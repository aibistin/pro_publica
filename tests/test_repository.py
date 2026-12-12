import sqlite3

from pp990.models import Organization
from pp990.parsing.irs_xml import parse_return
from pp990.storage import FilingRow, Repository
from tests.conftest import PRINCETON, fixture_bytes


def _org(name: str = "Princeton University") -> Organization:
    return Organization(ein=PRINCETON, name=name, city="Princeton", state="NJ")


def _filing(**kw) -> FilingRow:
    base = {"ein": PRINCETON, "tax_prd": 202406, "tax_prd_yr": 2024, "totrevenue": 100}
    return FilingRow(**{**base, **kw})


def test_schema_created(repo: Repository):
    with sqlite3.connect(repo.db_path) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {
        "organizations",
        "filings",
        "schedule_entries",
        "schedule_fields",
        "v_schedule_r_partnerships",
        "v_schedule_d_investments",
    } <= names


def test_upsert_is_in_place(repo: Repository):
    repo.upsert_organization(_org())
    first = repo.get_organization(PRINCETON)
    repo.upsert_organization(_org("Princeton Univ (renamed)"))
    second = repo.get_organization(PRINCETON)
    assert second["name"] == "Princeton Univ (renamed)"
    assert second["first_saved_at"] == first["first_saved_at"]
    assert len(repo.list_organizations()) == 1


def test_filing_upsert_keeps_known_values(repo: Repository):
    repo.upsert_organization(_org())
    repo.upsert_filing(_filing(object_id="123456789012345678"))
    repo.upsert_filing(_filing(totrevenue=None, object_id=None, totassetsend=5))
    [row] = repo.list_filings(PRINCETON)
    assert row["totrevenue"] == 100
    assert row["object_id"] == "123456789012345678"
    assert row["totassetsend"] == 5


def test_replace_schedules_and_views(repo: Repository):
    repo.upsert_organization(_org())
    repo.upsert_filing(_filing())
    parsed = parse_return(fixture_bytes("sample_990.xml"))
    count = repo.replace_schedules(PRINCETON, 202406, "202511349349305891", parsed)
    assert count == len(parsed.entries)
    # Re-running replaces rather than duplicates
    repo.replace_schedules(PRINCETON, 202406, "202511349349305891", parsed)
    assert len(repo.list_schedule_entries(PRINCETON)) == count
    assert repo.list_filings(PRINCETON)[0]["schedules_status"] == "saved"

    part3 = repo.list_schedule_entries(PRINCETON, schedule="R", part="III")
    assert next(e["name"] for e in part3) == "ALPHA VENTURE PARTNERS FUND III LP"
    assert part3[0]["data"]["OwnershipPct"] == "0.320000"

    with repo.connect() as conn:
        rows = conn.execute(
            "SELECT relationship, partnership, ownership_pct, share_eoy_assets "
            "FROM v_schedule_r_partnerships ORDER BY partnership"
        ).fetchall()
        invest = conn.execute("SELECT description, book_value FROM v_schedule_d_investments").fetchall()
    assert next(tuple(r) for r in rows) == (
        "related",
        "ALPHA VENTURE PARTNERS FUND III LP",
        "0.320000",
        75000000,
    )
    assert ("unrelated", "GAMMA CREDIT OPPORTUNITIES LP") in [(r[0], r[1]) for r in rows]
    assert ("PRIVATE EQUITY FUNDS", 9876543210) in [tuple(r) for r in invest]


def test_status_does_not_downgrade_saved(repo: Repository):
    repo.upsert_organization(_org())
    repo.upsert_filing(_filing())
    repo.replace_schedules(PRINCETON, 202406, None, parse_return(fixture_bytes("sample_990.xml")))
    repo.set_schedules_status(PRINCETON, 202406, "unavailable")
    assert repo.list_filings(PRINCETON)[0]["schedules_status"] == "saved"


def test_delete_cascades(repo: Repository):
    repo.upsert_organization(_org())
    repo.upsert_filing(_filing())
    repo.replace_schedules(PRINCETON, 202406, None, parse_return(fixture_bytes("sample_990.xml")))
    assert repo.delete_organization(PRINCETON)
    assert repo.list_filings(PRINCETON) == []
    assert repo.list_schedule_entries(PRINCETON) == []
    assert repo.list_schedule_fields(PRINCETON) == []
    assert not repo.delete_organization(PRINCETON)

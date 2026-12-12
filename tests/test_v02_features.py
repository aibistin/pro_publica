"""Schedule F, import paths (link, folder, re-parse), investments view and entity search."""

import pytest
from fastapi.testclient import TestClient

from pp990 import investments as inv
from pp990.api import create_api
from pp990.client import check_xml_link, object_id_from_text
from pp990.errors import XmlUnavailableError
from pp990.parsing.irs_xml import parse_return
from pp990.ui.gradio_app import UiHandlers
from tests.conftest import OBJECT_ID_2024, PRINCETON, S3_LINK, fixture_bytes

XML = fixture_bytes("sample_990.xml")


# ----------------------------------------------------------------- parsing


def test_schedule_f_regions():
    parsed = parse_return(XML)
    regions = [e for e in parsed.entries if e.schedule == "F" and e.part == "I"]
    assert [(r.name, r.amount, r.description) for r in regions] == [
        ("Europe (Including Iceland and Greenland)", 812_000_000, "Investments"),
        ("East Asia and the Pacific", 1_250_000_000, "Investments"),
    ]
    fields = {f.path: f.value for f in parsed.fields if f.schedule == "F"}
    assert fields["ForeignPartnershipInd"] == "true"


# ----------------------------------------------------------- links and ids


@pytest.mark.parametrize(
    "url",
    [
        S3_LINK,
        "https://pp-990-xml.s3.amazonaws.com/202511349349305891_public.xml",
        "https://projects.propublica.org/nonprofits/download-xml?object_id=202511349349305891",
    ],
)
def test_accepts_propublica_links(url):
    check_xml_link(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://pp-990-xml.s3.us-east-1.amazonaws.com/x_public.xml",
        "https://evil.example.com/202511349349305891_public.xml",
        "https://pp-990-xml.s3.amazonaws.com.evil.com/x.xml",
        "https://projects.propublica.org/nonprofits/organizations/1",
        "file:///etc/passwd",
        "not a url",
    ],
)
def test_rejects_other_links(url):
    with pytest.raises(ValueError):
        check_xml_link(url)


def test_object_id_from_text():
    assert object_id_from_text("202602759349300800_public.xml") == "202602759349300800"
    assert object_id_from_text(S3_LINK) == OBJECT_ID_2024
    assert object_id_from_text("990.xml") is None


def test_expired_link_message(make_client):
    with pytest.raises(XmlUnavailableError, match="expired"):
        make_client().fetch_xml_link(S3_LINK + "&expired=1")


# ------------------------------------------------------------------ service


def test_missing_then_import_from_link(make_service):
    service = make_service()  # automatic download is blocked (403)
    service.save(PRINCETON, [202406, 202306])
    missing = service.missing_xml()
    assert {m.tax_prd for m in missing} == {202406, 202306}
    m = next(m for m in missing if m.tax_prd == 202406)
    assert m.xml_url.endswith(OBJECT_ID_2024) and m.full_url.endswith(f"{OBJECT_ID_2024}/full")

    result = service.import_from_link(S3_LINK)
    assert result.tax_prd == 202406 and result.object_id == OBJECT_ID_2024
    assert {m.tax_prd for m in service.missing_xml()} == {202306}


def test_import_folder(make_service, tmp_path, repo):
    (tmp_path / f"{OBJECT_ID_2024}_public.xml").write_bytes(XML)
    (tmp_path / "notes.xml").write_bytes(b"<?xml version='1.0'?><notes/>")
    (tmp_path / "ignore.txt").write_text("hi")
    outcomes = make_service(xml_available={}).import_folder(tmp_path)
    assert [(o.source, o.ok) for o in outcomes] == [
        ("202511349349305891_public.xml", True),
        ("notes.xml", False),
    ]
    assert repo.list_schedule_entries(PRINCETON)


def test_import_folder_missing(make_service, tmp_path):
    with pytest.raises(ValueError, match="not found"):
        make_service(xml_available={}).import_folder(tmp_path / "nope")


def test_import_uses_saved_object_id_when_name_has_none(make_service, settings):
    service = make_service()
    service.save(PRINCETON, [202406])
    result = service.import_xml(XML, "download.xml")
    assert result.object_id == OBJECT_ID_2024
    assert (settings.xml_dir / "210634501" / f"{OBJECT_ID_2024}.xml").is_file()


def test_reparse_saved(make_service, repo):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406])
    with repo.connect() as conn:
        conn.execute("DELETE FROM schedule_entries")
    outcomes = service.reparse_saved()
    assert [o.ok for o in outcomes] == [True]
    assert repo.list_schedule_entries(PRINCETON)


def test_investments_view(make_service):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406, 202306])  # 202306 has no XML available
    view = service.investments(PRINCETON)
    assert view.tax_periods == [202406]
    assert [m.tax_prd for m in view.missing] == [202306]

    names = [e.name for e in view.entities]
    assert names[0] == "ALPHA VENTURE PARTNERS FUND III LP"  # largest share of assets first
    assert "PRINCO BLOCKER CORP" in names and "GAMMA CREDIT OPPORTUNITIES LP" in names
    alpha = view.entities[0]
    assert alpha.relationship == "Related partnership"
    assert alpha.ownership_pct == 32.0 and alpha.general_partner is False
    assert alpha.domicile == "DE"

    cats = {(a.category, a.amount) for a in view.assets}
    assert ("PRIVATE EQUITY FUNDS", 9_876_543_210) in cats
    assert ("Total - other securities", 14_456_433_333) in cats
    assert ("Endowment - end of current year", 34_100_000_000) in cats

    assert next(f.region for f in view.foreign) == "East Asia and the Pacific"
    assert any("foreign partnership" in f for f in view.foreign_flags)


def test_investments_requires_saved_org(make_service):
    with pytest.raises(ValueError, match="not saved"):
        make_service(xml_available={}).investments(PRINCETON)


def test_search_entities(make_service):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406])
    matches = service.search_entities("venture")
    assert [m.name for m in matches] == ["ALPHA VENTURE PARTNERS FUND III LP"]
    assert matches[0].organization == "Princeton University"
    assert service.search_entities("100%_nothing") == []
    with pytest.raises(ValueError):
        service.search_entities("a")


@pytest.mark.parametrize(
    ("raw", "expected"), [("0.32", 32.0), ("1.000000", 100.0), ("45", 45.0), (None, None), ("x", None)]
)
def test_ownership_percent(raw, expected):
    assert inv.ownership_percent(raw) == expected


# --------------------------------------------------------------- api and ui


def test_api_endpoints(make_service, tmp_path):
    api = TestClient(create_api(make_service()))
    api.post(f"/api/organizations/{PRINCETON}/save", json={"tax_periods": [202406]})
    assert api.get("/api/xml/missing").json()[0]["tax_prd"] == 202406
    bad = api.post("/api/xml/import-link", json={"url": "https://example.com/x.xml"})
    assert bad.status_code == 400
    assert api.post("/api/xml/import-link", json={"url": S3_LINK}).status_code == 200
    assert api.get("/api/xml/missing").json() == []
    view = api.get(f"/api/saved/{PRINCETON}/investments").json()
    assert view["entities"][0]["name"] == "ALPHA VENTURE PARTNERS FUND III LP"
    assert api.get("/api/entities/search", params={"q": "blocker"}).json()[0]["name"] == "PRINCO BLOCKER CORP"
    assert api.post("/api/xml/reparse", json={}).status_code == 200
    (tmp_path / "a.xml").write_bytes(XML)
    assert api.post("/api/xml/import-folder", json={"folder": str(tmp_path)}).json()[0]["ok"]


def test_ui_handlers(make_service):
    h = UiHandlers(make_service())
    h.service.save(PRINCETON, [202406])
    missing, button = h.missing()
    assert "Open XML" in missing and button["interactive"] is True
    text, missing, button, cleared = h.import_link(S3_LINK)
    assert "Imported" in text and "Every saved year" in missing and cleared == ""
    assert button["interactive"] is False  # nothing left to download

    out = h.investments_for_org(str(PRINCETON))
    period_update, summary, entities, assets, foreign, answers, xlsx, csv = out
    # Opens on the latest year, with "All years" offered last
    assert period_update["value"] == "202406"
    assert period_update["choices"][-1][1] == ""
    # Download buttons are armed with real files as soon as an organization is chosen
    assert xlsx["interactive"] and xlsx["value"].endswith(".xlsx")
    assert csv["interactive"] and csv["value"].endswith(".zip")
    assert "Princeton University" in summary and "In 2024-06" in summary
    assert entities.iloc[0]["Name"] == "ALPHA VENTURE PARTNERS FUND III LP"
    assert entities.iloc[0]["Ownership"] == "32%"
    assert "Period" not in entities.columns  # one year: the period column would be redundant
    assert not assets.empty and not foreign.empty
    assert list(answers.columns) == ["Question", "2024"]

    table, note = h.search_entities("partners")
    assert len(table) == 1 and "1 saved organization" in note

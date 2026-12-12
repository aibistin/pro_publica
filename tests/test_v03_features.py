"""Trends series, CSV/Excel exports and the read-only SQL box."""

import sqlite3
import zipfile

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pp990 import trends
from pp990.api import create_api
from pp990.exports import safe_name, write_csv, write_excel
from pp990.parsing.irs_xml import parse_return
from pp990.sql import QueryError, run_query
from pp990.ui import formatting as fmt
from pp990.ui.gradio_app import UiHandlers
from tests.conftest import OBJECT_ID_2024, PRINCETON, fixture_bytes

XML = fixture_bytes("sample_990.xml")


@pytest.fixture
def saved(make_service):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406, 202306, 202206])
    return service


# ------------------------------------------------------------------- parsing


def test_main_form_totals_are_captured():
    xml = XML.replace(
        b"<TotalRevenueAmt>3208577000</TotalRevenueAmt>",
        b"<CYTotalRevenueAmt>3208577000</CYTotalRevenueAmt><TotalAssetsEOYAmt>45000000000</TotalAssetsEOYAmt>",
    )
    fields = {f.path: f.value for f in parse_return(xml).fields if f.schedule == "990"}
    assert fields == {"CYTotalRevenueAmt": "3208577000", "TotalAssetsEOYAmt": "45000000000"}
    assert "990" not in parse_return(xml).schedules_present


# -------------------------------------------------------------------- trends


def _entry(tax_prd, schedule, part, group, amount=None, description=None, **data):
    return {
        "tax_prd": tax_prd,
        "schedule": schedule,
        "part": part,
        "group_name": group,
        "amount": amount,
        "description": description,
        "data": {k: str(v) for k, v in data.items()},
    }


def test_financials_fall_back_to_xml_totals():
    filings = [
        {"tax_prd": 202406, "totrevenue": 100, "totfuncexpns": 90, "totassetsend": 500, "totliabend": 50},
        {
            "tax_prd": 202506,
            "totrevenue": None,
            "totfuncexpns": None,
            "totassetsend": None,
            "totliabend": None,
        },
    ]
    fields = [{"tax_prd": 202506, "schedule": "990", "path": "CYTotalRevenueAmt", "value": "120"}]
    df = trends.financials(filings, fields)
    revenue = df[df.measure == "Revenue"].set_index("fiscal_year")
    assert revenue.amount.to_dict() == {2024: 100, 2025: 120}
    assert revenue.loc[2025, "source"] == "990 XML"
    assert 2025 not in set(df[df.measure == "Assets"].fiscal_year)  # no data, no invented point


def test_endowment_history_newest_filing_wins():
    entries = [
        _entry(202406, "D", "V", "CYEndwmtFundGrp", EndYearBalanceAmt=10),
        _entry(202406, "D", "V", "CYMinus1YrEndwmtFundGrp", EndYearBalanceAmt=9),
        _entry(202306, "D", "V", "CYEndwmtFundGrp", EndYearBalanceAmt=8),  # restated later as 9
        _entry(202306, "D", "V", "CYMinus1YrEndwmtFundGrp", EndYearBalanceAmt=7),
    ]
    df = trends.endowment(entries).set_index("fiscal_year")
    assert df.amount.to_dict() == {2022: 7, 2023: 9, 2024: 10}


def test_investment_categories_fold_into_other():
    entries = [
        _entry(202406, "D", "VII", "OtherSecuritiesGrp", amount=100 - i, description=f"CAT {i}")
        for i in range(10)
    ]
    df = trends.investment_categories(entries)
    assert df.measure.nunique() == trends.MAX_CATEGORIES + 1
    assert df[df.measure == "Other"].amount.item() == 93 + 92 + 91
    assert fmt.category_order(df)[0] == "Cat 0" and fmt.category_order(df)[-1] == "Other"


def test_foreign_split():
    entries = [
        _entry(
            202406,
            "F",
            "I",
            "AccountActivitiesOutsideUSGrp",
            TypeOfActivitiesConductedTxt="Investments",
            RegionTotalExpendituresAmt=5,
        ),
        _entry(
            202406,
            "F",
            "I",
            "AccountActivitiesOutsideUSGrp",
            TypeOfActivitiesConductedTxt="Education",
            RegionTotalExpendituresAmt=3,
        ),
        _entry(
            202406,
            "F",
            "I",
            "AccountActivitiesOutsideUSGrp",
            TypeOfActivitiesConductedTxt="investment mgmt",
            RegionTotalExpendituresAmt=2,
        ),
    ]
    df = trends.foreign_investments(entries).set_index("measure")
    assert df.amount.to_dict() == {"Investments abroad": 7, "Other activity abroad": 3}


def test_chart_frame_scales_and_colors_follow_series():
    df = pd.DataFrame(
        {
            "fiscal_year": [2023, 2024],
            "measure": ["Assets", "Liabilities"],
            "amount": [2.5e9, 1.0e9],
            "source": ["x", "x"],
        }
    )
    frame, colors, unit = fmt.chart_frame(df, ["Liabilities", "Assets"])
    assert unit == "USD billions" and list(frame.Value) == [2.5, 1.0]
    assert colors == {"Liabilities": fmt.SERIES_COLORS[0], "Assets": fmt.SERIES_COLORS[1]}
    assert fmt.chart_frame(df.assign(amount=[5e6, 1e6]))[2] == "USD millions"


def test_service_trends(saved):
    series = saved.trends(PRINCETON)
    assert set(series) == {"financials", "endowment", "investment_categories", "foreign_investments"}
    assert set(series["financials"].fiscal_year) == {2022, 2023, 2024}
    assert not series["endowment"].empty and not series["investment_categories"].empty


def test_trends_requires_saved_org(make_service):
    with pytest.raises(ValueError, match="not saved"):
        make_service(xml_available={}).trends(PRINCETON)


# -------------------------------------------------------------------- export


def test_excel_keeps_numbers(tmp_path):
    frames = {"Sheet / one?": pd.DataFrame({"name": ["A"], "amount": [1_234_567_890]})}
    path = write_excel(frames, "Princeton: 21-0634501", tmp_path)
    assert path.name == "Princeton 21-0634501.xlsx"
    back = pd.read_excel(path, sheet_name=None)
    assert list(back) == ["Sheet one"]
    assert back["Sheet one"].amount.item() == 1_234_567_890


def test_csv_single_and_zip(tmp_path):
    one = write_csv({"a": pd.DataFrame({"x": [1]})}, "one", tmp_path)
    assert one.suffix == ".csv" and one.read_text(encoding="utf-8-sig").splitlines() == ["x", "1"]
    many = write_csv({"a": pd.DataFrame({"x": [1]}), "b": pd.DataFrame({"y": [2]})}, "many", tmp_path)
    assert zipfile.ZipFile(many).namelist() == ["a.csv", "b.csv"]


def test_safe_name():
    assert safe_name("NYU & Co's / FY2024") == "NYU Cos FY2024"
    assert "/" not in safe_name("a/b") and safe_name("???") == "export"


def test_export_investments(saved):
    path = saved.export_investments(PRINCETON, "xlsx")
    sheets = pd.read_excel(path, sheet_name=None)
    assert list(sheets) == ["Schedule R entities", "Schedule D assets", "Schedule F abroad", "Trends"]
    assert "ALPHA VENTURE PARTNERS FUND III LP" in set(sheets["Schedule R entities"].name)
    assert saved.export_investments(PRINCETON, "csv").suffix == ".zip"


# ----------------------------------------------------------------------- SQL


def test_select_works(saved):
    result = saved.run_sql("SELECT name, ein FROM organizations;")
    assert result.columns == ["name", "ein"] and result.rows == [("Princeton University", PRINCETON)]


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM organizations",
        "UPDATE organizations SET name = 'x'",
        "INSERT INTO organizations (ein, strein, name, first_saved_at, last_fetched_at)"
        " VALUES (1, '', 'x', '', '')",
        "DROP TABLE organizations",
        "CREATE TABLE t (x)",
        "ATTACH DATABASE '/tmp/evil.db' AS evil",
        "PRAGMA query_only = OFF",
        "SELECT 1; DELETE FROM organizations",
    ],
)
def test_writes_are_refused(saved, query):
    with pytest.raises(QueryError):
        saved.run_sql(query)
    assert saved.run_sql("SELECT COUNT(*) FROM organizations").rows == [(1,)]


def test_example_queries_all_run(saved):
    from pp990.sql import EXAMPLE_QUERIES

    for name, query in EXAMPLE_QUERIES.items():
        assert saved.run_sql(query).columns, name


def test_row_cap_and_timeout(tmp_path):
    db = tmp_path / "x.db"
    sqlite3.connect(db).close()
    capped = run_query(
        db,
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 50) SELECT i FROM n",
        max_rows=10,
    )
    assert len(capped.rows) == 10 and capped.truncated
    with pytest.raises(QueryError, match="longer than"):
        run_query(
            db,
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT COUNT(*) FROM n",
            timeout_seconds=0.3,
        )


def test_empty_query(saved):
    with pytest.raises(QueryError, match="Type a query"):
        saved.run_sql("   ")


def test_schema_lists_tables_and_views(saved):
    tables = {t.name: t for t in saved.schema()}
    assert {"organizations", "filings", "schedule_entries", "v_schedule_r_partnerships"} <= set(tables)
    assert tables["organizations"].kind == "table" and tables["organizations"].rows == 1
    assert tables["v_schedule_r_partnerships"].kind == "view"
    filings = {c.name: c for c in tables["filings"].columns}
    assert filings["ein"].key == "primary key, → organizations.ein"
    assert filings["tax_prd"].key == "primary key"
    assert filings["tax_prd"].type == "INTEGER" and "YYYYMM" in filings["tax_prd"].description


def test_every_column_is_documented(saved):
    for table in saved.schema():
        assert table.description, table.name
        for column in table.columns:
            assert column.description, f"{table.name}.{column.name}"


def test_readonly_pragmas_allowed(saved):
    rows = saved.run_sql("SELECT name, type FROM pragma_table_info('filings')").rows
    assert ("tax_prd", "INTEGER") in rows
    assert saved.run_sql("PRAGMA table_info(organizations)").rows
    for query in ("PRAGMA user_version = 99", "PRAGMA journal_mode = DELETE", "PRAGMA writable_schema = 1"):
        with pytest.raises(QueryError):
            saved.run_sql(query)


# ---------------------------------------------------------------- API and UI


def test_api(saved):
    api = TestClient(create_api(saved))
    assert set(api.get(f"/api/saved/{PRINCETON}/trends").json()) >= {"financials", "endowment"}
    body = api.post("/api/sql", json={"query": "SELECT ein FROM organizations"}).json()
    assert body["rows"] == [[PRINCETON]] and body["truncated"] is False
    assert api.post("/api/sql", json={"query": "DELETE FROM organizations"}).status_code == 400
    export = api.get(f"/api/saved/{PRINCETON}/investments/export", params={"format": "csv"})
    assert export.status_code == 200 and export.content[:2] == b"PK"
    xlsx = api.post("/api/sql/export", json={"query": "SELECT 1 AS one", "format": "xlsx"})
    assert xlsx.status_code == 200
    schema = api.get("/api/sql/schema").json()
    assert "organizations" in {t["name"] for t in schema["tables"]} and "filings" in schema["relationships"]
    assert api.get("/api/sql/examples").json()


def test_ui_handlers(saved):
    h = UiHandlers(saved)
    note, income, balance, endow, cats, abroad, table, cat_pick = h.show_trends(str(PRINCETON))
    assert cat_pick["value"] == cat_pick["choices"] and cat_pick["choices"]
    assert "Fiscal years 2022-2024" in note
    assert income["visible"] and income["y_title"] == "USD billions"
    assert set(income["value"].Series) == {"Revenue", "Expenses"}
    assert all(c["visible"] for c in (balance, endow, cats, abroad))
    assert not table.empty
    df, status, xlsx, csv = h.run_sql("SELECT name FROM organizations")
    assert xlsx["interactive"] and xlsx["value"].endswith(".xlsx") and csv["value"].endswith(".csv")
    assert df["visible"] and list(df["value"].name) == ["Princeton University"] and "1 row" in status
    assert h.export_sql("SELECT 1", "csv")["value"].endswith(".csv")
    assert h.export_investments(str(PRINCETON), "", "xlsx")["value"].endswith(".xlsx")
    assert h.export_investments(None, "", "xlsx")["interactive"] is False
    assert h.export_sql("DELETE FROM organizations", "csv")["interactive"] is False
    overview, pick, columns, info = h.schema()
    assert "organizations" in set(overview.Name) and pick["value"] in set(overview.Name)
    assert not columns.empty and "rows" in info
    query, tabs = h.start_query("filings")
    assert query.startswith("SELECT *") and "FROM filings" in query and tabs["selected"] == "sql-query"


def test_saved_xml_is_reread_once_after_parser_update(saved, repo):
    repo.set_meta("parser_version", "1")
    with repo.connect() as conn:
        conn.execute("DELETE FROM schedule_fields WHERE schedule = 'D'")
    outcomes = saved.refresh_parsed_data()
    assert outcomes and all(o.ok for o in outcomes)
    assert repo.list_schedule_fields(PRINCETON, schedule="D")
    assert saved.refresh_parsed_data() == []  # only once per parser version


def test_state_choices():
    values = [v for _, v in fmt.STATE_CHOICES]
    assert values[0] == "" and len(values) == len(set(values)) == 1 + 51 + 5 + 1
    assert ("New Jersey (NJ)", "NJ") in fmt.STATE_CHOICES and values[-1] == "ZZ"


def test_search_handler_passes_state_filter(saved, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        saved, "search", lambda q, page=0, state=None: seen.update(state=state) or saved.client.search(q)
    )
    h = UiHandlers(saved)
    h.new_search("princeton", "NJ")
    assert seen["state"] == "NJ"
    h.new_search("princeton", "")
    assert seen["state"] is None

import pytest
from fastapi.testclient import TestClient

from pp990.api import create_api
from pp990.models import SearchResult
from pp990.ui import formatting as fmt
from pp990.ui.gradio_app import UiHandlers, build_ui
from tests.conftest import OBJECT_ID_2024, PRINCETON, fixture_bytes

XML = fixture_bytes("sample_990.xml")


@pytest.fixture
def api(make_service):
    return TestClient(create_api(make_service(xml_available={OBJECT_ID_2024: XML})))


class TestApi:
    def test_search(self, api):
        body = api.get("/api/search", params={"q": "princeton"}).json()
        assert body["organizations"][0]["ein"] == PRINCETON

    def test_preview_save_and_read_back(self, api):
        preview = api.get(f"/api/organizations/{PRINCETON}/preview").json()
        assert preview["organization"]["name"] == "Princeton University"
        report = api.post(f"/api/organizations/{PRINCETON}/save", json={"tax_periods": [202406]}).json()
        assert report["years"][0]["schedules_status"] == "saved"
        saved = api.get("/api/saved").json()
        assert saved[0]["ein"] == PRINCETON and saved[0]["filing_count"] == 1
        sched = api.get(f"/api/saved/{PRINCETON}/schedules", params={"schedule": "R", "part": "III"}).json()
        assert sched["entries"][0]["name"] == "ALPHA VENTURE PARTNERS FUND III LP"
        assert api.delete(f"/api/saved/{PRINCETON}").json() == {"deleted": True}
        assert api.delete(f"/api/saved/{PRINCETON}").status_code == 404

    @pytest.mark.parametrize("schedule", ["D", "F", "R"])
    def test_schedule_filter(self, api, schedule):
        api.post(f"/api/organizations/{PRINCETON}/save", json={"tax_periods": [202406]})
        resp = api.get(f"/api/saved/{PRINCETON}/schedules", params={"schedule": schedule})
        assert resp.status_code == 200
        assert {e["schedule"] for e in resp.json()["entries"]} == {schedule}

    def test_schedule_filter_rejects_unknown(self, api):
        resp = api.get(f"/api/saved/{PRINCETON}/schedules", params={"schedule": "X"})
        assert resp.status_code == 422

    def test_errors(self, api):
        assert api.get("/api/organizations/999999999/preview").status_code == 404
        resp = api.post(f"/api/organizations/{PRINCETON}/save", json={"tax_periods": [199912]})
        assert resp.status_code == 400

    def test_import_xml(self, api):
        resp = api.post("/api/xml/import", files={"file": (f"{OBJECT_ID_2024}.xml", XML, "text/xml")})
        assert resp.status_code == 200 and resp.json()["schedule_entries"] > 0
        bad = api.post("/api/xml/import", files={"file": ("x.xml", b"<html/>", "text/xml")})
        assert bad.status_code == 400


class TestFormatting:
    @pytest.mark.parametrize(
        ("value", "text"),
        [(None, ""), (950, "$950"), (12_500, "$12.5K"), (3_208_577_000, "$3.2B"), (-2_500_000, "-$2.5M")],
    )
    def test_money(self, value, text):
        assert fmt.money(value) == text

    def test_empty_search(self):
        result = SearchResult(query="x", total_results=0, num_pages=0, cur_page=0, organizations=[])
        assert fmt.search_table(result).empty
        assert "No organizations" in fmt.search_status(result)


class TestUiHandlers:
    def test_full_flow(self, make_service, tmp_path):
        h = UiHandlers(make_service(xml_available={OBJECT_ID_2024: XML}))
        _table, status, eins, _page, _pages = h.new_search("princeton", "")
        assert eins[0] == PRINCETON and "matches" in status

        out = h.load_preview(str(PRINCETON))
        assert out[0] == str(PRINCETON) and "Princeton University" in out[1]
        choices = out[3]["choices"]
        assert ("2024-06 (XML)", "202406") in choices

        confirm_text, _ = h.ask_confirm(str(PRINCETON), ["202406"], True)
        assert "Save Princeton University" in confirm_text

        result_md, result_df, *_ = h.confirm_save(str(PRINCETON), ["202406"], True)
        assert "Saved Princeton University" in result_md
        assert result_df["value"].iloc[0]["Schedules"] == "saved"

        filings, _, entries, fields, _rows, _details = h.show_saved(str(PRINCETON))
        assert len(filings) == 1 and not entries.empty and not fields.empty
        entries, *_ = h.filter_schedules(str(PRINCETON), "202406", "R", "vi")
        assert list(entries["Name"]) == ["GAMMA CREDIT OPPORTUNITIES LP"]

        xml_file = tmp_path / f"{OBJECT_ID_2024}.xml"
        xml_file.write_bytes(XML)
        text, _missing, _button = h.import_files([str(xml_file)])
        assert "✅" in text

    def test_ui_builds(self, make_service):
        assert build_ui(make_service(xml_available={})) is not None

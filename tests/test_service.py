import pytest

from pp990.errors import XmlParseError
from tests.conftest import OBJECT_ID_2024, PRINCETON, fixture_bytes

XML = fixture_bytes("sample_990.xml")


def test_preview_merges_api_and_html(make_service):
    preview = make_service(xml_available={}).preview(PRINCETON)
    years = {y.tax_prd: y for y in preview.years}
    # 202506 is only on the HTML page (the API extract lags); 201006 is PDF-only
    assert set(years) == {202506, 202406, 202306, 202206, 201006}
    assert years[202506].object_id and not years[202506].has_extract
    assert years[202406].object_id == OBJECT_ID_2024 and years[202406].has_extract
    assert years[201006].object_id is None and years[201006].pdf_url
    assert [y.tax_prd for y in preview.years] == sorted(years, reverse=True)
    assert not preview.already_saved


def test_preview_writes_nothing(make_service, repo):
    make_service(xml_available={}).preview(PRINCETON)
    assert repo.list_organizations() == []


def test_save_selected_years_with_schedules(make_service, repo, settings):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    report = service.save(PRINCETON, [202406, 201006])
    by_year = {y.tax_prd: y for y in report.years}
    assert by_year[202406].schedules_status == "saved"
    assert by_year[202406].schedule_entries > 0
    assert by_year[201006].schedules_status == "skipped"
    assert {f["tax_prd"] for f in repo.list_filings(PRINCETON)} == {202406, 201006}
    assert (settings.xml_dir / "210634501" / f"{OBJECT_ID_2024}.xml").is_file()  # cached for next time

    preview = service.preview(PRINCETON)
    assert preview.already_saved
    assert {y.tax_prd for y in preview.years if y.already_saved} == {202406, 201006}


def test_save_reports_unavailable_xml(make_service, repo):
    report = make_service().save(PRINCETON, [202506])  # mocked 403 security check
    [year] = report.years
    assert year.filing_saved
    assert year.schedules_status == "unavailable"
    assert year.xml_url and "download-xml" in year.xml_url
    assert repo.list_filings(PRINCETON)[0]["schedules_status"] == "unavailable"
    assert "XML not yet available for 1" in report.summary


def test_resave_updates_in_place(make_service, repo):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406])
    first = len(repo.list_schedule_entries(PRINCETON))
    service.save(PRINCETON, [202406])
    assert len(repo.list_filings(PRINCETON)) == 1
    assert len(repo.list_schedule_entries(PRINCETON)) == first


def test_save_without_schedules(make_service, repo):
    report = make_service(xml_available={OBJECT_ID_2024: XML}).save(
        PRINCETON, [202406], include_schedules=False
    )
    assert report.years[0].schedules_status == "not_requested"
    assert repo.list_schedule_entries(PRINCETON) == []


def test_save_rejects_unknown_period(make_service):
    with pytest.raises(ValueError, match="199912"):
        make_service(xml_available={}).save(PRINCETON, [199912])


def test_save_rejects_xml_for_other_ein(make_service):
    other = XML.replace(b"<EIN>210634501</EIN>", b"<EIN>999999999</EIN>", 1)
    report = make_service(xml_available={OBJECT_ID_2024: other}).save(PRINCETON, [202406])
    assert report.years[0].schedules_status == "error"
    assert "99-9999999" in report.years[0].message


def test_import_xml_for_unsaved_org(make_service, repo):
    service = make_service(xml_available={})
    result = service.import_xml(XML, f"{OBJECT_ID_2024}.xml")
    assert result.ein == PRINCETON and result.tax_prd == 202406
    assert result.object_id == OBJECT_ID_2024
    assert repo.get_organization(PRINCETON)["name"] == "Princeton University"
    [filing] = repo.list_filings(PRINCETON)
    assert filing["schedules_status"] == "saved" and filing["totrevenue"] is not None


def test_import_rejects_non_990(make_service):
    with pytest.raises(XmlParseError):
        make_service(xml_available={}).import_xml(b"<html></html>", "x.xml")


def test_search_requires_text(make_service):
    with pytest.raises(ValueError):
        make_service(xml_available={}).search("   ")

import httpx
import pytest

from pp990.client import ProPublicaClient
from pp990.errors import OrganizationNotFoundError, XmlUnavailableError
from tests.conftest import OBJECT_ID_2024, PRINCETON


def test_search(make_client):
    result = make_client().search("princeton")
    assert result.total_results > 0
    assert result.organizations[0].ein == PRINCETON
    assert result.organizations[0].name == "Princeton University"


def test_search_sends_filters(settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.url.params)
        return httpx.Response(
            200, json={"total_results": 0, "num_pages": 0, "cur_page": 1, "organizations": []}
        )

    client = ProPublicaClient(settings, http=httpx.Client(transport=httpx.MockTransport(handler)))
    client.search("museum", page=1, state="nj", ntee=2, c_code=3)
    assert seen == {"q": "museum", "page": "1", "state[id]": "NJ", "ntee[id]": "2", "c_code[id]": "3"}


def test_search_without_matches_returns_empty(make_client):
    result = make_client().search("zzznomatch")
    assert result.total_results == 0 and result.organizations == []


def test_get_organization_merges_filings(make_client):
    detail = make_client().get_organization("21-0634501")
    assert detail.organization.name == "Princeton University"
    assert detail.organization.strein == "21-0634501"
    periods = {f.tax_prd: f for f in detail.filings}
    assert set(periods) == {202406, 202306, 202206, 201006}
    assert periods[202406].has_extract and periods[202406].totrevenue is not None
    assert not periods[201006].has_extract and periods[201006].pdf_url


def test_unknown_organization(make_client):
    with pytest.raises(OrganizationNotFoundError):
        make_client().get_organization(999999999)


def test_filing_index(make_client):
    docs = make_client().get_filing_index(PRINCETON)
    assert any(d.object_id == OBJECT_ID_2024 for d in docs)


def test_fetch_xml_reports_security_check(make_client):
    with pytest.raises(XmlUnavailableError) as info:
        make_client(xml_status=403).fetch_xml(OBJECT_ID_2024)
    assert "security check" in str(info.value)
    assert info.value.download_url.endswith(f"object_id={OBJECT_ID_2024}")


def test_fetch_xml_success(make_client):
    content = make_client(xml_status=200).fetch_xml(OBJECT_ID_2024)
    assert content.lstrip().startswith(b"<?xml")


def test_retries_server_errors(settings, monkeypatch):
    monkeypatch.setattr("pp990.client.time.sleep", lambda s: None)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503)
        return httpx.Response(
            200, json={"total_results": 0, "num_pages": 0, "cur_page": 0, "organizations": []}
        )

    client = ProPublicaClient(settings, http=httpx.Client(transport=httpx.MockTransport(handler)))
    client.search("x")
    assert len(calls) == 3

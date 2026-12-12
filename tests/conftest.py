"""Shared fixtures. No test touches the network unless it is marked ``live``."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from pp990.client import ProPublicaClient
from pp990.config import Settings
from pp990.errors import XmlUnavailableError
from pp990.service import ResearchService
from pp990.storage import Repository
from pp990.xml_sources import CachedXmlSource, LocalXmlCache, ProPublicaXmlSource

FIXTURES = Path(__file__).parent / "fixtures"
PRINCETON = 210634501
# object_id of the FY June 2024 990 in the HTML fixture
OBJECT_ID_2024 = "202511349349305891"
S3_EXPIRED = (
    b'<?xml version="1.0" encoding="UTF-8"?><Error><Code>AccessDenied</Code>'
    b"<Message>Request has expired</Message></Error>"
)
S3_LINK = f"https://pp-990-xml.s3.us-east-1.amazonaws.com/{OBJECT_ID_2024}_public.xml?X-Amz-Signature=abc"
SECURITY_CHECK_HTML = b"<!DOCTYPE html><html><head><title>Security Check \xe2\x80\x94 ProPublica</title>"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(Settings(), data_dir=tmp_path / "data", min_request_interval=0.0)


def make_handler(xml_status: int = 403) -> Callable[[httpx.Request], httpx.Response]:
    """Mock ProPublica: JSON API + HTML page from fixtures; XML returns a security check."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host.startswith("pp-990-xml.s3"):
            if "expired" in str(request.url):
                return httpx.Response(403, content=S3_EXPIRED)
            return httpx.Response(200, content=fixture_bytes("sample_990.xml"))
        if path.endswith("/search.json"):
            if request.url.params.get("q") == "zzznomatch":
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, content=fixture_bytes("search_princeton.json"))
        if path.endswith(f"/organizations/{PRINCETON}.json"):
            return httpx.Response(200, content=fixture_bytes("org_210634501.json"))
        if path.endswith(".json"):
            return httpx.Response(404, json={"error": "not found"})
        if path.endswith(f"/organizations/{PRINCETON}"):
            return httpx.Response(200, content=fixture_bytes("org_210634501.html"))
        if path.endswith("/download-xml"):
            if xml_status == 200:
                return httpx.Response(200, content=fixture_bytes("sample_990.xml"))
            return httpx.Response(xml_status, content=SECURITY_CHECK_HTML)
        return httpx.Response(404)

    return handler


@pytest.fixture
def make_client(settings: Settings) -> Callable[..., ProPublicaClient]:
    def factory(xml_status: int = 403) -> ProPublicaClient:
        http = httpx.Client(transport=httpx.MockTransport(make_handler(xml_status)))
        return ProPublicaClient(settings, http=http)

    return factory


class FakeXmlSource:
    """Serves the sample XML for known object ids; everything else is unavailable."""

    def __init__(self, available: dict[str, bytes]) -> None:
        self.available = available
        self.requested: list[str] = []

    def get(self, object_id: str, ein: int | None = None) -> bytes:
        self.requested.append(object_id)
        if object_id in self.available:
            return self.available[object_id]
        raise XmlUnavailableError("blocked", object_id=object_id, download_url=f"https://x/{object_id}")


@pytest.fixture
def repo(settings: Settings) -> Repository:
    return Repository(settings.db_path)


@pytest.fixture
def make_service(settings: Settings, make_client, repo: Repository) -> Callable[..., ResearchService]:
    def factory(xml_available: dict[str, bytes] | None = None, xml_status: int = 403) -> ResearchService:
        """``xml_available`` given: use a fake XML source; otherwise go through the
        mocked ProPublica download link (403 security check by default)."""
        client = make_client(xml_status)
        cache = LocalXmlCache(settings.xml_dir)
        remote = FakeXmlSource(xml_available) if xml_available is not None else ProPublicaXmlSource(client)
        return ResearchService(client, repo, cache, CachedXmlSource(cache, remote))

    return factory

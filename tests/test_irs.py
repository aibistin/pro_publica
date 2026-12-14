"""IRS archive source: discovery, listing via range requests, extraction, caching."""

import io
import struct
import zipfile
import zlib

import httpx
import inflate64
import pytest

from pp990.errors import XmlUnavailableError
from pp990.irs import IrsArchive, IrsXmlSource
from pp990.xml_sources import CachedXmlSource, ChainedXmlSource, LocalXmlCache, ein_folder
from tests.conftest import OBJECT_ID_2024, PRINCETON, fixture_bytes

XML = fixture_bytes("sample_990.xml")
BASE = "https://irs.test/990/xml"
OLD_ID = "202300000000000077"


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def _zip_deflate64(name: str, data: bytes, crc: int | None = None) -> bytes:
    """``zipfile`` can't write Deflate64, so store the compressed bytes and correct the headers."""
    deflater = inflate64.Deflater()
    payload = deflater.deflate(data) + deflater.flush()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr(name, payload)
    raw = bytearray(buf.getvalue())
    crc = zlib.crc32(data) if crc is None else crc
    # Local header, then central directory: method, CRC and uncompressed size
    for start, shift in ((0, 0), (raw.rindex(b"PK\x01\x02"), 2)):
        struct.pack_into("<H", raw, start + shift + 8, 9)
        struct.pack_into("<I", raw, start + shift + 14, crc)
        struct.pack_into("<I", raw, start + shift + 22, len(data))
    return bytes(raw)


class FakeIrs:
    """Serves 2025_TEOS_XML_01A (filler) and 02A (has our return) with Range support."""

    def __init__(self) -> None:
        filler = {f"2025000000000000{i:02d}_public.xml": b"<?xml version='1.0'?><Return/>" for i in range(30)}
        self.archives = {
            "/990/xml/2025/2025_TEOS_XML_01A.zip": _zip(filler),
            "/990/xml/2025/2025_TEOS_XML_02A.zip": _zip({f"{OBJECT_ID_2024}_public.xml": XML}),
            # An older year, where the return sits in a sub-folder of the second archive
            "/990/xml/2023/2023_TEOS_XML_01A.zip": _zip(filler),
            "/990/xml/2023/2023_TEOS_XML_03A.zip": _zip({f"batch/{OLD_ID}_public.xml": XML}),
        }
        self.requests: list[tuple[str, str, str | None]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        self.requests.append((request.method, request.url.path, rng))
        body = self.archives.get(request.url.path)
        if body is None:
            return httpx.Response(302, headers={"Location": "https://www.irs.gov/404"})
        if request.method == "HEAD":
            return httpx.Response(200, headers={"Content-Length": str(len(body))})
        assert rng and rng.startswith("bytes="), "only range requests are allowed"
        start, end = (int(x) for x in rng[6:].split("-"))
        return httpx.Response(206, content=body[start : end + 1])


@pytest.fixture
def irs(tmp_path):
    fake = FakeIrs()
    archive = IrsArchive(
        tmp_path / "irs.sqlite", http=httpx.Client(transport=httpx.MockTransport(fake)), base_url=BASE
    )
    return archive, fake


def test_fetch_one_return_with_range_requests(irs):
    archive, fake = irs
    assert archive.fetch(OBJECT_ID_2024) == XML
    assert archive.archives_for_year(2025) == ["2025_TEOS_XML_01A", "2025_TEOS_XML_02A"]
    gets = [r for r in fake.requests if r[0] == "GET"]
    assert gets and all(r[2] for r in gets)  # never a whole-archive download


def test_fetch_from_deflate64_archive(irs):
    archive, fake = irs
    large = XML + b"<!-- " + bytes(range(32, 127)) * 5000 + b" -->"
    fake.archives["/990/xml/2025/2025_TEOS_XML_02A.zip"] = _zip_deflate64(
        f"batch/{OBJECT_ID_2024}_public.xml", large
    )
    assert archive.fetch(OBJECT_ID_2024) == large


@pytest.mark.parametrize("damage", ["crc", "data"])
def test_damaged_deflate64_is_reported(irs, damage):
    archive, fake = irs
    name = f"{OBJECT_ID_2024}_public.xml"
    body = bytearray(_zip_deflate64(name, XML, crc=1 if damage == "crc" else None))
    if damage == "data":
        start = 30 + len(name)
        body[start : start + 40] = b"\xff" * 40
    fake.archives["/990/xml/2025/2025_TEOS_XML_02A.zip"] = bytes(body)
    with pytest.raises(XmlUnavailableError, match="IRS download failed"):
        archive.fetch(OBJECT_ID_2024)


def test_membership_is_cached(irs, tmp_path):
    archive, fake = irs
    archive.fetch(OBJECT_ID_2024)
    # A new instance (e.g. next app start) finds it without probing or listing again
    fresh = IrsArchive(
        tmp_path / "irs.sqlite", http=httpx.Client(transport=httpx.MockTransport(fake)), base_url=BASE
    )
    fake.requests.clear()
    assert fresh.locate(OBJECT_ID_2024) == (2025, "2025_TEOS_XML_02A")
    assert fake.requests == []


def test_unpublished_return(irs):
    archive, _ = irs
    with pytest.raises(XmlUnavailableError, match="Not published"):
        archive.fetch("202599999999999999")


def test_chain_saves_into_ein_folder(irs, tmp_path):
    archive, _ = irs
    cache = LocalXmlCache(tmp_path / "xml")
    source = CachedXmlSource(cache, ChainedXmlSource(IrsXmlSource(archive)))
    assert source.get(OBJECT_ID_2024, PRINCETON) == XML
    assert (tmp_path / "xml" / "210634501" / f"{OBJECT_ID_2024}.xml").read_bytes() == XML
    assert cache.files_for(PRINCETON)[0].name == f"{OBJECT_ID_2024}.xml"


def test_chain_reports_all_reasons():
    class Fails:
        def __init__(self, msg, url=None):
            self.msg, self.url = msg, url

        def get(self, object_id, ein=None):
            raise XmlUnavailableError(self.msg, object_id, self.url)

    with pytest.raises(XmlUnavailableError) as info:
        ChainedXmlSource(Fails("irs: not yet"), Fails("propublica: blocked", "https://pp/x")).get("1" * 18)
    assert "irs: not yet" in str(info.value) and "propublica: blocked" in str(info.value)
    assert info.value.download_url == "https://pp/x"


def test_ein_folder_keeps_leading_zeros(tmp_path):
    assert ein_folder(42702867) == "042702867"
    cache = LocalXmlCache(tmp_path)
    assert cache.path_for(OBJECT_ID_2024, "04-2702867").parent.name == "042702867"


def test_legacy_flat_file_is_found_and_moved(tmp_path):
    cache = LocalXmlCache(tmp_path)
    (tmp_path / f"{OBJECT_ID_2024}.xml").write_bytes(XML)
    assert cache.has(OBJECT_ID_2024)
    cache.put(OBJECT_ID_2024, XML, PRINCETON)
    assert not (tmp_path / f"{OBJECT_ID_2024}.xml").exists()
    assert cache.has(OBJECT_ID_2024, PRINCETON)


def test_service_downloads_missing_automatically(make_service, settings, irs, repo):
    archive, _ = irs
    service = make_service()  # ProPublica blocked -> years saved as unavailable
    service.save(PRINCETON, [202406])
    assert service.missing_xml()
    service.xml_source = CachedXmlSource(service.xml_cache, ChainedXmlSource(IrsXmlSource(archive)))
    outcomes = service.download_missing()
    assert [o.ok for o in outcomes] == [True]
    assert service.missing_xml() == []
    assert repo.list_schedule_entries(PRINCETON, schedule="R")
    assert (settings.xml_dir / "210634501" / f"{OBJECT_ID_2024}.xml").is_file()


def test_older_year_is_discovered_before_searching(irs):
    """Regression: a year never seen before must be probed before its archives are scanned."""
    archive, _ = irs
    assert archive.fetch(OLD_ID) == XML
    assert archive.archives_for_year(2023) == ["2023_TEOS_XML_01A", "2023_TEOS_XML_03A"]


def test_cache_file_stays_small(irs, tmp_path):
    archive, _ = irs
    archive.fetch(OBJECT_ID_2024)
    assert (tmp_path / "irs.sqlite").stat().st_size < 100_000


def test_bom_prefixed_xml_is_accepted(tmp_path):
    cache = LocalXmlCache(tmp_path)
    cache.put(OBJECT_ID_2024, b"\xef\xbb\xbf" + XML, PRINCETON)
    assert cache.has(OBJECT_ID_2024, PRINCETON)


@pytest.mark.parametrize(
    ("object_id", "expected"),
    [
        ("201721359349304687", "Too old"),  # processed 2017
        ("201801359349306295", "Not in the IRS archive"),  # processed 2018: archive starts 2019
        ("202611349349307136", "Not published by the IRS yet"),
    ],
)
def test_unavailable_reason(object_id, expected):
    from pp990.irs import unavailable_reason

    assert unavailable_reason(object_id).startswith(expected)

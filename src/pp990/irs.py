"""Automatic 990 XML downloads from the IRS's own public e-file archive.

The IRS publishes every e-filed 990 as XML inside large ZIP archives
(``https://apps.irs.gov/pub/epostcard/990/xml/<year>/<name>.zip``, hundreds of MB
each). Rather than downloading whole archives, this module reads only what it
needs using HTTP range requests:

1. an archive's file list (its ZIP "central directory", a few MB), once per
   archive, remembering which ``object_id``\\s it contains; then
2. the single compressed XML file (typically well under 1 MB).

What each archive contains is stored compactly (a compressed, sorted array of
ids, about 1 MB per archive) in ``data/irs_archive.sqlite``, so later lookups
need no listing at all.
"""

from __future__ import annotations

import io
import logging
import re
import sqlite3
import struct
import threading
import zipfile
import zlib
from array import array
from bisect import bisect_left
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import inflate64

from pp990.errors import XmlUnavailableError

log = logging.getLogger(__name__)

IRS_BASE_URL = "https://apps.irs.gov/pub/epostcard/990/xml"
FIRST_YEAR = 2019  # earliest year the IRS publishes in this archive
_MEMBER_RE = re.compile(r"(?:^|/)(\d{18})_public\.xml$")
_DEFLATE64 = 9  # ZIP compression method some IRS archives use; zipfile can't read it
_LOCAL_HEADER_SIZE = 30
_REDISCOVER_AFTER = timedelta(hours=12)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS irs_archives (
    year INTEGER NOT NULL,
    name TEXT NOT NULL,
    size INTEGER,
    listed_at TEXT,
    member_count INTEGER,
    members BLOB,                 -- zlib-compressed sorted array of int64 object ids
    PRIMARY KEY (year, name)
);
CREATE TABLE IF NOT EXISTS irs_years (year INTEGER PRIMARY KEY, discovered_at TEXT NOT NULL);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _pack(ids: list[int]) -> bytes:
    return zlib.compress(array("q", sorted(ids)).tobytes(), 6)


def _unpack(blob: bytes) -> array:
    values = array("q")
    values.frombytes(zlib.decompress(blob))
    return values


def _contains(sorted_ids: array, value: int) -> bool:
    i = bisect_left(sorted_ids, value)
    return i < len(sorted_ids) and sorted_ids[i] == value


def unavailable_reason(object_id: str) -> str:
    """Why the IRS archive has no copy: too old for it, or not published yet."""
    if int(object_id[:4]) < FIRST_YEAR - 1:
        return (
            f"Too old for the IRS archive: it only has returns processed from {FIRST_YEAR} on "
            "(this one was processed earlier)"
        )
    if int(object_id[:4]) < FIRST_YEAR:
        return (
            f"Not in the IRS archive: it starts with returns processed in {FIRST_YEAR}, and this one "
            "was processed in " + object_id[:4]
        )
    return "Not published by the IRS yet (new filings appear a few months after they are filed)"


class HttpRangeFile(io.RawIOBase):
    """A read-only, seekable file backed by HTTP range requests."""

    def __init__(self, http: httpx.Client, url: str, size: int) -> None:
        self.http, self.url, self.size, self.pos = http, url, size, 0
        self.bytes_fetched = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = max(0, base + offset)
        return self.pos

    def readinto(self, buffer) -> int:
        length = min(len(buffer), self.size - self.pos)
        if length <= 0:
            return 0
        response = self.http.get(self.url, headers={"Range": f"bytes={self.pos}-{self.pos + length - 1}"})
        if response.status_code != 206:
            raise OSError(f"Range request to {self.url} returned HTTP {response.status_code}")
        data = response.content
        buffer[: len(data)] = data
        self.pos += len(data)
        self.bytes_fetched += len(data)
        return len(data)


def _read_deflate64(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Extract a Deflate64 member, with the same length and CRC checks ``zipfile`` makes."""
    raw = archive.fp
    raw.seek(info.header_offset)
    header = raw.read(_LOCAL_HEADER_SIZE)
    if len(header) != _LOCAL_HEADER_SIZE or not header.startswith(b"PK\x03\x04"):
        raise zipfile.BadZipFile(f"Bad local header for {info.filename}")
    # The local name and extra field can differ in length from the central directory's copy
    name_length, extra_length = struct.unpack_from("<HH", header, 26)
    raw.seek(name_length + extra_length, io.SEEK_CUR)
    compressed = raw.read(info.compress_size)
    try:
        data = inflate64.Inflater().inflate(compressed)
    except Exception as exc:  # the library doesn't document its exception types
        raise zipfile.BadZipFile(f"Could not decompress {info.filename}: {exc}") from exc
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise zipfile.BadZipFile(f"Damaged data for {info.filename}")
    return data


class _OpenArchive:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.zip = archive
        self.by_id: dict[str, str] = {}
        for member in archive.namelist():
            match = _MEMBER_RE.search(member)
            if match:
                self.by_id[match.group(1)] = member

    def read(self, object_id: str) -> bytes:
        info = self.zip.getinfo(self.by_id[object_id])
        return _read_deflate64(self.zip, info) if info.compress_type == _DEFLATE64 else self.zip.read(info)


class IrsArchive:
    """Locate and extract single returns from the IRS XML archives."""

    def __init__(
        self,
        cache_db: Path,
        http: httpx.Client | None = None,
        base_url: str = IRS_BASE_URL,
        max_open_archives: int = 4,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=120, follow_redirects=False)
        self.cache_db = cache_db
        cache_db.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._open: OrderedDict[tuple[int, str], _OpenArchive] = OrderedDict()
        self._members: dict[tuple[int, str], array] = {}
        self._max_open = max_open_archives
        with self._db() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.cache_db)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def archive_url(self, year: int, name: str) -> str:
        return f"{self.base_url}/{year}/{name}.zip"

    # ---------------------------------------------------------------- discovery

    def _head_size(self, url: str) -> int | None:
        """Archive size in bytes, or None if it doesn't exist (the IRS redirects to /404)."""
        response = self.http.head(url)
        if response.status_code != 200:
            return None
        return int(response.headers.get("content-length", 0)) or None

    def archives_for_year(self, year: int, refresh: bool = False) -> list[str]:
        """Names of the archives published for ``year`` (probed with HEAD, then cached)."""
        with self._lock, self._db() as conn:
            row = conn.execute("SELECT discovered_at FROM irs_years WHERE year = ?", (year,)).fetchone()
            stale = row is None or (
                year >= datetime.now(UTC).year - 1
                and datetime.fromisoformat(row[0]) < datetime.now(UTC) - _REDISCOVER_AFTER
            )
            if refresh or stale:
                self._discover(conn, year)
            rows = conn.execute("SELECT name FROM irs_archives WHERE year = ? ORDER BY name", (year,))
            return [r[0] for r in rows]

    def _discover(self, conn: sqlite3.Connection, year: int) -> None:
        """Probe the IRS naming patterns with HEAD requests and record what exists."""
        known = {r[0] for r in conn.execute("SELECT name FROM irs_archives WHERE year = ?", (year,))}

        def exists(name: str) -> bool:
            if name in known:
                return True
            size = self._head_size(self.archive_url(year, name))
            if size is None:
                return False
            conn.execute(
                "INSERT OR REPLACE INTO irs_archives (year, name, size) VALUES (?, ?, ?)", (year, name, size)
            )
            return True

        if year in (2019, 2020):
            exists(f"{year}_TEOS_XML_CT1")
            for i in range(1, 13):
                if not exists(f"download990xml_{year}_{i}"):
                    break
        else:  # e.g. 2025_TEOS_XML_11A, 11B, ... one or more archives per month
            for month in range(1, 13):
                for letter in "ABCDEFGH":
                    if not exists(f"{year}_TEOS_XML_{month:02d}{letter}"):
                        break
        conn.execute("INSERT OR REPLACE INTO irs_years (year, discovered_at) VALUES (?, ?)", (year, _now()))

    # ------------------------------------------------------------------ listing

    def _open_archive(self, year: int, name: str) -> _OpenArchive:
        key = (year, name)
        if key in self._open:
            self._open.move_to_end(key)
            return self._open[key]
        url = self.archive_url(year, name)
        with self._db() as conn:
            row = conn.execute(
                "SELECT size FROM irs_archives WHERE year = ? AND name = ?", (year, name)
            ).fetchone()
        size = row[0] if row and row[0] else self._head_size(url)
        if not size:
            raise OSError(f"IRS archive {name} is not available")
        raw = HttpRangeFile(self.http, url, size)
        opened = _OpenArchive(zipfile.ZipFile(io.BufferedReader(raw, buffer_size=256 * 1024)))
        self._open[key] = opened
        while len(self._open) > self._max_open:
            self._open.popitem(last=False)
        return opened

    def _members_of(self, year: int, name: str) -> array | None:
        """Sorted object ids in an archive, or None if it hasn't been listed yet."""
        key = (year, name)
        if key not in self._members:
            with self._db() as conn:
                row = conn.execute(
                    "SELECT members FROM irs_archives WHERE year = ? AND name = ?", (year, name)
                ).fetchone()
            if not row or row[0] is None:
                return None
            self._members[key] = _unpack(row[0])
        return self._members[key]

    def _list_archive(self, year: int, name: str) -> array:
        opened = self._open_archive(year, name)
        ids = [int(object_id) for object_id in opened.by_id]
        with self._db() as conn:
            conn.execute(
                "UPDATE irs_archives SET listed_at = ?, member_count = ?, members = ?"
                " WHERE year = ? AND name = ?",
                (_now(), len(ids), _pack(ids), year, name),
            )
        self._members[(year, name)] = array("q", sorted(ids))
        log.info("Listed IRS archive %s/%s: %d returns", year, name, len(ids))
        return self._members[(year, name)]

    def locate(self, object_id: str) -> tuple[int, str] | None:
        """Find which (year, archive) holds ``object_id``, listing archives as needed."""
        target = int(object_id)
        prefix = int(object_id[:4])
        this_year = datetime.now(UTC).year
        with self._lock:
            # A return is published in the year its id starts with, or the next one.
            years = [y for y in (prefix, prefix + 1) if FIRST_YEAR <= y <= this_year]
            for refresh in (False, True):
                if refresh and all(y < this_year - 1 for y in years):
                    break  # older years don't get new archives
                for year in years:
                    names = self.archives_for_year(year, refresh=refresh)
                    unlisted = []
                    for name in names:
                        members = self._members_of(year, name)
                        if members is None:
                            unlisted.append(name)
                        elif _contains(members, target):
                            return year, name
                    for name in unlisted:
                        if _contains(self._list_archive(year, name), target):
                            return year, name
            return None

    # ---------------------------------------------------------------- download

    def fetch(self, object_id: str) -> bytes:
        """Download one return's XML. Raises ``XmlUnavailableError`` if not published."""
        try:
            found = self.locate(object_id)
            if found is None:
                raise XmlUnavailableError(unavailable_reason(object_id), object_id=object_id)
            with self._lock:
                return self._open_archive(*found).read(object_id)
        except (httpx.HTTPError, OSError, zipfile.BadZipFile, KeyError, NotImplementedError) as exc:
            raise XmlUnavailableError(f"IRS download failed: {exc}", object_id=object_id) from exc


class IrsXmlSource:
    """``XmlSource`` adapter for :class:`IrsArchive`."""

    def __init__(self, archive: IrsArchive) -> None:
        self.archive = archive

    def get(self, object_id: str, ein: int | None = None) -> bytes:
        return self.archive.fetch(object_id)

"""Where 990 XML files come from, and where they are kept.

Files are stored as ``data/xml/<ein>/<object_id>.xml``, one folder per
organization (the EIN as 9 digits, e.g. ``data/xml/135562308/``).

``XmlSource`` is a small protocol so new sources can be added without touching
the service layer. The default chain is: local files -> IRS archive -> ProPublica.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Protocol

from pp990.client import ProPublicaClient, looks_like_irs_xml
from pp990.errors import XmlUnavailableError

log = logging.getLogger(__name__)

_OBJECT_ID_RE = re.compile(r"^\d{10,24}$")


def validate_object_id(object_id: str) -> str:
    if not _OBJECT_ID_RE.match(object_id or ""):
        raise ValueError(f"Invalid object_id: {object_id!r}")
    return object_id


def ein_folder(ein: int | str) -> str:
    """Folder name for an organization: its EIN as 9 digits (leading zeros kept)."""
    digits = "".join(ch for ch in str(ein) if ch.isdigit())
    if not digits or len(digits) > 9:
        raise ValueError(f"Invalid EIN: {ein!r}")
    return digits.zfill(9)


class XmlSource(Protocol):
    def get(self, object_id: str, ein: int | None = None) -> bytes:
        """Return the XML for ``object_id`` or raise ``XmlUnavailableError``."""
        ...


class LocalXmlCache:
    """XML files on disk under ``<xml_dir>/<ein>/<object_id>.xml``."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path_for(self, object_id: str, ein: int | str) -> Path:
        return self.directory / ein_folder(ein) / f"{validate_object_id(object_id)}.xml"

    def find(self, object_id: str, ein: int | str | None = None) -> Path | None:
        validate_object_id(object_id)
        if ein is not None:
            path = self.path_for(object_id, ein)
            if path.is_file():
                return path
        # Any organization folder, or the flat layout used by version 0.2
        for path in (*self.directory.glob(f"*/{object_id}.xml"), self.directory / f"{object_id}.xml"):
            if path.is_file():
                return path
        return None

    def has(self, object_id: str, ein: int | str | None = None) -> bool:
        return self.find(object_id, ein) is not None

    def get(self, object_id: str, ein: int | None = None) -> bytes:
        path = self.find(object_id, ein)
        if path is None:
            raise XmlUnavailableError(f"No saved XML for {object_id}", object_id=object_id)
        return path.read_bytes()

    def put(self, object_id: str, content: bytes, ein: int | str) -> Path:
        if not looks_like_irs_xml(content):
            raise ValueError("Content is not an IRS XML return")
        path = self.path_for(object_id, ein)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        legacy = self.directory / f"{object_id}.xml"
        if legacy.is_file() and legacy != path:
            legacy.unlink()
        return path

    def files_for(self, ein: int | str) -> list[Path]:
        folder = self.directory / ein_folder(ein)
        return sorted(folder.glob("*.xml")) if folder.is_dir() else []


class ProPublicaXmlSource:
    """Fetch XML through ProPublica's download link (usually refused by its bot check)."""

    def __init__(self, client: ProPublicaClient) -> None:
        self.client = client

    def get(self, object_id: str, ein: int | None = None) -> bytes:
        return self.client.fetch_xml(validate_object_id(object_id))


class ChainedXmlSource:
    """Try each source in turn; report every reason if all of them fail."""

    def __init__(self, *sources: XmlSource) -> None:
        self.sources = sources

    def get(self, object_id: str, ein: int | None = None) -> bytes:
        reasons, download_url = [], None
        for source in self.sources:
            try:
                return source.get(object_id, ein)
            except XmlUnavailableError as exc:
                reasons.append(str(exc))
                download_url = download_url or exc.download_url
        raise XmlUnavailableError("; ".join(reasons) or "No XML source", object_id, download_url)


class CachedXmlSource:
    """Use the local files first, then a remote source; save what the remote returns."""

    def __init__(self, cache: LocalXmlCache, remote: XmlSource | None) -> None:
        self.cache = cache
        self.remote = remote

    def get(self, object_id: str, ein: int | None = None) -> bytes:
        if self.cache.has(object_id, ein):
            return self.cache.get(object_id, ein)
        if self.remote is None:
            raise XmlUnavailableError(f"No saved XML for {object_id}", object_id=object_id)
        content = self.remote.get(object_id, ein)
        if ein is not None:
            try:
                self.cache.put(object_id, content, ein)
            except (OSError, ValueError) as exc:  # saving is best-effort
                log.warning("Could not save XML %s: %s", object_id, exc)
        return content

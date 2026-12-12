"""HTTP client for ProPublica's Nonprofit Explorer.

Covers the documented JSON API (search, organization) plus two pages of the
public website that the API does not expose: the organization HTML page (to
find each return's XML ``object_id``) and the XML download link.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from pp990.config import Settings
from pp990.errors import OrganizationNotFoundError, ProPublicaAPIError, XmlUnavailableError
from pp990.models import (
    FilingDocument,
    FilingSummary,
    Organization,
    OrganizationDetail,
    OrganizationSummary,
    SearchResult,
    normalize_ein,
)
from pp990.parsing.filing_index import parse_filing_index

log = logging.getLogger(__name__)

_RETRY_STATUSES = {429, 500, 502, 503, 504}
_FINANCIAL_FIELDS = ("totrevenue", "totfuncexpns", "totassetsend", "totliabend", "totnetassetend")


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def looks_like_irs_xml(content: bytes) -> bool:
    """True for an IRS e-file return (tolerates a UTF-8 byte-order mark and no declaration)."""
    head = content[:20000].removeprefix(b"\xef\xbb\xbf").lstrip()
    return (head.startswith(b"<?xml") or head.startswith(b"<Return")) and b"<Return" in head


class ProPublicaClient:
    """Thin, polite wrapper around the Nonprofit Explorer endpoints."""

    def __init__(self, settings: Settings, http: httpx.Client | None = None) -> None:
        self.settings = settings
        self._http = http or httpx.Client(
            timeout=settings.timeout_seconds,
            headers={"User-Agent": settings.user_agent},
            follow_redirects=True,
        )
        self._last_request = 0.0

    # ------------------------------------------------------------------ plumbing

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ProPublicaClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _throttle(self) -> None:
        wait = self.settings.min_request_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _get(self, url: str, params: dict[str, Any] | None = None, retries: int = 3) -> httpx.Response:
        delay = 1.0
        for attempt in range(retries + 1):
            self._throttle()
            try:
                response = self._http.get(url, params=params)
            except httpx.HTTPError as exc:
                if attempt == retries:
                    raise ProPublicaAPIError(f"Request to {url} failed: {exc}") from exc
                log.warning("Request error %s, retrying in %.1fs", exc, delay)
            else:
                if response.status_code not in _RETRY_STATUSES or attempt == retries:
                    return response
                log.warning("HTTP %s from %s, retrying in %.1fs", response.status_code, url, delay)
            time.sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")  # pragma: no cover

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self._get(url, params)
        if response.status_code == 404:
            raise OrganizationNotFoundError("Not found", status_code=404)
        if response.status_code != 200:
            raise ProPublicaAPIError(
                f"ProPublica returned HTTP {response.status_code}", status_code=response.status_code
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ProPublicaAPIError("ProPublica returned invalid JSON") from exc

    # ---------------------------------------------------------------- endpoints

    def search(
        self,
        query: str,
        page: int = 0,
        state: str | None = None,
        ntee: int | None = None,
        c_code: int | None = None,
    ) -> SearchResult:
        """Search organizations by name, alternate name or city (25 per page)."""
        params: dict[str, Any] = {"q": query, "page": page}
        if state:
            params["state[id]"] = state.upper()
        if ntee:
            params["ntee[id]"] = ntee
        if c_code:
            params["c_code[id]"] = c_code
        try:
            data = self._get_json(f"{self.settings.api_base_url}/search.json", params)
        except OrganizationNotFoundError:  # the API answers 404 when nothing matches
            return SearchResult(query=query, total_results=0, num_pages=0, cur_page=page, organizations=[])
        return SearchResult(
            query=query,
            total_results=data.get("total_results", 0),
            num_pages=data.get("num_pages", 0),
            cur_page=data.get("cur_page", page),
            per_page=data.get("per_page"),
            organizations=[OrganizationSummary(**org) for org in data.get("organizations", [])],
        )

    def get_organization(self, ein: int | str) -> OrganizationDetail:
        """Organization profile plus every filing year the API knows about."""
        ein_int = normalize_ein(ein)
        try:
            data = self._get_json(f"{self.settings.api_base_url}/organizations/{ein_int}.json")
        except OrganizationNotFoundError as exc:
            raise OrganizationNotFoundError(f"No organization with EIN {ein}", 404) from exc
        org_raw = data.get("organization") or {}
        known = Organization.model_fields.keys() - {"raw"}
        organization = Organization(**{k: v for k, v in org_raw.items() if k in known}, raw=org_raw)

        filings: list[FilingSummary] = []
        for raw in data.get("filings_with_data", []):
            filings.append(
                FilingSummary(
                    ein=ein_int,
                    tax_prd=int(raw["tax_prd"]),
                    tax_prd_yr=int(raw.get("tax_prd_yr") or int(raw["tax_prd"]) // 100),
                    formtype=_as_int(raw.get("formtype")),
                    pdf_url=raw.get("pdf_url"),
                    has_extract=True,
                    raw=raw,
                    **{f: _as_int(raw.get(f)) for f in _FINANCIAL_FIELDS},
                )
            )
        with_data = {f.tax_prd for f in filings}
        for raw in data.get("filings_without_data", []):
            if int(raw["tax_prd"]) in with_data:
                continue
            filings.append(
                FilingSummary(
                    ein=ein_int,
                    tax_prd=int(raw["tax_prd"]),
                    tax_prd_yr=int(raw.get("tax_prd_yr") or int(raw["tax_prd"]) // 100),
                    formtype=_as_int(raw.get("formtype")),
                    pdf_url=raw.get("pdf_url"),
                    has_extract=False,
                    raw=raw,
                )
            )
        return OrganizationDetail(organization=organization, filings=filings)

    def organization_page_url(self, ein: int | str) -> str:
        return f"{self.settings.site_base_url}/organizations/{normalize_ein(ein)}"

    def xml_download_url(self, object_id: str) -> str:
        return f"{self.settings.site_base_url}/download-xml?object_id={object_id}"

    def get_filing_index(self, ein: int | str) -> list[FilingDocument]:
        """E-filed returns (with XML object_ids) listed on the organization page."""
        response = self._get(self.organization_page_url(ein))
        if response.status_code != 200:
            raise ProPublicaAPIError(
                f"Organization page returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        return parse_filing_index(response.text)

    def fetch_xml(self, object_id: str) -> bytes:
        """Download a return's XML.

        ProPublica may answer with a browser "Security Check" page instead of the
        file. That is reported as ``XmlUnavailableError`` (with the URL to open in
        a browser) rather than worked around.
        """
        url = self.xml_download_url(object_id)
        response = self._get(url, retries=1)
        if response.status_code == 200 and looks_like_irs_xml(response.content):
            return response.content
        reason = (
            "ProPublica returned a browser security check"
            if b"Security Check" in response.content[:5000]
            else f"ProPublica returned HTTP {response.status_code}"
        )
        raise XmlUnavailableError(
            f"{reason} for XML {object_id}; download it in a browser and import it.",
            object_id=object_id,
            download_url=url,
        )

    def fetch_xml_link(self, url: str, max_bytes: int = 50 * 1024 * 1024) -> bytes:
        """Download XML from a link the user copied from their browser.

        Only ProPublica's XML download link and the signed ``pp-990-xml`` S3 links
        it redirects to are accepted. Signed links expire after 30 minutes.
        """
        check_xml_link(url)
        object_id = object_id_from_text(url) or "unknown"
        try:
            with self._http.stream("GET", url) as response:
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise ProPublicaAPIError("The file is larger than 50 MB")
                    chunks.append(chunk)
                content = b"".join(chunks)
                status = response.status_code
        except httpx.HTTPError as exc:
            raise ProPublicaAPIError(f"Could not download the link: {exc}") from exc
        if status == 200 and looks_like_irs_xml(content):
            return content
        if b"Request has expired" in content[:2000]:
            reason = (
                "This link has expired (they only work for 30 minutes). Open the XML link "
                "on ProPublica again and paste the new address."
            )
        elif b"Security Check" in content[:5000]:
            reason = "ProPublica asked for a browser security check. Open the link in your browser first."
        else:
            reason = f"The link did not return a 990 XML file (HTTP {status})."
        raise XmlUnavailableError(reason, object_id=object_id, download_url=url)


_OBJECT_ID_TEXT_RE = re.compile(r"(?<!\d)(\d{18})(?!\d)")
_S3_HOST_RE = re.compile(r"^pp-990-xml\.s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com$")


def object_id_from_text(text: str) -> str | None:
    """Find an 18-digit IRS object_id in a file name or URL."""
    match = _OBJECT_ID_TEXT_RE.search(text or "")
    return match.group(1) if match else None


def check_xml_link(url: str) -> None:
    """Raise ``ValueError`` unless ``url`` is a ProPublica XML link."""
    try:
        parsed = httpx.URL(url.strip())
    except Exception as exc:
        raise ValueError("That is not a valid web address") from exc
    host = (parsed.host or "").lower()
    if parsed.scheme != "https":
        raise ValueError("The link must start with https://")
    if host == "projects.propublica.org" and parsed.path.startswith("/nonprofits/download-xml"):
        return
    if _S3_HOST_RE.match(host) and parsed.path.endswith(".xml"):
        return
    raise ValueError(
        "Paste the XML link from ProPublica (projects.propublica.org/nonprofits/download-xml?...) "
        "or the pp-990-xml...amazonaws.com address it opens"
    )

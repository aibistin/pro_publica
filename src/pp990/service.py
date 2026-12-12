"""Application service: the single entry point used by the Gradio UI and the REST API.

Workflow:
1. ``search``  - find organizations by text.
2. ``preview`` - fetch one organization and show what is available, year by year,
   without writing anything.
3. ``save``    - after the user confirms, store the organization, the chosen
   years, and (optionally) Schedules D, F and R parsed from each year's XML.
4. ``import_*`` - load XML the user fetched in their browser (file, link or folder).
5. ``investments`` - research view of the stored schedules.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pandas as pd

from pp990 import exports, trends
from pp990 import investments as inv
from pp990 import sql as sqlq
from pp990.client import ProPublicaClient, looks_like_irs_xml, object_id_from_text
from pp990.config import Settings
from pp990.errors import PP990Error, XmlParseError, XmlUnavailableError
from pp990.irs import IrsArchive, IrsXmlSource
from pp990.models import (
    EntityMatch,
    FilingSummary,
    FilingYearPreview,
    ImportOutcome,
    InvestmentsView,
    MissingXml,
    Organization,
    OrganizationDetail,
    OrganizationPreview,
    SavedOrganization,
    SaveReport,
    SearchResult,
    XmlImportResult,
    YearSaveResult,
    format_ein,
    normalize_ein,
)
from pp990.parsing.filing_index import main_returns_by_period
from pp990.parsing.irs_xml import PARSER_VERSION, parse_return
from pp990.storage.repository import FilingRow, Repository
from pp990.xml_sources import (
    CachedXmlSource,
    ChainedXmlSource,
    LocalXmlCache,
    ProPublicaXmlSource,
    XmlSource,
)

log = logging.getLogger(__name__)


@dataclass
class _PreviewBundle:
    preview: OrganizationPreview
    api_filings: dict[int, FilingSummary]
    created: float = field(default_factory=time.monotonic)


class ResearchService:
    PREVIEW_TTL_SECONDS = 600

    def __init__(
        self,
        client: ProPublicaClient,
        repository: Repository,
        xml_cache: LocalXmlCache,
        xml_source: XmlSource,
        import_dir: Path | None = None,
    ) -> None:
        self.client = client
        self.import_dir = import_dir or Path.home() / "Downloads"
        self.repo = repository
        self.xml_cache = xml_cache
        self.xml_source = xml_source
        self._previews: dict[int, _PreviewBundle] = {}

    @classmethod
    def from_settings(cls, settings: Settings) -> ResearchService:
        client = ProPublicaClient(settings)
        cache = LocalXmlCache(settings.xml_dir)
        return cls(
            client=client,
            repository=Repository(settings.db_path),
            xml_cache=cache,
            xml_source=CachedXmlSource(
                cache,
                ChainedXmlSource(
                    IrsXmlSource(IrsArchive(settings.irs_cache_path, base_url=settings.irs_base_url)),
                    ProPublicaXmlSource(client),
                ),
            ),
            import_dir=settings.import_dir,
        )

    # -------------------------------------------------------------------- search

    def search(
        self,
        query: str,
        page: int = 0,
        state: str | None = None,
        ntee: int | None = None,
        c_code: int | None = None,
    ) -> SearchResult:
        query = query.strip()
        if not query:
            raise ValueError("Enter a search term")
        return self.client.search(query, page=page, state=state, ntee=ntee, c_code=c_code)

    # ------------------------------------------------------------------- preview

    def preview(self, ein: int | str, refresh: bool = False) -> OrganizationPreview:
        """Fetch an organization and list its filing years. Writes nothing."""
        ein_int = normalize_ein(ein)
        cached = self._previews.get(ein_int)
        if cached and not refresh and time.monotonic() - cached.created < self.PREVIEW_TTL_SECONDS:
            self._refresh_local_flags(cached.preview)
            return cached.preview
        bundle = self._build_preview(ein_int)
        self._previews[ein_int] = bundle
        return bundle.preview

    def _build_preview(self, ein: int) -> _PreviewBundle:
        detail: OrganizationDetail = self.client.get_organization(ein)
        warnings: list[str] = []
        try:
            documents = main_returns_by_period(self.client.get_filing_index(ein))
        except PP990Error as exc:
            documents = {}
            warnings.append(f"Could not read the list of XML returns: {exc}")

        api_filings = {f.tax_prd: f for f in detail.filings}
        years: list[FilingYearPreview] = []
        for tax_prd in sorted(set(api_filings) | set(documents), reverse=True):
            api = api_filings.get(tax_prd)
            doc = documents.get(tax_prd)
            years.append(
                FilingYearPreview(
                    tax_prd=tax_prd,
                    tax_prd_yr=api.tax_prd_yr if api else tax_prd // 100,
                    form=(doc.form if doc else api.form_name if api else None),
                    has_extract=bool(api and api.has_extract),
                    totrevenue=api.totrevenue if api else None,
                    totfuncexpns=api.totfuncexpns if api else None,
                    totassetsend=api.totassetsend if api else None,
                    totliabend=api.totliabend if api else None,
                    pdf_url=api.pdf_url if api else None,
                    object_id=doc.object_id if doc else None,
                    xml_url=self.client.xml_download_url(doc.object_id) if doc else None,
                )
            )
        preview = OrganizationPreview(organization=detail.organization, years=years, warnings=warnings)
        self._refresh_local_flags(preview)
        return _PreviewBundle(preview=preview, api_filings=api_filings)

    def _refresh_local_flags(self, preview: OrganizationPreview) -> None:
        ein = preview.organization.ein
        saved_org = self.repo.get_organization(ein)
        saved_periods = self.repo.saved_tax_periods(ein) if saved_org else set()
        preview.already_saved = saved_org is not None
        preview.last_fetched_at = saved_org["last_fetched_at"] if saved_org else None
        for year in preview.years:
            year.already_saved = year.tax_prd in saved_periods
            year.xml_cached = bool(year.object_id and self.xml_cache.has(year.object_id, ein))

    # ---------------------------------------------------------------------- save

    def save(
        self,
        ein: int | str,
        tax_periods: list[int] | None = None,
        include_schedules: bool = True,
    ) -> SaveReport:
        """Store the organization and the selected years (all years when ``None``)."""
        ein_int = normalize_ein(ein)
        self.preview(ein_int)  # ensures a fresh-enough bundle exists
        bundle = self._previews[ein_int]
        preview = bundle.preview
        available = {y.tax_prd: y for y in preview.years}
        selected = list(available) if tax_periods is None else [int(t) for t in tax_periods]
        unknown = [t for t in selected if t not in available]
        if unknown:
            raise ValueError(f"Tax periods not available for this organization: {unknown}")

        self.repo.upsert_organization(preview.organization)
        results: list[YearSaveResult] = []
        for tax_prd in sorted(selected, reverse=True):
            year = available[tax_prd]
            api = bundle.api_filings.get(tax_prd)
            self.repo.upsert_filing(self._filing_row(ein_int, year, api))
            result = YearSaveResult(tax_prd=tax_prd, filing_saved=True, xml_url=year.xml_url)
            if include_schedules:
                self._save_schedules(ein_int, year, result)
            results.append(result)

        self._refresh_local_flags(preview)
        return SaveReport(ein=ein_int, name=preview.organization.name, organization_saved=True, years=results)

    @staticmethod
    def _filing_row(ein: int, year: FilingYearPreview, api: FilingSummary | None) -> FilingRow:
        return FilingRow(
            ein=ein,
            tax_prd=year.tax_prd,
            tax_prd_yr=year.tax_prd_yr,
            formtype=api.formtype if api else None,
            form_name=year.form,
            has_extract=year.has_extract,
            totrevenue=year.totrevenue,
            totfuncexpns=year.totfuncexpns,
            totassetsend=year.totassetsend,
            totliabend=year.totliabend,
            totnetassetend=api.totnetassetend if api else None,
            pdf_url=year.pdf_url,
            object_id=year.object_id,
            xml_url=year.xml_url,
            raw=api.raw if api else None,
        )

    def _save_schedules(self, ein: int, year: FilingYearPreview, result: YearSaveResult) -> None:
        if not year.object_id:
            result.schedules_status = "skipped"
            result.message = "No e-filed XML for this year (PDF only)."
            self.repo.set_schedules_status(ein, year.tax_prd, "skipped")
            return
        try:
            content = self.xml_source.get(year.object_id, ein)
            parsed = parse_return(content)
        except XmlUnavailableError as exc:
            result.schedules_status = "unavailable"
            result.message = str(exc)
            self.repo.set_schedules_status(ein, year.tax_prd, "unavailable")
            return
        except XmlParseError as exc:
            result.schedules_status = "error"
            result.message = str(exc)
            self.repo.set_schedules_status(ein, year.tax_prd, "error")
            return
        if parsed.ein is not None and parsed.ein != ein:
            result.schedules_status = "error"
            result.message = f"XML belongs to EIN {format_ein(parsed.ein)}, not {format_ein(ein)}"
            self.repo.set_schedules_status(ein, year.tax_prd, "error")
            return
        result.schedule_entries = self.repo.replace_schedules(ein, year.tax_prd, year.object_id, parsed)
        result.schedules_status = "saved"
        missing = {"D", "R"} - set(parsed.schedules_present)
        if missing:
            result.message = f"Return has no Schedule {', '.join(sorted(missing))}."

    # --------------------------------------------------------------- XML import

    def import_xml(self, content: bytes, filename: str | None = None) -> XmlImportResult:
        """Store the schedules of an XML file the user downloaded themselves."""
        parsed = parse_return(content)
        if parsed.ein is None or parsed.tax_prd is None:
            raise XmlParseError("The XML has no filer EIN or tax period in its header")
        ein, tax_prd = parsed.ein, parsed.tax_prd

        object_id = object_id_from_text(filename or "") or self.repo.object_id_for(ein, tax_prd)
        if not self.repo.has_organization(ein):
            try:
                detail = self.client.get_organization(ein)
                organization = detail.organization
                api_filing = next((f for f in detail.filings if f.tax_prd == tax_prd), None)
            except PP990Error:
                organization = Organization(ein=ein, name=f"Unknown organization {format_ein(ein)}")
                api_filing = None
            self.repo.upsert_organization(organization)
        else:
            api_filing = None
        if not self.repo.has_filing(ein, tax_prd):
            self.repo.upsert_filing(
                FilingRow(
                    ein=ein,
                    tax_prd=tax_prd,
                    tax_prd_yr=api_filing.tax_prd_yr if api_filing else tax_prd // 100,
                    formtype=api_filing.formtype if api_filing else None,
                    form_name=parsed.return_type,
                    has_extract=bool(api_filing),
                    totrevenue=api_filing.totrevenue if api_filing else None,
                    totfuncexpns=api_filing.totfuncexpns if api_filing else None,
                    totassetsend=api_filing.totassetsend if api_filing else None,
                    totliabend=api_filing.totliabend if api_filing else None,
                    totnetassetend=api_filing.totnetassetend if api_filing else None,
                    pdf_url=api_filing.pdf_url if api_filing else None,
                    object_id=object_id,
                    raw=api_filing.raw if api_filing else None,
                )
            )
        if object_id:
            try:
                self.xml_cache.put(object_id, content, ein)
            except (OSError, ValueError) as exc:
                log.warning("Could not cache imported XML: %s", exc)
        count = self.repo.replace_schedules(ein, tax_prd, object_id, parsed)
        self._previews.pop(ein, None)
        return XmlImportResult(
            object_id=object_id,
            ein=ein,
            tax_prd=tax_prd,
            schedule_entries=count,
            message=(
                f"Imported {count} schedule rows for {format_ein(ein)}, "
                f"tax period {tax_prd // 100}-{tax_prd % 100:02d}"
            ),
        )

    # -------------------------------------------------------------- saved data

    def saved_organizations(self) -> list[SavedOrganization]:
        return self.repo.list_organizations()

    def saved_filings(self, ein: int | str) -> list[dict[str, Any]]:
        return self.repo.list_filings(normalize_ein(ein))

    def saved_schedule_entries(
        self,
        ein: int | str,
        tax_prd: int | None = None,
        schedule: str | None = None,
        part: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.repo.list_schedule_entries(normalize_ein(ein), tax_prd, schedule, part)

    def saved_schedule_fields(
        self, ein: int | str, tax_prd: int | None = None, schedule: str | None = None
    ) -> list[dict[str, Any]]:
        return self.repo.list_schedule_fields(normalize_ein(ein), tax_prd, schedule)

    def delete_organization(self, ein: int | str) -> bool:
        ein_int = normalize_ein(ein)
        self._previews.pop(ein_int, None)
        return self.repo.delete_organization(ein_int)

    # ----------------------------------------------------- import helpers (v0.2)

    def missing_xml(self, ein: int | str | None = None) -> list[MissingXml]:
        """Saved years with an e-filed XML whose schedules are not loaded yet."""
        rows = self.repo.list_missing_xml(normalize_ein(ein) if ein is not None else None)
        site = self.client.settings.site_base_url
        return [
            MissingXml(
                **row,
                xml_url=self.client.xml_download_url(row["object_id"]),
                full_url=f"{site}/organizations/{row['ein']}/{row['object_id']}/full",
            )
            for row in rows
        ]

    def import_from_link(self, url: str) -> XmlImportResult:
        """Download and import XML from a link the user copied from their browser."""
        content = self.client.fetch_xml_link(url.strip())
        return self.import_xml(content, object_id_from_text(url) or None)

    def import_folder(self, folder: str | Path | None = None) -> list[ImportOutcome]:
        """Import every 990 XML file directly inside ``folder`` (default: Downloads)."""
        directory = Path(folder).expanduser() if folder else self.import_dir
        if not directory.is_dir():
            raise ValueError(f"Folder not found: {directory}")
        outcomes: list[ImportOutcome] = []
        for path in sorted(directory.glob("*.xml")):
            try:
                if path.stat().st_size > 50 * 1024 * 1024:
                    outcomes.append(ImportOutcome(source=path.name, ok=False, message="Skipped: over 50 MB"))
                    continue
                content = path.read_bytes()
                if not looks_like_irs_xml(content):
                    outcomes.append(
                        ImportOutcome(source=path.name, ok=False, message="Skipped: not a 990 XML return")
                    )
                    continue
                result = self.import_xml(content, path.name)
                outcomes.append(self.to_outcome(path.name, result))
            except (PP990Error, OSError, ValueError) as exc:
                outcomes.append(ImportOutcome(source=path.name, ok=False, message=str(exc)))
        return outcomes

    def reparse_saved(self, ein: int | str | None = None) -> list[ImportOutcome]:
        """Re-read cached XML files, e.g. after the parser learns a new schedule."""
        outcomes = []
        for row in self.repo.filings_with_object_ids(normalize_ein(ein) if ein is not None else None):
            if not self.xml_cache.has(row["object_id"], row["ein"]):
                continue
            source = f"{row['object_id']}.xml"
            try:
                result = self.import_xml(self.xml_cache.get(row["object_id"], row["ein"]), source)
                outcomes.append(self.to_outcome(source, result))
            except PP990Error as exc:
                outcomes.append(ImportOutcome(source=source, ok=False, message=str(exc)))
        return outcomes

    def refresh_parsed_data(self) -> list[ImportOutcome]:
        """Re-read saved XML once after the parser has learned more (runs at start-up)."""
        if self.repo.get_meta("parser_version") == str(PARSER_VERSION):
            return []
        outcomes = self.reparse_saved()
        self.repo.set_meta("parser_version", str(PARSER_VERSION))
        return outcomes

    @staticmethod
    def to_outcome(source: str, result: XmlImportResult) -> ImportOutcome:
        return ImportOutcome(
            source=source,
            ok=True,
            message=result.message,
            ein=result.ein,
            tax_prd=result.tax_prd,
            schedule_entries=result.schedule_entries,
        )

    def download_missing(self, ein: int | str | None = None) -> list[ImportOutcome]:
        """Download and parse the XML of every saved year that is still missing it."""
        outcomes = []
        for m in self.missing_xml(ein):
            source = f"{m.name} {m.tax_prd // 100}-{m.tax_prd % 100:02d}"
            try:
                content = self.xml_source.get(m.object_id, m.ein)
                parsed = parse_return(content)
                count = self.repo.replace_schedules(m.ein, m.tax_prd, m.object_id, parsed)
                outcomes.append(
                    ImportOutcome(
                        source=source,
                        ok=True,
                        ein=m.ein,
                        tax_prd=m.tax_prd,
                        schedule_entries=count,
                        message=f"Downloaded and stored {count} schedule rows",
                    )
                )
            except (PP990Error, ValueError) as exc:
                self.repo.set_schedules_status(m.ein, m.tax_prd, "unavailable")
                outcomes.append(
                    ImportOutcome(source=source, ok=False, ein=m.ein, tax_prd=m.tax_prd, message=str(exc))
                )
            self._previews.pop(m.ein, None)
        return outcomes

    # -------------------------------------------------------------- research

    def investments(self, ein: int | str, tax_prd: int | None = None) -> InvestmentsView:
        ein_int = normalize_ein(ein)
        org = self.repo.get_organization(ein_int)
        if org is None:
            raise ValueError(f"{format_ein(ein_int)} is not saved yet")
        entries = self.repo.list_schedule_entries(ein_int, tax_prd)
        fields = self.repo.list_schedule_fields(ein_int, tax_prd)
        periods = sorted({e["tax_prd"] for e in entries} | {f["tax_prd"] for f in fields}, reverse=True)
        return InvestmentsView(
            ein=ein_int,
            name=org["name"],
            tax_periods=periods,
            entities=inv.build_entities(entries),
            assets=inv.build_assets(entries, fields),
            foreign=inv.build_foreign(entries),
            foreign_flags=inv.build_foreign_flags(fields),
            foreign_answers=inv.build_foreign_answers(fields),
            missing=self.missing_xml(ein_int),
        )

    def search_entities(self, text: str) -> list[EntityMatch]:
        """Find a fund or company name across every saved organization's Schedule R."""
        text = text.strip()
        if len(text) < 2:
            raise ValueError("Type at least 2 characters")
        return [
            EntityMatch(
                ein=r["ein"],
                organization=r["organization"],
                tax_prd=r["tax_prd"],
                relationship=inv.RELATIONSHIPS.get(r["part"], r["part"]),
                name=r["name"],
                entity_ein=r["entity_ein"],
                ownership_pct=inv.ownership_percent(r["data"].get("OwnershipPct")),
                share_eoy_assets=inv.to_int(r["data"].get("ShareOfEOYAssetsAmt")),
            )
            for r in self.repo.search_entities(text)
        ]

    # ------------------------------------------------------ trends, SQL, export

    def trends(self, ein: int | str) -> dict[str, pd.DataFrame]:
        """Year-by-year series (raw dollars) for the Trends charts."""
        ein_int = normalize_ein(ein)
        if self.repo.get_organization(ein_int) is None:
            raise ValueError(f"{format_ein(ein_int)} is not saved yet")
        return trends.all_series(
            self.repo.list_filings(ein_int),
            self.repo.list_schedule_entries(ein_int),
            self.repo.list_schedule_fields(ein_int),
        )

    def run_sql(self, query: str, max_rows: int = 5000) -> sqlq.QueryResult:
        return sqlq.run_query(self.repo.db_path, query, max_rows=max_rows)

    def schema(self) -> list[sqlq.TableInfo]:
        return sqlq.describe_schema(self.repo.db_path)

    def export_investments(
        self, ein: int | str, fmt: Literal["xlsx", "csv"] = "xlsx", tax_prd: int | None = None
    ) -> Path:
        view = self.investments(ein, tax_prd)
        frames = exports.investments_frames(view)
        frames["Trends"] = pd.concat(
            [df.assign(series=name) for name, df in self.trends(ein).items() if not df.empty]
            or [pd.DataFrame(columns=[*trends.COLUMNS, "series"])],
            ignore_index=True,
        )
        name = f"{view.name} {format_ein(view.ein)} investments"
        return exports.write_excel(frames, name) if fmt == "xlsx" else exports.write_csv(frames, name)

    def export_query(self, query: str, fmt: Literal["xlsx", "csv"] = "xlsx") -> Path:
        result = self.run_sql(query, max_rows=1_000_000)
        frame = pd.DataFrame(result.rows, columns=result.columns)
        frames = {"Query": frame}
        return (
            exports.write_excel(frames, "query results")
            if fmt == "xlsx"
            else exports.write_csv(frames, "query results")
        )

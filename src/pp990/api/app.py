"""REST API (FastAPI). This is the contract the future Vue.js front end will use.

Interactive docs are served at ``/docs`` when the app runs.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from pp990.errors import OrganizationNotFoundError, PP990Error, XmlParseError
from pp990.models import (
    EntityMatch,
    ImportOutcome,
    InvestmentsView,
    MissingXml,
    OrganizationPreview,
    SavedOrganization,
    SaveReport,
    SearchResult,
    XmlImportResult,
)
from pp990.service import ResearchService
from pp990.sql import EXAMPLE_QUERIES, RELATIONSHIPS, QueryError

MAX_XML_BYTES = 50 * 1024 * 1024


class SaveRequest(BaseModel):
    tax_periods: list[int] | None = Field(
        default=None, description="YYYYMM tax periods to save; omit to save every year"
    )
    include_schedules: bool = True


class LinkImportRequest(BaseModel):
    url: str = Field(description="ProPublica XML link or the pp-990-xml S3 address it opens")


class FolderImportRequest(BaseModel):
    folder: str | None = Field(default=None, description="Folder to scan; default is ~/Downloads")


class SqlRequest(BaseModel):
    query: str
    max_rows: int = Field(default=5000, ge=1, le=100_000)


class SqlExportRequest(BaseModel):
    query: str
    format: Literal["xlsx", "csv"] = "xlsx"


class EinRequest(BaseModel):
    ein: int | None = None


def create_api(service: ResearchService, cors_origins: list[str] | None = None) -> FastAPI:
    app = FastAPI(
        title="ProPublica 990 Research API",
        version="0.2.0",
        description="Search nonprofits, preview their filings, and save them with Schedules D, F and R.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins or ["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_service() -> ResearchService:
        return service

    def _http_error(exc: Exception) -> HTTPException:
        if isinstance(exc, OrganizationNotFoundError):
            return HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, (ValueError, XmlParseError, QueryError)):
            return HTTPException(status_code=400, detail=str(exc))
        if isinstance(exc, PP990Error):
            return HTTPException(status_code=502, detail=str(exc))
        raise exc

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/search", response_model=SearchResult)
    def search(
        q: str = Query(..., min_length=1, description="Search text"),
        page: int = Query(0, ge=0),
        state: str | None = Query(None, min_length=2, max_length=2),
        ntee: int | None = Query(None, ge=1, le=10),
        c_code: int | None = Query(None, ge=2, le=92),
        svc: ResearchService = Depends(get_service),
    ) -> SearchResult:
        try:
            return svc.search(q, page=page, state=state, ntee=ntee, c_code=c_code)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/organizations/{ein}/preview", response_model=OrganizationPreview)
    def preview(
        ein: str, refresh: bool = False, svc: ResearchService = Depends(get_service)
    ) -> OrganizationPreview:
        try:
            return svc.preview(ein, refresh=refresh)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/organizations/{ein}/save", response_model=SaveReport)
    def save(ein: str, body: SaveRequest, svc: ResearchService = Depends(get_service)) -> SaveReport:
        try:
            return svc.save(ein, body.tax_periods, include_schedules=body.include_schedules)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/xml/import", response_model=XmlImportResult)
    async def import_xml(
        file: UploadFile = File(...), svc: ResearchService = Depends(get_service)
    ) -> XmlImportResult:
        content = await file.read(MAX_XML_BYTES + 1)
        if len(content) > MAX_XML_BYTES:
            raise HTTPException(status_code=413, detail="File too large")
        try:
            return svc.import_xml(content, file.filename)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/saved", response_model=list[SavedOrganization])
    def saved(svc: ResearchService = Depends(get_service)) -> list[SavedOrganization]:
        return svc.saved_organizations()

    @app.get("/api/saved/{ein}/filings")
    def saved_filings(ein: str, svc: ResearchService = Depends(get_service)) -> list[dict[str, Any]]:
        try:
            return svc.saved_filings(ein)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/saved/{ein}/schedules")
    def saved_schedules(
        ein: str,
        tax_prd: int | None = None,
        schedule: str | None = Query(None, pattern="^[DFR]$"),
        part: str | None = None,
        svc: ResearchService = Depends(get_service),
    ) -> dict[str, list[dict[str, Any]]]:
        try:
            return {
                "entries": svc.saved_schedule_entries(ein, tax_prd, schedule, part),
                "fields": svc.saved_schedule_fields(ein, tax_prd, schedule),
            }
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.delete("/api/saved/{ein}")
    def delete_saved(ein: str, svc: ResearchService = Depends(get_service)) -> dict[str, bool]:
        try:
            deleted = svc.delete_organization(ein)
        except Exception as exc:
            raise _http_error(exc) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Organization is not saved")
        return {"deleted": True}

    @app.get("/api/xml/missing", response_model=list[MissingXml])
    def missing_xml(ein: str | None = None, svc: ResearchService = Depends(get_service)) -> list[MissingXml]:
        try:
            return svc.missing_xml(ein)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/xml/import-link", response_model=XmlImportResult)
    def import_link(body: LinkImportRequest, svc: ResearchService = Depends(get_service)) -> XmlImportResult:
        try:
            return svc.import_from_link(body.url)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/xml/import-folder", response_model=list[ImportOutcome])
    def import_folder(
        body: FolderImportRequest, svc: ResearchService = Depends(get_service)
    ) -> list[ImportOutcome]:
        try:
            return svc.import_folder(body.folder)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/xml/download-missing", response_model=list[ImportOutcome])
    def download_missing(
        body: EinRequest, svc: ResearchService = Depends(get_service)
    ) -> list[ImportOutcome]:
        try:
            return svc.download_missing(body.ein)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.post("/api/xml/reparse", response_model=list[ImportOutcome])
    def reparse(body: EinRequest, svc: ResearchService = Depends(get_service)) -> list[ImportOutcome]:
        try:
            return svc.reparse_saved(body.ein)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/saved/{ein}/investments", response_model=InvestmentsView)
    def investments(
        ein: str, tax_prd: int | None = None, svc: ResearchService = Depends(get_service)
    ) -> InvestmentsView:
        try:
            return svc.investments(ein, tax_prd)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/entities/search", response_model=list[EntityMatch])
    def search_entities(
        q: str = Query(..., min_length=2), svc: ResearchService = Depends(get_service)
    ) -> list[EntityMatch]:
        try:
            return svc.search_entities(q)
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/saved/{ein}/trends")
    def trends(ein: str, svc: ResearchService = Depends(get_service)) -> dict[str, list[dict[str, Any]]]:
        """Year-by-year series in long form: fiscal_year, measure, amount (USD), source."""
        try:
            return {name: df.to_dict("records") for name, df in svc.trends(ein).items()}
        except Exception as exc:
            raise _http_error(exc) from exc

    @app.get("/api/saved/{ein}/investments/export")
    def export_investments(
        ein: str,
        format: Literal["xlsx", "csv"] = "xlsx",
        tax_prd: int | None = None,
        svc: ResearchService = Depends(get_service),
    ) -> FileResponse:
        try:
            path = svc.export_investments(ein, format, tax_prd)
        except Exception as exc:
            raise _http_error(exc) from exc
        return FileResponse(path, filename=path.name)

    @app.post("/api/sql")
    def run_sql(body: SqlRequest, svc: ResearchService = Depends(get_service)) -> dict[str, Any]:
        try:
            result = svc.run_sql(body.query, body.max_rows)
        except Exception as exc:
            raise _http_error(exc) from exc
        return {
            "columns": result.columns,
            "rows": [list(r) for r in result.rows],
            "truncated": result.truncated,
            "seconds": result.seconds,
        }

    @app.post("/api/sql/export")
    def export_sql(body: SqlExportRequest, svc: ResearchService = Depends(get_service)) -> FileResponse:
        try:
            path = svc.export_query(body.query, body.format)
        except Exception as exc:
            raise _http_error(exc) from exc
        return FileResponse(path, filename=path.name)

    @app.get("/api/sql/schema")
    def sql_schema(svc: ResearchService = Depends(get_service)) -> dict[str, Any]:
        """Tables and views with column types, keys and descriptions."""
        return {"tables": [asdict(t) for t in svc.schema()], "relationships": RELATIONSHIPS}

    @app.get("/api/sql/examples")
    def sql_examples() -> dict[str, str]:
        return {k: v.strip() for k, v in EXAMPLE_QUERIES.items()}

    return app

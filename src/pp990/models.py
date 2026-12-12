"""Domain models shared by the client, parsers, storage, service and API layers.

Pydantic models are used so the same objects serialize cleanly through FastAPI
for the future Vue.js front end.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

FORM_TYPES: dict[int, str] = {0: "990", 1: "990-EZ", 2: "990-PF"}


def format_ein(ein: int | str) -> str:
    """Return an EIN in ``XX-XXXXXXX`` form, restoring dropped leading zeros."""
    digits = "".join(ch for ch in str(ein) if ch.isdigit()).zfill(9)
    return f"{digits[:2]}-{digits[2:]}"


def normalize_ein(ein: int | str) -> int:
    """Return an EIN as an integer (the key ProPublica and the database use)."""
    digits = "".join(ch for ch in str(ein) if ch.isdigit())
    if not digits or len(digits) > 9:
        raise ValueError(f"Invalid EIN: {ein!r}")
    return int(digits)


# --------------------------------------------------------------------------- search


class OrganizationSummary(BaseModel):
    """One row of a search result."""

    ein: int
    strein: str | None = None
    name: str
    sub_name: str | None = None
    city: str | None = None
    state: str | None = None
    ntee_code: str | None = None
    subseccd: int | None = None


class SearchResult(BaseModel):
    query: str
    total_results: int
    num_pages: int
    cur_page: int
    per_page: int | None = None
    organizations: list[OrganizationSummary]


# --------------------------------------------------------------------- organization


class Organization(BaseModel):
    """Organization profile from the IRS Business Master File, via ProPublica."""

    ein: int
    name: str
    careofname: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    zipcode: str | None = None
    ntee_code: str | None = None
    subsection_code: int | None = None
    ruling_date: str | None = None
    asset_amount: int | None = None
    income_amount: int | None = None
    revenue_amount: int | None = None
    latest_object_id: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)

    @property
    def strein(self) -> str:
        return format_ein(self.ein)


class FilingSummary(BaseModel):
    """A filing year as returned by the API (``filings_with_data`` or ``_without_data``)."""

    ein: int
    tax_prd: int  # YYYYMM, fiscal year-end month
    tax_prd_yr: int
    formtype: int | None = None
    pdf_url: str | None = None
    has_extract: bool = False
    totrevenue: int | None = None
    totfuncexpns: int | None = None
    totassetsend: int | None = None
    totliabend: int | None = None
    totnetassetend: int | None = None
    raw: dict[str, Any] = Field(default_factory=dict, repr=False)

    @property
    def form_name(self) -> str:
        return FORM_TYPES.get(self.formtype or 0, str(self.formtype))


class FilingDocument(BaseModel):
    """An e-filed return listed on the organization's ProPublica page."""

    tax_prd: int
    form: str  # "990", "990-T", "990-PF", ...
    object_id: str
    filed_on: str | None = None

    @property
    def is_990_return(self) -> bool:
        """True for the main return (990, 990-EZ, 990-PF); false for 990-T etc."""
        return self.form in {"990", "990-EZ", "990EZ", "990-PF", "990PF"}


class OrganizationDetail(BaseModel):
    """Everything the API returns for one organization."""

    organization: Organization
    filings: list[FilingSummary]


class FilingYearPreview(BaseModel):
    """One tax period in the preview, merged from the API and the HTML page."""

    tax_prd: int
    tax_prd_yr: int
    form: str | None = None
    has_extract: bool = False
    totrevenue: int | None = None
    totfuncexpns: int | None = None
    totassetsend: int | None = None
    totliabend: int | None = None
    pdf_url: str | None = None
    object_id: str | None = None
    xml_url: str | None = None
    xml_cached: bool = False
    already_saved: bool = False

    @property
    def label(self) -> str:
        return f"{self.tax_prd // 100}-{self.tax_prd % 100:02d}"


class OrganizationPreview(BaseModel):
    organization: Organization
    years: list[FilingYearPreview]
    already_saved: bool = False
    last_fetched_at: datetime | None = None
    warnings: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------ schedules

ScheduleCode = Literal["D", "R"]


class ScheduleEntry(BaseModel):
    """One repeating row of a schedule table (e.g. a Schedule R Part III partnership)."""

    schedule: str
    part: str | None = None
    group_name: str
    row_index: int
    name: str | None = None
    entity_ein: str | None = None
    description: str | None = None
    amount: int | None = None
    data: dict[str, str] = Field(default_factory=dict)


class ScheduleField(BaseModel):
    """A single non-repeating value from a schedule (e.g. an endowment balance)."""

    schedule: str
    path: str
    value: str


class ParsedReturn(BaseModel):
    """The parts of a 990 XML return this application stores."""

    ein: int | None = None
    tax_prd: int | None = None
    return_type: str | None = None
    tax_year: int | None = None
    schedules_present: list[str] = Field(default_factory=list)
    entries: list[ScheduleEntry] = Field(default_factory=list)
    fields: list[ScheduleField] = Field(default_factory=list)


# --------------------------------------------------------------------------- saving


class YearSaveResult(BaseModel):
    tax_prd: int
    filing_saved: bool = False
    schedules_status: Literal["saved", "skipped", "unavailable", "not_requested", "error"] = "not_requested"
    schedule_entries: int = 0
    message: str | None = None
    xml_url: str | None = None


class SaveReport(BaseModel):
    ein: int
    name: str
    organization_saved: bool
    years: list[YearSaveResult]

    @property
    def summary(self) -> str:
        saved = sum(1 for y in self.years if y.filing_saved)
        with_sched = sum(1 for y in self.years if y.schedules_status == "saved")
        missing = sum(1 for y in self.years if y.schedules_status == "unavailable")
        text = f"Saved {self.name} ({format_ein(self.ein)}): {saved} filing year(s)"
        text += f", schedules parsed for {with_sched}"
        if missing:
            text += f", XML not yet available for {missing}"
        return text


class SavedOrganization(BaseModel):
    ein: int
    name: str
    city: str | None = None
    state: str | None = None
    filing_count: int = 0
    schedule_entry_count: int = 0
    last_fetched_at: str | None = None


class XmlImportResult(BaseModel):
    object_id: str | None
    ein: int | None
    tax_prd: int | None
    schedule_entries: int
    message: str


# ---------------------------------------------------------------------- importing


class MissingXml(BaseModel):
    """A saved filing year whose schedules have not been loaded yet."""

    ein: int
    name: str
    tax_prd: int
    object_id: str
    status: str
    xml_url: str
    full_url: str


class ImportOutcome(BaseModel):
    """Result of importing one file or link."""

    source: str
    ok: bool
    message: str
    ein: int | None = None
    tax_prd: int | None = None
    schedule_entries: int = 0


# -------------------------------------------------------------------- investments


class InvestmentEntity(BaseModel):
    """A named organization from Schedule R (Parts I-IV and VI)."""

    tax_prd: int
    part: str
    relationship: str
    name: str | None
    entity_ein: str | None = None
    activity: str | None = None
    domicile: str | None = None
    entity_type: str | None = None
    predominant_income: str | None = None
    ownership_pct: float | None = None
    share_eoy_assets: int | None = None
    share_total_income: int | None = None
    end_of_year_assets: int | None = None
    general_partner: bool | None = None


class AssetLine(BaseModel):
    """An investment, asset or endowment line from Schedule D."""

    tax_prd: int
    part: str | None
    section: str
    category: str
    amount: int | None = None
    valuation_method: str | None = None


class ForeignActivity(BaseModel):
    """A Schedule F Part I region row (activities and investments abroad)."""

    tax_prd: int
    region: str | None
    activity: str | None = None
    offices: int | None = None
    employees: int | None = None
    amount: int | None = None


class ForeignAnswer(BaseModel):
    """A Schedule F Part IV yes/no answer (e.g. owns an interest in a foreign partnership)."""

    tax_prd: int
    question: str
    answer: bool


class InvestmentsView(BaseModel):
    ein: int
    name: str
    tax_periods: list[int]
    entities: list[InvestmentEntity] = Field(default_factory=list)
    assets: list[AssetLine] = Field(default_factory=list)
    foreign: list[ForeignActivity] = Field(default_factory=list)
    foreign_flags: list[str] = Field(default_factory=list)
    foreign_answers: list[ForeignAnswer] = Field(default_factory=list)
    missing: list[MissingXml] = Field(default_factory=list)


class EntityMatch(BaseModel):
    """An entity name found in some saved organization's Schedule R."""

    ein: int
    organization: str
    tax_prd: int
    relationship: str
    name: str | None
    entity_ein: str | None = None
    ownership_pct: float | None = None
    share_eoy_assets: int | None = None

"""Read-only SQL over the research database, for ad-hoc questions, and its documented schema.

Three layers keep it read-only: the file is opened with ``mode=ro``, SQLite's
``query_only`` pragma is set, and an authorizer refuses every action except
reading. Queries also get a row cap and a time limit.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}


class QueryError(ValueError):
    """The query was refused or failed; the message is safe to show the user."""


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    seconds: float


# PRAGMAs that only describe the database (used as e.g. ``SELECT * FROM pragma_table_info('filings')``)
_READONLY_PRAGMAS = {
    "table_info",
    "table_xinfo",
    "table_list",
    "index_list",
    "index_info",
    "index_xinfo",
    "foreign_key_list",
}


def _authorizer(action: int, arg1: str | None, *_args: object) -> int:
    if action in _ALLOWED_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _READONLY_PRAGMAS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def run_query(db_path: Path, query: str, max_rows: int = 5000, timeout_seconds: float = 10.0) -> QueryResult:
    query = (query or "").strip().rstrip(";").strip()
    if not query:
        raise QueryError("Type a query first")
    if not db_path.is_file():
        raise QueryError("The database has not been created yet")
    started = time.monotonic()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=timeout_seconds)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_authorizer)
        conn.set_progress_handler(lambda: int(time.monotonic() - started > timeout_seconds), 10_000)
        try:
            cursor = conn.execute(query)
            rows = cursor.fetchmany(max_rows + 1)
        except sqlite3.DatabaseError as exc:
            message = str(exc)
            if "not authorized" in message:
                message = "Only SELECT queries are allowed (this box is read-only)"
            elif "interrupted" in message:
                message = f"The query took longer than {timeout_seconds:.0f} seconds and was stopped"
            raise QueryError(message) from exc
        except sqlite3.ProgrammingError as exc:  # e.g. more than one statement
            raise QueryError(str(exc)) from exc
        columns = [d[0] for d in cursor.description or []]
    finally:
        conn.close()
    return QueryResult(
        columns=columns,
        rows=rows[:max_rows],
        truncated=len(rows) > max_rows,
        seconds=round(time.monotonic() - started, 3),
    )


@dataclass
class ColumnInfo:
    name: str
    type: str
    key: str
    description: str


@dataclass
class TableInfo:
    name: str
    kind: str  # "table" or "view"
    description: str
    rows: int
    columns: list[ColumnInfo]


def describe_schema(db_path: Path) -> list[TableInfo]:
    """Every table and view with column types, keys, descriptions and row counts."""
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        objects = conn.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view')"
            " AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        tables = []
        for name, kind in objects:
            docs = SCHEMA_DOCS.get(name, {})
            foreign = {
                row[3]: f"→ {row[2]}.{row[4]}" for row in conn.execute(f'PRAGMA foreign_key_list("{name}")')
            }
            columns = []
            for _cid, column, col_type, _notnull, _default, pk in conn.execute(
                f'PRAGMA table_info("{name}")'
            ):
                key = ", ".join(k for k in ("primary key" if pk else "", foreign.get(column, "")) if k)
                columns.append(ColumnInfo(column, col_type or "", key, docs.get(column, "")))
            count = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            tables.append(TableInfo(name, kind, docs.get("", ""), count, columns))
        return tables
    finally:
        conn.close()


RELATIONSHIPS = """\
organizations (one row per EIN)
  └─ filings (one row per EIN and tax period)              filings.ein → organizations.ein
       ├─ schedule_entries (table rows of Schedules D/F/R)  (ein, tax_prd) → filings
       └─ schedule_fields (single values from D/F/R, and the main 990 totals as schedule '990')
Views: v_schedule_r_partnerships, v_schedule_d_investments, v_filing_financials join these for you."""

_FILING_KEY = {
    "ein": "Organization EIN (9 digits, as a number)",
    "tax_prd": "Fiscal year end, YYYYMM (202408 = Aug 2024)",
}
_SCHEDULE = "Schedule letter: D, F or R ('990' in schedule_fields = main form totals)"

SCHEMA_DOCS: dict[str, dict[str, str]] = {
    "organizations": {
        "": "One row per saved nonprofit (IRS Business Master File profile via ProPublica).",
        "ein": "Employer Identification Number (9 digits, as a number)",
        "strein": "EIN formatted XX-XXXXXXX",
        "name": "Organization name",
        "careofname": "'In care of' name on the IRS record",
        "address": "Street address on the IRS record",
        "city": "City",
        "state": "State (2-letter code)",
        "zipcode": "ZIP code",
        "subsection_code": "501(c) subsection, e.g. 3 = 501(c)(3)",
        "ntee_code": "NTEE category code, e.g. B43 = universities",
        "ruling_date": "Date of the IRS exemption ruling",
        "asset_amount": "Latest total assets on the IRS master file (USD)",
        "income_amount": "Latest total income on the IRS master file (USD)",
        "revenue_amount": "Latest revenue on the IRS master file (USD)",
        "latest_object_id": "IRS id of the newest e-filed return",
        "raw_json": "Every field ProPublica returned for the organization",
        "first_saved_at": "When you first saved it (UTC)",
        "last_fetched_at": "When it was last refreshed (UTC)",
    },
    "filings": {
        "": "One row per organization and tax year you saved.",
        **_FILING_KEY,
        "tax_prd_yr": "Tax year (the year the fiscal year began, IRS convention)",
        "formtype": "0 = 990, 1 = 990-EZ, 2 = 990-PF",
        "form_name": "Form name, e.g. 990",
        "has_extract": "1 if ProPublica's API had financial data for this year",
        "totrevenue": "Total revenue (USD, ProPublica extract)",
        "totfuncexpns": "Total functional expenses (USD)",
        "totassetsend": "Total assets at year end (USD)",
        "totliabend": "Total liabilities at year end (USD)",
        "totnetassetend": "Net assets at year end (USD)",
        "pdf_url": "Link to the scanned return",
        "object_id": "IRS e-file id; the XML is data/xml/<ein>/<object_id>.xml",
        "xml_url": "ProPublica link to the XML",
        "raw_json": "Every field ProPublica returned for this year (40-120 IRS line items)",
        "schedules_status": "saved, unavailable, skipped, error or not_requested",
        "schedules_parsed_at": "When the schedules were last read from the XML (UTC)",
        "last_fetched_at": "When this row was last refreshed (UTC)",
    },
    "schedule_entries": {
        "": "Every table row of Schedules D, F and R (one row per partnership, region, category...).",
        "id": "Row number",
        **_FILING_KEY,
        "object_id": "IRS e-file id of the return the row came from",
        "schedule": _SCHEDULE,
        "part": "Form part as a roman numeral, e.g. R III = related partnerships",
        "group_name": "IRS element name, e.g. IdRelatedOrgTxblPartnershipGrp",
        "row_index": "Position within its group (0 = first)",
        "name": "Entity, region or line name",
        "entity_ein": "EIN of the related entity, when reported",
        "description": "Activity or description",
        "amount": "Main amount of the row (share of assets, book value, ...)",
        "data_json": "All values of the row as JSON; read with json_extract(data_json, '$.OwnershipPct')",
    },
    "schedule_fields": {
        "": "Single values from the schedules (totals, yes/no answers) and the main 990 totals.",
        **_FILING_KEY,
        "object_id": "IRS e-file id of the return",
        "schedule": _SCHEDULE,
        "path": "IRS element name, e.g. TotalBookValueSecuritiesAmt",
        "value": "The value as text; CAST(value AS INTEGER) for amounts",
    },
    "app_meta": {"": "Internal settings of the app.", "key": "Setting name", "value": "Setting value"},
    "v_schedule_r_partnerships": {
        "": "Partnerships named on Schedule R: related (Part III) and unrelated (Part VI).",
        "organization": "Name of the saved organization",
        "relationship": "related or unrelated",
        "partnership": "Partnership or fund name",
        "primary_activity": "Its primary activity",
        "domicile_state": "US state of legal domicile",
        "domicile_country": "Foreign country code of legal domicile (CJ = Cayman Islands)",
        "predominant_income": "Related, unrelated or excluded income",
        "share_total_income": "The organization's share of the partnership's income (USD)",
        "share_eoy_assets": "The organization's share of the partnership's year-end assets (USD)",
        "general_partner": "true if the organization is the general or managing partner",
        "ownership_pct": "Ownership as reported (usually a fraction: 0.32 = 32%)",
        **_FILING_KEY,
        "entity_ein": "EIN of the partnership, when reported",
    },
    "v_schedule_d_investments": {
        "": "Schedule D investments (Part VII), program-related investments (VIII) and other assets (IX).",
        "organization": "Name of the saved organization",
        "part": "VII, VIII or IX",
        "group_name": "IRS element name",
        "description": "Category, e.g. PRIVATE EQUITY FUNDS",
        "book_value": "Book value at year end (USD)",
        "valuation_method": "C = cost, F = fair market value",
        **_FILING_KEY,
    },
    "v_filing_financials": {
        "": "Financial summary per saved year.",
        "organization": "Name of the saved organization",
        **{
            k: v
            for k, v in [
                ("form_name", "Form name"),
                ("totrevenue", "Total revenue (USD)"),
                ("totfuncexpns", "Total functional expenses (USD)"),
                ("totassetsend", "Total assets (USD)"),
                ("totliabend", "Total liabilities (USD)"),
                ("totnetassetend", "Net assets (USD)"),
                ("schedules_status", "Whether the schedules are loaded"),
            ]
        },
        **_FILING_KEY,
    },
}


EXAMPLE_QUERIES: dict[str, str] = {
    "Funds and partnerships named on Schedule R (largest first)": """
SELECT organization, tax_prd, relationship, partnership, domicile_state, domicile_country,
       ownership_pct, share_eoy_assets
FROM v_schedule_r_partnerships
ORDER BY share_eoy_assets DESC""",
    "Entities reported by more than one saved organization": """
SELECT e.name, COUNT(DISTINCT ein) AS organizations, GROUP_CONCAT(DISTINCT o.name) AS reported_by
FROM schedule_entries e JOIN organizations o USING (ein)
WHERE e.schedule = 'R' AND e.part IN ('I', 'II', 'III', 'IV', 'VI') AND e.name IS NOT NULL
GROUP BY UPPER(e.name)
HAVING COUNT(DISTINCT ein) > 1
ORDER BY organizations DESC, e.name""",
    "Investment categories by year (Schedule D Part VII)": """
SELECT organization, tax_prd, description, book_value, valuation_method
FROM v_schedule_d_investments
WHERE part = 'VII'
ORDER BY organization, tax_prd DESC, book_value DESC""",
    "Endowment balance at year end": """
SELECT o.name AS organization, e.tax_prd,
       CAST(json_extract(e.data_json, '$.EndYearBalanceAmt') AS INTEGER) AS endowment_eoy
FROM schedule_entries e JOIN organizations o USING (ein)
WHERE e.group_name = 'CYEndwmtFundGrp'
ORDER BY organization, tax_prd DESC""",
    "Investments abroad by region (Schedule F)": """
SELECT o.name AS organization, e.tax_prd, e.name AS region, e.description AS activity, e.amount
FROM schedule_entries e JOIN organizations o USING (ein)
WHERE e.schedule = 'F' AND e.part = 'I'
ORDER BY organization, tax_prd DESC, e.amount DESC""",
    "Financial summary by year": """
SELECT organization, tax_prd, totrevenue, totfuncexpns, totassetsend, totliabend, schedules_status
FROM v_filing_financials
ORDER BY organization, tax_prd DESC""",
}

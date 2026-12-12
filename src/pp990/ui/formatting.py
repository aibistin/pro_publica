"""Pure functions that turn service results into tables and text for the UI.

Kept separate from Gradio so they are easy to unit test and reuse.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from pp990.models import (
    AssetLine,
    EntityMatch,
    FilingYearPreview,
    ImportOutcome,
    InvestmentsView,
    MissingXml,
    OrganizationPreview,
    SavedOrganization,
    SaveReport,
    SearchResult,
    format_ein,
)
from pp990.parsing.irs_xml import PART_TITLES
from pp990.trends import category_key

SEARCH_COLUMNS = ["EIN", "Name", "City", "State", "NTEE"]


def money(value: int | None) -> str:
    if value is None:
        return ""
    sign = "-" if value < 0 else ""
    value = abs(value)
    for limit, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if value >= limit:
            return f"{sign}${value / limit:,.1f}{suffix}"
    return f"{sign}${value:,}"


def period_label(tax_prd: int) -> str:
    return f"{tax_prd // 100}-{tax_prd % 100:02d}"


def search_table(result: SearchResult) -> pd.DataFrame:
    rows = [
        [
            format_ein(o.ein),
            o.name + (f" ({o.sub_name})" if o.sub_name and o.sub_name != o.name else ""),
            o.city or "",
            o.state or "",
            o.ntee_code or "",
        ]
        for o in result.organizations
    ]
    return pd.DataFrame(rows, columns=SEARCH_COLUMNS)


def search_status(result: SearchResult) -> str:
    if result.total_results == 0:
        return f'No organizations match "{result.query}".'
    return (
        f'{result.total_results:,} matches for "{result.query}" - page {result.cur_page + 1} '
        f"of {max(result.num_pages, 1)}. Click a row to preview it."
    )


def preview_markdown(preview: OrganizationPreview) -> str:
    org = preview.organization
    lines = [f"### {org.name}", f"**EIN** {format_ein(org.ein)}"]
    place = ", ".join(p for p in (org.address, org.city, org.state, org.zipcode) if p)
    if place:
        lines.append(f"**Address** {place}")
    facts = []
    if org.ntee_code:
        facts.append(f"NTEE {org.ntee_code}")
    if org.subsection_code:
        facts.append(f"501(c)({org.subsection_code})")
    if org.ruling_date:
        facts.append(f"ruling {org.ruling_date}")
    if facts:
        lines.append(" · ".join(facts))
    if org.asset_amount is not None:
        lines.append(
            f"**Latest IRS figures** assets {money(org.asset_amount)}, "
            f"income {money(org.income_amount)}, revenue {money(org.revenue_amount)}"
        )
    with_xml = sum(1 for y in preview.years if y.object_id)
    lines.append(
        f"**Filing years** {len(preview.years)} found, {with_xml} with e-filed XML (Schedules D, F & R)."
    )
    if preview.already_saved:
        lines.append(
            f"> Already in your database (last fetched {preview.last_fetched_at}). "
            "Saving again updates it in place."
        )
    for warning in preview.warnings:
        lines.append(f"> ⚠️ {warning}")
    return "\n\n".join(lines)


def years_table(years: list[FilingYearPreview]) -> pd.DataFrame:
    rows = [
        [
            period_label(y.tax_prd),
            y.form or "",
            money(y.totrevenue),
            money(y.totfuncexpns),
            money(y.totassetsend),
            money(y.totliabend),
            "cached" if y.xml_cached else ("yes" if y.object_id else "no"),
            "yes" if y.already_saved else "",
        ]
        for y in years
    ]
    return pd.DataFrame(
        rows,
        columns=["Period", "Form", "Revenue", "Expenses", "Assets", "Liabilities", "XML", "Saved"],
    )


def year_choices(years: list[FilingYearPreview]) -> list[tuple[str, str]]:
    """(label, value) pairs for the year checklist; values are tax periods as strings."""
    choices = []
    for y in years:
        tags = [] if (y.form or "990") == "990" else [y.form or "?"]
        if y.object_id:
            tags.append("XML")
        if not y.has_extract:
            tags.append("no figures")
        if y.already_saved:
            tags.append("saved")
        label = period_label(y.tax_prd) + (f" ({', '.join(tags)})" if tags else "")
        choices.append((label, str(y.tax_prd)))
    return choices


def confirm_markdown(preview: OrganizationPreview, selected: list[int], include_schedules: bool) -> str:
    by_period = {y.tax_prd: y for y in preview.years}
    chosen = [by_period[t] for t in selected if t in by_period]
    resaving = sum(1 for y in chosen if y.already_saved)
    xml = sum(1 for y in chosen if y.object_id)
    text = (
        f"**Save {preview.organization.name} ({format_ein(preview.organization.ein)})?**\n\n"
        f"{len(chosen)} year(s): {', '.join(period_label(y.tax_prd) for y in chosen)}."
    )
    if include_schedules:
        text += f" Schedules D, F and R will be fetched for the {xml} year(s) with XML."
    if resaving:
        text += f" {resaving} year(s) are already saved and will be updated."
    return text


def save_report_markdown(report: SaveReport) -> str:
    text = f"✅ {report.summary}."
    manual = [y for y in report.years if y.schedules_status == "unavailable" and y.xml_url]
    if manual:
        text += (
            "\n\nThe IRS archive doesn't have the XML for these years (the **Note** column below "
            "says why). Open a link in your browser and add the file on the **XML files** tab:\n\n"
        )
        text += "\n".join(f"- {period_label(y.tax_prd)}: [{y.xml_url}]({y.xml_url})" for y in manual)
    return text


def save_report_table(report: SaveReport) -> pd.DataFrame:
    rows = [
        [
            period_label(y.tax_prd),
            "yes" if y.filing_saved else "no",
            y.schedules_status,
            y.schedule_entries,
            y.message or "",
        ]
        for y in report.years
    ]
    return pd.DataFrame(rows, columns=["Period", "Filing saved", "Schedules", "Rows", "Note"])


def saved_choices(orgs: list[SavedOrganization]) -> list[tuple[str, str]]:
    return [
        (f"{o.name} ({format_ein(o.ein)}) - {o.filing_count} yrs, {o.schedule_entry_count} rows", str(o.ein))
        for o in orgs
    ]


def saved_filings_table(filings: list[dict[str, Any]]) -> pd.DataFrame:
    rows = [
        [
            period_label(f["tax_prd"]),
            f["form_name"] or "",
            money(f["totrevenue"]),
            money(f["totfuncexpns"]),
            money(f["totassetsend"]),
            money(f["totliabend"]),
            f["schedules_status"],
            f["schedule_entries"],
            f["object_id"] or "",
        ]
        for f in filings
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "Period",
            "Form",
            "Revenue",
            "Expenses",
            "Assets",
            "Liabilities",
            "Schedules",
            "Rows",
            "XML object_id",
        ],
    )


def part_label(schedule: str, part: str | None) -> str:
    if not part:
        return f"Sched {schedule}"
    title = PART_TITLES.get(schedule, {}).get(part, "")
    return f"Sched {schedule} Part {part}" + (f" - {title}" if title else "")


def schedule_entries_table(entries: list[dict[str, Any]]) -> pd.DataFrame:
    """Schedule rows; columns no row fills are left out, the full values are one click away."""
    rows = []
    for e in entries:
        data = e["data"]
        rows.append(
            [
                period_label(e["tax_prd"]),
                part_label(e["schedule"], e["part"]),
                e["name"] or "",
                e["description"] or "",
                money(e["amount"]) if e["amount"] is not None else "",
                data.get("LegalDomicileStateCd") or data.get("LegalDomicileForeignCountryCd") or "",
                e["entity_ein"] or "",
                data.get("OwnershipPct", ""),
            ]
        )
    columns = ["Period", "Part", "Name", "Activity / description", "Amount", "Domicile", "EIN", "Ownership %"]
    return drop_empty_columns(pd.DataFrame(rows, columns=columns), keep=("Period", "Part"))


def entry_details_markdown(entry: dict[str, Any] | None) -> str:
    """Every value of one schedule row, shown when the row is clicked."""
    if not entry:
        return "_Click a row above to see all of its values._"
    lines = [
        f"**{entry.get('name') or entry['group_name']}**, {part_label(entry['schedule'], entry['part'])}, "
        f"{period_label(entry['tax_prd'])}",
        "",
        "| Field | Value |",
        "|---|---|",
    ]
    lines += [f"| {k} | {str(v).replace('|', '/')} |" for k, v in entry["data"].items()]
    return "\n".join(lines)


def schedule_fields_table(fields: list[dict[str, Any]]) -> pd.DataFrame:
    def schedule_name(code: str) -> str:
        return "Form 990 (main)" if code == "990" else f"Sched {code}"

    rows = [[period_label(f["tax_prd"]), schedule_name(f["schedule"]), f["path"], f["value"]] for f in fields]
    return pd.DataFrame(rows, columns=["Period", "Schedule", "Field", "Value"])


# ------------------------------------------------------------------ import tab


def pct(value: float | None) -> str:
    return "" if value is None else f"{value:,.2f}".rstrip("0").rstrip(".") + "%"


def missing_markdown(missing: list[MissingXml]) -> str:
    if not missing:
        return "✅ Every saved year that has an e-filed XML return has its schedules loaded."
    lines = [
        f"**{len(missing)} saved year(s) still need their XML.** Click the button below to "
        "download them from the IRS.",
        "",
        "| Organization | Tax period | Status | XML | Readable return |",
        "|---|---|---|---|---|",
    ]
    for m in missing:
        lines.append(
            f"| {m.name} ({format_ein(m.ein)}) | {period_label(m.tax_prd)} | {m.status} | "
            f"[Open XML]({m.xml_url}) | [View return]({m.full_url}) |"
        )
    return "\n".join(lines)


def outcomes_markdown(outcomes: list[ImportOutcome]) -> str:
    if not outcomes:
        return "No .xml files found."
    ok = sum(1 for o in outcomes if o.ok)
    lines = [f"Imported **{ok}** of {len(outcomes)} file(s).", ""]
    lines += [f"- {'✅' if o.ok else '⚠️'} **{o.source}**: {o.message}" for o in outcomes]
    return "\n".join(lines)


# ------------------------------------------------------------- investments tab


def drop_empty_columns(df: pd.DataFrame, keep: tuple[str, ...] = ()) -> pd.DataFrame:
    """Remove columns that are blank in every row (e.g. Ownership when nobody reports it)."""
    if df.empty:
        return df
    blank = df.apply(lambda col: col.map(lambda v: v is None or str(v).strip() in ("", "nan")).all())
    return df[[c for c in df.columns if c in keep or not blank[c]]]


def summary_year(view: InvestmentsView, period: int | None) -> int | None:
    """The year the summary describes: the chosen one, else the latest with data."""
    return period or (max(view.tax_periods) if view.tax_periods else None)


def investments_summary(
    view: InvestmentsView, period: int | None = None, all_periods: list[int] | None = None
) -> str:
    years = ", ".join(period_label(t) for t in (all_periods or view.tax_periods)) or "none yet"
    lines = [f"### {view.name} ({format_ein(view.ein)})", f"**Years with schedules loaded:** {years}"]
    year = summary_year(view, period)
    if year is not None:
        entities = [e for e in view.entities if e.tax_prd == year]
        partnerships = [e for e in entities if e.part in ("III", "IV", "VI")]
        abroad = [f for f in view.foreign if f.tax_prd == year]
        invested = sum(f.amount or 0 for f in abroad if "invest" in (f.activity or "").lower())
        securities = next(
            (a.amount for a in view.assets if a.tax_prd == year and a.category == "Total - other securities"),
            None,
        )
        scope = (
            f"**In {period_label(year)}:**"
            if period
            else f"**Latest year, {period_label(year)}** (the tables show every year side by side):"
        )
        facts = [
            f"{len(entities)} named entities on Schedule R, {len(partnerships)} of them "
            "partnerships or corporations",
        ]
        if securities is not None:
            facts.append(f"{money(securities)} in other securities (Schedule D Part VII)")
        if abroad:
            facts.append(f"{money(invested)} of investments abroad (Schedule F)")
        lines.append(scope + " " + "; ".join(facts) + ".")
    if view.missing:
        links = ", ".join(f"[{period_label(m.tax_prd)}]({m.xml_url})" for m in view.missing)
        lines.append(f"> ⚠️ Schedules not loaded yet for {links}. Get them on the **XML files** tab.")
    if not view.tax_periods:
        lines.append("> No schedule data yet: download its XML on the **XML files** tab.")
    lines.append(
        "> The 990 does not list individual portfolio companies. Schedule R names related "
        "entities (subsidiaries, controlled partnerships, blocker corporations); Schedule D "
        "gives investment *categories*; Schedule F gives regions."
    )
    return "\n\n".join(lines)


def year_headers(years: list[int]) -> dict[int, str]:
    """Column headings for year columns: just "2025" when that is unambiguous (narrower)."""
    short = {y: str(y // 100) for y in years}
    if len(set(short.values())) == len(years):
        return short
    return {y: period_label(y) for y in years}


def _year_columns(view: InvestmentsView, rows: list) -> list[int]:
    return sorted({r.tax_prd for r in rows} or set(view.tax_periods), reverse=True)


def _pivot(
    records: list[dict[str, Any]],
    keys: list[str],
    years: list[int],
    trailing: tuple[str, ...] = (),
    drop_blank_rows: bool = False,
) -> pd.DataFrame:
    """One row per ``keys`` combination, one money column per year (newest first).

    ``trailing`` keys are shown after the year columns, so the numbers stay in view.
    A year where the row exists but reports no amount stays blank, never "$0".
    Rows are ordered by the newest year's amount (largest first), then the year before, ...
    """
    table: dict[tuple, dict[int, int | None]] = {}
    for r in records:
        cells = table.setdefault(tuple(r[k] for k in keys), {})
        amount = r["amount"]
        if amount is None:
            cells.setdefault(r["tax_prd"], None)
        else:
            cells[r["tax_prd"]] = (cells.get(r["tax_prd"]) or 0) + amount

    def by_newest_year(item: tuple[tuple, dict[int, int | None]]) -> tuple[int, ...]:
        # Compare the newest year first, then the one before, ...; a blank sorts last
        return tuple(-1 if item[1].get(y) is None else item[1][y] for y in years)

    headers = year_headers(years)
    lead = [k for k in keys if k not in trailing]
    rows = []
    for key, cells in sorted(table.items(), key=by_newest_year, reverse=True):
        if drop_blank_rows and all(cells.get(y) is None for y in years):
            continue
        values = dict(zip(keys, key, strict=True))
        rows.append(
            [values[k] for k in lead]
            + [money(cells[y]) if cells.get(y) is not None else "" for y in years]
            + [values[k] for k in trailing]
        )
    return pd.DataFrame(rows, columns=lead + [headers[y] for y in years] + list(trailing))


ENTITY_COLUMNS = [
    "Name",
    "Relationship",
    "Assets (share)",
    "Ownership",
    "Domicile",
    "Activity",
    "Income (share)",
    "Type / income",
    "GP?",
    "EIN",
]


def entities_table(view: InvestmentsView, all_years: bool = False) -> pd.DataFrame:
    """One year: a row per entity. All years: a row per entity with its share of assets by year."""
    if all_years:
        records = [
            {
                "Name": e.name or "",
                "Relationship": e.relationship,
                "Activity": e.activity or "",
                "Domicile": e.domicile or "",
                "tax_prd": e.tax_prd,
                "amount": e.share_eoy_assets if e.share_eoy_assets is not None else e.end_of_year_assets,
            }
            for e in view.entities
        ]
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for r in sorted(records, key=lambda r: r["tax_prd"]):
            latest[(r["Name"], r["Relationship"])] = r  # activity/domicile as last reported
        for r in records:
            r.update({k: latest[(r["Name"], r["Relationship"])][k] for k in ("Activity", "Domicile")})
        df = _pivot(
            records,
            ["Name", "Relationship", "Activity", "Domicile"],
            _year_columns(view, view.entities),
            trailing=("Activity", "Domicile"),
        )
        return drop_empty_columns(df, keep=("Name",))
    rows = [
        [
            e.name or "",
            e.relationship,
            money(e.share_eoy_assets if e.share_eoy_assets is not None else e.end_of_year_assets),
            pct(e.ownership_pct),
            e.domicile or "",
            e.activity or "",
            money(e.share_total_income),
            e.entity_type or e.predominant_income or "",
            {True: "yes", False: "no"}.get(e.general_partner, ""),
            e.entity_ein or "",
        ]
        for e in view.entities
    ]
    return drop_empty_columns(pd.DataFrame(rows, columns=ENTITY_COLUMNS), keep=("Name", "Relationship"))


_PART_ORDER = {p: i for i, p in enumerate(("VII", "VIII", "IX", "V", "VI", "X"))}
_ENDOWMENT_ORDER = {
    "Endowment - end of current year": 1,
    "Endowment - end of prior year": 2,
    "Endowment - 2 years prior": 3,
    "Endowment - 3 years prior": 4,
    "Endowment - 4 years prior": 5,
}


def _section(a: AssetLine) -> str:
    return f"Part {a.part} - {a.section}" if a.part else a.section


def assets_table(view: InvestmentsView, all_years: bool = False) -> pd.DataFrame:
    if all_years:
        # Spelling variants of one category become one row, under its newest spelling. Only
        # each filing's own year-end endowment is shown: "N years prior" lines would put the
        # wrong year's value under a year's column.
        lines = [
            a for a in view.assets if not a.category.startswith("Endowment - ") or "current" in a.category
        ]
        newest: dict[tuple[str, str], str] = {}
        for a in sorted(lines, key=lambda a: a.tax_prd):
            newest[(_section(a), category_key(a.category))] = a.category
        records = [
            {
                "Section": _section(a),
                "Category": newest[(_section(a), category_key(a.category))],
                "tax_prd": a.tax_prd,
                "amount": a.amount,
            }
            for a in lines
        ]
        df = _pivot(records, ["Section", "Category"], _year_columns(view, view.assets), drop_blank_rows=True)
        if not df.empty:  # keep the form's part order, largest first within a part
            df["_o"] = df["Section"].map(
                lambda s: _PART_ORDER.get(s.split(" - ")[0].removeprefix("Part "), 99)
            )
            df = df.sort_values("_o", kind="stable").drop(columns="_o").reset_index(drop=True)
        return df

    def order(a: AssetLine) -> tuple:
        # Part order; endowment years newest first; elsewhere the largest first, blanks
        # after, the part's total last
        return (
            _PART_ORDER.get(a.part or "", 99),
            a.category.startswith("Total"),
            _ENDOWMENT_ORDER.get(a.category, 0),
            a.amount is None,
            -(a.amount or 0),
        )

    rows = [
        [_section(a), a.category, money(a.amount), a.valuation_method or ""]
        for a in sorted(view.assets, key=order)
    ]
    return drop_empty_columns(
        pd.DataFrame(rows, columns=["Section", "Category", "Amount", "Valuation"]),
        keep=("Section", "Category"),
    )


def foreign_table(view: InvestmentsView, all_years: bool = False) -> pd.DataFrame:
    if all_years:
        records = [
            {"Region": f.region or "", "Activity": f.activity or "", "tax_prd": f.tax_prd, "amount": f.amount}
            for f in view.foreign
        ]
        return _pivot(
            records, ["Region", "Activity"], _year_columns(view, view.foreign), drop_blank_rows=True
        )
    rows = [
        [
            f.region or "",
            f.activity or "",
            money(f.amount),
            "" if f.offices is None else f.offices,
            "" if f.employees is None else f.employees,
        ]
        for f in view.foreign
    ]
    return drop_empty_columns(
        pd.DataFrame(rows, columns=["Region", "Activity", "Amount", "Offices", "Employees"]),
        keep=("Region", "Activity"),
    )


def foreign_answers_table(view: InvestmentsView) -> pd.DataFrame:
    """Schedule F Part IV yes/no answers: a row per question, a column per year."""
    years = sorted({a.tax_prd for a in view.foreign_answers}, reverse=True)
    headers = year_headers(years)
    table: dict[str, dict[int, bool]] = {}
    for a in view.foreign_answers:
        table.setdefault(a.question, {})[a.tax_prd] = a.answer
    rows = [
        [question] + [{True: "yes", False: "no"}.get(by_year.get(y), "") for y in years]
        for question, by_year in table.items()
    ]
    return pd.DataFrame(rows, columns=["Question"] + [headers[y] for y in years])


def entity_matches_table(matches: list[EntityMatch]) -> pd.DataFrame:
    rows = [
        [
            m.name or "",
            m.organization,
            format_ein(m.ein),
            period_label(m.tax_prd),
            m.relationship,
            pct(m.ownership_pct),
            money(m.share_eoy_assets),
        ]
        for m in matches
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "Entity",
            "Organization",
            "Org EIN",
            "Period",
            "Relationship",
            "Ownership",
            "Assets (share)",
        ],
    )


# --------------------------------------------------------------------- trends

# Categorical palette, assigned in fixed order (validated reference palette, light mode).
SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]


def chart_frame(df: pd.DataFrame, order: list[str] | None = None) -> tuple[pd.DataFrame, dict[str, str], str]:
    """Scale amounts to millions or billions, label years, and give each series a fixed color.

    ``order`` fixes which series gets which color (color follows the series, not its rank).
    Returns (frame, color_map, unit label).
    """
    if df.empty:
        return pd.DataFrame(columns=["Year", "Series", "Value"]), {}, ""
    biggest = df["amount"].abs().max()
    divisor, unit = (1e9, "USD billions") if biggest >= 1e9 else (1e6, "USD millions")
    out = pd.DataFrame(
        {
            "Year": df["fiscal_year"].astype(str),
            "Series": df["measure"],
            "Value": (df["amount"] / divisor).round(3),
        }
    ).sort_values(["Year", "Series"])
    present = list(dict.fromkeys(df["measure"]))
    names = [n for n in (order or []) if n in present] + [n for n in present if n not in (order or [])]
    colors = {name: SERIES_COLORS[i % len(SERIES_COLORS)] for i, name in enumerate(names)}
    return out, colors, unit


def category_order(df: pd.DataFrame) -> list[str]:
    """Largest category (summed over all years) first; "Other" always last."""
    if df.empty:
        return []
    ranking = df.groupby("measure")["amount"].sum().sort_values(ascending=False)
    names = [m for m in ranking.index if m != "Other"]
    return names + (["Other"] if "Other" in set(df.measure) else [])


def trends_table(series: dict[str, pd.DataFrame]) -> pd.DataFrame:
    frames = [df.assign(chart=name.replace("_", " ")) for name, df in series.items() if not df.empty]
    if not frames:
        return pd.DataFrame(columns=["chart", "fiscal_year", "measure", "amount", "source"])
    df = pd.concat(frames, ignore_index=True)[["chart", "fiscal_year", "measure", "amount", "source"]]
    return df.sort_values(["chart", "measure", "fiscal_year"]).reset_index(drop=True)


def query_status(result) -> str:
    text = f"{len(result.rows):,} row(s) in {result.seconds:.2f}s."
    if result.truncated:
        text += f" Showing the first {len(result.rows):,}; the export includes every row."
    return text


def schema_overview(tables) -> pd.DataFrame:
    rows = [[t.name, t.kind, t.rows, t.description] for t in tables]
    return pd.DataFrame(rows, columns=["Name", "Kind", "Rows", "What it holds"])


def schema_columns(table) -> pd.DataFrame:
    rows = [[c.name, c.type, c.key, c.description] for c in table.columns]
    return pd.DataFrame(rows, columns=["Column", "Type", "Key", "Meaning"])


# ---------------------------------------------------------------- search filter

US_STATES: dict[str, str] = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}
US_TERRITORIES: dict[str, str] = {
    "AS": "American Samoa",
    "GU": "Guam",
    "MP": "Northern Mariana Islands",
    "PR": "Puerto Rico",
    "VI": "U.S. Virgin Islands",
}

# (label, value) pairs for the State drop-down; "" means no filter.
STATE_CHOICES: list[tuple[str, str]] = (
    [("All states", "")]
    + [(f"{name} ({code})", code) for code, name in US_STATES.items()]
    + [(f"{name} ({code})", code) for code, name in US_TERRITORIES.items()]
    + [("Outside the U.S. (ZZ)", "ZZ")]
)

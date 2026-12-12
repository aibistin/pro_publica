"""Year-by-year series for the Trends charts.

Pure functions over repository rows. Every series is returned in "long" form
(one row per year and measure) with raw dollar amounts, which is what both the
charts and the exports want.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from pp990.investments import D_GROUP_LABELS, to_int

FINANCIAL_MEASURES: dict[str, tuple[str, str]] = {
    # measure: (API column, main-form XML field)
    "Revenue": ("totrevenue", "CYTotalRevenueAmt"),
    "Expenses": ("totfuncexpns", "CYTotalExpensesAmt"),
    "Assets": ("totassetsend", "TotalAssetsEOYAmt"),
    "Liabilities": ("totliabend", "TotalLiabilitiesEOYAmt"),
}

ENDOWMENT_GROUPS = {
    "CYEndwmtFundGrp": 0,
    "CYMinus1YrEndwmtFundGrp": 1,
    "CYMinus2YrEndwmtFundGrp": 2,
    "CYMinus3YrEndwmtFundGrp": 3,
    "CYMinus4YrEndwmtFundGrp": 4,
}

COLUMNS = ["fiscal_year", "measure", "amount", "source"]
MAX_CATEGORIES = 7  # more than this folds into "Other" (8 colors in the palette)


def fiscal_year(tax_prd: int) -> int:
    """The calendar year the fiscal year ends in (``202408`` -> 2024)."""
    return tax_prd // 100


def _frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=COLUMNS)
    return df.sort_values(["measure", "fiscal_year"]).reset_index(drop=True) if not df.empty else df


def financials(filings: list[dict[str, Any]], fields: list[dict[str, Any]]) -> pd.DataFrame:
    """Revenue, expenses, assets, liabilities per year: API figures, else the XML's own totals."""
    xml = {(f["tax_prd"], f["path"]): f["value"] for f in fields if f["schedule"] == "990"}
    rows = []
    for filing in filings:
        for measure, (api_col, xml_field) in FINANCIAL_MEASURES.items():
            amount, source = filing.get(api_col), "ProPublica API"
            if amount is None:
                amount, source = to_int(xml.get((filing["tax_prd"], xml_field))), "990 XML"
            if amount is not None:
                rows.append(
                    {
                        "fiscal_year": fiscal_year(filing["tax_prd"]),
                        "measure": measure,
                        "amount": amount,
                        "source": source,
                    }
                )
    return _frame(rows)


def endowment(entries: list[dict[str, Any]]) -> pd.DataFrame:
    """End-of-year endowment balance. Each filing reports five years; the newest filing wins."""
    best: dict[int, tuple[int, int]] = {}  # year -> (filing tax_prd, amount)
    for e in entries:
        offset = ENDOWMENT_GROUPS.get(e["group_name"]) if e["schedule"] == "D" else None
        if offset is None:
            continue
        amount = to_int(e["data"].get("EndYearBalanceAmt"))
        if amount is None:
            continue
        year = fiscal_year(e["tax_prd"]) - offset
        if year not in best or e["tax_prd"] > best[year][0]:
            best[year] = (e["tax_prd"], amount)
    rows = [
        {
            "fiscal_year": y,
            "measure": "Endowment (end of year)",
            "amount": amt,
            "source": f"Schedule D, {p // 100} filing",
        }
        for y, (p, amt) in best.items()
    ]
    return _frame(rows)


def category_key(label: str) -> str:
    """Group spelling variants: "Bond Proceed Awaiting Drawdown" == "BOND PROCEEDS AWAITING DRAWDOWN"."""
    words = re.sub(r"[^a-z0-9 ]+", " ", label.lower()).split()
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words)


def investment_categories(entries: list[dict[str, Any]]) -> pd.DataFrame:
    """Schedule D Part VII categories per year; beyond the largest few, folded into "Other"."""
    rows, display = [], {}
    for e in sorted(entries, key=lambda e: e["tax_prd"]):
        if e["schedule"] != "D" or e["part"] != "VII" or e["amount"] is None:
            continue
        label = (e["description"] or D_GROUP_LABELS.get(e["group_name"], e["group_name"])).strip()
        key = category_key(label)
        display[key] = label.title()  # the newest spelling wins
        rows.append(
            {
                "fiscal_year": fiscal_year(e["tax_prd"]),
                "measure": key,
                "amount": e["amount"],
                "source": "Schedule D Part VII",
            }
        )
    df = pd.DataFrame(rows, columns=COLUMNS)
    df["measure"] = df["measure"].map(display)
    if df.empty:
        return df
    df = df.groupby(["fiscal_year", "measure", "source"], as_index=False)["amount"].sum()
    # Rank by the total over all years, so a category renamed in one year doesn't vanish
    ranking = df.groupby("measure")["amount"].sum().sort_values(ascending=False)
    keep = list(ranking.index[:MAX_CATEGORIES])
    if df.measure.nunique() > MAX_CATEGORIES:
        df.loc[~df.measure.isin(keep), "measure"] = "Other"
        df = df.groupby(["fiscal_year", "measure", "source"], as_index=False)["amount"].sum()
    return _frame(df[COLUMNS].to_dict("records"))


def foreign_investments(entries: list[dict[str, Any]]) -> pd.DataFrame:
    """Schedule F Part I amounts per year, split into investments vs. other activity."""
    rows = []
    for e in entries:
        if e["schedule"] != "F" or e["part"] != "I":
            continue
        amount = to_int(e["data"].get("RegionTotalExpendituresAmt"))
        if amount is None:
            continue
        activity = (e["data"].get("TypeOfActivitiesConductedTxt") or "").lower()
        measure = "Investments abroad" if "invest" in activity else "Other activity abroad"
        rows.append(
            {
                "fiscal_year": fiscal_year(e["tax_prd"]),
                "measure": measure,
                "amount": amount,
                "source": "Schedule F Part I",
            }
        )
    df = pd.DataFrame(rows, columns=COLUMNS)
    if df.empty:
        return df
    df = df.groupby(["fiscal_year", "measure", "source"], as_index=False)["amount"].sum()
    return _frame(df[COLUMNS].to_dict("records"))


def all_series(
    filings: list[dict[str, Any]], entries: list[dict[str, Any]], fields: list[dict[str, Any]]
) -> dict[str, pd.DataFrame]:
    return {
        "financials": financials(filings, fields),
        "endowment": endowment(entries),
        "investment_categories": investment_categories(entries),
        "foreign_investments": foreign_investments(entries),
    }

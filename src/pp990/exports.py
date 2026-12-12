"""CSV and Excel exports with raw values (numbers stay numbers, not "$1.2B")."""

from __future__ import annotations

import re
import tempfile
import zipfile
from pathlib import Path

import pandas as pd

from pp990.models import InvestmentsView

_SAFE = re.compile(r"[^A-Za-z0-9 ._-]+")


def safe_name(text: str) -> str:
    """A file name made only of letters, digits, spaces and ``._-``."""
    return _SAFE.sub("", text).strip().replace("  ", " ") or "export"


def investments_frames(view: InvestmentsView) -> dict[str, pd.DataFrame]:
    def frame(rows: list, columns: list[str]) -> pd.DataFrame:
        return pd.DataFrame([r.model_dump() for r in rows], columns=columns)

    return {
        "Schedule R entities": frame(
            view.entities,
            [
                "tax_prd",
                "part",
                "relationship",
                "name",
                "entity_ein",
                "activity",
                "domicile",
                "entity_type",
                "predominant_income",
                "ownership_pct",
                "share_eoy_assets",
                "share_total_income",
                "end_of_year_assets",
                "general_partner",
            ],
        ),
        "Schedule D assets": frame(
            view.assets, ["tax_prd", "part", "section", "category", "amount", "valuation_method"]
        ),
        "Schedule F abroad": frame(
            view.foreign, ["tax_prd", "region", "activity", "offices", "employees", "amount"]
        ),
    }


def _out_dir(directory: Path | None) -> Path:
    path = directory or Path(tempfile.mkdtemp(prefix="pp990-export-"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_excel(frames: dict[str, pd.DataFrame], name: str, directory: Path | None = None) -> Path:
    """One workbook, one sheet per table (sheet names trimmed to Excel's 31 characters)."""
    path = _out_dir(directory) / f"{safe_name(name)}.xlsx"
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for sheet, df in frames.items():
            df.to_excel(writer, sheet_name=safe_name(sheet)[:31], index=False)
            worksheet = writer.sheets[safe_name(sheet)[:31]]
            worksheet.freeze_panes = "A2"
            for column_cells in worksheet.columns:
                width = max((len(str(c.value)) for c in column_cells if c.value is not None), default=8)
                worksheet.column_dimensions[column_cells[0].column_letter].width = min(max(width + 2, 8), 60)
    return path


def write_csv(frames: dict[str, pd.DataFrame], name: str, directory: Path | None = None) -> Path:
    """A single ``.csv`` for one table, or a ``.zip`` of CSVs for several."""
    out = _out_dir(directory)
    if len(frames) == 1:
        path = out / f"{safe_name(name)}.csv"
        next(iter(frames.values())).to_csv(path, index=False, encoding="utf-8-sig")
        return path
    path = out / f"{safe_name(name)}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for sheet, df in frames.items():
            archive.writestr(f"{safe_name(sheet)}.csv", df.to_csv(index=False).encode("utf-8-sig"))
    return path

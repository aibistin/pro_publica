"""Turn stored schedule rows into an investment-research view.

Pure functions only (no I/O), so they are easy to test. Input rows have the
shape returned by ``Repository.list_schedule_entries`` / ``list_schedule_fields``.
"""

from __future__ import annotations

from typing import Any

from pp990.models import AssetLine, ForeignActivity, ForeignAnswer, InvestmentEntity
from pp990.parsing.irs_xml import PART_TITLES

# Short labels: they share table width with the amounts. Schedule R parts: I disregarded
# (wholly owned) entities, II related tax-exempt organizations, III related partnerships,
# IV related corporations or trusts, VI unrelated partnerships.
RELATIONSHIPS: dict[str, str] = {
    "I": "Wholly owned",
    "II": "Related tax-exempt",
    "III": "Related partnership",
    "IV": "Related corp./trust",
    "VI": "Unrelated partnership",
}

# Readable names for Schedule D groups that carry no description of their own.
D_GROUP_LABELS: dict[str, str] = {
    "CYEndwmtFundGrp": "Endowment - end of current year",
    "CYMinus1YrEndwmtFundGrp": "Endowment - end of prior year",
    "CYMinus2YrEndwmtFundGrp": "Endowment - 2 years prior",
    "CYMinus3YrEndwmtFundGrp": "Endowment - 3 years prior",
    "CYMinus4YrEndwmtFundGrp": "Endowment - 4 years prior",
    "LandGrp": "Land",
    "BuildingsGrp": "Buildings",
    "LeaseholdImprovementsGrp": "Leasehold improvements",
    "EquipmentGrp": "Equipment",
    "OtherLandBuildingsGrp": "Other land/buildings",
    "FinancialDerivativesGrp": "Financial derivatives",
    "CloselyHeldEquityInterestsGrp": "Closely held equity interests",
}

D_TOTAL_FIELDS: dict[str, tuple[str, str]] = {
    "TotalBookValueSecuritiesAmt": ("VII", "Total - other securities"),
    "TotalBookValueProgramRltdAmt": ("VIII", "Total - program-related investments"),
    "TotalBookValueOtherAssetsAmt": ("IX", "Total - other assets"),
    "TotalBookValueLandBuildingsAmt": ("VI", "Total - land, buildings & equipment"),
    "TotalLiabilitiesAmt": ("X", "Total - other liabilities"),
}

D_ASSET_PARTS = ("V", "VI", "VII", "VIII", "IX", "X")

F_FLAGS: dict[str, str] = {
    "ForeignCorpOwnershipInd": "Owns an interest in a foreign corporation",
    "ForeignPartnershipInd": "Owns an interest in a foreign partnership",
    "PassiveForeignInvestmestCoInd": "Shareholder of a passive foreign investment company (PFIC)",
    "InterestInForeignTrustInd": "Has an interest in a foreign trust",
    "TransferToForeignCorpInd": "Transferred property to a foreign corporation",
    "BoycottCountriesInd": "Operations in or related to a boycotting country",
}


def to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def ownership_percent(value: str | None) -> float | None:
    """IRS ratios are usually fractions (``0.32`` = 32%); some filers enter 32."""
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return round(number * 100 if number <= 1 else number, 4)


def _yes(value: str | None) -> bool | None:
    if value is None:
        return None
    return value.strip().lower() in ("true", "1", "x", "yes")


def build_entities(entries: list[dict[str, Any]]) -> list[InvestmentEntity]:
    rows = []
    for e in entries:
        if e["schedule"] != "R" or e["part"] not in RELATIONSHIPS:
            continue
        d = e["data"]
        rows.append(
            InvestmentEntity(
                tax_prd=e["tax_prd"],
                part=e["part"],
                relationship=RELATIONSHIPS[e["part"]],
                name=e["name"],
                entity_ein=e["entity_ein"],
                activity=d.get("PrimaryActivitiesTxt"),
                domicile=d.get("LegalDomicileStateCd") or d.get("LegalDomicileForeignCountryCd"),
                entity_type=d.get("EntityTypeTxt") or d.get("ExemptCodeSectionTxt"),
                predominant_income=d.get("PredominantIncomeTypeTxt") or d.get("PredominateIncomeDesc"),
                ownership_pct=ownership_percent(d.get("OwnershipPct")),
                share_eoy_assets=to_int(d.get("ShareOfEOYAssetsAmt")),
                share_total_income=to_int(d.get("ShareOfTotalIncomeAmt")),
                end_of_year_assets=to_int(d.get("EndOfYearAssetsAmt")),
                general_partner=_yes(d.get("GeneralOrManagingPartnerInd")),
            )
        )
    # Largest holdings first within each year
    rows.sort(key=lambda r: (-r.tax_prd, -(r.share_eoy_assets or r.end_of_year_assets or 0)))
    return rows


def build_assets(entries: list[dict[str, Any]], fields: list[dict[str, Any]]) -> list[AssetLine]:
    lines = []
    for e in entries:
        if e["schedule"] != "D" or e["part"] not in D_ASSET_PARTS:
            continue
        category = e["description"] or D_GROUP_LABELS.get(e["group_name"], e["group_name"])
        lines.append(
            AssetLine(
                tax_prd=e["tax_prd"],
                part=e["part"],
                section=PART_TITLES["D"].get(e["part"], ""),
                category=category,
                amount=e["amount"],
                valuation_method=e["data"].get("MethodValuationCd"),
            )
        )
    for f in fields:
        if f["schedule"] == "D" and f["path"] in D_TOTAL_FIELDS:
            part, label = D_TOTAL_FIELDS[f["path"]]
            lines.append(
                AssetLine(
                    tax_prd=f["tax_prd"],
                    part=part,
                    section=PART_TITLES["D"].get(part, ""),
                    category=label,
                    amount=to_int(f["value"]),
                )
            )
    # Investments first (what researchers look for), then endowment, property, other
    order = {p: i for i, p in enumerate(("VII", "VIII", "IX", "V", "VI", "X"))}
    lines.sort(key=lambda a: (-a.tax_prd, order.get(a.part or "", 99), a.category.startswith("Total")))
    return lines


def build_foreign(entries: list[dict[str, Any]]) -> list[ForeignActivity]:
    rows = [
        ForeignActivity(
            tax_prd=e["tax_prd"],
            region=e["data"].get("RegionTxt"),
            activity=e["data"].get("TypeOfActivitiesConductedTxt"),
            offices=to_int(e["data"].get("OfficesCnt")),
            employees=to_int(e["data"].get("EmployeeCnt")),
            amount=to_int(e["data"].get("RegionTotalExpendituresAmt")),
        )
        for e in entries
        if e["schedule"] == "F" and e["part"] == "I"
    ]
    rows.sort(key=lambda r: (-r.tax_prd, -(r.amount or 0)))
    return rows


def build_foreign_flags(fields: list[dict[str, Any]]) -> list[str]:
    flags = []
    for f in fields:
        if f["schedule"] == "F" and f["path"] in F_FLAGS and _yes(f["value"]):
            text = f"{f['tax_prd'] // 100}-{f['tax_prd'] % 100:02d}: {F_FLAGS[f['path']]}"
            if text not in flags:
                flags.append(text)
    return flags


def build_foreign_answers(fields: list[dict[str, Any]]) -> list[ForeignAnswer]:
    """Schedule F Part IV yes/no answers, one row per question and year."""
    answers = [
        ForeignAnswer(tax_prd=f["tax_prd"], question=F_FLAGS[f["path"]], answer=bool(_yes(f["value"])))
        for f in fields
        if f["schedule"] == "F" and f["path"] in F_FLAGS
    ]
    return sorted(answers, key=lambda a: (list(F_FLAGS.values()).index(a.question), -a.tax_prd))

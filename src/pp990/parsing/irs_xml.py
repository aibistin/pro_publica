"""Extract Schedules D, F and R from an IRS e-file 990 XML return.

The parser is namespace-agnostic and schema-version tolerant: rather than
hard-coding every element, it walks each schedule and

* turns every child element that has sub-elements into a ``ScheduleEntry``
  (a table row such as a Schedule R Part III partnership), flattening its
  leaves into ``data`` (``"RelatedOrganizationName/BusinessNameLine1Txt": ...``);
* turns every child element that is a plain value into a ``ScheduleField``.

A few common columns (name, EIN, description, amount) are lifted out of
``data`` so they can be queried directly in SQL.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET

from pp990.errors import XmlParseError
from pp990.models import ParsedReturn, ScheduleEntry, ScheduleField

SCHEDULE_ELEMENTS: dict[str, str] = {
    "IRS990ScheduleD": "D",
    "IRS990ScheduleF": "F",
    "IRS990ScheduleR": "R",
}

# Bump when the parser extracts more, so saved XML files are re-read on the next start.
PARSER_VERSION = 3

DEFAULT_SCHEDULES: tuple[str, ...] = ("D", "F", "R")

# Part I summary totals from the main Form 990, stored as fields of schedule "990".
# They fill years the ProPublica API has no financial extract for yet.
MAIN_FORM_FIELDS: tuple[str, ...] = (
    "CYTotalRevenueAmt",
    "CYTotalExpensesAmt",
    "CYContributionsGrantsAmt",
    "CYInvestmentIncomeAmt",
    "CYGrantsAndSimilarPaidAmt",
    "CYSalariesCompEmpBnftPaidAmt",
    "TotalAssetsEOYAmt",
    "TotalLiabilitiesEOYAmt",
    "NetAssetsOrFundBalancesEOYAmt",
)

# Group element -> form part, for the current (2013+) schemas.
GROUP_PARTS: dict[str, dict[str, str]] = {
    "D": {
        "CYEndwmtFundGrp": "V",
        "CYMinus1YrEndwmtFundGrp": "V",
        "CYMinus2YrEndwmtFundGrp": "V",
        "CYMinus3YrEndwmtFundGrp": "V",
        "CYMinus4YrEndwmtFundGrp": "V",
        "LandGrp": "VI",
        "BuildingsGrp": "VI",
        "LeaseholdImprovementsGrp": "VI",
        "EquipmentGrp": "VI",
        "OtherLandBuildingsGrp": "VI",
        "FinancialDerivativesGrp": "VII",
        "CloselyHeldEquityInterestsGrp": "VII",
        "OtherSecuritiesGrp": "VII",
        "InvstProgramRelatedOrgGrp": "VIII",
        "OtherAssetsOrgGrp": "IX",
        "OtherLiabilitiesOrgGrp": "X",
        "ArtPublicExhibitionAmountsGrp": "III",
        "HeldWorksArtGrp": "III",
        "SupplementalInformationDetail": "XIII",
    },
    "F": {
        "AccountActivitiesOutsideUSGrp": "I",
        "GrantsToOrgOutsideUSGrp": "II",
        "ForeignIndividualsGrantsGrp": "III",
        "SupplementalInformationDetail": "V",
    },
    "R": {
        "IdDisregardedEntitiesGrp": "I",
        "IdRelatedTaxExemptOrgGrp": "II",
        "IdRelatedOrgTxblPartnershipGrp": "III",
        "IdRelatedOrgTxblCorpTrGrp": "IV",
        "TransactionsRelatedOrgGrp": "V",
        "UnrelatedOrgTxblPartnershipGrp": "VI",
        "SupplementalInformationDetail": "VII",
    },
}

PART_TITLES: dict[str, dict[str, str]] = {
    "D": {
        "I": "Donor advised funds",
        "II": "Conservation easements",
        "III": "Art & historical treasures",
        "IV": "Escrow & custodial arrangements",
        "V": "Endowment funds",
        "VI": "Land, buildings & equipment",
        "VII": "Investments - other securities",
        "VIII": "Investments - program related",
        "IX": "Other assets",
        "X": "Other liabilities",
        "XIII": "Supplemental information",
    },
    "F": {
        "I": "Activities & investments outside the U.S., by region",
        "II": "Grants to organizations outside the U.S.",
        "III": "Grants to individuals outside the U.S.",
        "IV": "Foreign forms (ownership in foreign entities)",
        "V": "Supplemental information",
    },
    "R": {
        "I": "Disregarded entities",
        "II": "Related tax-exempt organizations",
        "III": "Related organizations taxable as a partnership",
        "IV": "Related organizations taxable as a corporation or trust",
        "V": "Transactions with related organizations",
        "VI": "Unrelated organizations taxable as a partnership",
        "VII": "Supplemental information",
    },
}

# 2010-2012 schemas name groups like "Form990ScheduleRPartIII".
_LEGACY_PART_RE = re.compile(r"Part([IVX]+)$")

_NAME_SUFFIX = "BusinessNameLine1Txt"
_LEGACY_NAME_SUFFIX = "BusinessNameLine1"
_NAME_EXCLUDE_PREFIX = "DirectControllingEntityName"
_FALLBACK_NAME_KEYS = ("RegionTxt",)
_DESCRIPTION_KEYS = (
    "PrimaryActivitiesTxt",
    "TypeOfActivitiesConductedTxt",
    "PurposeOfGrantTxt",
    "TypeOfAssistanceTxt",
    "Desc",
    "Description",
    "TransactionTypeTxt",
    "FormAndLineReferenceDesc",
)
_AMOUNT_KEYS = (
    "ShareOfEOYAssetsAmt",
    "EndOfYearAssetsAmt",
    "BookValueAmt",
    "EndYearBalanceAmt",
    "InvolvedAmt",
    "Amt",
    "TotalIncomeAmt",
    "ShareOfTotalIncomeAmt",
    "RegionTotalExpendituresAmt",
    "CashGrantAmt",
)


def local_name(tag: str) -> str:
    """Strip an XML namespace: ``{http://www.irs.gov/efile}EIN`` -> ``EIN``."""
    return tag.rsplit("}", 1)[-1]


def _children(el: Element) -> list[Element]:
    return list(el)


def _text(el: Element | None) -> str | None:
    if el is None or el.text is None:
        return None
    value = el.text.strip()
    return value or None


def _find_path(root: Element, *names: str) -> Element | None:
    """Follow a chain of local names from ``root`` (first match at each level)."""
    current: Element | None = root
    for name in names:
        if current is None:
            return None
        current = next((c for c in current if local_name(c.tag) == name), None)
    return current


def _flatten(el: Element, prefix: str = "") -> Iterable[tuple[str, str]]:
    for child in el:
        name = local_name(child.tag)
        path = f"{prefix}/{name}" if prefix else name
        if len(child):
            yield from _flatten(child, path)
        else:
            value = _text(child)
            if value is not None:
                yield path, value


def _flatten_unique(el: Element) -> dict[str, str]:
    data: dict[str, str] = {}
    for path, value in _flatten(el):
        key, n = path, 2
        while key in data:
            key, n = f"{path}[{n}]", n + 1
        data[key] = value
    return data


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _pick_name(data: dict[str, str]) -> str | None:
    candidates = [
        (k, v)
        for k, v in data.items()
        if (k.endswith(_NAME_SUFFIX) or k.endswith(_LEGACY_NAME_SUFFIX))
        and not k.startswith(_NAME_EXCLUDE_PREFIX)
    ]
    if not candidates:
        return _pick(data, _FALLBACK_NAME_KEYS)
    # Prefer line 1 of the name; append line 2 if present on the same parent.
    key, value = candidates[0]
    line2 = data.get(key.replace("Line1", "Line2"))
    return f"{value} {line2}" if line2 else value


def _pick(data: dict[str, str], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in data:
            return data[key]
    return None


def part_for(schedule: str, group_name: str) -> str | None:
    part = GROUP_PARTS.get(schedule, {}).get(group_name)
    if part:
        return part
    legacy = _LEGACY_PART_RE.search(group_name)
    return legacy.group(1) if legacy else None


def _parse_schedule(schedule: str, el: Element) -> tuple[list[ScheduleEntry], list[ScheduleField]]:
    entries: list[ScheduleEntry] = []
    fields: list[ScheduleField] = []
    counters: dict[str, int] = defaultdict(int)
    for child in _children(el):
        name = local_name(child.tag)
        if len(child):
            data = _flatten_unique(child)
            if not data:
                continue
            entries.append(
                ScheduleEntry(
                    schedule=schedule,
                    part=part_for(schedule, name),
                    group_name=name,
                    row_index=counters[name],
                    name=_pick_name(data),
                    entity_ein=data.get("EIN"),
                    description=_pick(data, _DESCRIPTION_KEYS),
                    amount=_to_int(_pick(data, _AMOUNT_KEYS)),
                    data=data,
                )
            )
            counters[name] += 1
        else:
            value = _text(child)
            if value is not None:
                fields.append(ScheduleField(schedule=schedule, path=name, value=value))
    return entries, fields


def _tax_prd_from_date(value: str | None) -> int | None:
    """``"2024-06-30"`` -> ``202406``."""
    if not value or len(value) < 7:
        return None
    try:
        return int(value[:4]) * 100 + int(value[5:7])
    except ValueError:
        return None


def parse_return(
    xml_bytes: bytes, schedules: Iterable[str] = DEFAULT_SCHEDULES, include_main_form: bool = True
) -> ParsedReturn:
    """Parse a 990 XML document and extract the requested schedules."""
    wanted = set(schedules)
    try:
        root = SafeET.fromstring(xml_bytes)
    except Exception as exc:  # defusedxml raises several exception types
        raise XmlParseError(f"Not a valid XML document: {exc}") from exc
    if local_name(root.tag) != "Return":
        raise XmlParseError(f"Expected an IRS <Return> document, found <{local_name(root.tag)}>")

    header = _find_path(root, "ReturnHeader")
    ein_text = _text(_find_path(header, "Filer", "EIN")) if header is not None else None
    tax_end = _text(_find_path(header, "TaxPeriodEndDt")) if header is not None else None
    if tax_end is None and header is not None:  # pre-2013 schema
        tax_end = _text(_find_path(header, "TaxPeriodEndDate"))
    return_type = None
    tax_year = None
    if header is not None:
        return_type = _text(_find_path(header, "ReturnTypeCd")) or _text(_find_path(header, "ReturnType"))
        tax_year = _to_int(_text(_find_path(header, "TaxYr")) or _text(_find_path(header, "TaxYear")))

    result = ParsedReturn(
        ein=_to_int(ein_text),
        tax_prd=_tax_prd_from_date(tax_end),
        return_type=return_type,
        tax_year=tax_year,
    )

    return_data = _find_path(root, "ReturnData")
    if return_data is None:
        return result
    for child in return_data:
        if local_name(child.tag) == "IRS990" and include_main_form:
            for item in child:
                name = local_name(item.tag)
                value = _text(item)
                if name in MAIN_FORM_FIELDS and value is not None and not len(item):
                    result.fields.append(ScheduleField(schedule="990", path=name, value=value))
            continue
        code = SCHEDULE_ELEMENTS.get(local_name(child.tag))
        if code is None:
            continue
        result.schedules_present.append(code)
        if code not in wanted:
            continue
        entries, fields = _parse_schedule(code, child)
        result.entries.extend(entries)
        result.fields.extend(fields)
    return result

"""Parse the list of e-filed returns from an organization's ProPublica HTML page.

The JSON API does not expose the IRS ``object_id`` of each e-filed return, which
is needed to locate its XML. The organization page lists one
``section.single-filing-period`` per fiscal year, each holding
``section.document-links`` blocks (990, 990-T, Audit...) with an XML link.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from pp990.models import FilingDocument

_OBJECT_ID_RE = re.compile(r"object_id=(\d+)")
_YEAR_RE = re.compile(r"(19|20)\d{2}")
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}


def parse_fiscal_period(label: str) -> int | None:
    """Turn ``"Fiscal Year Ending Sept. 2020"`` into ``202009`` (YYYYMM).

    Returns ``None`` when the text does not contain a recognizable month and year.
    """
    text = label.lower().replace("fiscal year ending", " ")
    year_match = _YEAR_RE.search(text)
    if not year_match:
        return None
    month = None
    for word in re.findall(r"[a-z]+", text):
        if word[:3] in _MONTHS:
            month = _MONTHS[word[:3]]
            break
    if month is None:
        return None
    return int(year_match.group(0)) * 100 + month


def parse_filing_index(html: str) -> list[FilingDocument]:
    """Return every e-filed return (with an XML link) listed on the page."""
    soup = BeautifulSoup(html, "html.parser")
    documents: list[FilingDocument] = []
    for period in soup.select("section.single-filing-period"):
        heading = period.select_one("h3")
        tax_prd = parse_fiscal_period(heading.get_text(" ", strip=True)) if heading else None
        if tax_prd is None:
            continue
        for block in period.select("section.document-links"):
            link = block.select_one('a[href*="download-xml"]')
            if link is None:
                continue
            match = _OBJECT_ID_RE.search(str(link.get("href", "")))
            if not match:
                continue
            form_el = block.select_one("h5")
            filed_el = block.select_one(".filed-on")
            filed_on = filed_el.get_text(strip=True) if filed_el else None
            if filed_on and filed_on.lower().startswith("filed on "):
                filed_on = filed_on[len("filed on ") :]
            documents.append(
                FilingDocument(
                    tax_prd=tax_prd,
                    form=form_el.get_text(strip=True) if form_el else "unknown",
                    object_id=match.group(1),
                    filed_on=filed_on,
                )
            )
    return documents


def main_returns_by_period(documents: list[FilingDocument]) -> dict[int, FilingDocument]:
    """Pick the main 990/990-EZ/990-PF return for each tax period (first listed wins)."""
    result: dict[int, FilingDocument] = {}
    for doc in documents:
        if doc.is_990_return and doc.tax_prd not in result:
            result[doc.tax_prd] = doc
    return result

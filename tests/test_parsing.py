import pytest

from pp990.errors import XmlParseError
from pp990.parsing.filing_index import main_returns_by_period, parse_filing_index, parse_fiscal_period
from pp990.parsing.irs_xml import parse_return, part_for
from tests.conftest import OBJECT_ID_2024, fixture_bytes


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Fiscal Year Ending June 2025", 202506),
        ("Fiscal Year Ending Sept. 2020", 202009),
        ("Fiscal Year Ending Dec. 2019", 201912),
        ("fiscal year ending  march   2001", 200103),
        ("Something else", None),
        ("Fiscal Year Ending 2020", None),
    ],
)
def test_parse_fiscal_period(label, expected):
    assert parse_fiscal_period(label) == expected


class TestFilingIndex:
    def test_lists_990_and_990t_documents(self):
        docs = parse_filing_index(fixture_bytes("org_210634501.html").decode())
        assert {(d.tax_prd, d.form) for d in docs} == {
            (202506, "990"),
            (202506, "990-T"),
            (202406, "990"),
            (202406, "990-T"),
            (202306, "990"),
            (202306, "990-T"),
        }
        assert all(d.object_id.isdigit() and len(d.object_id) == 18 for d in docs)

    def test_main_returns_skip_990t(self):
        docs = parse_filing_index(fixture_bytes("org_210634501.html").decode())
        main = main_returns_by_period(docs)
        assert set(main) == {202506, 202406, 202306}
        assert main[202406].object_id == OBJECT_ID_2024
        assert main[202406].filed_on == "May 14, 2025"

    def test_page_without_filings(self):
        assert parse_filing_index("<html><body><p>nothing</p></body></html>") == []


@pytest.fixture(scope="module")
def parsed():
    return parse_return(fixture_bytes("sample_990.xml"))


class TestIrsXml:
    def test_header(self, parsed):
        assert parsed.ein == 210634501
        assert parsed.tax_prd == 202406
        assert parsed.return_type == "990"
        assert parsed.tax_year == 2023
        assert parsed.schedules_present == ["D", "F", "R"]

    def test_schedule_r_partnerships(self, parsed):
        related = [e for e in parsed.entries if e.schedule == "R" and e.part == "III"]
        assert [e.name for e in related] == [
            "ALPHA VENTURE PARTNERS FUND III LP",
            "BETA GROWTH EQUITY OFFSHORE FUND LP",  # name line 2 appended
        ]
        alpha = related[0]
        assert alpha.entity_ein == "222222222"
        assert alpha.amount == 75_000_000  # share of end-of-year assets
        assert alpha.data["OwnershipPct"] == "0.320000"
        assert alpha.row_index == 0 and related[1].row_index == 1
        # The controlling entity's name must not be mistaken for the partnership name
        assert alpha.data["DirectControllingEntityName/BusinessNameLine1Txt"] == "PRINCETON UNIVERSITY"

    def test_schedule_r_all_parts(self, parsed):
        parts = {e.part for e in parsed.entries if e.schedule == "R"}
        assert parts == {"I", "III", "IV", "V", "VI", "VII"}
        unrelated = next(e for e in parsed.entries if e.part == "VI" and e.schedule == "R")
        assert unrelated.name == "GAMMA CREDIT OPPORTUNITIES LP"

    def test_schedule_d(self, parsed):
        securities = [e for e in parsed.entries if e.group_name == "OtherSecuritiesGrp"]
        assert [(e.description, e.amount, e.part) for e in securities] == [
            ("PRIVATE EQUITY FUNDS", 9_876_543_210, "VII"),
            ("VENTURE CAPITAL FUNDS", 4_567_890_123, "VII"),
        ]
        endowment = next(e for e in parsed.entries if e.group_name == "CYEndwmtFundGrp")
        assert endowment.part == "V"
        assert endowment.amount == 34_100_000_000
        fields = {f.path: f.value for f in parsed.fields if f.schedule == "D"}
        assert fields["TotalBookValueSecuritiesAmt"] == "14456433333"
        assert fields["DonorAdvisedFundInd"] == "true"

    def test_only_requested_schedules(self):
        parsed = parse_return(fixture_bytes("sample_990.xml"), schedules=["R"])
        assert {e.schedule for e in parsed.entries} == {"R"}
        assert parsed.schedules_present == ["D", "F", "R"]

    def test_no_namespace_and_legacy_part_names(self):
        xml = b"""<?xml version="1.0"?><Return><ReturnHeader><TaxPeriodEndDate>2011-12-31</TaxPeriodEndDate>
        <Filer><EIN>123456789</EIN></Filer></ReturnHeader><ReturnData><IRS990ScheduleR>
        <Form990ScheduleRPartIII><NameOfRelatedOrganization><BusinessNameLine1>OLD FUND LP</BusinessNameLine1>
        </NameOfRelatedOrganization></Form990ScheduleRPartIII></IRS990ScheduleR></ReturnData></Return>"""
        parsed = parse_return(xml)
        assert parsed.tax_prd == 201112
        assert parsed.entries[0].part == "III"
        assert parsed.entries[0].name == "OLD FUND LP"

    def test_rejects_html(self):
        with pytest.raises(XmlParseError):
            parse_return(b"<html><body>Security Check</body></html>")

    def test_rejects_garbage(self):
        with pytest.raises(XmlParseError):
            parse_return(b"not xml at all")

    def test_rejects_entity_expansion(self):
        bomb = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><Return>&a;</Return>'
        with pytest.raises(XmlParseError):
            parse_return(bomb)


def test_part_for_unknown_group():
    assert part_for("R", "SomethingNew") is None
    assert part_for("D", "OtherSecuritiesGrp") == "VII"

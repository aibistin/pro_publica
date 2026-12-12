"""UI review fixes: per-year summaries, side-by-side years, answers grid, lean tables,
row details, category picker, merged spellings, shared organization, compact year list."""

import pandas as pd
import pytest

from pp990 import trends
from pp990.models import (
    AssetLine,
    ForeignActivity,
    ForeignAnswer,
    InvestmentEntity,
    InvestmentsView,
)
from pp990.ui import formatting as fmt
from pp990.ui.gradio_app import UiHandlers
from tests.conftest import OBJECT_ID_2024, PRINCETON, fixture_bytes

XML = fixture_bytes("sample_990.xml")


def _entity(tax_prd, name, assets, part="III", ownership=None):
    return InvestmentEntity(
        tax_prd=tax_prd,
        part=part,
        relationship="Related partnership",
        name=name,
        share_eoy_assets=assets,
        ownership_pct=ownership,
    )


@pytest.fixture
def view():
    return InvestmentsView(
        ein=PRINCETON,
        name="Princeton University",
        tax_periods=[202406, 202306],
        entities=[
            _entity(202406, "FUND A", 300),
            _entity(202306, "FUND A", 200),
            _entity(202406, "FUND B", None),
            _entity(202306, "FUND C", 900),
        ],
        assets=[
            AssetLine(
                tax_prd=202406,
                part="VII",
                section="Investments - other securities",
                category="Total - other securities",
                amount=5_000_000_000,
            ),
            AssetLine(
                tax_prd=202306,
                part="VII",
                section="Investments - other securities",
                category="Total - other securities",
                amount=4_000_000_000,
            ),
        ],
        foreign=[
            ForeignActivity(tax_prd=202406, region="Europe", activity="Investments", amount=100),
            ForeignActivity(tax_prd=202306, region="Europe", activity="Investments", amount=70),
            ForeignActivity(tax_prd=202406, region="Asia", activity="Program services", amount=50),
        ],
        foreign_answers=[
            ForeignAnswer(tax_prd=202406, question="Owns an interest in a foreign partnership", answer=True),
            ForeignAnswer(tax_prd=202306, question="Owns an interest in a foreign partnership", answer=False),
        ],
    )


# ------------------------------------------------------ 1-2: summary and years


def test_summary_describes_one_year_not_the_sum(view):
    text = fmt.investments_summary(view)  # "All years": summary is the latest year
    assert "Latest year, 2024-06" in text
    assert "2 named entities" in text  # 2024 rows only, not 4
    assert "$5.0B in other securities" in text
    assert "$100 of investments abroad" in text  # program services excluded, 2023 not added
    assert "In 2023-06" in fmt.investments_summary(view, 202306)


def test_all_years_is_one_row_per_entity(view):
    df = fmt.entities_table(view, all_years=True)
    # Held now first; a fund only reported in an older year next; never reported last
    assert list(df.Name) == ["FUND A", "FUND C", "FUND B"]
    assert list(df.columns[1:]) == ["Relationship", "2024", "2023"]  # numbers before details
    row_b = df.set_index("Name").loc["FUND B"]
    assert row_b["2024"] == "" and row_b["2023"] == ""  # never a fake "$0"
    assert df.set_index("Name").loc["FUND C", "2024"] == ""


def test_assets_and_foreign_side_by_side(view):
    assets = fmt.assets_table(view, all_years=True)
    assert assets.iloc[0][["2024", "2023"]].tolist() == ["$5.0B", "$4.0B"]
    foreign = fmt.foreign_table(view, all_years=True)
    assert len(foreign) == 2 and foreign.iloc[0]["2023"] == "$70"


# --------------------------------------------------------- 3-5: readability


def test_answers_grid(view):
    df = fmt.foreign_answers_table(view)
    assert df.to_dict("records") == [
        {"Question": "Owns an interest in a foreign partnership", "2024": "yes", "2023": "no"}
    ]


def test_empty_columns_are_dropped(view):
    df = fmt.entities_table(view.model_copy(update={"entities": view.entities[:1]}))
    assert "Ownership" not in df.columns and "EIN" not in df.columns
    assert {"Relationship", "Name", "Assets (share)"} <= set(df.columns)


def test_raw_rows_have_details_on_click(make_service):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406])
    h = UiHandlers(service)
    _filings, _periods, entries_df, _fields, entries, details = h.show_saved(str(PRINCETON))
    assert "All values" not in entries_df.columns
    assert "Click a row" in details

    class Select:
        index = (0, 1)

    text = h.entry_details(entries, Select())
    assert ("| Field | Value |" in text and entries[0]["group_name"] in text) or entries[0]["name"] in text


def test_main_form_values_are_labelled():
    df = fmt.schedule_fields_table([{"tax_prd": 202406, "schedule": "990", "path": "X", "value": "1"}])
    assert df.Schedule.item() == "Form 990 (main)"


# ------------------------------------------------------------------ 6: trends


def test_spelling_variants_merge_and_newest_label_wins():
    entries = [
        {
            "tax_prd": 202306,
            "schedule": "D",
            "part": "VII",
            "group_name": "OtherSecuritiesGrp",
            "amount": 5,
            "description": "BOND PROCEED AWAITING DRAWDOWN",
            "data": {},
        },
        {
            "tax_prd": 202406,
            "schedule": "D",
            "part": "VII",
            "group_name": "OtherSecuritiesGrp",
            "amount": 7,
            "description": "Bond Proceeds Awaiting Drawdown",
            "data": {},
        },
    ]
    df = trends.investment_categories(entries)
    assert set(df.measure) == {"Bond Proceeds Awaiting Drawdown"} and len(df) == 2


def test_year_labels_are_short():
    df = pd.DataFrame({"fiscal_year": [2015], "measure": ["Assets"], "amount": [1e9], "source": ["x"]})
    assert fmt.chart_frame(df)[0].Year.item() == "2015"


def test_category_picker_keeps_colors(make_service):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406])
    h = UiHandlers(service)
    *_, pick = h.show_trends(str(PRINCETON))
    order = pick["choices"]
    assert len(order) >= 2
    chart = h.show_categories(str(PRINCETON), order[1:])  # untick the largest
    assert chart["visible"] and order[0] not in set(chart["value"].Series)
    assert chart["color_map"][order[1]] == fmt.SERIES_COLORS[1]  # colour follows the category
    assert h.show_categories(str(PRINCETON), [])["visible"] is False


# --------------------------------------------- 7-8: shared org and small items


def test_shared_organization_choice(make_service):
    service = make_service(xml_available={OBJECT_ID_2024: XML})
    service.save(PRINCETON, [202406])
    h = UiHandlers(service)
    assert h.refresh_saved(str(PRINCETON))["value"] == str(PRINCETON)
    assert h.refresh_saved("999999999")["value"] is None  # unknown or deleted: no selection
    assert h.remember_org(None, str(PRINCETON)) == str(PRINCETON)
    assert h.remember_org("123", str(PRINCETON)) == "123"
    *_, org = h.confirm_save(str(PRINCETON), ["202406"], True)
    assert org == str(PRINCETON)


def test_recent_years_and_compact_labels(make_service):
    h = UiHandlers(make_service(xml_available={}))
    h.load_preview(str(PRINCETON))
    assert h.select_recent_years(str(PRINCETON), 2)["value"] == ["202506", "202406"]
    labels = [label for label, _ in fmt.year_choices(h.service.preview(PRINCETON).years)]
    assert "2022-06" in labels and "2010-06 (no figures)" in labels


def test_year_headers_stay_unambiguous():
    assert fmt.year_headers([202406, 202306]) == {202406: "2024", 202306: "2023"}
    # Two periods ending in one calendar year (e.g. after a fiscal-year change): keep months
    assert fmt.year_headers([202412, 202406]) == {202412: "2024-12", 202406: "2024-06"}


def test_assets_all_years_merges_spellings_and_hides_prior_year_endowment():
    view = InvestmentsView(
        ein=1,
        name="x",
        tax_periods=[202406, 202306],
        assets=[
            AssetLine(
                tax_prd=202306, part="VII", section="s", category="BOND PROCEED AWAITING DRAWDOWN", amount=5
            ),
            AssetLine(
                tax_prd=202406, part="VII", section="s", category="Bond Proceeds Awaiting Drawdown", amount=7
            ),
            AssetLine(tax_prd=202406, part="VII", section="s", category="Financial derivatives", amount=None),
            AssetLine(
                tax_prd=202406, part="V", section="e", category="Endowment - end of current year", amount=9
            ),
            AssetLine(tax_prd=202406, part="V", section="e", category="Endowment - 4 years prior", amount=3),
        ],
    )
    df = fmt.assets_table(view, all_years=True)
    assert list(df.Category) == ["Bond Proceeds Awaiting Drawdown", "Endowment - end of current year"]
    assert df.iloc[0][["2024", "2023"]].tolist() == ["$7", "$5"]


def test_single_year_assets_blanks_after_amounts_total_last():
    view = InvestmentsView(
        ein=1,
        name="x",
        tax_periods=[202406],
        assets=[
            AssetLine(
                tax_prd=202406, part="VII", section="s", category="Total - other securities", amount=12
            ),
            AssetLine(tax_prd=202406, part="VII", section="s", category="Financial derivatives", amount=None),
            AssetLine(tax_prd=202406, part="VII", section="s", category="PE", amount=10),
            AssetLine(tax_prd=202406, part="VII", section="s", category="VC", amount=2),
        ],
    )
    assert list(fmt.assets_table(view).Category) == [
        "PE",
        "VC",
        "Financial derivatives",
        "Total - other securities",
    ]


def test_summary_lists_every_year_even_for_one_year(view):
    text = fmt.investments_summary(view, 202306, [202406, 202306, 202206])
    assert "2024-06, 2023-06, 2022-06" in text and "In 2023-06" in text


def test_single_year_endowment_in_time_order():
    view = InvestmentsView(
        ein=1,
        name="x",
        tax_periods=[202406],
        assets=[
            AssetLine(tax_prd=202406, part="V", section="e", category="Endowment - 4 years prior", amount=99),
            AssetLine(
                tax_prd=202406, part="V", section="e", category="Endowment - end of current year", amount=5
            ),
            AssetLine(
                tax_prd=202406, part="V", section="e", category="Endowment - end of prior year", amount=7
            ),
        ],
    )
    assert list(fmt.assets_table(view).Category) == [
        "Endowment - end of current year",
        "Endowment - end of prior year",
        "Endowment - 4 years prior",
    ]

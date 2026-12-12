"""Gradio user interface.

The UI is deliberately thin: every handler calls ``ResearchService`` and hands
the result to a function in ``pp990.ui.formatting``. The future Vue.js front end
will replace this module and talk to ``pp990.api`` instead.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import gradio as gr
import pandas as pd

from pp990 import sql as sqlq
from pp990.errors import PP990Error
from pp990.models import ImportOutcome, InvestmentsView, OrganizationPreview
from pp990.service import ResearchService
from pp990.ui import formatting as fmt

log = logging.getLogger(__name__)

EMPTY = pd.DataFrame()

# Empty tables still show their real column headings (Gradio otherwise shows "1 2 3").
EMPTY_ENTITIES = pd.DataFrame(columns=fmt.ENTITY_COLUMNS)
EMPTY_ASSETS = pd.DataFrame(columns=["Section", "Category", "Amount", "Valuation"])
EMPTY_FOREIGN = pd.DataFrame(columns=["Region", "Activity", "Amount", "Offices", "Employees"])
EMPTY_ANSWERS = pd.DataFrame(columns=["Question"])
EMPTY_FILINGS = fmt.saved_filings_table([])
EMPTY_ENTRIES = fmt.schedule_entries_table([])
EMPTY_FIELDS = fmt.schedule_fields_table([])
EMPTY_TRENDS = fmt.trends_table({})
EMPTY_SCHEMA = fmt.schema_overview([])
EMPTY_COLUMNS = pd.DataFrame(columns=["Column", "Type", "Key", "Meaning"])
PICK_ORG = "_Choose an organization above to see its data._"
NO_DOWNLOADS = (gr.update(value=None, interactive=False), gr.update(value=None, interactive=False))
ALL_YEARS = ("All years, side by side", "")


def _user_error(exc: Exception) -> gr.Error:
    if isinstance(exc, (PP990Error, ValueError)):
        return gr.Error(str(exc))
    log.exception("Unexpected error")
    return gr.Error(f"Unexpected error: {exc}")


class UiHandlers:
    """Event handlers, kept free of layout code so they can be tested directly."""

    def __init__(self, service: ResearchService) -> None:
        self.service = service

    # ---------------------------------------------------------------- search tab

    def search(self, query: str, state: str, page: int) -> tuple[Any, ...]:
        try:
            result = self.service.search(query, page=int(page), state=(state or "").strip() or None)
        except Exception as exc:
            raise _user_error(exc) from exc
        eins = [o.ein for o in result.organizations]
        return fmt.search_table(result), fmt.search_status(result), eins, result.cur_page, result.num_pages

    def new_search(self, query: str, state: str) -> tuple[Any, ...]:
        return self.search(query, state, 0)

    def next_page(self, query: str, state: str, page: int, num_pages: int) -> tuple[Any, ...]:
        return self.search(query, state, min(int(page) + 1, max(int(num_pages) - 1, 0)))

    def prev_page(self, query: str, state: str, page: int) -> tuple[Any, ...]:
        return self.search(query, state, max(int(page) - 1, 0))

    def select_result(self, eins: list[int], evt: gr.SelectData) -> tuple[Any, ...]:
        row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
        if not eins or row is None or row >= len(eins):
            raise gr.Error("Select a row from the search results")
        return self.load_preview(str(eins[row]))

    def load_preview(self, ein: str, refresh: bool = False) -> tuple[Any, ...]:
        if not (ein or "").strip():
            raise gr.Error("Enter an EIN or pick a search result")
        try:
            preview = self.service.preview(ein, refresh=refresh)
        except Exception as exc:
            raise _user_error(exc) from exc
        return self._preview_outputs(preview)

    def refresh_preview(self, ein: str) -> tuple[Any, ...]:
        return self.load_preview(ein, refresh=True)

    def _preview_outputs(self, preview: OrganizationPreview) -> tuple[Any, ...]:
        return (
            str(preview.organization.ein),
            fmt.preview_markdown(preview),
            fmt.years_table(preview.years),
            gr.update(choices=fmt.year_choices(preview.years), value=[]),
            gr.update(visible=True),  # preview panel
            gr.update(visible=False),  # confirm panel
            "",  # save result text
            gr.update(value=EMPTY, visible=False),  # save result table
        )

    def select_all_years(self, ein: str) -> Any:
        preview = self.service.preview(ein)
        return gr.update(value=[str(y.tax_prd) for y in preview.years])

    def select_xml_years(self, ein: str) -> Any:
        preview = self.service.preview(ein)
        return gr.update(value=[str(y.tax_prd) for y in preview.years if y.object_id])

    def select_recent_years(self, ein: str, count: int = 5) -> Any:
        preview = self.service.preview(ein)
        newest = sorted((y.tax_prd for y in preview.years), reverse=True)[:count]
        return gr.update(value=[str(t) for t in newest])

    @staticmethod
    def select_no_years() -> Any:
        return gr.update(value=[])

    def ask_confirm(self, ein: str, selected: list[str], include_schedules: bool) -> tuple[Any, ...]:
        if not ein:
            raise gr.Error("Preview an organization first")
        if not selected:
            raise gr.Error("Tick at least one filing year to save")
        preview = self.service.preview(ein)
        text = fmt.confirm_markdown(preview, [int(s) for s in selected], include_schedules)
        return text, gr.update(visible=True)

    def confirm_save(self, ein: str, selected: list[str], include_schedules: bool) -> tuple[Any, ...]:
        try:
            report = self.service.save(ein, [int(s) for s in selected], include_schedules)
            preview = self.service.preview(ein)
        except Exception as exc:
            raise _user_error(exc) from exc
        gr.Info(f"{report.summary}.")  # a notice in the corner, visible wherever the page is scrolled
        return (
            fmt.save_report_markdown(report),
            gr.update(value=fmt.save_report_table(report), visible=True),
            gr.update(visible=False),
            fmt.preview_markdown(preview),
            fmt.years_table(preview.years),
            gr.update(choices=fmt.year_choices(preview.years), value=selected),
            str(report.ein),  # the other tabs open on the organization just saved
        )

    @staticmethod
    def cancel_save() -> Any:
        return gr.update(visible=False)

    # ------------------------------------------------- shared organization choice

    def refresh_saved(self, selected: str | None = None) -> Any:
        """Organization list for a tab's picker, keeping the organization chosen on another tab."""
        choices = fmt.saved_choices(self.service.saved_organizations())
        values = {value for _, value in choices}
        return gr.update(choices=choices, value=selected if selected in values else None)

    @staticmethod
    def remember_org(ein: str | None, current: str | None) -> str | None:
        """Store a tab's choice so the other tabs open on the same organization."""
        return ein or current

    # ----------------------------------------------------------------- raw tab

    def show_saved(self, ein: str | None) -> tuple[Any, ...]:
        if not ein:
            return (
                EMPTY_FILINGS,
                gr.update(choices=[("All years", "")], value=""),
                EMPTY_ENTRIES,
                EMPTY_FIELDS,
                [],
                fmt.entry_details_markdown(None),
            )
        filings = self.service.saved_filings(ein)
        periods = [("All years", "")] + [(fmt.period_label(f["tax_prd"]), str(f["tax_prd"])) for f in filings]
        return (
            fmt.saved_filings_table(filings),
            gr.update(choices=periods, value=""),
            *self._schedules(ein, "", "All", ""),
        )

    def filter_schedules(self, ein: str | None, period: str, schedule: str, part: str) -> tuple[Any, ...]:
        if not ein:
            return EMPTY_ENTRIES, EMPTY_FIELDS, [], fmt.entry_details_markdown(None)
        return self._schedules(ein, period, schedule, part)

    def _schedules(self, ein: str, period: str, schedule: str, part: str) -> tuple[Any, ...]:
        tax_prd = int(period) if period else None
        sched = None if schedule in ("", "All", None) else schedule
        part_value = (part or "").strip().upper() or None
        entries = self.service.saved_schedule_entries(ein, tax_prd, sched, part_value)
        fields = self.service.saved_schedule_fields(ein, tax_prd, sched)
        return (
            fmt.schedule_entries_table(entries),
            fmt.schedule_fields_table(fields),
            entries,
            fmt.entry_details_markdown(None),
        )

    @staticmethod
    def entry_details(entries: list[dict[str, Any]], evt: gr.SelectData) -> str:
        row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
        if row is None or not 0 <= row < len(entries or []):
            return fmt.entry_details_markdown(None)
        return fmt.entry_details_markdown(entries[row])

    def delete_saved(self, ein: str | None, confirmed: bool) -> tuple[Any, ...]:
        if not ein:
            raise gr.Error("Choose an organization first")
        if not confirmed:
            raise gr.Error("Tick the confirmation box to delete")
        self.service.delete_organization(ein)
        gr.Info("Deleted")
        return self.refresh_saved(), EMPTY_FILINGS, EMPTY_ENTRIES, EMPTY_FIELDS, False, None

    # ---------------------------------------------------------------- XML tab

    def missing(self) -> tuple[str, Any]:
        """The list of years still waiting for XML, and whether there is anything to download."""
        missing = self.service.missing_xml()
        label = f"Download missing XML from the IRS ({len(missing)})" if missing else "Nothing to download"
        return fmt.missing_markdown(missing), gr.update(value=label, interactive=bool(missing))

    def download_missing(self) -> tuple[Any, ...]:
        outcomes = self.service.download_missing()
        if not outcomes:
            return "Nothing to download: every saved year already has its XML.", *self.missing()
        return fmt.outcomes_markdown(outcomes), *self.missing()

    def import_link(self, url: str) -> tuple[Any, ...]:
        if not (url or "").strip():
            raise gr.Error("Paste the XML link first")
        try:
            result = self.service.import_from_link(url)
        except Exception as exc:
            raise _user_error(exc) from exc
        return f"✅ {result.message}", *self.missing(), ""

    def import_folder(self, folder: str) -> tuple[Any, ...]:
        try:
            outcomes = self.service.import_folder(folder or None)
        except Exception as exc:
            raise _user_error(exc) from exc
        return fmt.outcomes_markdown(outcomes), *self.missing()

    def import_files(self, files: list[Any] | None) -> tuple[Any, ...]:
        if not files:
            raise gr.Error("Choose one or more .xml files")
        outcomes = []
        for f in files:
            path = Path(f if isinstance(f, str) else f.name)
            try:
                result = self.service.import_xml(path.read_bytes(), path.name)
                outcomes.append(self.service.to_outcome(path.name, result))
            except Exception as exc:  # report per file, keep going
                outcomes.append(ImportOutcome(source=path.name, ok=False, message=str(exc)))
        return fmt.outcomes_markdown(outcomes), *self.missing()

    def reparse(self) -> tuple[Any, ...]:
        outcomes = self.service.reparse_saved()
        if not outcomes:
            return "No saved XML files to re-read yet.", *self.missing()
        return fmt.outcomes_markdown(outcomes), *self.missing()

    # ----------------------------------------------------------- investments tab

    def investments_for_org(self, ein: str | None) -> tuple[Any, ...]:
        """Open an organization on its latest year (the summary and tables describe one year)."""
        if not ein:
            return (
                gr.update(choices=[ALL_YEARS], value=""),
                PICK_ORG,
                EMPTY_ENTITIES,
                EMPTY_ASSETS,
                EMPTY_FOREIGN,
                EMPTY_ANSWERS,
                *NO_DOWNLOADS,
            )
        periods = self.service.investments(ein).tax_periods
        choices = [(fmt.period_label(t), str(t)) for t in periods] + [ALL_YEARS]
        period = str(periods[0]) if periods else ""
        return (gr.update(choices=choices, value=period), *self.investments_for_period(ein, period))

    def investments_for_period(self, ein: str | None, period: str | None) -> tuple[Any, ...]:
        if not ein:
            return PICK_ORG, EMPTY_ENTITIES, EMPTY_ASSETS, EMPTY_FOREIGN, EMPTY_ANSWERS, *NO_DOWNLOADS
        period = period or ""
        view = self.service.investments(ein, int(period) if period else None)
        return self._investment_outputs(view, ein, period)

    def _investment_outputs(self, view: InvestmentsView, ein: str, period: str) -> tuple[Any, ...]:
        all_years = period == ""
        periods = view.tax_periods if all_years else self.service.investments(ein).tax_periods
        return (
            fmt.investments_summary(view, int(period) if period else None, periods),
            fmt.entities_table(view, all_years),
            fmt.assets_table(view, all_years),
            fmt.foreign_table(view, all_years),
            fmt.foreign_answers_table(view),
            self.export_investments(ein, period, "xlsx"),
            self.export_investments(ein, period, "csv"),
        )

    def search_entities(self, text: str) -> tuple[Any, str]:
        try:
            matches = self.service.search_entities(text or "")
        except Exception as exc:
            raise _user_error(exc) from exc
        orgs = len({m.ein for m in matches})
        note = f"{len(matches)} match(es) across {orgs} saved organization(s)." if matches else "No matches."
        return fmt.entity_matches_table(matches), note

    # ------------------------------------------------------------- exports

    def export_investments(self, ein: str | None, period: str, fmt: str) -> Any:
        """Prepare the file behind a download button (so one click downloads it)."""
        if not ein:
            return gr.update(value=None, interactive=False)
        try:
            path = self.service.export_investments(ein, fmt, int(period) if period else None)
        except Exception:
            log.exception("Export failed")
            return gr.update(value=None, interactive=False)
        return gr.update(value=str(path), interactive=True)

    # -------------------------------------------------------------- trends tab

    def show_trends(self, ein: str | None) -> tuple[Any, ...]:
        if not ein:
            hidden = gr.update(visible=False)
            return (
                PICK_ORG,
                hidden,
                hidden,
                hidden,
                hidden,
                hidden,
                EMPTY_TRENDS,
                gr.update(choices=[], value=[]),
            )
        series = self.service.trends(ein)
        fin = series["financials"]
        categories = series["investment_categories"]
        order = fmt.category_order(categories)
        charts = [
            self._chart(fin[fin.measure.isin(["Revenue", "Expenses"])], ["Revenue", "Expenses"]),
            self._chart(fin[fin.measure.isin(["Assets", "Liabilities"])], ["Assets", "Liabilities"]),
            self._chart(series["endowment"]),
            self._chart(categories, order),
            self._chart(series["foreign_investments"], ["Investments abroad", "Other activity abroad"]),
        ]
        years = sorted({int(y) for df in series.values() for y in df.get("fiscal_year", [])})
        note = (
            f"Fiscal years {years[0]}-{years[-1]}. Revenue/expenses/assets come from ProPublica's "
            "extract, or the 990 XML when ProPublica has none; the other charts come from the "
            "schedules. Each chart has its own scale."
            if years
            else "No data yet: save some years on **Search & Save**."
        )
        return (note, *charts, fmt.trends_table(series), gr.update(choices=order, value=order))

    def show_categories(self, ein: str | None, selected: list[str] | None) -> Any:
        """Redraw the category chart with only the ticked categories (colors stay put)."""
        if not ein:
            return gr.update(visible=False)
        categories = self.service.trends(ein)["investment_categories"]
        order = fmt.category_order(categories)
        chosen = categories[categories.measure.isin(selected or [])]
        if chosen.empty:
            return gr.update(visible=False)
        frame, colors, unit = fmt.chart_frame(chosen, order)
        colors = {name: fmt.SERIES_COLORS[i % len(fmt.SERIES_COLORS)] for i, name in enumerate(order)}
        return gr.update(value=frame, color_map=colors, y_title=unit, visible=True)

    @staticmethod
    def _chart(df: pd.DataFrame, order: list[str] | None = None) -> Any:
        frame, colors, unit = fmt.chart_frame(df, order)
        if frame.empty:
            return gr.update(visible=False)
        return gr.update(value=frame, color_map=colors, y_title=unit, visible=True)

    # ----------------------------------------------------------------- SQL tab

    def run_sql(self, query: str) -> tuple[Any, ...]:
        try:
            result = self.service.run_sql(query)
        except Exception as exc:
            raise _user_error(exc) from exc
        frame = pd.DataFrame(result.rows, columns=result.columns)
        return (
            gr.update(value=frame, visible=True),
            fmt.query_status(result),
            self.export_sql(query, "xlsx"),
            self.export_sql(query, "csv"),
        )

    def export_sql(self, query: str, fmt_name: str) -> Any:
        """Prepare the file behind a download button (so one click downloads it)."""
        try:
            path = self.service.export_query(query, fmt_name)
        except Exception:
            log.exception("Export failed")
            return gr.update(value=None, interactive=False)
        return gr.update(value=str(path), interactive=True)

    def schema(self) -> tuple[Any, ...]:
        tables = self.service.schema()
        names = [t.name for t in tables]
        first = names[0] if names else None
        return (fmt.schema_overview(tables), gr.update(choices=names, value=first), *self.schema_table(first))

    def schema_table(self, name: str | None) -> tuple[Any, str]:
        table = next((t for t in self.service.schema() if t.name == name), None)
        if table is None:
            return EMPTY_COLUMNS, ""
        text = f"**{table.name}** ({table.kind}, {table.rows:,} rows): {table.description}"
        return fmt.schema_columns(table), text

    @staticmethod
    def start_query(name: str | None) -> tuple[Any, Any]:
        if not name:
            raise gr.Error("Choose a table or view first")
        return f"SELECT *\nFROM {name}\nLIMIT 100", gr.update(selected="sql-query")


# Applied when the app is mounted (see pp990.cli.build_app).
UI_CSS = """
/* The save confirmation is a dialog fixed in the middle of the window, over a dimmed page,
   so it is visible wherever the page is scrolled and whatever the window size. */
#confirm-panel {
    position: fixed;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    z-index: 1000;
    width: min(640px, calc(100vw - 32px));
    max-height: calc(100vh - 32px);
    overflow-y: auto;
    border: 2px solid var(--color-accent);
    border-radius: var(--radius-lg);
    padding: var(--spacing-xl);
    background: var(--background-fill-primary);
    box-shadow: 0 0 0 100vmax rgba(0, 0, 0, 0.45), 0 12px 32px rgba(0, 0, 0, 0.3);
}
/* Gradio repeats the id on an inner wrapper; keep that one in normal flow. */
#confirm-panel #confirm-panel {
    position: static;
    transform: none;
    width: auto;
    max-height: none;
    overflow: visible;
    border: 0;
    padding: 0;
    box-shadow: none;
    background: transparent;
}
/* A compact year checklist: organizations can have 25+ filing years. */
#years-pick label {
    padding: 2px 8px;
    font-size: var(--text-sm);
}
#years-pick .wrap {
    gap: 4px;
}
"""


def scroll_into_view(elem_id: str) -> str:
    """Browser-side snippet that scrolls an element to the middle of the screen once it renders."""
    return (
        f"() => {{ setTimeout(() => {{ const el = document.getElementById('{elem_id}');"
        " if (el) el.scrollIntoView({behavior: 'smooth', block: 'center'}); }, 150); }"
    )


def build_ui(service: ResearchService) -> gr.Blocks:
    h = UiHandlers(service)
    with gr.Blocks(title="ProPublica 990 Research") as demo:
        # The organization chosen on any tab; the other tabs open on it too.
        org_state = gr.State(None)
        gr.Markdown(
            "# ProPublica 990 Research\n"
            "Search nonprofits on ProPublica's Nonprofit Explorer, preview their filings, "
            "and save the years you want (with Schedules D, F and R) to the local database."
        )
        with gr.Tabs():
            # ---------------------------------------------------------- search
            with gr.Tab("Search & Save"):
                eins_state = gr.State([])
                page_state = gr.State(0)
                pages_state = gr.State(0)
                current_ein = gr.State("")
                with gr.Row():
                    query = gr.Textbox(
                        label="Search organizations", placeholder="e.g. Princeton University", scale=4
                    )
                    state = gr.Dropdown(
                        label="State",
                        choices=fmt.STATE_CHOICES,
                        value="",
                        filterable=True,
                        scale=1,
                    )
                    search_btn = gr.Button("Search", variant="primary", scale=1)
                status = gr.Markdown()
                results = gr.Dataframe(
                    headers=fmt.SEARCH_COLUMNS, interactive=False, wrap=True, max_height=360
                )
                with gr.Row():
                    prev_btn = gr.Button("◀ Previous page", size="sm")
                    next_btn = gr.Button("Next page ▶", size="sm")
                    ein_box = gr.Textbox(
                        label="Or go straight to an EIN", placeholder="21-0634501", max_lines=1
                    )
                    ein_btn = gr.Button("Preview EIN", size="sm")

                with gr.Group(visible=False) as preview_panel:
                    preview_md = gr.Markdown()
                    years_df = gr.Dataframe(
                        interactive=False, wrap=True, max_height=320, label="Filing years"
                    )
                    with gr.Row():
                        recent_btn = gr.Button("Last 5 years", size="sm")
                        xml_btn = gr.Button("Years with XML", size="sm")
                        all_btn = gr.Button("All years", size="sm")
                        none_btn = gr.Button("Clear", size="sm")
                        refresh_btn = gr.Button("Re-fetch from ProPublica", size="sm")
                    years_pick = gr.CheckboxGroup(
                        label="Years to save (XML = schedules available; no figures = ProPublica has "
                        "no financial summary)",
                        choices=[],
                        elem_id="years-pick",
                    )
                    include = gr.Checkbox(
                        value=True, label="Also download the XML (IRS archive) and parse Schedules D, F and R"
                    )
                    save_btn = gr.Button("Save selected years…", variant="primary")
                    with gr.Group(visible=False, elem_id="confirm-panel") as confirm_panel:
                        confirm_md = gr.Markdown()
                        with gr.Row():
                            yes_btn = gr.Button("Yes, save", variant="primary")
                            no_btn = gr.Button("Cancel")
                    result_md = gr.Markdown(elem_id="save-result")
                    result_df = gr.Dataframe(
                        interactive=False, wrap=True, label="Save results", visible=False
                    )

                search_outputs = [results, status, eins_state, page_state, pages_state]
                preview_outputs = [
                    current_ein,
                    preview_md,
                    years_df,
                    years_pick,
                    preview_panel,
                    confirm_panel,
                    result_md,
                    result_df,
                ]
                search_btn.click(h.new_search, [query, state], search_outputs)
                query.submit(h.new_search, [query, state], search_outputs)
                next_btn.click(h.next_page, [query, state, page_state, pages_state], search_outputs)
                prev_btn.click(h.prev_page, [query, state, page_state], search_outputs)
                results.select(h.select_result, [eins_state], preview_outputs)
                ein_btn.click(h.load_preview, [ein_box], preview_outputs)
                ein_box.submit(h.load_preview, [ein_box], preview_outputs)
                refresh_btn.click(h.refresh_preview, [current_ein], preview_outputs)
                recent_btn.click(h.select_recent_years, [current_ein], years_pick)
                xml_btn.click(h.select_xml_years, [current_ein], years_pick)
                all_btn.click(h.select_all_years, [current_ein], years_pick)
                none_btn.click(h.select_no_years, None, years_pick)
                # The confirmation is a centred dialog (see UI_CSS); the results appear below the
                # long list of years, so scroll them into view.
                save_btn.click(h.ask_confirm, [current_ein, years_pick, include], [confirm_md, confirm_panel])
                no_btn.click(h.cancel_save, None, confirm_panel)
                yes_btn.click(
                    h.confirm_save,
                    [current_ein, years_pick, include],
                    [result_md, result_df, confirm_panel, preview_md, years_df, years_pick, org_state],
                ).success(None, None, None, js=scroll_into_view("save-result"))

            # ----------------------------------------------------- investments
            with gr.Tab("Investments") as inv_tab:
                gr.Markdown(
                    "What each saved organization reports about its holdings: related entities "
                    "and partnerships (Schedule R), investment and asset categories (Schedule D), "
                    "and activity abroad (Schedule F). Pick a year, or **All years, side by side** "
                    "to follow each holding over time."
                )
                with gr.Row():
                    inv_org = gr.Dropdown(label="Organization", choices=[], scale=4)
                    inv_period = gr.Dropdown(label="Tax period", choices=[ALL_YEARS], value="", scale=2)
                    inv_refresh = gr.Button("Refresh list", scale=1)
                with gr.Row():
                    inv_xlsx = gr.DownloadButton("Download Excel", size="sm", interactive=False)
                    inv_csv = gr.DownloadButton("Download CSV", size="sm", interactive=False)
                inv_summary = gr.Markdown(PICK_ORG)
                gr.Markdown("#### Named entities - Schedule R (largest share of assets first)")
                # The first column (name/region) stays put while the year columns scroll sideways
                inv_entities = gr.Dataframe(
                    value=EMPTY_ENTITIES, interactive=False, wrap=True, max_height=520, pinned_columns=1
                )
                gr.Markdown("#### Investments, assets & endowment - Schedule D")
                inv_assets = gr.Dataframe(value=EMPTY_ASSETS, interactive=False, wrap=True, max_height=420)
                gr.Markdown("#### Outside the U.S. - Schedule F, Part I")
                inv_foreign = gr.Dataframe(
                    value=EMPTY_FOREIGN, interactive=False, wrap=True, max_height=300, pinned_columns=1
                )
                gr.Markdown("#### Foreign ownership questions - Schedule F, Part IV")
                inv_answers = gr.Dataframe(value=EMPTY_ANSWERS, interactive=False, wrap=True)
                with gr.Accordion("Find a fund or company across all saved organizations", open=True):
                    with gr.Row():
                        ent_query = gr.Textbox(
                            label="Name contains", placeholder="e.g. Sequoia, Capital, Partners LP", scale=4
                        )
                        ent_btn = gr.Button("Search", scale=1)
                    ent_note = gr.Markdown()
                    ent_df = gr.Dataframe(
                        value=fmt.entity_matches_table([]), interactive=False, wrap=True, max_height=420
                    )

                inv_outputs = [
                    inv_summary,
                    inv_entities,
                    inv_assets,
                    inv_foreign,
                    inv_answers,
                    inv_xlsx,
                    inv_csv,
                ]
                inv_tab.select(h.refresh_saved, [org_state], inv_org)
                inv_refresh.click(h.refresh_saved, [org_state], inv_org)
                inv_org.change(h.investments_for_org, [inv_org], [inv_period, *inv_outputs])
                inv_org.change(h.remember_org, [inv_org, org_state], org_state)
                inv_period.input(h.investments_for_period, [inv_org, inv_period], inv_outputs)
                ent_btn.click(h.search_entities, [ent_query], [ent_df, ent_note])
                ent_query.submit(h.search_entities, [ent_query], [ent_df, ent_note])

            # ---------------------------------------------------------- trends
            with gr.Tab("Trends") as trends_tab:
                with gr.Row():
                    tr_org = gr.Dropdown(label="Organization", choices=[], scale=4)
                    tr_refresh = gr.Button("Refresh list", scale=1)
                tr_note = gr.Markdown(PICK_ORG)
                plot_args = {
                    "x": "Year",
                    "y": "Value",
                    "color": "Series",
                    "sort": "x",
                    "height": 300,
                    "x_label_angle": -45,
                    "tooltip": ["Year", "Series", "Value"],
                    "visible": False,
                }
                with gr.Row():
                    tr_income = gr.LinePlot(title="Revenue and expenses", **plot_args)
                    tr_balance = gr.LinePlot(title="Assets and liabilities", **plot_args)
                with gr.Row():
                    tr_endow = gr.LinePlot(title="Endowment at year end (Schedule D)", **plot_args)
                    tr_abroad = gr.LinePlot(title="Spending and investments abroad (Schedule F)", **plot_args)
                # Stacked bars: one bar per year split by category (a category reported in a
                # single year still shows, which a line cannot)
                tr_cats = gr.BarPlot(
                    title="Investments by category (Schedule D Part VII)", **{**plot_args, "height": 380}
                )
                tr_cat_pick = gr.CheckboxGroup(
                    label="Categories shown (untick a large one to see the smaller ones in detail)",
                    choices=[],
                )
                with gr.Accordion("Data behind the charts", open=False):
                    tr_table = gr.Dataframe(value=EMPTY_TRENDS, interactive=False, wrap=True, max_height=400)

                tr_outputs = [
                    tr_note,
                    tr_income,
                    tr_balance,
                    tr_endow,
                    tr_cats,
                    tr_abroad,
                    tr_table,
                    tr_cat_pick,
                ]
                trends_tab.select(h.refresh_saved, [org_state], tr_org)
                tr_refresh.click(h.refresh_saved, [org_state], tr_org)
                tr_org.change(h.show_trends, [tr_org], tr_outputs)
                tr_org.change(h.remember_org, [tr_org, org_state], org_state)
                tr_cat_pick.input(h.show_categories, [tr_org, tr_cat_pick], tr_cats)

            # ---------------------------------------------------------- import
            with gr.Tab("XML files") as import_tab:
                gr.Markdown(
                    "### XML files (Schedules D, F and R)\n"
                    "Saving a year on **Search & Save** downloads its XML from the IRS public "
                    "archive into `data/xml/<EIN>/<object_id>.xml`. Years whose XML the IRS "
                    "doesn't have (not yet published, or too old for its archive) are listed below."
                )
                with gr.Group():
                    with gr.Row():
                        gr.Markdown("#### Years still waiting for their XML")
                        missing_refresh = gr.Button("Refresh", size="sm", scale=0)
                    missing_md = gr.Markdown()
                    download_btn = gr.Button("Download missing XML from the IRS", variant="primary")
                import_md = gr.Markdown()
                with gr.Accordion("If the IRS doesn't have a year: add the file yourself", open=False):
                    gr.Markdown(
                        "The IRS publishes new filings a few months after they are filed, and its "
                        "archive starts with returns processed in 2019. For anything else, get the "
                        "file from ProPublica in your browser (**Open XML** above), then:"
                    )
                    with gr.Row():
                        link_box = gr.Textbox(
                            label="Paste the address the XML opened at (valid 30 minutes)",
                            placeholder="https://pp-990-xml.s3...",
                            scale=5,
                        )
                        link_btn = gr.Button("Import link", scale=1)
                    with gr.Row():
                        folder_box = gr.Textbox(
                            label="...or import every saved .xml file in a folder",
                            value=str(service.import_dir),
                            scale=5,
                        )
                        folder_btn = gr.Button("Import folder", scale=1)
                    files = gr.File(label="...or upload files", file_count="multiple", file_types=[".xml"])
                    import_btn = gr.Button("Upload and import")
                with gr.Accordion("Maintenance", open=False):
                    gr.Markdown(
                        "Re-read every XML file already saved in `data/xml/`. The app does this by "
                        "itself after an update; use it if you replaced files by hand."
                    )
                    reparse_btn = gr.Button("Re-read saved XML files")

                missing_outputs = [missing_md, download_btn]
                import_tab.select(h.missing, None, missing_outputs)
                missing_refresh.click(h.missing, None, missing_outputs)
                download_btn.click(h.download_missing, None, [import_md, *missing_outputs])
                link_btn.click(h.import_link, [link_box], [import_md, *missing_outputs, link_box])
                link_box.submit(h.import_link, [link_box], [import_md, *missing_outputs, link_box])
                folder_btn.click(h.import_folder, [folder_box], [import_md, *missing_outputs])
                import_btn.click(h.import_files, [files], [import_md, *missing_outputs])
                reparse_btn.click(h.reparse, None, [import_md, *missing_outputs])

            # ----------------------------------------------------------- saved
            with gr.Tab("Raw schedule data") as saved_tab:
                entries_state = gr.State([])
                with gr.Row():
                    saved_pick = gr.Dropdown(label="Saved organization", choices=[], scale=4)
                    saved_refresh = gr.Button("Refresh list", scale=1)
                saved_filings = gr.Dataframe(
                    value=EMPTY_FILINGS, interactive=False, wrap=True, label="Saved filings"
                )
                with gr.Row():
                    period_pick = gr.Dropdown(label="Tax period", choices=[("All years", "")], value="")
                    sched_pick = gr.Radio(["All", "D", "F", "R"], value="All", label="Schedule")
                    part_pick = gr.Textbox(label="Part (e.g. III)", max_lines=1)
                    filter_btn = gr.Button("Filter")
                entries_df = gr.Dataframe(
                    value=EMPTY_ENTRIES,
                    interactive=False,
                    wrap=True,
                    label="Schedule rows (click a row to see all its values)",
                    max_height=480,
                )
                entry_md = gr.Markdown(fmt.entry_details_markdown(None))
                fields_df = gr.Dataframe(
                    value=EMPTY_FIELDS, interactive=False, wrap=True, label="Schedule values", max_height=360
                )
                with gr.Accordion("Delete this organization", open=False):
                    delete_ok = gr.Checkbox(label="I understand this removes all its saved data")
                    delete_btn = gr.Button("Delete", variant="stop")

                schedule_outputs = [entries_df, fields_df, entries_state, entry_md]
                saved_tab.select(h.refresh_saved, [org_state], saved_pick)
                saved_refresh.click(h.refresh_saved, [org_state], saved_pick)
                saved_pick.change(h.show_saved, [saved_pick], [saved_filings, period_pick, *schedule_outputs])
                saved_pick.change(h.remember_org, [saved_pick, org_state], org_state)
                filter_inputs = [saved_pick, period_pick, sched_pick, part_pick]
                filter_btn.click(h.filter_schedules, filter_inputs, schedule_outputs)
                period_pick.input(h.filter_schedules, filter_inputs, schedule_outputs)
                sched_pick.input(h.filter_schedules, filter_inputs, schedule_outputs)
                entries_df.select(h.entry_details, [entries_state], entry_md)
                delete_btn.click(
                    h.delete_saved,
                    [saved_pick, delete_ok],
                    [saved_pick, saved_filings, entries_df, fields_df, delete_ok, org_state],
                )

            # ------------------------------------------------------------- SQL
            with gr.Tab("SQL") as sql_tab, gr.Tabs() as sql_tabs:
                with gr.Tab("Query", id="sql-query"):
                    gr.Markdown(
                        "Ask the database anything with a SQL `SELECT`. This box is read-only: it "
                        "cannot change or delete data. Pick an example, or start from a table on "
                        "the **Schema** tab."
                    )
                    sql_example = gr.Dropdown(
                        label="Examples", choices=list(sqlq.EXAMPLE_QUERIES), value=None
                    )
                    sql_box = gr.Code(language="sql", label="Query", lines=8, interactive=True)
                    with gr.Row():
                        sql_run = gr.Button("Run", variant="primary")
                        sql_xlsx = gr.DownloadButton("Download Excel", size="sm", interactive=False)
                        sql_csv = gr.DownloadButton("Download CSV", size="sm", interactive=False)
                    sql_status = gr.Markdown()
                    sql_df = gr.Dataframe(interactive=False, wrap=True, max_height=520, visible=False)
                with gr.Tab("Schema", id="sql-schema") as schema_tab:
                    gr.Markdown("#### Tables and views")
                    schema_df = gr.Dataframe(value=EMPTY_SCHEMA, interactive=False, wrap=True)
                    gr.Markdown("#### How they connect")
                    gr.Code(value=sqlq.RELATIONSHIPS, language=None, interactive=False, show_label=False)
                    gr.Markdown("#### Columns")
                    with gr.Row():
                        schema_pick = gr.Dropdown(label="Table or view", choices=[], scale=4)
                        schema_use = gr.Button("Start a query from it", scale=1)
                    schema_info = gr.Markdown()
                    schema_cols = gr.Dataframe(
                        value=EMPTY_COLUMNS, interactive=False, wrap=True, max_height=560
                    )
                    gr.Markdown(
                        "You can also query the schema yourself, e.g. "
                        "`SELECT name, type FROM pragma_table_info('filings')` or "
                        "`SELECT type, name, sql FROM sqlite_master`."
                    )

                sql_example.change(
                    lambda name: sqlq.EXAMPLE_QUERIES.get(name, "").strip(), [sql_example], sql_box
                )
                sql_run.click(h.run_sql, [sql_box], [sql_df, sql_status, sql_xlsx, sql_csv])
                # Editing the query makes the old results stale: re-run to download again
                sql_box.input(lambda: NO_DOWNLOADS, None, [sql_xlsx, sql_csv])
                schema_outputs = [schema_df, schema_pick, schema_cols, schema_info]
                schema_tab.select(h.schema, None, schema_outputs)
                sql_tab.select(h.schema, None, schema_outputs)
                schema_pick.change(h.schema_table, [schema_pick], [schema_cols, schema_info])
                schema_use.click(h.start_query, [schema_pick], [sql_box, sql_tabs])
    return demo

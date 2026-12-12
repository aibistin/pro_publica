# ProPublica 990 Research (`pp990`)

Search nonprofits on ProPublica's [Nonprofit Explorer](https://projects.propublica.org/nonprofits/api),
preview their IRS Form 990 filings, and save the years you choose to a local SQLite database,
including the rows of **Schedule D** (endowment, investments, other assets), **Schedule F**
(activities and investments abroad) and **Schedule R** (related organizations and partnerships),
plus the main 990 totals.

## Quick start

```bash
uv sync
uv run pp990 serve            # UI: http://127.0.0.1:7860/ui   API docs: http://127.0.0.1:7860/docs
uv run pytest                 # offline test suite
```

Restart `pp990 serve` after updating the code; run `uv sync` only when `pyproject.toml` changes.
Several browser windows can use the app at the same time.

Everything is stored under `data/`:

| Path | What it is |
| --- | --- |
| `data/propublica.db` | the research database |
| `data/xml/<EIN>/<object_id>.xml` | the 990 XML for each saved year |
| `data/irs_archive.sqlite` | cache of which IRS archive holds which return (a few MB) |

## Using the app

### Search & Save

1. Search by name, optionally limited with the **State** drop-down.
2. Pick an organization to preview every filing year (revenue, expenses, assets, liabilities, whether
   the XML exists, whether it is already saved).
3. Tick the years to keep (**Last 5 years** selects the recent ones) and press **Save**.
4. A confirmation dialog lists what will be written; nothing is saved until you press **Yes, save**.

Saving again updates in place (keyed by EIN and tax period). The organization you work with is
remembered across the other tabs.

### Investments

For one year (the latest by default) or **All years, side by side**:

* **Entities**: named entities from Schedule R (wholly owned, related tax-exempt, related
  partnership, related corporation/trust, unrelated partnership) with ownership %, share of assets
  and income, domicile and activity. The Name column stays visible when scrolling sideways.
* **Investments and assets**: Schedule D investment, asset and endowment lines. In the all-years
  view, lines whose names are spelled differently in different years are merged and blank years stay
  blank (not $0).
* **Abroad**: Schedule F amounts by region, plus the Schedule F yes/no answers.
* A search box finds a fund or company name across every saved organization.
* **Download Excel / Download CSV** export the tables (and the trend data), one sheet each.

Note: Form 990 does not list individual portfolio companies. Endowment holdings in outside funds
appear only as categories (Schedule D) unless the fund is related enough to be named on Schedule R.

### Trends

Charts per organization: revenue and expenses, assets and liabilities, endowment at year end (each
filing reports five years, so the history reaches back further than the years you saved), spending
and investments abroad (Schedule F), and investments by category (Schedule D Part VII) as stacked
bars. Categories are merged across spelling differences; the seven largest are shown and the rest
grouped as "Other", and you can choose which categories to show. Amounts come from ProPublica's
extract or, for years it doesn't cover yet, the totals in the 990 XML. "Data behind the charts"
shows the numbers.

### XML files

Saving a year downloads its XML automatically (see below). This tab lists saved years still missing
their XML, with **Download missing XML from the IRS** (CLI: `uv run pp990 download-missing`). For
returns the IRS archive doesn't have, you can paste a ProPublica XML link, import a folder of
saved files, or upload files.

### Raw schedule data

Every stored schedule row and value for a saved year, filterable by schedule and part. Click a row
to see all of its values.

### SQL

A read-only query box with example queries. The **Schema** sub-tab lists every table and view (row
counts, how they connect) and every column's type, key and meaning; "Start a query from it" opens
a query on the chosen table. Read-only `PRAGMA table_info` and friends work too. The database is
opened read-only, anything but reading is refused, queries stop after 10 seconds and at most 5,000
rows are shown (exports include every row). Results can be downloaded as CSV or Excel.

## Where the data comes from

| Step | Source | What you get |
| --- | --- | --- |
| Search | `GET /api/v2/search.json` | name, EIN, city, state, NTEE (25 per page) |
| Preview | `GET /api/v2/organizations/{ein}.json` + the organization's HTML page | every filing year with financial summary, PDF link, and the XML `object_id` (the API doesn't provide it) |
| Save | the above + each year's 990 XML | `organizations`, `filings`, `schedule_entries`, `schedule_fields` |

### Getting the XML: automatic, from the IRS

ProPublica's own XML download sits behind a browser security check, so the app reads the
**IRS's public e-file archive** (`https://apps.irs.gov/pub/epostcard/990/xml/`) instead.

The IRS packs returns into monthly ZIP archives of several hundred MB. The app never downloads a
whole archive: it reads each archive's file list once (remembered in `data/irs_archive.sqlite`)
and then fetches only the one compressed file it needs (usually under 1 MB) with HTTP range
requests. The first save from a given IRS year can take 20-40 seconds while it learns that year's
archives; after that a save takes a few seconds.

The archive covers returns processed from 2019 on, and new filings appear a few months after they
are filed. When a year can't be fetched, the app says why (too old, or not published yet).

When the app is updated to read more of the form, it re-reads the saved XML files once at
start-up, so existing data gains the new fields automatically.

## Database

* `organizations`: one row per EIN (IRS Business Master File profile + raw JSON).
* `filings`: one row per EIN + tax period (YYYYMM): API financial summary, all raw API fields
  in `raw_json`, `object_id`, and `schedules_status` (`saved`, `unavailable`, `skipped`, `error`).
* `schedule_entries`: every repeating row of Schedules D, F and R, with the form `part`
  (roman numeral), common columns (`name`, `entity_ein`, `description`, `amount`) and every
  value in `data_json`.
* `schedule_fields`: single values (e.g. `TotalBookValueSecuritiesAmt`, endowment percentages);
  main-form totals (revenue, expenses, assets, net assets) are stored under schedule `990`.
* `app_meta`: internal settings (e.g. the parser version last applied).

Ready-made views:

```sql
-- LP / partnership holdings (Schedule R Parts III and VI)
SELECT organization, tax_prd, relationship, partnership, ownership_pct, share_eoy_assets
FROM v_schedule_r_partnerships ORDER BY share_eoy_assets DESC;

-- Investments, program-related investments, other assets (Schedule D Parts VII-IX)
SELECT * FROM v_schedule_d_investments;

SELECT * FROM v_filing_financials;
```

## REST API (for the future Vue.js front end)

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/search?q=&page=&state=&ntee=&c_code=` | search |
| GET | `/api/organizations/{ein}/preview` | preview (writes nothing) |
| POST | `/api/organizations/{ein}/save` `{"tax_periods": [202406], "include_schedules": true}` | save |
| GET | `/api/saved` | saved organizations |
| GET | `/api/saved/{ein}/filings` | saved filing years |
| GET | `/api/saved/{ein}/schedules?tax_prd=&schedule=R&part=III` | schedule rows + values |
| GET | `/api/saved/{ein}/investments?tax_prd=` | investments view (entities, assets, regions, answers) |
| GET | `/api/saved/{ein}/investments/export?format=xlsx` | Investments export (xlsx or csv) |
| GET | `/api/saved/{ein}/trends` | year-by-year series (long form, raw USD) |
| GET | `/api/entities/search?q=` | find an entity name across all saved organizations |
| DELETE | `/api/saved/{ein}` | remove an organization |
| GET | `/api/xml/missing?ein=` | saved years still missing their XML, with links |
| POST | `/api/xml/download-missing` `{"ein": null}` | download missing XML from the IRS |
| POST | `/api/xml/import` (multipart `file`) | import a downloaded XML |
| POST | `/api/xml/import-link` `{"url": "..."}` | import from a ProPublica / pp-990-xml link |
| POST | `/api/xml/import-folder` `{"folder": null}` | import every 990 XML in a folder |
| POST | `/api/xml/reparse` `{"ein": null}` | re-parse cached XML |
| POST | `/api/sql` `{"query": "SELECT ..."}` | read-only query |
| POST | `/api/sql/export` `{"query": "...", "format": "csv"}` | query export |
| GET | `/api/sql/schema`, `/api/sql/examples` | tables/columns/relationships, example queries |

CORS allows `http://localhost:5173` (the Vite dev server) by default.

## Command line

```bash
uv run pp990 serve --host 127.0.0.1 --port 7860
uv run pp990 search "princeton" --state NJ
uv run pp990 save 210634501 --years 202406 202306      # --no-schedules to skip the XML
uv run pp990 download-missing --ein 210634501
```

## Configuration

Environment variables (all optional):

| Variable | Default |
| --- | --- |
| `PP990_DATA_DIR` | `data/` in the project |
| `PP990_DB_PATH` | `<data dir>/propublica.db` |
| `PP990_IMPORT_DIR` | `~/Downloads` (default folder for "import a folder") |
| `PP990_IRS_BASE_URL` | `https://apps.irs.gov/pub/epostcard/990/xml` |

## Layout

```
src/pp990/
  config.py          settings (PP990_* environment overrides)
  errors.py          exception types
  models.py          pydantic models shared by every layer
  client.py          ProPublica HTTP client (polite throttling, retries)
  parsing/           HTML filing-index parser; IRS 990 XML parser (main form + Schedules D/F/R)
  irs.py             IRS archive reader (range requests, one file at a time)
  xml_sources.py     XML storage (data/xml/<EIN>/) and the source chain: local → IRS → ProPublica
  storage/           SQLite schema + repository
  service.py         search / preview / save / import / views: the one entry point
  investments.py     builds the Investments view from stored schedule rows
  trends.py          year-by-year series for the Trends charts
  exports.py         CSV / Excel exports
  sql.py             read-only SQL runner, schema description, example queries
  api/               FastAPI app
  ui/                Gradio app (gradio_app.py) + pure formatting helpers (formatting.py)
  cli.py             `pp990` command
tests/               offline pytest suite (mocked ProPublica, S3 and IRS; sample 990 XML)
docs/PLANNING.md     original requirements
```

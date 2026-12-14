# CLAUDE.md

Guidance for Claude (and other contributors) working in this repository. User-facing documentation
is in `README.md`; the original requirements are in `docs/PLANNING.md` (read it, don't edit it).

## What this is

`pp990` downloads nonprofit data from ProPublica's Nonprofit Explorer and IRS Form 990 XML into a
local SQLite database (`data/propublica.db`) for research. The research goal: see what assets an
organization holds (Schedule D), where it invests abroad (Schedule F), and which related entities
and partnerships / LP funds it names (Schedule R). The UI is Gradio for now; a Vue.js front end
will replace it later, built on the FastAPI layer.

## Commands

```bash
uv sync                          # install (Python 3.12)
uv run pp990 serve               # UI at /ui, API docs at /docs, port 7860
uv run pytest -q                 # offline tests; must all pass
uv run ruff check . && uv run ruff format .   # line length 110
```

## Architecture

Layers, each depending only on those above it:

1. `config.py`, `errors.py`, `models.py` (pydantic v2 models shared everywhere)
2. `client.py` (ProPublica HTTP), `irs.py` (IRS archive), `xml_sources.py` (local cache → IRS →
   ProPublica chain), `parsing/` (filing-index HTML, 990 XML)
3. `storage/` (`schema.py` DDL + views, `repository.py` all SQL writes/reads)
4. `investments.py`, `trends.py`, `exports.py`, `sql.py`: pure builders over stored rows
5. `service.py`: `ResearchService`, the single entry point used by every front end
6. Front ends: `api/app.py` (FastAPI), `ui/gradio_app.py` (Gradio), `cli.py`

Rules:

* Front ends call `ResearchService` only, never the repository or clients directly. Anything the
  Gradio UI can do should also be reachable through the REST API, because Vue.js will need it.
* Keep `ui/formatting.py` pure (data in, DataFrames/Markdown out, no I/O) so it stays testable;
  `ui/gradio_app.py` holds the `UiHandlers` class and the layout in `build_ui`.
* All SQL lives in `storage/repository.py` (plus read-only user queries in `sql.py`).
* New columns or tables need a matching entry in `sql.SCHEMA_DOCS`; the SQL tab's Schema view
  documents every column.

## Data and parsing

* Filings are keyed by EIN + tax period (`tax_prd`, YYYYMM). Saving again upserts in place;
  `upsert_filing` uses COALESCE so a later save never blanks known values, and
  `set_schedules_status` never downgrades `saved`.
* The XML `object_id` is not in the API; it is parsed from the organization's HTML page.
* `parsing/irs_xml.py` is namespace-agnostic and handles old and new IRS element names. If you
  change what it extracts, bump `PARSER_VERSION`: at start-up `refresh_parsed_data` re-parses the
  saved XML once per version, so existing databases pick up the new fields.
* Main-form totals are stored in `schedule_fields` under schedule `"990"`.
* XML files live at `data/xml/<EIN, 9 digits>/<object_id>.xml`.

### IRS archive (how XML is fetched)

* Base URL `https://apps.irs.gov/pub/epostcard/990/xml/<year>/<name>.zip`. Archive names are
  discovered by HEAD requests (a missing archive redirects to /404). Names: `download990xml_{y}_{n}`
  and `{y}_TEOS_XML_CT1` for 2019-2020, `{y}_TEOS_XML_{MM}{A-H}` later.
* Never download whole archives: `HttpRangeFile` + `zipfile` read the central directory and the one
  member needed. Membership is cached in `data/irs_archive.sqlite` as zlib-compressed int64 arrays.
* Some archives use Deflate64, which `zipfile` can't read: `_read_deflate64` uses `inflate64` (chosen
  because it has Windows wheels; `zipfile-deflate64` needs a C compiler there); some files start with a UTF-8 BOM.
* An object_id's prefix is the processing year; look in that year and the next. Only returns
  processed from 2019 on exist; `unavailable_reason` explains gaps to the user.

### Do not

* Do not try to get past ProPublica's "Security Check" on its `download-xml` links (no spoofed
  user agents, no scraping around it). Use the IRS archive or the user's own downloaded files /
  pasted signed S3 links (`fetch_xml_link` accepts only ProPublica and `pp-990-xml.s3*` hosts).
* Do not loosen the read-only SQL guard in `sql.py` (read-only connection, `query_only`, authorizer
  allowing only SELECT/READ/FUNCTION/RECURSIVE and listed read-only PRAGMAs, 10 s, 5,000 rows).
* Do not write to the user's database during UI checks (never press "Yes, save" on real data).

## Gradio notes (6.x)

* Mounted into FastAPI at `/ui` with `css=UI_CSS` passed to `mount_gradio_app`.
* Empty tables must use the `EMPTY_*` frames with headers; otherwise Gradio shows "1 2 3" columns.
* Downloads use `gr.DownloadButton` with the file prepared when the data loads, so one click
  downloads.
* The save confirmation is a fixed-position dialog (`#confirm-panel`). Gradio repeats `elem_id`
  on an inner wrapper, so the CSS resets `#confirm-panel #confirm-panel`.
* The selected organization is shared across tabs through `org_state` (`gr.State`).
* Line charts can't show a series with a single point; the category chart is a stacked `gr.BarPlot`.
* Charts follow the fixed categorical palette in `ui/formatting.py`, one y-axis per chart, at most
  seven categories plus "Other".

## Tests

* Everything runs offline: `tests/conftest.py` mocks ProPublica, S3 and the IRS with
  `httpx.MockTransport`; `FakeXmlSource` stands in for XML downloads; `tests/fixtures/sample_990.xml`
  has Schedules D, F and R.
* Add a test with every behaviour change; tests are grouped by feature (`test_v02_features.py`,
  `test_v03_features.py`, `test_v04_review_fixes.py`, …).
* For UI layout changes, check the page in a real browser (Playwright is fine), including a
  narrow window.

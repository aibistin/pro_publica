"""SQLite schema. Bump ``SCHEMA_VERSION`` and add a migration step when it changes."""

SCHEMA_VERSION = 1

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS organizations (
    ein               INTEGER PRIMARY KEY,
    strein            TEXT NOT NULL,
    name              TEXT NOT NULL,
    careofname        TEXT,
    address           TEXT,
    city              TEXT,
    state             TEXT,
    zipcode           TEXT,
    ntee_code         TEXT,
    subsection_code   INTEGER,
    ruling_date       TEXT,
    asset_amount      INTEGER,
    income_amount     INTEGER,
    revenue_amount    INTEGER,
    latest_object_id  TEXT,
    raw_json          TEXT,
    first_saved_at    TEXT NOT NULL,
    last_fetched_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS filings (
    ein                  INTEGER NOT NULL REFERENCES organizations(ein) ON DELETE CASCADE,
    tax_prd              INTEGER NOT NULL,          -- YYYYMM fiscal year end
    tax_prd_yr           INTEGER NOT NULL,
    formtype             INTEGER,                   -- 0=990, 1=990-EZ, 2=990-PF
    form_name            TEXT,
    has_extract          INTEGER NOT NULL DEFAULT 0,-- API returned financial data
    totrevenue           INTEGER,
    totfuncexpns         INTEGER,
    totassetsend         INTEGER,
    totliabend           INTEGER,
    totnetassetend       INTEGER,
    pdf_url              TEXT,
    object_id            TEXT,                      -- IRS e-file id of the XML return
    xml_url              TEXT,
    raw_json             TEXT,                      -- every field the API returned
    schedules_status     TEXT NOT NULL DEFAULT 'not_requested',
    schedules_parsed_at  TEXT,
    last_fetched_at      TEXT NOT NULL,
    PRIMARY KEY (ein, tax_prd)
);

CREATE TABLE IF NOT EXISTS schedule_entries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ein          INTEGER NOT NULL,
    tax_prd      INTEGER NOT NULL,
    object_id    TEXT,
    schedule     TEXT NOT NULL,                     -- 'D' or 'R'
    part         TEXT,                              -- roman numeral, e.g. 'III'
    group_name   TEXT NOT NULL,                     -- IRS element, e.g. IdRelatedOrgTxblPartnershipGrp
    row_index    INTEGER NOT NULL,
    name         TEXT,
    entity_ein   TEXT,
    description  TEXT,
    amount       INTEGER,
    data_json    TEXT NOT NULL,                     -- all values of the row
    FOREIGN KEY (ein, tax_prd) REFERENCES filings(ein, tax_prd) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_sched_entries_filing ON schedule_entries(ein, tax_prd);
CREATE INDEX IF NOT EXISTS ix_sched_entries_name ON schedule_entries(name);

CREATE TABLE IF NOT EXISTS schedule_fields (
    ein        INTEGER NOT NULL,
    tax_prd    INTEGER NOT NULL,
    object_id  TEXT,
    schedule   TEXT NOT NULL,
    path       TEXT NOT NULL,
    value      TEXT,
    PRIMARY KEY (ein, tax_prd, schedule, path),
    FOREIGN KEY (ein, tax_prd) REFERENCES filings(ein, tax_prd) ON DELETE CASCADE
);

-- Convenience views for research queries ---------------------------------------
CREATE VIEW IF NOT EXISTS v_schedule_r_partnerships AS
SELECT e.ein, o.name AS organization, e.tax_prd,
       CASE e.part WHEN 'III' THEN 'related' ELSE 'unrelated' END AS relationship,
       e.name AS partnership, e.entity_ein,
       e.description AS primary_activity,
       json_extract(e.data_json, '$.LegalDomicileStateCd') AS domicile_state,
       json_extract(e.data_json, '$.LegalDomicileForeignCountryCd') AS domicile_country,
       COALESCE(json_extract(e.data_json, '$.PredominantIncomeTypeTxt'),
                json_extract(e.data_json, '$.PredominateIncomeDesc')) AS predominant_income,
       CAST(json_extract(e.data_json, '$.ShareOfTotalIncomeAmt') AS INTEGER) AS share_total_income,
       CAST(json_extract(e.data_json, '$.ShareOfEOYAssetsAmt') AS INTEGER) AS share_eoy_assets,
       json_extract(e.data_json, '$.GeneralOrManagingPartnerInd') AS general_partner,
       json_extract(e.data_json, '$.OwnershipPct') AS ownership_pct
FROM schedule_entries e JOIN organizations o ON o.ein = e.ein
WHERE e.schedule = 'R' AND e.part IN ('III', 'VI');

CREATE VIEW IF NOT EXISTS v_schedule_d_investments AS
SELECT e.ein, o.name AS organization, e.tax_prd, e.part, e.group_name,
       COALESCE(e.description, e.group_name) AS description,
       e.amount AS book_value,
       json_extract(e.data_json, '$.MethodValuationCd') AS valuation_method
FROM schedule_entries e JOIN organizations o ON o.ein = e.ein
WHERE e.schedule = 'D' AND e.part IN ('VII', 'VIII', 'IX');

CREATE VIEW IF NOT EXISTS v_filing_financials AS
SELECT f.ein, o.name AS organization, f.tax_prd, f.form_name, f.totrevenue,
       f.totfuncexpns, f.totassetsend, f.totliabend, f.totnetassetend, f.schedules_status
FROM filings f JOIN organizations o ON o.ein = f.ein;
"""

"""SQLite persistence. All writes are upserts keyed by EIN (and tax period)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pp990.models import Organization, ParsedReturn, SavedOrganization, format_ein
from pp990.storage.schema import SCHEMA_V1, SCHEMA_VERSION


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class FilingRow:
    """Values written to the ``filings`` table for one tax period."""

    ein: int
    tax_prd: int
    tax_prd_yr: int
    formtype: int | None = None
    form_name: str | None = None
    has_extract: bool = False
    totrevenue: int | None = None
    totfuncexpns: int | None = None
    totassetsend: int | None = None
    totliabend: int | None = None
    totnetassetend: int | None = None
    pdf_url: str | None = None
    object_id: str | None = None
    xml_url: str | None = None
    raw: dict[str, Any] | None = None


class Repository:
    """Data-access object for the research database."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:  # commits on success, rolls back on error
                yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version < 1:
                conn.executescript(SCHEMA_V1)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT)")

    def get_meta(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
            return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES (?, ?)", (key, value))

    # -------------------------------------------------------------------- writes

    def upsert_organization(self, org: Organization, conn: sqlite3.Connection | None = None) -> None:
        now = utcnow()
        values = {
            "ein": org.ein,
            "strein": format_ein(org.ein),
            "name": org.name,
            "careofname": org.careofname,
            "address": org.address,
            "city": org.city,
            "state": org.state,
            "zipcode": org.zipcode,
            "ntee_code": org.ntee_code,
            "subsection_code": org.subsection_code,
            "ruling_date": org.ruling_date,
            "asset_amount": org.asset_amount,
            "income_amount": org.income_amount,
            "revenue_amount": org.revenue_amount,
            "latest_object_id": org.latest_object_id,
            "raw_json": json.dumps(org.raw) if org.raw else None,
            "first_saved_at": now,
            "last_fetched_at": now,
        }
        updates = ", ".join(f"{k} = excluded.{k}" for k in values if k not in ("ein", "first_saved_at"))
        sql = (
            f"INSERT INTO organizations ({', '.join(values)}) "
            f"VALUES ({', '.join(':' + k for k in values)}) "
            f"ON CONFLICT(ein) DO UPDATE SET {updates}"
        )
        if conn is None:
            with self.connect() as own:
                own.execute(sql, values)
        else:
            conn.execute(sql, values)

    def upsert_filing(self, row: FilingRow, conn: sqlite3.Connection | None = None) -> None:
        values = {
            "ein": row.ein,
            "tax_prd": row.tax_prd,
            "tax_prd_yr": row.tax_prd_yr,
            "formtype": row.formtype,
            "form_name": row.form_name,
            "has_extract": int(row.has_extract),
            "totrevenue": row.totrevenue,
            "totfuncexpns": row.totfuncexpns,
            "totassetsend": row.totassetsend,
            "totliabend": row.totliabend,
            "totnetassetend": row.totnetassetend,
            "pdf_url": row.pdf_url,
            "object_id": row.object_id,
            "xml_url": row.xml_url,
            "raw_json": json.dumps(row.raw) if row.raw else None,
            "last_fetched_at": utcnow(),
        }
        # Never overwrite known values with NULLs from a sparser source.
        updates = ", ".join(
            f"{k} = COALESCE(excluded.{k}, {k})" for k in values if k not in ("ein", "tax_prd")
        )
        sql = (
            f"INSERT INTO filings ({', '.join(values)}) "
            f"VALUES ({', '.join(':' + k for k in values)}) "
            f"ON CONFLICT(ein, tax_prd) DO UPDATE SET {updates}"
        )
        if conn is None:
            with self.connect() as own:
                own.execute(sql, values)
        else:
            conn.execute(sql, values)

    def replace_schedules(self, ein: int, tax_prd: int, object_id: str | None, parsed: ParsedReturn) -> int:
        """Replace all schedule rows of one filing. Returns the number of entries stored."""
        with self.connect() as conn:
            conn.execute("DELETE FROM schedule_entries WHERE ein = ? AND tax_prd = ?", (ein, tax_prd))
            conn.execute("DELETE FROM schedule_fields WHERE ein = ? AND tax_prd = ?", (ein, tax_prd))
            conn.executemany(
                "INSERT INTO schedule_entries (ein, tax_prd, object_id, schedule, part, group_name,"
                " row_index, name, entity_ein, description, amount, data_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        ein,
                        tax_prd,
                        object_id,
                        e.schedule,
                        e.part,
                        e.group_name,
                        e.row_index,
                        e.name,
                        e.entity_ein,
                        e.description,
                        e.amount,
                        json.dumps(e.data),
                    )
                    for e in parsed.entries
                ],
            )
            conn.executemany(
                "INSERT OR REPLACE INTO schedule_fields (ein, tax_prd, object_id, schedule, path, value)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(ein, tax_prd, object_id, f.schedule, f.path, f.value) for f in parsed.fields],
            )
            conn.execute(
                "UPDATE filings SET schedules_status = 'saved', schedules_parsed_at = ?,"
                " object_id = COALESCE(?, object_id) WHERE ein = ? AND tax_prd = ?",
                (utcnow(), object_id, ein, tax_prd),
            )
        return len(parsed.entries)

    def set_schedules_status(self, ein: int, tax_prd: int, status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE filings SET schedules_status = ? WHERE ein = ? AND tax_prd = ?"
                " AND schedules_status != 'saved'",
                (status, ein, tax_prd),
            )

    def delete_organization(self, ein: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM organizations WHERE ein = ?", (ein,))
            return cur.rowcount > 0

    # --------------------------------------------------------------------- reads

    def has_organization(self, ein: int) -> bool:
        with self.connect() as conn:
            return conn.execute("SELECT 1 FROM organizations WHERE ein = ?", (ein,)).fetchone() is not None

    def has_filing(self, ein: int, tax_prd: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM filings WHERE ein = ? AND tax_prd = ?", (ein, tax_prd)
            ).fetchone()
            return row is not None

    def get_organization(self, ein: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM organizations WHERE ein = ?", (ein,)).fetchone()
            return dict(row) if row else None

    def saved_tax_periods(self, ein: int) -> set[int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT tax_prd FROM filings WHERE ein = ?", (ein,)).fetchall()
            return {r[0] for r in rows}

    def list_organizations(self) -> list[SavedOrganization]:
        sql = """
            SELECT o.ein, o.name, o.city, o.state, o.last_fetched_at,
                   (SELECT COUNT(*) FROM filings f WHERE f.ein = o.ein) AS filing_count,
                   (SELECT COUNT(*) FROM schedule_entries s WHERE s.ein = o.ein) AS schedule_entry_count
            FROM organizations o ORDER BY o.name
        """
        with self.connect() as conn:
            return [SavedOrganization(**dict(r)) for r in conn.execute(sql).fetchall()]

    def list_filings(self, ein: int) -> list[dict[str, Any]]:
        sql = """
            SELECT f.tax_prd, f.form_name, f.totrevenue, f.totfuncexpns, f.totassetsend,
                   f.totliabend, f.totnetassetend, f.object_id, f.schedules_status,
                   f.pdf_url, f.xml_url, f.last_fetched_at,
                   (SELECT COUNT(*) FROM schedule_entries s
                     WHERE s.ein = f.ein AND s.tax_prd = f.tax_prd) AS schedule_entries
            FROM filings f WHERE f.ein = ? ORDER BY f.tax_prd DESC
        """
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, (ein,)).fetchall()]

    def get_filing_raw(self, ein: int, tax_prd: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT raw_json FROM filings WHERE ein = ? AND tax_prd = ?", (ein, tax_prd)
            ).fetchone()
            return json.loads(row[0]) if row and row[0] else None

    def list_schedule_entries(
        self,
        ein: int,
        tax_prd: int | None = None,
        schedule: str | None = None,
        part: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses, params = ["ein = ?"], [ein]
        for column, value in (("tax_prd", tax_prd), ("schedule", schedule), ("part", part)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        sql = (
            "SELECT tax_prd, schedule, part, group_name, row_index, name, entity_ein,"
            " description, amount, data_json FROM schedule_entries"
            f" WHERE {' AND '.join(clauses)}"
            " ORDER BY tax_prd DESC, schedule, part, group_name, row_index"
        )
        with self.connect() as conn:
            rows = []
            for r in conn.execute(sql, params).fetchall():
                item = dict(r)
                item["data"] = json.loads(item.pop("data_json"))
                rows.append(item)
            return rows

    def list_schedule_fields(
        self, ein: int, tax_prd: int | None = None, schedule: str | None = None
    ) -> list[dict[str, Any]]:
        clauses, params = ["ein = ?"], [ein]
        if tax_prd is not None:
            clauses.append("tax_prd = ?")
            params.append(tax_prd)
        if schedule is not None:
            clauses.append("schedule = ?")
            params.append(schedule)
        sql = (
            "SELECT tax_prd, schedule, path, value FROM schedule_fields"
            f" WHERE {' AND '.join(clauses)} ORDER BY tax_prd DESC, schedule, path"
        )
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_missing_xml(self, ein: int | None = None) -> list[dict[str, Any]]:
        """Saved years that have an XML return but no parsed schedules yet."""
        sql = (
            "SELECT f.ein, o.name, f.tax_prd, f.object_id, f.schedules_status AS status"
            " FROM filings f JOIN organizations o ON o.ein = f.ein"
            " WHERE f.object_id IS NOT NULL AND f.schedules_status != 'saved'"
        )
        params: list[Any] = []
        if ein is not None:
            sql += " AND f.ein = ?"
            params.append(ein)
        sql += " ORDER BY o.name, f.tax_prd DESC"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def filings_with_object_ids(self, ein: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT ein, tax_prd, object_id FROM filings WHERE object_id IS NOT NULL"
        params: list[Any] = []
        if ein is not None:
            sql += " AND ein = ?"
            params.append(ein)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def object_id_for(self, ein: int, tax_prd: int) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT object_id FROM filings WHERE ein = ? AND tax_prd = ?", (ein, tax_prd)
            ).fetchone()
            return row[0] if row else None

    def search_entities(self, text: str, limit: int = 500) -> list[dict[str, Any]]:
        """Schedule R organizations whose name contains ``text`` (case-insensitive)."""
        sql = (
            "SELECT e.ein, o.name AS organization, e.tax_prd, e.part, e.name, e.entity_ein,"
            " e.data_json FROM schedule_entries e JOIN organizations o ON o.ein = e.ein"
            " WHERE e.schedule = 'R' AND e.part IN ('I', 'II', 'III', 'IV', 'VI')"
            " AND e.name LIKE ? ESCAPE '\\' COLLATE NOCASE"
            " ORDER BY e.name, o.name, e.tax_prd DESC LIMIT ?"
        )
        pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self.connect() as conn:
            rows = []
            for r in conn.execute(sql, (pattern, limit)).fetchall():
                item = dict(r)
                item["data"] = json.loads(item.pop("data_json"))
                rows.append(item)
            return rows

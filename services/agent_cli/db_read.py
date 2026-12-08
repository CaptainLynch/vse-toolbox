"""One bounded SQLite read transaction per command."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing

from core.form_snapshot_rows import decode_form_snapshot_row

from .contract import BUDGETS, Failure
from .paths import hold_database

LONG_CYCLE_CONCLUSION_TABLE = "p_sign_daily_long_cycle_conclusion"

COLUMNS = {
    "sqlite_master": ("name", "type", "tbl_name", "sql"),
    "sqlite_schema": ("name", "type", "tbl_name", "sql"),
    "app_settings": ("setting_key", "value_json"),
    "p_sign_daily_scheduled_reports": (
        "project_id", "job_id", "business_date", "generated_at", "data_date",
        "export_blocked", "status_gate_json", "result_json",
    ),
    LONG_CYCLE_CONCLUSION_TABLE: ("project", "part_key", "include"),
    "deliverable_form_snapshots": (
        "id", "snapshot_key", "form_key", "report_type", "snapshot_at", "row_count", "schema_json", "summary_json",
    ),
    "deliverable_form_rows": (
        "id", "snapshot_id", "row_key", "row_number", "sheet_name", "values_json", "dimensions_json", "cost_json",
        "is_completed", "submitted_date", "planned_date", "overdue_state",
        "status_key", "department_key", "section_key", "model_key", "stage_key", "official_join",
    ),
    "data_model_vehicle_arch_links": ("id", "vehicle", "serial", "active", "effective_from", "effective_to", "revision"),
    "project_status_phases": (
        "id", "display_name", "status", "start_date", "end_date", "overall_progress", "planned_progress", "updated_at",
    ),
    "project_status_milestones": ("id", "phase_id", "name", "milestone_date", "status", "type", "sort_order"),
    "project_status_deliverables": (
        "id", "phase_id", "name", "source", "status", "progress", "planned_date", "actual_date", "sort_order",
    ),
    "project_status_update_bindings": (
        "deliverable_id", "last_success_at", "mode", "enabled", "sync_state", "match_rule_json",
    ),
    "project_status_analysis_snapshots": (
        "id", "deliverable_id", "source_run_id", "total_count", "completed_count", "incomplete_count", "overdue_count",
        "due_soon_count", "missing_due_date_count", "department_counts_json", "snapshot_at",
    ),
    "project_status_analysis_items": (
        "deliverable_id", "source_run_id", "item_key", "department", "is_completed", "planned_date", "actual_date",
        "source_status", "source_stage", "source_type",
    ),
}
FORM_TABLES = ("deliverable_form_snapshots", "deliverable_form_rows")
ROW_ALIASES = frozenset(("ROWID", "rowid", "_rowid_", "oid", ""))
FUNCTIONS = frozenset(("length", "count", "typeof"))


def authorizer(tables):
    columns = {name: set(COLUMNS[name]) | ROW_ALIASES for name in (*tables, "sqlite_master", "sqlite_schema")}

    def allow(action, arg1, arg2, dbname, source):
        if source is not None:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and dbname == "main" and arg2 in columns.get(arg1, ()):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and arg1 is None and (arg2 or "").lower() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_TRANSACTION and arg1 == "ROLLBACK":
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return allow


def db_error(code, retryable=False):
    return Failure("db_unavailable", code, retryable=retryable)


def input_budget():
    return Failure("blocked", "input_budget_exceeded")


class ReadSession:
    def __init__(self, conn, deadline, tables):
        self.__conn = conn
        self.deadline = deadline
        self.rows = 0
        self.bytes = 0
        placeholders = ", ".join("?" for _ in tables)
        self.tables = {
            name for name, ddl in conn.execute(
                f"SELECT name, sql FROM main.sqlite_master WHERE type = 'table' AND name IN ({placeholders})", tables
            )
            if isinstance(ddl, str) and not ddl.upper().startswith("CREATE VIRTUAL TABLE")
        }

    def has_table(self, table):
        return table in self.tables

    def require(self, table):
        if table not in self.tables:
            raise db_error("schema_missing")

    def count_form_rows(self, snapshot_id):
        self.require(FORM_TABLES[1])
        return self.__conn.execute(
            "SELECT count(*) FROM main.deliverable_form_rows WHERE snapshot_id = ?", (snapshot_id,),
        ).fetchone()[0]

    def select(self, table, columns, *, where="", params=(), order="", limit=None, optional_columns=()):
        """Execute a fixed domain query. Clauses and identifiers are internal constants."""
        self.require(table)
        if not set(columns) <= (set(COLUMNS[table]) | ROW_ALIASES):
            raise ValueError("Unexpected SQL projection")
        suffix = (f" WHERE {where}" if where else "") + (f" ORDER BY {order}" if order else "")
        if limit is not None:
            suffix += " LIMIT ?"
            params = (*params, limit)

        # Measure sizes before pulling strings/blobs across the SQLite boundary.
        sizes = ", ".join(f'length(CAST({col} AS BLOB))' for col in columns)
        try:
            cursor = self.__conn.execute(f"SELECT {sizes} FROM main.{table}{suffix}", params)
        except sqlite3.OperationalError as exc:
            if optional_columns and "no such column" in str(exc).lower():
                reduced = tuple(col for col in columns if col not in optional_columns)
                return self.select(
                    table, reduced, where=where, params=params[:-1] if limit is not None else params,
                    order=order, limit=limit,
                )
            raise
        for row in cursor:
            self.check_time()
            self.rows += 1
            self.bytes += sum(value or 0 for value in row)
            if self.rows > BUDGETS["rows"] or self.bytes > BUDGETS["inputBytes"]:
                raise input_budget()
        cursor = self.__conn.execute(f"SELECT {', '.join(columns)} FROM main.{table}{suffix}", params)
        records = []
        while batch := cursor.fetchmany(512):
            self.check_time()
            records.extend(map(dict, batch))
        return records

    def check_time(self):
        if time.monotonic() >= self.deadline:
            raise db_error("read_timeout", True)


def _sqlite_failure(exc):
    code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
    message = str(exc).lower()
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return db_error("busy", True)
    if code == sqlite3.SQLITE_INTERRUPT:
        return db_error("read_timeout", True)
    if "no such column" in message or "no such table" in message:
        return db_error("schema_missing")
    if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return db_error("invalid_database")
    if code == sqlite3.SQLITE_READONLY:
        return db_error("wal_access")
    return db_error("open_failed")


def read_snapshot(source, tables, reader):
    deadline = time.monotonic() + 4
    try:
        with hold_database(source.database):
            uri = source.database.resolve(strict=True).as_uri() + "?mode=ro&cache=private"
            for attempt in range(2):
                try:
                    with closing(sqlite3.connect(
                        uri, uri=True, timeout=0.75, isolation_level=None, cached_statements=0,
                    )) as conn:
                        conn.row_factory = sqlite3.Row
                        conn.execute("PRAGMA query_only=ON")
                        conn.execute("PRAGMA trusted_schema=OFF")
                        conn.execute("PRAGMA temp_store=MEMORY")
                        conn.execute("PRAGMA busy_timeout=750")
                        conn.execute("BEGIN DEFERRED")
                        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                        conn.set_authorizer(authorizer(tables))
                        try:
                            session = ReadSession(conn, deadline, tables)
                            payload = reader(session)
                            session.check_time()
                            return payload
                        finally:
                            conn.set_progress_handler(None, 0)
                            if conn.in_transaction:
                                conn.execute("ROLLBACK")
                except sqlite3.DatabaseError as exc:
                    failure = _sqlite_failure(exc)
                    if failure.code == "busy" and attempt == 0 and deadline - time.monotonic() > 0.75:
                        continue
                    raise failure from None
    except FileNotFoundError:
        raise db_error("db_missing") from None
    except OSError:
        raise db_error("open_failed") from None


def json_value(value, default):
    try:
        decoded = json.loads(value)
    except (ValueError, TypeError, RecursionError):
        return default
    return decoded if isinstance(decoded, type(default)) else default


def form_snapshots(tx, key, *, at=None, schema=False, limit=1):
    columns = ("id", "form_key", "report_type", "snapshot_at", "row_count")
    if schema:
        columns += ("schema_json",)
    return tx.select(
        "deliverable_form_snapshots", columns,
        where="form_key = ?" if at is None else "form_key = ? AND snapshot_at = ?",
        params=(key,) if at is None else (key, at), order="snapshot_at DESC, id DESC", limit=limit,
    )


def form_rows(tx, snapshot):
    count = snapshot["row_count"]
    if type(count) is not int or count < 0:
        raise db_error("evidence_incomplete")
    if tx.count_form_rows(snapshot["id"]) != count:
        raise db_error("evidence_incomplete")
    if count > BUDGETS["rows"]:
        raise input_budget()
    rows = tx.select(
        "deliverable_form_rows", COLUMNS["deliverable_form_rows"],
        where="snapshot_id = ?", params=(snapshot["id"],), order="row_number, id",
        optional_columns=("official_join",),
    )
    if len(rows) != count:
        raise db_error("evidence_incomplete")
    decoded = [decode_form_snapshot_row(row, keep_filter_keys=True) for row in rows]
    if any(
        not isinstance(row["values"], list) or not isinstance(row["dimensions"], dict)
        or not isinstance(row["cost"], dict)
        for row in decoded
    ):
        raise db_error("invalid_database")
    return decoded

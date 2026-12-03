"""Minimal, non-destructive schema upgrades for existing SQLite databases.

create_all() adds missing TABLES but never alters existing ones, so:
  * columns introduced later are added with ALTER TABLE ... ADD COLUMN;
  * tables whose constraints changed (SQLite cannot ALTER a column's NOT NULL / UNIQUE) are
    rebuilt with SQLite's documented 12-step procedure: new table -> copy every row -> drop
    old -> rename, inside ONE transaction with a foreign-key check before COMMIT. Rows are
    copied, never transformed or dropped; on any error the transaction rolls back.
Every step is idempotent. (A one-week project does not justify Alembic.)
"""
from __future__ import annotations

import logging

from sqlalchemy import Engine, inspect, text
from sqlalchemy.schema import CreateIndex, CreateTable

from app.database import Base
import app.models  # noqa: F401  (register all tables)

log = logging.getLogger(__name__)

# table -> [(column, DDL fragment)] added after the table first shipped
ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "documents": [
        ("document_type", "VARCHAR(16)"),
        ("processing_status", "VARCHAR(32) NOT NULL DEFAULT 'UPLOADED'"),
        ("processed_at", "DATETIME"),
    ],
    "extracted_invoices": [
        ("text_attempt_id", "VARCHAR(36)"), ("provider", "VARCHAR(32)"), ("model", "VARCHAR(100)"),
        ("prompt_version", "VARCHAR(40)"), ("status", "VARCHAR(32)"), ("warnings", "JSON"),
        ("uncertain_fields", "JSON"), ("structured_payload", "JSON"), ("provider_calls", "JSON"),
        ("duration_ms", "INTEGER"), ("error_code", "VARCHAR(64)"), ("error_message", "TEXT"),
    ],
    "extracted_line_items": [
        ("item_code", "VARCHAR(64)"), ("source_verified", "BOOLEAN"), ("raw_values", "JSON"),
    ],
    "validation_results": [("status", "VARCHAR(16)")],
    "audit_events": [("run_id", "VARCHAR(36)")],
}

# Phase 8 relaxed NOT NULL on some ledger columns, added UNIQUE run_id / idempotency_key and a
# CHECK constraint: these tables are rebuilt when the live schema differs from the model.
# Phase 9 widened the status CHECK constraints of processing_runs / stage_events (INTERRUPTED, WARNING)
# and added a UNIQUE run idempotency key and a unique (run_id, sequence) event index.
REBUILD_TABLES = ("invoice_records", "decisions", "processing_runs", "stage_events")


class MigrationError(RuntimeError):
    pass


def _needs_rebuild(insp, table_name: str) -> bool:
    table = Base.metadata.tables[table_name]
    live = {c["name"]: c for c in insp.get_columns(table_name)}
    for col in table.columns:
        if col.name not in live:
            return True
        if not col.primary_key and bool(live[col.name]["nullable"]) != bool(col.nullable):
            return True
    return False


def _rebuild_sqlite_table(engine: Engine, table_name: str) -> int:
    """Rebuild one table to the current model definition, preserving every row."""
    table = Base.metadata.tables[table_name]
    tmp = f"_rebuild_{table_name}"
    ddl = str(CreateTable(table).compile(dialect=engine.dialect)).strip()
    head = f"CREATE TABLE {table_name} "
    if not ddl.startswith(head):
        raise MigrationError(f"Unexpected DDL for {table_name}")
    ddl = f"CREATE TABLE {tmp} " + ddl[len(head):]
    raw = engine.raw_connection()
    dbapi = raw.driver_connection
    old_isolation = dbapi.isolation_level
    try:
        dbapi.isolation_level = None              # explicit BEGIN/COMMIT below
        cur = dbapi.cursor()
        cur.execute("PRAGMA foreign_keys=OFF")    # must be set outside a transaction
        try:
            cur.execute("BEGIN IMMEDIATE")
            before = cur.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            live_cols = {r[1] for r in cur.execute(f"PRAGMA table_info({table_name})").fetchall()}
            common = ", ".join(c.name for c in table.columns if c.name in live_cols)
            cur.execute(f"DROP TABLE IF EXISTS {tmp}")
            cur.execute(ddl)
            cur.execute(f"INSERT INTO {tmp} ({common}) SELECT {common} FROM {table_name}")
            cur.execute(f"DROP TABLE {table_name}")
            cur.execute(f"ALTER TABLE {tmp} RENAME TO {table_name}")
            for idx in table.indexes:
                cur.execute(str(CreateIndex(idx).compile(dialect=engine.dialect)))
            after = cur.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            problems = cur.execute("PRAGMA foreign_key_check").fetchall()
            if after != before or problems:
                raise MigrationError(f"Rebuild of {table_name} failed verification "
                                     f"(rows {before}->{after}, fk problems {problems[:3]})")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
        return after
    finally:
        dbapi.isolation_level = old_isolation
        raw.close()


def upgrade_schema(engine: Engine) -> list[str]:
    """Create missing tables, add missing columns. Returns the list of applied changes."""
    applied: list[str] = []
    before = set(inspect(engine).get_table_names())
    Base.metadata.create_all(engine)
    for t in sorted(set(inspect(engine).get_table_names()) - before):
        applied.append(f"created table {t}")
    if engine.dialect.name == "sqlite":
        for t in REBUILD_TABLES:
            if t in before and _needs_rebuild(inspect(engine), t):
                rows = _rebuild_sqlite_table(engine, t)
                applied.append(f"rebuilt table {t} ({rows} rows preserved)")
    with engine.begin() as conn:
        insp = inspect(conn)
        for table, cols in ADDED_COLUMNS.items():
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols:
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    applied.append(f"added column {table}.{name}")
    for change in applied:
        log.info("schema upgrade: %s", change)
    return applied

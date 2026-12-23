"""Database layer: SQLite connection, WAL mode, schema initialization, artifact helpers."""

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, declarative_base

from . import config  # noqa: F401  (loads root .env + backend/.env before env reads)

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./artifacts/axyym.db")

# Ensure artifacts directory exists
if DATABASE_URL.startswith("sqlite:///"):
    db_path = DATABASE_URL.replace("sqlite:///", "")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def save_artifact(
    db,
    run_id: str,
    writer: str,
    source_tool: str,
    payload: Dict[str, Any],
    verified_by_python: bool = False,
    epistemic_tier: Optional[str] = None,
    test_spec_hash: Optional[str] = None,
    registration_tier: Optional[str] = None,
    revision_of: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a new artifact version (never overwrite). Returns id/version."""
    row = db.execute(
        text(
            "SELECT COALESCE(MAX(version), 0) AS v, artifact_id FROM artifacts "
            "WHERE run_id = :run_id AND writer = :writer "
            "GROUP BY artifact_id ORDER BY v DESC LIMIT 1"
        ),
        {"run_id": run_id, "writer": writer},
    ).fetchone()
    # The GROUP BY above is fragile across versions; use a plain MAX query instead.
    row = db.execute(
        text(
            "SELECT COALESCE(MAX(version), 0) FROM artifacts "
            "WHERE run_id = :run_id AND writer = :writer"
        ),
        {"run_id": run_id, "writer": writer},
    ).fetchone()
    version = int(row[0]) + 1 if row else 1
    if revision_of is None and version > 1:
        prev = db.execute(
            text(
                "SELECT artifact_id FROM artifacts WHERE run_id = :run_id "
                "AND writer = :writer ORDER BY version DESC LIMIT 1"
            ),
            {"run_id": run_id, "writer": writer},
        ).fetchone()
        revision_of = prev[0] if prev else None

    artifact_id = f"{run_id}_{writer}_v{version}"
    db.execute(
        text(
            "INSERT INTO artifacts (artifact_id, run_id, writer, version, revision_of, "
            "source_tool, verified_by_python, payload, timestamp, epistemic_tier, "
            "test_spec_hash, registration_tier) VALUES (:artifact_id, :run_id, :writer, "
            ":version, :revision_of, :source_tool, :verified, :payload, :ts, :tier, "
            ":spec_hash, :reg_tier)"
        ),
        {
            "artifact_id": artifact_id,
            "run_id": run_id,
            "writer": writer,
            "version": version,
            "revision_of": revision_of,
            "source_tool": source_tool,
            "verified": 1 if verified_by_python else 0,
            "payload": json.dumps(payload, default=str),
            "ts": utc_now(),
            "tier": epistemic_tier,
            "spec_hash": test_spec_hash,
            "reg_tier": registration_tier,
        },
    )
    db.commit()
    return {"artifact_id": artifact_id, "version": version}


def get_latest_artifact(db, run_id: str, writer: str) -> Optional[Dict[str, Any]]:
    row = db.execute(
        text(
            "SELECT artifact_id, version, source_tool, verified_by_python, payload, "
            "timestamp, epistemic_tier, test_spec_hash, registration_tier FROM artifacts "
            "WHERE run_id = :run_id AND writer = :writer ORDER BY version DESC LIMIT 1"
        ),
        {"run_id": run_id, "writer": writer},
    ).fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row[4])
    except Exception:
        payload = {}
    return {
        "artifact_id": row[0],
        "version": row[1],
        "source_tool": row[2],
        "verified_by_python": bool(row[3]),
        "payload": payload,
        "timestamp": row[5],
        "epistemic_tier": row[6],
        "test_spec_hash": row[7],
        "registration_tier": row[8],
    }


def log_telemetry(
    db,
    run_id: str,
    node: str,
    event_type: str,
    token_in: int = 0,
    token_out: int = 0,
    latency_ms: int = 0,
):
    db.execute(
        text(
            "INSERT INTO telemetry (event_id, run_id, node, event_type, token_in, "
            "token_out, latency_ms, timestamp) VALUES (:event_id, :run_id, :node, "
            ":event_type, :token_in, :token_out, :latency_ms, :ts)"
        ),
        {
            "event_id": str(uuid.uuid4()),
            "run_id": run_id,
            "node": node,
            "event_type": event_type,
            "token_in": int(token_in or 0),
            "token_out": int(token_out or 0),
            "latency_ms": int(latency_ms or 0),
            "ts": utc_now(),
        },
    )
    db.commit()


def _repair_fk_references(db_path: str):
    """Repair child FKs that a previous rename pointed at runs_old_axyym."""
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND sql LIKE '%runs_old_axyym%'"
        ).fetchall()
        if not rows:
            return
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute(
            "UPDATE sqlite_master SET sql = REPLACE(sql, 'runs_old_axyym', 'runs') "
            "WHERE type='table' AND sql LIKE '%runs_old_axyym%'"
        )
        conn.execute("PRAGMA writable_schema=OFF")
        conn.commit()
    finally:
        conn.close()


def _migrate_runs_csv_hash_unique(db_path: str):
    """Drop the UNIQUE constraint on runs.csv_hash in pre-existing DBs.

    The original schema made csv_hash UNIQUE, so uploading the same CSV
    twice (common in demos/tests) failed with an IntegrityError. Recreate
    the table without UNIQUE while preserving rows.
    """
    _repair_fk_references(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='runs'"
        ).fetchone()
        if not row or not row[0]:
            return
        if "csv_hash TEXT NOT NULL UNIQUE" not in row[0]:
            return
        conn.execute("PRAGMA foreign_keys=OFF")
        # legacy_alter_table prevents the rename from rewriting child FKs to runs_old_axyym
        conn.execute("PRAGMA legacy_alter_table=ON")
        conn.execute("ALTER TABLE runs RENAME TO runs_old_axyym")
        conn.execute(
            """CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                research_question TEXT NOT NULL,
                csv_filename TEXT NOT NULL,
                csv_hash TEXT NOT NULL,
                csv_schema TEXT,
                max_retries INTEGER DEFAULT 2,
                status TEXT DEFAULT 'pending',
                null_result_confirmed BOOLEAN DEFAULT FALSE,
                created_at TEXT NOT NULL,
                completed_at TEXT
            )"""
        )
        conn.execute(
            "INSERT INTO runs (run_id, research_question, csv_filename, csv_hash, "
            "csv_schema, max_retries, status, null_result_confirmed, created_at, completed_at) "
            "SELECT run_id, research_question, csv_filename, csv_hash, csv_schema, "
            "COALESCE(max_retries,2), COALESCE(status,'pending'), "
            "COALESCE(null_result_confirmed,0), created_at, completed_at FROM runs_old_axyym"
        )
        conn.execute("DROP TABLE runs_old_axyym")
        conn.execute("PRAGMA legacy_alter_table=OFF")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.commit()
    finally:
        conn.close()


def init_db():
    """Execute schema.sql on startup and enable WAL mode for SQLite."""
    if DATABASE_URL.startswith("sqlite"):
        db_path = DATABASE_URL.replace("sqlite:///", "")
        _migrate_runs_csv_hash_unique(db_path)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.commit()
        finally:
            conn.close()

    # Execute schema.sql
    schema_path = Path(__file__).parent / "schema.sql"
    if schema_path.exists():
        with open(schema_path, "r", encoding="utf-8") as f:
            schema_sql = f.read()

        statements = [s.strip() for s in schema_sql.split(";") if s.strip()]
        with engine.begin() as conn:
            for stmt in statements:
                if stmt.upper().startswith("PRAGMA"):
                    continue
                conn.execute(text(stmt))

    # Migration for pre-existing DBs: runs.user_id (per-user history)
    if DATABASE_URL.startswith("sqlite"):
        db_path = DATABASE_URL.replace("sqlite:///", "")
        conn = sqlite3.connect(db_path)
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)")]
            if cols and "user_id" not in cols:
                conn.execute("ALTER TABLE runs ADD COLUMN user_id TEXT")
                conn.commit()
        finally:
            conn.close()
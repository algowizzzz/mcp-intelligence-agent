"""
Durable job store for batch recipe runs (REQ-19 R-19.6 / Story 11).

The tools that read and write this are stateless — they hold nothing between calls.
All batch state lives here, in SQLite, keyed by (batch_id, row_key). That is what
gives us three things at once:

  * resume after a crash, because state outlives the process
  * idempotency, because 'submitted' rows are skipped on re-run
  * progress polling without holding a live connection

Row identity comes from a KEY COLUMN in the source data, never the row index —
re-exported CSVs reorder, and index-keyed resume would silently skip wrong rows.

Status lifecycle:
    pending  ──▶ in_flight ──▶ submitted
                     │
                     ├──▶ failed        (deterministic failure; safe to retry)
                     └──▶ needs_review  (process died while in_flight — we cannot
                                         know whether the submit landed, so a human
                                         decides. Never auto-retried.)
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "jobs.db"

_lock = threading.Lock()

TERMINAL_OK = "submitted"
RETRYABLE = ("pending", "failed")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with _lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS batches (
                batch_id    TEXT PRIMARY KEY,
                recipe_id   TEXT NOT NULL,
                source_name TEXT,
                key_column  TEXT NOT NULL,
                total       INTEGER NOT NULL,
                state       TEXT NOT NULL,
                dry_run     INTEGER NOT NULL DEFAULT 0,
                created_at  TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE IF NOT EXISTS batch_rows (
                batch_id   TEXT NOT NULL,
                row_key    TEXT NOT NULL,
                idx        INTEGER NOT NULL,
                status     TEXT NOT NULL,
                attempt    INTEGER NOT NULL DEFAULT 0,
                inputs     TEXT NOT NULL,
                error      TEXT,
                evidence   TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (batch_id, row_key)
            );
            CREATE INDEX IF NOT EXISTS ix_rows_batch ON batch_rows(batch_id, idx);
            """
        )


# ────────────────────────────── batch lifecycle ───────────────────────────────

def create_batch(batch_id: str, recipe_id: str, key_column: str,
                 rows: List[Dict[str, Any]], source_name: str = "",
                 dry_run: bool = False) -> Dict[str, Any]:
    """Register a batch and its rows. Duplicate row_keys in the source are rejected
    up front — silently collapsing them would under-report what was entered."""
    seen: Dict[str, int] = {}
    dupes: List[str] = []
    for i, r in enumerate(rows):
        k = str(r.get(key_column, "")).strip()
        if not k:
            raise ValueError(f"Row {i + 1} has an empty key column '{key_column}'")
        if k in seen:
            dupes.append(k)
        seen[k] = i
    if dupes:
        raise ValueError(
            f"Duplicate values in key column '{key_column}': {', '.join(sorted(set(dupes))[:5])}"
            f"{' …' if len(set(dupes)) > 5 else ''}. Each row must be uniquely identifiable."
        )

    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO batches (batch_id, recipe_id, source_name, key_column, total,"
            " state, dry_run, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (batch_id, recipe_id, source_name, key_column, len(rows),
             "running", 1 if dry_run else 0, _now()),
        )
        conn.executemany(
            "INSERT INTO batch_rows (batch_id, row_key, idx, status, attempt, inputs,"
            " updated_at) VALUES (?,?,?,?,?,?,?)",
            [(batch_id, str(r[key_column]).strip(), i, "pending", 0, json.dumps(r), _now())
             for i, r in enumerate(rows)],
        )
    return get_batch(batch_id)


def claim_row(batch_id: str, row_key: str) -> None:
    """Mark a row in_flight BEFORE the submit fires.

    Deliberately written ahead of the action, not after: if the process dies
    mid-submit we cannot know whether it landed, and an in_flight row is later
    promoted to needs_review rather than blindly retried.
    """
    with _lock, _connect() as conn:
        conn.execute(
            "UPDATE batch_rows SET status='in_flight', attempt=attempt+1, updated_at=?"
            " WHERE batch_id=? AND row_key=?",
            (_now(), batch_id, row_key),
        )


def finish_row(batch_id: str, row_key: str, status: str,
               error: Optional[str] = None, evidence: Optional[str] = None) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "UPDATE batch_rows SET status=?, error=?, evidence=?, updated_at=?"
            " WHERE batch_id=? AND row_key=?",
            (status, error, evidence, _now(), batch_id, row_key),
        )


def pending_rows(batch_id: str) -> List[Dict[str, Any]]:
    """Rows still eligible to run. Skips 'submitted' (idempotency) and
    'needs_review' (a human must decide)."""
    with _lock, _connect() as conn:
        cur = conn.execute(
            "SELECT * FROM batch_rows WHERE batch_id=? AND status IN (?,?)"
            " ORDER BY idx",
            (batch_id, *RETRYABLE),
        )
        return [dict(r) for r in cur.fetchall()]


def promote_stale_in_flight(batch_id: str) -> int:
    """On resume, any row left in_flight belonged to a process that died mid-submit.
    We cannot know whether it landed — flag for human review, never auto-retry.
    This is the single guard against double-submitting into a system of record."""
    with _lock, _connect() as conn:
        cur = conn.execute(
            "UPDATE batch_rows SET status='needs_review', updated_at=?,"
            " error='Process ended while this row was mid-submit. Verify in the target"
            " system before retrying — it may or may not have been created.'"
            " WHERE batch_id=? AND status='in_flight'",
            (_now(), batch_id),
        )
        return cur.rowcount


def set_batch_state(batch_id: str, state: str) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "UPDATE batches SET state=?, finished_at=? WHERE batch_id=?",
            (state, _now() if state in ("done", "halted", "cancelled") else None, batch_id),
        )


def get_batch(batch_id: str) -> Dict[str, Any]:
    with _lock, _connect() as conn:
        b = conn.execute("SELECT * FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
        if not b:
            raise KeyError(f"Unknown batch_id: {batch_id}")
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM batch_rows WHERE batch_id=? ORDER BY idx", (batch_id,)).fetchall()]

    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        r.pop("inputs", None)

    return {
        "batch_id": b["batch_id"],
        "recipe_id": b["recipe_id"],
        "source_name": b["source_name"],
        "key_column": b["key_column"],
        "dry_run": bool(b["dry_run"]),
        "state": b["state"],
        "total": b["total"],
        "counts": counts,
        "submitted": counts.get("submitted", 0),
        "failed": counts.get("failed", 0),
        "needs_review": counts.get("needs_review", 0),
        "remaining": counts.get("pending", 0) + counts.get("in_flight", 0),
        "created_at": b["created_at"],
        "finished_at": b["finished_at"],
        "rows": rows,
    }


def list_batches(limit: int = 25) -> List[Dict[str, Any]]:
    with _lock, _connect() as conn:
        cur = conn.execute(
            "SELECT batch_id, recipe_id, state, total, created_at FROM batches"
            " ORDER BY created_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in cur.fetchall()]


def row_inputs(batch_id: str, row_key: str) -> Dict[str, Any]:
    with _lock, _connect() as conn:
        r = conn.execute(
            "SELECT inputs FROM batch_rows WHERE batch_id=? AND row_key=?",
            (batch_id, row_key)).fetchone()
        return json.loads(r["inputs"]) if r else {}

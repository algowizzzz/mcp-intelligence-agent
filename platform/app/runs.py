"""
Run orchestration — the platform delegates execution to browser-node and mirrors
the result (REQ-20 §4).

Division of labour:
  * browser-node owns the browser, the recipe steps and live batch progress.
  * the platform owns who ran what, when, under which automation and version, and
    keeps a durable copy for history and analytics once a run settles.

The mirror is deliberately one-way. browser-node stays usable on its own (REQ-19
acceptance #6) and the platform never becomes a required dependency of execution.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
from typing import Any, Dict, List, Optional

import httpx

from . import db

logger = logging.getLogger("understudy.runs")

BROWSER_NODE_URL = os.getenv("BROWSER_NODE_URL", "http://127.0.0.1:3003")
SINGLE_RUN_TIMEOUT = 180.0


class BrowserNodeDown(Exception):
    """browser-node is unreachable. Surfaced to the user as guidance, not a stack trace."""

    message = ("The Data Entry Browser is not running on this machine. "
               "Open it from your desktop shortcut, sign in to the target system, "
               "then try again.")


async def node_status() -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as c:
            r = await c.get(f"{BROWSER_NODE_URL}/api/status")
            r.raise_for_status()
            return r.json()
    except Exception:                                          # noqa: BLE001
        return {"browser": {"connected": False}, "offline": True}


async def _post(path: str, **kwargs) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=kwargs.pop("timeout", 60.0),
                                     trust_env=False) as c:
            r = await c.post(f"{BROWSER_NODE_URL}{path}", **kwargs)
            if r.status_code >= 500:
                r.raise_for_status()
            return r.json()
    except httpx.HTTPError as exc:
        logger.warning("browser-node call failed: %s", exc)
        raise BrowserNodeDown() from exc


async def _get(path: str) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=20.0, trust_env=False) as c:
            r = await c.get(f"{BROWSER_NODE_URL}{path}")
            r.raise_for_status()
            return r.json()
    except httpx.HTTPError as exc:
        raise BrowserNodeDown() from exc


# ─────────────────────────────────── single ───────────────────────────────────

async def run_single(user: Dict[str, Any], automation: Dict[str, Any],
                     inputs: Dict[str, Any], dry_run: bool) -> Dict[str, Any]:
    run_id = db.uid("run")
    db.x("INSERT INTO runs (id, org_id, automation_id, user_id, mode, source_name,"
         " dry_run, total, status, started_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
         (run_id, user["org_id"], automation["id"], user["id"], "single",
          "single record", int(dry_run), 1, "running", db.now()))

    result = await _post("/api/run", json={
        "recipe_id": automation["recipe_id"], "inputs": inputs, "dry_run": dry_run,
    }, timeout=SINGLE_RUN_TIMEOUT)

    ok = bool(result.get("ok"))
    evidence = (result.get("evidence") or [None])[-1]
    detail = result.get("message", "")
    if result.get("detail"):
        detail = f"{detail} — {result['detail']}"

    key = str(inputs.get(_key_field(automation), "record"))
    db.x("INSERT OR REPLACE INTO run_rows (run_id, row_key, idx, status, error, evidence)"
         " VALUES (?,?,?,?,?,?)",
         (run_id, key, 0, "submitted" if ok else "failed",
          None if ok else detail, evidence))
    db.x("UPDATE runs SET status='done', submitted=?, failed=?, finished_at=?"
         " WHERE id=?", (1 if ok else 0, 0 if ok else 1, db.now(), run_id))

    result["run_id"] = run_id
    return result


def _key_field(automation: Dict[str, Any]) -> str:
    try:
        fields = json.loads(automation.get("inputs_json") or "[]")
        return fields[0]["name"] if fields else "record"
    except (ValueError, KeyError, IndexError):
        return "record"


# ─────────────────────────────────── batch ────────────────────────────────────

def parse_csv(text: str) -> List[Dict[str, str]]:
    rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()}
            for r in csv.DictReader(io.StringIO(text))]
    if not rows:
        raise ValueError("That file has a header row but no data rows.")
    return rows


def check_columns(automation: Dict[str, Any], rows: List[Dict[str, str]]) -> None:
    """Catch a wrong file before anything is entered anywhere."""
    declared = [f["name"] for f in json.loads(automation.get("inputs_json") or "[]")
                if f.get("required", True)]
    missing = [c for c in declared if c not in (rows[0] if rows else {})]
    if missing:
        raise ValueError(
            f"That file is missing the column(s): {', '.join(missing)}. "
            f"This automation needs: {', '.join(declared)}.")


async def start_batch(user: Dict[str, Any], automation: Dict[str, Any],
                      csv_text: str, source_name: str, dry_run: bool) -> str:
    rows = parse_csv(csv_text)
    check_columns(automation, rows)

    payload = await _post("/mcp", json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "browser_recipe_run_batch", "arguments": {
            "recipe_id": automation["recipe_id"], "csv_text": csv_text,
            "dry_run": dry_run}},
    })
    if payload.get("error"):
        raise ValueError(payload["error"].get("message", "Could not start the run."))
    body = json.loads(payload["result"]["content"][0]["text"])
    batch_id = body["batch_id"]

    run_id = db.uid("run")
    db.x("INSERT INTO runs (id, org_id, automation_id, user_id, mode, batch_id,"
         " source_name, dry_run, total, status, started_at)"
         " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
         (run_id, user["org_id"], automation["id"], user["id"], "batch", batch_id,
          source_name, int(dry_run), len(rows), "running", db.now()))
    return run_id


async def sync_run(run_id: str) -> Dict[str, Any]:
    """Pull live state from browser-node into the platform's own tables.

    Safe to call repeatedly; it is how the run page polls. Once a run settles the
    mirrored copy is what history and analytics read, so browser-node can be
    restarted or its job db rotated without losing the record.
    """
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run:
        raise KeyError(run_id)
    if run["mode"] != "batch" or not run["batch_id"]:
        return run
    if run["status"] in ("done", "halted", "cancelled"):
        return run

    try:
        b = await _get(f"/api/batch/{run['batch_id']}")
    except BrowserNodeDown:
        return run

    db.xmany(
        "INSERT OR REPLACE INTO run_rows (run_id, row_key, idx, status, error, evidence)"
        " VALUES (?,?,?,?,?,?)",
        [(run_id, r["row_key"], r["idx"], r["status"], r.get("error"),
          r.get("evidence")) for r in b.get("rows", [])])

    settled = b["state"] in ("done", "halted", "cancelled")
    db.x("UPDATE runs SET submitted=?, failed=?, needs_review=?, status=?, finished_at=?"
         " WHERE id=?",
         (b.get("submitted", 0), b.get("failed", 0), b.get("needs_review", 0),
          b["state"], db.now() if settled else None, run_id))
    return db.q1("SELECT * FROM runs WHERE id=?", (run_id,))


async def resume_run(run_id: str) -> None:
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run or not run["batch_id"]:
        raise ValueError("This run cannot be resumed.")
    await _post(f"/api/batch/{run['batch_id']}/resume")
    db.x("UPDATE runs SET status='running', finished_at=NULL WHERE id=?", (run_id,))


def run_rows(run_id: str) -> List[Dict[str, Any]]:
    return db.q("SELECT * FROM run_rows WHERE run_id=? ORDER BY idx", (run_id,))

"""
RiskGPT Automations — schema and data access (REQ-20 §4).

SQLite because the platform is single-tenant-per-install and deployed inside the
customer's network. Every table carries org_id so a hosted multi-tenant build is a
migration, not a rewrite.

Two design rules worth keeping:
  * Published automation versions are IMMUTABLE — "which version entered that record
    in March?" must be answerable (REQ-20 §5).
  * audit is append-only. Nothing in the app ever UPDATEs or DELETEs from it.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# Overridable so the end-to-end suite can run against a throwaway database.
# Without this the suite only passes on a virgin install — registration is
# invite-only after the first account, so the second run finds the sign-up form
# gone and fails for a reason that has nothing to do with the code under test.
DB_PATH = Path(os.getenv("UNDERSTUDY_DB", "")) if os.getenv("UNDERSTUDY_DB") else (
    Path(__file__).resolve().parent.parent / "data" / "understudy.db")
_lock = threading.Lock()

CATEGORIES = ["Finance", "Procurement", "HR", "IT", "Compliance", "Sales"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS orgs (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',          -- owner | admin | member
    status TEXT NOT NULL DEFAULT 'active',        -- active | suspended
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    email TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    accepted_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS automations (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    name TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT 'deterministic',   -- deterministic | assisted
    category TEXT NOT NULL,
    target_system TEXT NOT NULL DEFAULT '',
    recipe_id TEXT,                               -- browser-node recipe, null when unbuilt
    inputs_json TEXT NOT NULL DEFAULT '[]',
    minutes_saved INTEGER NOT NULL DEFAULT 3,     -- manual minutes per record
    version INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'draft',          -- draft|in_review|published|deprecated
    created_by TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS grants (
    automation_id TEXT NOT NULL REFERENCES automations(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    can_run INTEGER NOT NULL DEFAULT 1,
    can_author INTEGER NOT NULL DEFAULT 0,
    can_approve INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (automation_id, user_id)
);

-- An approval request. Created when someone starts a real run of an automation
-- flagged as needing sign-off; the CSV rides along so the run can start the moment
-- an approver releases it, without the requester having to be present.
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    automation_id TEXT NOT NULL REFERENCES automations(id),
    requested_by TEXT NOT NULL REFERENCES users(id),
    decided_by TEXT,
    status TEXT NOT NULL DEFAULT 'pending',       -- pending | approved | declined
    source_name TEXT NOT NULL DEFAULT '',
    rows_count INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    run_id TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS favourites (
    user_id TEXT NOT NULL REFERENCES users(id),
    automation_id TEXT NOT NULL REFERENCES automations(id),
    PRIMARY KEY (user_id, automation_id)
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    automation_id TEXT NOT NULL REFERENCES automations(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    mode TEXT NOT NULL,                           -- single | batch
    batch_id TEXT,                                -- browser-node batch id
    source_name TEXT NOT NULL DEFAULT '',
    dry_run INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 1,
    submitted INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    needs_review INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',       -- running|done|halted|cancelled
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS run_rows (
    run_id TEXT NOT NULL REFERENCES runs(id),
    row_key TEXT NOT NULL,
    idx INTEGER NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    evidence TEXT,
    PRIMARY KEY (run_id, row_key)
);

-- A recording that has been stopped but not yet published. Kept in the database
-- rather than memory so a reviewer can close the tab, think, and come back.
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- A recurring run. The CSV is stored and RE-READ on every fire, and rows already
-- entered by this schedule are skipped — so "drop the latest export in this file"
-- becomes "enter only what is new", which is what these jobs actually are.
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    automation_id TEXT NOT NULL REFERENCES automations(id),
    created_by TEXT NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    cadence TEXT NOT NULL,                        -- daily | weekdays | weekly | monthly
    at_time TEXT NOT NULL DEFAULT '09:00',
    day_of_week INTEGER NOT NULL DEFAULT 0,       -- 0=Mon, for weekly
    day_of_month INTEGER NOT NULL DEFAULT 1,      -- for monthly
    source_name TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'idle',           -- idle | waiting_for_browser | running
    last_run_at TEXT,
    last_run_id TEXT,
    last_note TEXT NOT NULL DEFAULT '',
    next_due_at TEXT,
    created_at TEXT NOT NULL
);

-- Cross-run memory of what a schedule has already entered. Per-batch idempotency
-- cannot help here: each fire is a new batch, so without this a daily job would
-- re-enter yesterday's rows every morning.
CREATE TABLE IF NOT EXISTS schedule_keys (
    schedule_id TEXT NOT NULL REFERENCES schedules(id),
    row_key TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    PRIMARY KEY (schedule_id, row_key)
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT,
    user_id TEXT,
    actor TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

-- Every version of every automation, kept forever.
--
-- The catalogue row holds only what an automation looks like RIGHT NOW. That is
-- the wrong thing to keep alone: the question people actually ask is "what did
-- this do in March, when it entered those 400 rows?" — and until now the answer
-- was gone, because publishing overwrote the recipe file in place. The version
-- number was incremented while the thing it numbered was destroyed.
--
-- So the full recipe body is stored here, verbatim, on every publish. Rows in
-- this table are INSERT-only: never updated, never deleted, not even when the
-- automation is retired. It is the evidence trail behind every run that has ever
-- happened, and it is what makes an automation restorable after a bad change.
CREATE TABLE IF NOT EXISTS automation_versions (
    id TEXT PRIMARY KEY,
    automation_id TEXT NOT NULL REFERENCES automations(id),
    org_id TEXT NOT NULL REFERENCES orgs(id),
    version INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    target_system TEXT NOT NULL DEFAULT '',
    recipe_id TEXT,
    recipe_yaml TEXT NOT NULL DEFAULT '',         -- the whole recipe, as authored
    inputs_json TEXT NOT NULL DEFAULT '[]',
    minutes_saved INTEGER NOT NULL DEFAULT 3,
    source TEXT NOT NULL DEFAULT 'recording',     -- recording | yaml_upload | restore
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (automation_id, version)
);

CREATE INDEX IF NOT EXISTS ix_versions_auto
    ON automation_versions(automation_id, version DESC);

CREATE INDEX IF NOT EXISTS ix_runs_org   ON runs(org_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_runs_auto  ON runs(automation_id, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_audit_org  ON audit(org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_auto_org   ON automations(org_id, category);
"""


# Columns added after the first release. CREATE TABLE IF NOT EXISTS won't add them
# to an existing database, so they are applied explicitly and idempotently.
MIGRATIONS = [
    ("automations", "requires_approval", "INTEGER NOT NULL DEFAULT 0"),
    ("run_rows", "resolution", "TEXT"),
    # Retiring an automation is a state change, not a deletion — the runs that
    # already happened still point at it and still have to be explainable.
    ("automations", "retired_at", "TEXT"),
    ("automations", "retired_by", "TEXT"),
    ("automations", "retired_reason", "TEXT NOT NULL DEFAULT ''"),
    # A sample file supplied by whoever built the automation. We can generate one
    # from the declared inputs, but a generated file has example values, not
    # REAL-shaped ones — and the first thing a new user does is download it and
    # run it. The author knows what a valid row looks like; nobody else does.
    ("automations", "sample_csv", "TEXT NOT NULL DEFAULT ''"),
]


def init_db() -> None:
    with _lock, connect() as conn:
        conn.executescript(SCHEMA)
        for table, column, decl in MIGRATIONS:
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# ────────────────────────────────── helpers ───────────────────────────────────

def q(sql: str, args: tuple = ()) -> List[Dict[str, Any]]:
    with _lock, connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def q1(sql: str, args: tuple = ()) -> Optional[Dict[str, Any]]:
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: tuple = ()) -> None:
    with _lock, connect() as conn:
        conn.execute(sql, args)


def xmany(sql: str, rows: List[tuple]) -> None:
    with _lock, connect() as conn:
        conn.executemany(sql, rows)


def audit(org_id: Optional[str], user: Optional[Dict[str, Any]], action: str,
          target: str = "", detail: str = "", ip: str = "") -> None:
    """Append-only. Never updated, never deleted — see module docstring."""
    x("INSERT INTO audit (org_id, user_id, actor, action, target, detail, ip, created_at)"
      " VALUES (?,?,?,?,?,?,?,?)",
      (org_id, (user or {}).get("id"), (user or {}).get("email", "system"),
       action, target, detail, ip, now()))


# ─────────────────────────────── seed catalogue ───────────────────────────────

# What a NEW org starts with. Deliberately two entries, not thirty.
#
# There used to be a 29-entry catalogue here to prove the UI holds up at scale.
# That is a fine thing to demonstrate and a terrible thing to hand a customer:
# they sign in and find twenty-seven automations that do not exist, which reads
# as a broken product rather than a roadmap. The long list is still available —
# set UNDERSTUDY_DEMO_CATALOGUE=1 — but it is opt-in now.
CORE_AUTOMATIONS = [
    ("Create invoice", "Finance", "Acme Billing",
     "Raise a new invoice from a spreadsheet of billing lines.", 4,
     "acme_create_invoice", "published"),
    ("Record supplier payment", "Finance", "Acme Billing",
     "Mark supplier invoices as paid and attach the remittance reference.", 3,
     None, "draft"),
]

# Opt-in only. Proves the catalogue, search and category filters work at volume.
DEMO_CATALOGUE = [
    # (name, category, target, summary, minutes_saved, recipe_id|None, state)
    ("Month-end journal upload", "Finance", "NetSuite",
     "Post month-end journals from the close checklist workbook.", 6, None, "draft"),
    ("Expense report approval", "Finance", "Concur",
     "Approve expense reports under the auto-approve threshold.", 2, None, "draft"),
    ("Customer credit limit update", "Finance", "Acme Billing",
     "Apply revised credit limits after the quarterly review.", 3, None, "draft"),
    ("Bank reconciliation flags", "Finance", "NetSuite",
     "Flag unmatched bank lines for the treasury team.", 5, None, "draft"),

    ("Raise purchase order", "Procurement", "Coupa",
     "Create purchase orders from an approved requisition export.", 5, None, "draft"),
    ("Supplier onboarding", "Procurement", "Coupa",
     "Register new suppliers and attach compliance documents.", 12, None, "draft"),
    ("Contract renewal reminder", "Procurement", "Ariba",
     "Log renewal tasks for contracts expiring in 90 days.", 4, None, "draft"),
    ("Update supplier bank details", "Procurement", "Coupa",
     "Apply verified bank detail changes with dual approval.", 6, None, "draft"),
    ("Goods receipt entry", "Procurement", "SAP",
     "Enter goods receipts from the warehouse scan export.", 3, None, "draft"),

    ("New starter setup", "HR", "Workday",
     "Create employee records for new joiners from the offer tracker.", 15, None, "draft"),
    ("Leaver offboarding", "HR", "Workday",
     "Close records and trigger access revocation for leavers.", 10, None, "draft"),
    ("Payroll change upload", "HR", "ADP",
     "Apply approved salary and allowance changes.", 8, None, "draft"),
    ("Training compliance chase", "HR", "Cornerstone",
     "Assign overdue mandatory training and notify managers.", 3, None, "draft"),
    ("Org chart reassignment", "HR", "Workday",
     "Move reports to a new manager after a reorg.", 4, None, "draft"),

    ("User account provisioning", "IT", "Active Directory",
     "Create accounts and assign groups from the joiner list.", 9, None, "draft"),
    ("Licence reclaim", "IT", "Microsoft 365",
     "Remove licences from dormant accounts.", 4, None, "draft"),
    ("Ticket triage and routing", "IT", "ServiceNow",
     "Categorise and route inbound tickets by keyword rules.", 2, None, "draft"),
    ("Asset register update", "IT", "ServiceNow",
     "Update the asset register from procurement receipts.", 5, None, "draft"),
    ("Access recertification", "IT", "Okta",
     "Record quarterly access review decisions.", 7, None, "draft"),

    ("KYC record refresh", "Compliance", "Fenergo",
     "Refresh counterparty KYC records due for periodic review.", 18, None, "draft"),
    ("Regulatory filing upload", "Compliance", "Regulatory Portal",
     "Upload periodic returns and capture the receipt number.", 20, None, "draft"),
    ("Sanctions screening log", "Compliance", "World-Check",
     "Log screening outcomes against new counterparties.", 6, None, "draft"),
    ("Policy attestation chase", "Compliance", "Confluence",
     "Record attestations and chase outstanding staff.", 3, None, "draft"),

    ("Lead import and assignment", "Sales", "Salesforce",
     "Import event leads and assign by territory rules.", 3, None, "draft"),
    ("Opportunity stage hygiene", "Sales", "Salesforce",
     "Close out stale opportunities per the hygiene policy.", 2, None, "draft"),
    ("Quote generation", "Sales", "Salesforce CPQ",
     "Build quotes from the approved pricing sheet.", 8, None, "draft"),
    ("Renewal task creation", "Sales", "Salesforce",
     "Create renewal tasks 120 days before contract end.", 3, None, "draft"),
]


def seed_automations(org_id: str, created_by: str) -> int:
    """Idempotent — only seeds when the org has no automations yet."""
    existing = q1("SELECT COUNT(*) AS n FROM automations WHERE org_id=?", (org_id,))
    if existing and existing["n"]:
        return 0

    inputs_for_invoice = json.dumps([
        {"name": "invoice_ref", "label": "Invoice reference", "required": True,
         "example": "INV-1001", "note": "Must be unique."},
        {"name": "customer_id", "label": "Customer", "required": True, "example": "CUS-1001"},
        {"name": "amount", "label": "Amount", "required": True, "example": "1500.00"},
        {"name": "currency", "label": "Currency", "required": True, "example": "USD"},
        {"name": "due_date", "label": "Due date", "required": True, "example": "2026-09-30"},
    ])

    inputs_for_payment = json.dumps([
        {"name": "supplier_invoice_reference", "label": "Supplier invoice reference",
         "required": True, "example": "SUP-4401", "note": "Identifies the record."},
        {"name": "remittance_reference", "label": "Remittance reference",
         "required": True, "example": "REM-4401"},
        {"name": "payment_method", "label": "Payment method", "required": True,
         "example": "BACS", "note": "BACS, SWIFT or CHEQUE."},
        {"name": "amount_paid", "label": "Amount paid", "required": True,
         "example": "1250.00"},
        {"name": "payment_date", "label": "Payment date", "required": True,
         "example": "2026-09-01"},
    ])
    inputs_by_recipe = {
        "acme_create_invoice": inputs_for_invoice,
        "record_supplier_payment": inputs_for_payment,
    }

    catalogue = list(CORE_AUTOMATIONS)
    if os.getenv("UNDERSTUDY_DEMO_CATALOGUE") == "1":
        catalogue += DEMO_CATALOGUE

    rows = []
    for name, cat, target, summary, mins, recipe, state in catalogue:
        rows.append((
            uid("aut"), org_id, name, summary, "", "deterministic", cat, target,
            recipe, inputs_by_recipe.get(recipe, "[]"), mins, 1, state,
            created_by, now(),
        ))
    xmany(
        "INSERT INTO automations (id, org_id, name, summary, description, type, category,"
        " target_system, recipe_id, inputs_json, minutes_saved, version, state, created_by,"
        " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)

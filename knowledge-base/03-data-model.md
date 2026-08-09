# 3 — Data model

Two databases. Both SQLite in WAL mode today; the platform one is written to be
lifted to Postgres unchanged (see [Operations](09-operations.md)).

- `platform/data/understudy.db` — the org's record: who, what, when, and proof.
- `browser-node/data/jobs.db` — one machine's in-flight batch state.

Schema and migrations live in `platform/app/db.py`. `DB_PATH` honours the
`UNDERSTUDY_DB` environment variable so tests run against a throwaway file.

## Platform tables

```mermaid
erDiagram
    orgs ||--o{ users : has
    orgs ||--o{ automations : owns
    automations ||--o{ automation_versions : "every version, forever"
    automations ||--o{ runs : "executed as"
    automations ||--o{ grants : "access via"
    automations ||--o{ schedules : "fires"
    users ||--o{ runs : starts
    users ||--o{ grants : receives
    runs ||--o{ run_rows : "one per record"
    schedules ||--o{ schedule_keys : "already entered"
    orgs ||--o{ audit : "append-only"
```

| Table | Holds | Notes |
|---|---|---|
| `orgs` | Tenants | |
| `users` | People | PBKDF2-SHA256, 240k iterations |
| `invites` | Pending registrations | Registration is invite-only after the first account |
| `sessions` | Signed-in sessions | Cookie-backed |
| `automations` | The catalogue — **current** shape only | `state`: draft / in_review / published / deprecated / **retired**. `sample_csv` holds the author's own example file |
| `automation_versions` | **Every version ever published** | INSERT-only. The full recipe YAML |
| `grants` | Per-automation permissions | Three separate verbs: run / author / approve |
| `approvals` | Sign-off requests | Carries the CSV so a run can start the moment it is released |
| `favourites` | Per-user pins | |
| `runs` | One execution | totals: submitted / failed / needs_review |
| `run_rows` | **One row per record** | `status`, `error`, `evidence`, `resolution` |
| `schedules` | Recurring runs | Re-reads its source file on every fire |
| `schedule_keys` | Cross-run memory | Stops a daily job re-entering yesterday's rows |
| `audit` | Append-only trail | Never updated, never deleted |

### `automation_versions` — the point of the whole thing

The catalogue row holds only what an automation looks like **right now**. That is
the wrong thing to keep alone, because the question people actually ask is *"what
did this do in March, when it entered those 400 rows?"*

Before this table existed, the answer was gone: publishing incremented `version`
while overwriting the recipe file in place. A version number that increments
while the thing it numbers is destroyed is worse than no versioning — it looks
like a record.

```sql
CREATE TABLE automation_versions (
    id TEXT PRIMARY KEY,
    automation_id TEXT NOT NULL,
    org_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    name TEXT, summary TEXT, category TEXT, target_system TEXT,
    recipe_id TEXT,
    recipe_yaml TEXT NOT NULL,       -- the whole recipe, as authored
    inputs_json TEXT NOT NULL DEFAULT '[]',
    minutes_saved INTEGER,
    source TEXT NOT NULL,            -- recording | yaml_upload | restore | seed
    note TEXT, created_by TEXT, created_at TEXT NOT NULL,
    UNIQUE (automation_id, version)
);
```

Rules, enforced in `platform/app/versions.py`:

- `record()` is **INSERT-only**. There is deliberately no update and no delete.
- The recipe is stored as **YAML text**, not a pointer to a file. Files get
  overwritten; this does not.
- Rows survive retirement. Retiring an automation changes a state; it destroys
  nothing.

## Retention — what "delete" means here

Nothing is hard-deleted. `POST /automations/{id}/retire` sets
`state='retired'` plus `retired_at`, `retired_by`, `retired_reason`.

A retired automation:

- disappears from the catalogue and from listings (`_visible_query` excludes it),
- **cannot be run** — both run routes refuse it with an explanation,
- stays reachable by direct link, so its history stays readable,
- keeps every version, downloadable as YAML,
- can be restored (`/restore`), which is itself audited.

The runs that already happened still point at it and still have to be
explainable. That is the whole reason deletion is not offered.

## `run_rows` — why per-row and not per-run

A batch is not atomic and pretending otherwise loses information. Each row
carries its own status, its own error, and its own screenshot. When someone asks
"which fourteen of the four hundred failed, and why?", the answer is a query, not
an investigation.

`status` moves: `pending → in_flight → submitted | failed | needs_review`.

`in_flight` is written **before** the submit. A row found in `in_flight` at
startup is promoted to `needs_review` — never retried automatically.

## browser-node tables

| Table | Holds |
|---|---|
| `batches` | One dispatched batch |
| `batch_rows` | Per-row claim state and result — the idempotency ledger |

Plus `credentials.json`: encrypted with a key derived from a per-install random
secret in `data/.credkey` (mode 0600). See [Security](07-security-and-credentials.md).

## Adding a column

`CREATE TABLE IF NOT EXISTS` will not alter an existing table, so new columns go
in the `MIGRATIONS` list in `db.py` and are applied idempotently at startup:

```python
MIGRATIONS = [
    ("automations", "requires_approval", "INTEGER NOT NULL DEFAULT 0"),
    ("run_rows",    "resolution",        "TEXT"),
    ("automations", "retired_at",        "TEXT"),
    ("automations", "retired_by",        "TEXT"),
    ("automations", "retired_reason",    "TEXT NOT NULL DEFAULT ''"),
    ("automations", "sample_csv",        "TEXT NOT NULL DEFAULT ''"),
]
```

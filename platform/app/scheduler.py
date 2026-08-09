"""
Scheduled runs (REQ-20 Sprint 4).

The obvious way to do unattended automation is to run the browser on a server —
which is exactly what every competitor does, and exactly what forces them to hold
customer credentials. We are not doing that.

Instead a schedule fires against **a browser that is already signed in**. If that
browser is open, it runs. If it isn't, the schedule waits and says so, and runs as
soon as one is available. For a customer who genuinely needs 3am processing, the
answer is a shared runner: an always-on machine their IT owns, signed in once,
running browser-node. Still their browser, their login, no vault in our product.

Two behaviours make this useful rather than merely periodic:

  * the CSV is RE-READ on every fire, so replacing the file with a fresh export is
    the whole workflow
  * rows this schedule has already entered are skipped, so a daily job enters only
    what is new — per-batch idempotency cannot do this, because every fire is a
    different batch
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import db, runs

logger = logging.getLogger("understudy.scheduler")

TICK_SECONDS = 30
CADENCES = ["daily", "weekdays", "weekly", "monthly"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
            "Saturday", "Sunday"]


def _local_now() -> datetime:
    """Schedules are expressed in the operator's own working day, so local time is
    the honest clock here — not UTC."""
    return datetime.now()


def compute_next_due(cadence: str, at_time: str, day_of_week: int, day_of_month: int,
                     after: Optional[datetime] = None) -> datetime:
    after = after or _local_now()
    try:
        hh, mm = (int(x) for x in at_time.split(":"))
    except ValueError:
        hh, mm = 9, 0

    candidate = after.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if candidate <= after:
        candidate += timedelta(days=1)

    for _ in range(400):                       # generous, terminates on any calendar
        if cadence == "daily":
            return candidate
        if cadence == "weekdays" and candidate.weekday() < 5:
            return candidate
        if cadence == "weekly" and candidate.weekday() == day_of_week:
            return candidate
        if cadence == "monthly" and candidate.day == day_of_month:
            return candidate
        candidate += timedelta(days=1)
    return candidate


def describe(sched: Dict[str, Any]) -> str:
    t = sched["at_time"]
    if sched["cadence"] == "daily":
        return f"Every day at {t}"
    if sched["cadence"] == "weekdays":
        return f"Every weekday at {t}"
    if sched["cadence"] == "weekly":
        return f"Every {WEEKDAYS[sched['day_of_week'] % 7]} at {t}"
    return f"On day {sched['day_of_month']} of each month at {t}"


def reschedule(schedule_id: str) -> None:
    s = db.q1("SELECT * FROM schedules WHERE id=?", (schedule_id,))
    if not s:
        return
    nxt = compute_next_due(s["cadence"], s["at_time"], s["day_of_week"],
                           s["day_of_month"])
    db.x("UPDATE schedules SET next_due_at=? WHERE id=?",
         (nxt.isoformat(timespec="seconds"), schedule_id))


def new_rows(schedule_id: str, rows: List[Dict[str, str]], key: str
             ) -> Tuple[List[Dict[str, str]], int]:
    """Drop rows this schedule has already entered. Returns (fresh, skipped)."""
    seen = {r["row_key"] for r in
            db.q("SELECT row_key FROM schedule_keys WHERE schedule_id=?", (schedule_id,))}
    fresh = [r for r in rows if str(r.get(key, "")).strip() not in seen]
    return fresh, len(rows) - len(fresh)


def remember_submitted(schedule_id: str, run_id: str) -> None:
    """Record what actually went in, once a run has settled.

    Only `submitted` rows are remembered. A failed row must be retried by the next
    fire, and a needs-review row must be decided by a person — recording either as
    done would quietly lose work.
    """
    rows = db.q("SELECT row_key FROM run_rows WHERE run_id=? AND status='submitted'",
                (run_id,))
    if rows:
        db.xmany("INSERT OR IGNORE INTO schedule_keys (schedule_id, row_key, submitted_at)"
                 " VALUES (?,?,?)",
                 [(schedule_id, r["row_key"], db.now()) for r in rows])


async def settle(schedule_id: str) -> None:
    """Bring one schedule's previous run up to date and record what it entered.

    Called before every fire, not just on the tick. Without this, two fires in quick
    succession both see an empty key set and both enter the same rows — which is
    precisely the duplicate this feature exists to prevent.
    """
    s = db.q1("SELECT * FROM schedules WHERE id=?", (schedule_id,))
    if not s or not s["last_run_id"]:
        return
    try:
        run = await runs.sync_run(s["last_run_id"])
    except KeyError:
        return
    if run["status"] in ("done", "halted", "cancelled"):
        remember_submitted(schedule_id, s["last_run_id"])
        if s["state"] == "running":
            db.x("UPDATE schedules SET state='idle', last_note=? WHERE id=?",
                 (f"Entered {run['submitted']} of {run['total']}"
                  + (f", {run['failed']} failed" if run["failed"] else ""), schedule_id))


async def fire(sched: Dict[str, Any], manual: bool = False) -> Dict[str, Any]:
    """Run one schedule now. Returns {note, run_id} — run_id is None when nothing ran."""
    automation = db.q1("SELECT * FROM automations WHERE id=?", (sched["automation_id"],))
    user = db.q1("SELECT * FROM users WHERE id=?", (sched["created_by"],))
    if not automation or not user or not automation["recipe_id"]:
        return {"note": "That automation is no longer runnable.", "run_id": None}

    # Settle first, then check: a schedule must never overlap itself, or the second
    # fire re-enters rows the first one is still working through.
    await settle(sched["id"])
    current = db.q1("SELECT * FROM schedules WHERE id=?", (sched["id"],)) or sched
    if current["state"] == "running":
        return {"note": "That schedule is still running from last time.",
                "run_id": current["last_run_id"]}
    sched = current

    status = await runs.node_status()
    if not status.get("browser", {}).get("connected"):
        db.x("UPDATE schedules SET state='waiting_for_browser', last_note=? WHERE id=?",
             ("Waiting for a Data Entry Browser to be open.", sched["id"]))
        return {"note": "Waiting for a Data Entry Browser to be open.", "run_id": None}

    try:
        rows = runs.parse_csv(sched["payload"])
        runs.check_columns(automation, rows)
    except ValueError as exc:
        db.x("UPDATE schedules SET state='idle', last_note=? WHERE id=?",
             (str(exc), sched["id"]))
        return {"note": str(exc), "run_id": None}

    recipe_key = (runs._key_field(automation))
    fresh, skipped = new_rows(sched["id"], rows, recipe_key)
    if not fresh:
        db.x("UPDATE schedules SET state='idle', last_run_at=?, last_note=? WHERE id=?",
             (db.now(), f"Nothing new — all {len(rows)} row(s) already entered.",
              sched["id"]))
        reschedule(sched["id"])
        return {"note": f"Nothing new to enter — all {len(rows)} row(s) already done.",
                "run_id": None}

    header = ",".join(fresh[0].keys())
    csv_text = "\n".join([header] + [",".join(str(r.get(c, "")) for c in fresh[0])
                                     for r in fresh])
    try:
        run_id = await runs.start_batch(user, automation, csv_text,
                                        sched["source_name"], False)
    except (runs.BrowserNodeDown, ValueError) as exc:
        note = getattr(exc, "message", str(exc))
        db.x("UPDATE schedules SET state='waiting_for_browser', last_note=? WHERE id=?",
             (note, sched["id"]))
        return {"note": note, "run_id": None}

    note = f"Started {len(fresh)} new row(s)"
    if skipped:
        note += f", skipped {skipped} already entered"
    db.x("UPDATE schedules SET state='running', last_run_at=?, last_run_id=?,"
         " last_note=? WHERE id=?", (db.now(), run_id, note, sched["id"]))
    reschedule(sched["id"])
    db.audit(sched["org_id"], user,
             "schedule.fired_manually" if manual else "schedule.fired",
             sched["name"], note)
    return {"note": note, "run_id": run_id}


async def _settle_running() -> None:
    for s in db.q("SELECT id FROM schedules WHERE state='running'"
                  " AND last_run_id IS NOT NULL"):
        await settle(s["id"])


async def tick() -> None:
    await _settle_running()
    now = _local_now().isoformat(timespec="seconds")
    due = db.q("SELECT * FROM schedules WHERE enabled=1 AND state!='running'"
               " AND next_due_at IS NOT NULL AND next_due_at<=?", (now,))
    for s in due:
        outcome = await fire(s)
        logger.info("schedule %s: %s", s["name"], outcome["note"])


async def loop() -> None:
    """Background ticker. Deliberately dumb and idempotent — a missed tick just means
    the run happens on the next one, which is the right failure mode for a job that
    is defined as 'enter whatever is new'."""
    while True:
        try:
            await tick()
        except Exception:                                       # noqa: BLE001
            logger.exception("scheduler tick failed")
        await asyncio.sleep(TICK_SECONDS)

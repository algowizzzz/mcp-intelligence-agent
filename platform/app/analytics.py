"""
Insights (REQ-20 §6).

Two headline numbers only: records processed and time saved. Those are what get a
budget renewed. Everything else here earns its place by being actionable:

  * success-rate trend per automation — a falling line means a vendor changed their
    UI and that recipe is rotting. This is the early-warning system.
  * failure reasons GROUPED — "customer not found, 43%" tells someone to fix master
    data. A list of 200 individual errors tells them nothing.
  * needs-review queue — rows that died mid-submit. Someone must work this daily;
    it is a safety control, not a report.

Run counts and by-weekday volume are deliberately demoted to a small utilisation
panel. They look like insight and aren't.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from . import db

_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_NUMBERS = re.compile(r"\b[\w-]*\d[\w-]*\b")


def normalise_reason(error: str) -> str:
    """Collapse a specific failure into a class of failure.

    "Invoice reference already exists: INV-2001" and "...: INV-3007" are the same
    problem and must land in the same bucket, or grouping is pointless.
    """
    if not error:
        return "Unknown"
    text = error.split(" — ")[0].strip()
    text = _QUOTED.sub("'…'", text)
    text = _NUMBERS.sub("…", text)
    text = re.sub(r"\s+", " ", text).strip(" .:")
    return (text[:110] + "…") if len(text) > 110 else text or "Unknown"


def _scope(category: str = "", automation_id: str = "") -> tuple:
    """A category/automation filter as a SQL fragment plus its arguments.

    Shared by every figure on the dashboard so a filter cannot apply to the chart
    but not the headline — two numbers on one screen that disagree are worse than
    no numbers at all.
    """
    sql, args = "", ()
    if category:
        sql += " AND a.category=?"
        args = args + (category,)
    if automation_id:
        sql += " AND a.id=?"
        args = args + (automation_id,)
    return sql, args


def overview(org_id: str, days: int = 30, category: str = "",
             automation_id: str = "") -> Dict[str, Any]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="seconds")
    scope, scope_args = _scope(category, automation_id)

    totals = db.q1(
        "SELECT COUNT(*) AS runs, COALESCE(SUM(r.submitted),0) AS submitted,"
        " COALESCE(SUM(r.failed),0) AS failed,"
        " COALESCE(SUM(r.needs_review),0) AS needs_review"
        " FROM runs r JOIN automations a ON a.id = r.automation_id"
        " WHERE r.org_id=? AND r.started_at>=? AND r.dry_run=0" + scope,
        (org_id, since) + scope_args) or {}

    submitted = totals.get("submitted", 0) or 0
    failed = totals.get("failed", 0) or 0
    attempted = submitted + failed

    minutes = db.q1(
        "SELECT COALESCE(SUM(r.submitted * a.minutes_saved),0) AS m FROM runs r"
        " JOIN automations a ON a.id = r.automation_id"
        " WHERE r.org_id=? AND r.started_at>=? AND r.dry_run=0" + scope,
        (org_id, since) + scope_args) or {}
    minutes_saved = minutes.get("m", 0) or 0

    return {
        "days": days,
        "runs": totals.get("runs", 0) or 0,
        "records_processed": submitted,
        "failed": failed,
        "needs_review": totals.get("needs_review", 0) or 0,
        "success_rate": round(100 * submitted / attempted) if attempted else None,
        "hours_saved": round(minutes_saved / 60, 1),
        "minutes_saved": minutes_saved,
    }


def per_automation(org_id: str, days: int = 30, category: str = "",
                   automation_id: str = "") -> List[Dict[str, Any]]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="seconds")
    scope, scope_args = _scope(category, automation_id)
    rows = db.q(
        "SELECT a.id, a.name, a.category, a.state, a.minutes_saved,"
        " COUNT(r.id) AS runs, COALESCE(SUM(r.submitted),0) AS submitted,"
        " COALESCE(SUM(r.failed),0) AS failed, MAX(r.started_at) AS last_run"
        " FROM automations a LEFT JOIN runs r"
        "   ON r.automation_id = a.id AND r.started_at>=? AND r.dry_run=0"
        " WHERE a.org_id=?" + scope + " GROUP BY a.id ORDER BY submitted DESC, a.name",
        (since, org_id) + scope_args)
    for r in rows:
        attempted = (r["submitted"] or 0) + (r["failed"] or 0)
        r["success_rate"] = round(100 * r["submitted"] / attempted) if attempted else None
        r["minutes_total"] = (r["submitted"] or 0) * (r["minutes_saved"] or 0)
    return rows


def failure_reasons(org_id: str, days: int = 30, limit: int = 8, category: str = "",
                    automation_id: str = "") -> List[Dict[str, Any]]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="seconds")
    scope, scope_args = _scope(category, automation_id)
    rows = db.q(
        "SELECT rr.error, a.name AS automation FROM run_rows rr"
        " JOIN runs r ON r.id = rr.run_id JOIN automations a ON a.id = r.automation_id"
        " WHERE r.org_id=? AND r.started_at>=? AND rr.status IN ('failed','needs_review')"
        "   AND rr.error IS NOT NULL" + scope, (org_id, since) + scope_args)
    counter: Counter = Counter()
    examples: Dict[str, str] = {}
    for r in rows:
        reason = normalise_reason(r["error"])
        counter[reason] += 1
        examples.setdefault(reason, r["automation"])
    total = sum(counter.values())
    return [
        {"reason": reason, "count": n,
         "pct": round(100 * n / total) if total else 0,
         "automation": examples.get(reason, "")}
        for reason, n in counter.most_common(limit)
    ]


def needs_review(org_id: str, limit: int = 25) -> List[Dict[str, Any]]:
    return db.q(
        "SELECT rr.row_key, rr.error, rr.evidence, r.id AS run_id, r.started_at,"
        " a.name AS automation FROM run_rows rr"
        " JOIN runs r ON r.id = rr.run_id JOIN automations a ON a.id = r.automation_id"
        " WHERE r.org_id=? AND rr.status='needs_review'"
        " ORDER BY r.started_at DESC LIMIT ?", (org_id, limit))


def utilisation(org_id: str, days: int = 28, category: str = "",
                automation_id: str = "") -> Dict[str, Any]:
    """Volume by weekday and by day. Useful for capacity questions; not a headline.

    Takes the same filter as everything else on the page. A panel that quietly
    stays org-wide while the headline above it is filtered invites exactly the
    wrong conclusion — "Finance ran nothing, yet Wednesdays are busy?"
    """
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="seconds")
    scope, scope_args = _scope(category, automation_id)
    rows = db.q("SELECT r.started_at, r.submitted FROM runs r"
                " JOIN automations a ON a.id = r.automation_id"
                " WHERE r.org_id=? AND r.started_at>=? AND r.dry_run=0" + scope,
                (org_id, since) + scope_args)

    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    by_weekday = {n: 0 for n in names}
    by_day: Dict[str, int] = {}
    for r in rows:
        try:
            dt = datetime.fromisoformat(r["started_at"])
        except ValueError:
            continue
        by_weekday[names[dt.weekday()]] += r["submitted"] or 0
        by_day[dt.date().isoformat()] = by_day.get(dt.date().isoformat(), 0) + (
            r["submitted"] or 0)

    today = datetime.now(timezone.utc).date()
    series = [{"date": (today - timedelta(days=i)).isoformat(),
               "value": by_day.get((today - timedelta(days=i)).isoformat(), 0)}
              for i in range(days - 1, -1, -1)]

    peak = max(by_weekday.values()) or 1
    return {
        "by_weekday": [{"day": n, "value": by_weekday[n],
                        "pct": round(100 * by_weekday[n] / peak)} for n in names],
        "series": series,
        "series_max": max([s["value"] for s in series] + [1]),
    }

"""
Assistant loop test — the mechanics, without a model.

There is no API key on this machine, so the real planner cannot be exercised.
What CAN be tested is everything around it: snapshotting a page into refs,
resolving a ref back to an element, executing an action, feeding failures back,
and honouring the step limit. Those are where the bugs live; the model call is a
single well-typed request.

The planner here picks refs by matching the element's visible name — the same
information the model gets, chosen the same way, minus the intelligence.

Run:  .venv/bin/python tests/assistant_loop.py
"""
from __future__ import annotations

import asyncio, random, string, sys
from pathlib import Path

import httpx
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.assistant import ScriptedPlanner, run_task, planner_available
from app.runner import BrowserPool

ACME = "http://127.0.0.1:8900"
results = []


def record(tid, ok, note=""):
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"  {tid:8} {'PASS' if ok else 'FAIL'}  {note}")


class NamePlanner:
    """Picks refs by matching the element's visible name — mirrors how the model
    chooses, so ref resolution is genuinely exercised."""

    def __init__(self, plan):
        self.plan = list(plan)
        self.seen_snapshots = 0

    async def next_action(self, goal, snapshot, history):
        self.seen_snapshots += 1
        if not self.plan:
            return {"action": "done", "note": "plan complete"}
        want_name, act = self.plan[0]
        for el in snapshot["elements"]:
            if want_name.lower() in (el["name"] or "").lower():
                self.plan.pop(0)
                return {**act, "ref": el["ref"], "note": f"matched “{el['name']}”"}
        return {"action": "stuck",
                "note": f"no element named {want_name!r} on {snapshot['url']}"}


async def payments_count():
    async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
        return (await c.get(f"{ACME}/api/payment-records")).json()["count"]


async def ensure_signed_in(ctx) -> None:
    """Sign in to the demo system if the shared browser is not already.

    These tests used to rely on a session that merely happened to be there from
    earlier work — so the day something cleared cookies, six of them failed with
    "3 interactive elements found" and pointed at the snapshot code rather than at
    a login page. A suite should establish the state it depends on.
    """
    page = await ctx.new_page()
    try:
        await page.goto(f"{ACME}/payments/new", wait_until="networkidle")
        if "/login" not in page.url:
            return
        await page.fill("input[name=username]", "demo")
        await page.fill("input[name=password]", "demo123")
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
    finally:
        await page.close()


async def main() -> int:
    tag = "".join(random.choices(string.ascii_uppercase, k=4))
    pool = BrowserPool("http://127.0.0.1:9222")

    print("\nPlanner availability")
    ok, reason = planner_available()
    record("A-00", True, f"real planner available: {ok}" + (f" — {reason}" if reason else ""))

    print("\nSnapshot")
    ctx = await pool.context()
    await ensure_signed_in(ctx)
    page = await ctx.new_page()
    await page.goto(f"{ACME}/payments/new", wait_until="networkidle")
    from app.assistant import SNAPSHOT_JS
    snap = await page.evaluate(SNAPSHOT_JS, {"off": 0, "pass": "t"})
    await page.close()
    names = [e["name"] for e in snap["elements"]]
    record("A-01", len(snap["elements"]) >= 5,
           f"{len(snap['elements'])} interactive elements found")
    record("A-02", all(isinstance(e["ref"], int) for e in snap["elements"]),
           "every element carries a numeric ref")
    record("A-03", any("Supplier" in n for n in names) and any("method" in n.lower() for n in names),
           "fields identified by their visible names")
    record("A-04", any(e.get("options") for e in snap["elements"]),
           "dropdown options captured")

    print("\nLoop — driving a real form one action at a time")
    before = await payments_count()
    plan = [
        ("Supplier invoice reference", {"action": "type", "text": f"SUP-AI-{tag}"}),
        ("Remittance reference",       {"action": "type", "text": f"REM-AI-{tag}"}),
        ("Amount paid",                {"action": "type", "text": "432.00"}),
        ("Payment method",             {"action": "select", "value": "BACS"}),
        ("Payment date",               {"action": "type", "text": "2026-10-30"}),
        ("Record payment",             {"action": "click"}),
    ]
    steps = []
    out = await run_task(pool, "Record a supplier payment", f"{ACME}/payments/new",
                         NamePlanner(plan), max_steps=12, on_step=steps.append)
    for s in steps:
        print(f"      {s['step']}. {s['action']:7} {s.get('result', s.get('note',''))}")
    record("A-05", out["status"] in ("done", "step_limit") and len(steps) >= 6,
           f"{out['status']} after {out['steps']} step(s)")
    # Poll rather than read once: the browser's own submit is asynchronous, so a
    # single immediate read races the network even when the loop is correct.
    after = before
    for _ in range(15):
        after = await payments_count()
        if after > before:
            break
        await asyncio.sleep(0.4)
    record("A-06", after == before + 1, f"record entered ({before} -> {after})")

    print("\nReading detail on demand")
    from app.assistant import READ_JS
    ctx2 = await pool.context()
    page = await ctx2.new_page()
    await page.goto(f"{ACME}/invoices", wait_until="networkidle")
    found = await page.evaluate(READ_JS, None)
    table = (found.get("tables") or [{}])[0]
    record("A-11", bool(table.get("headers")) and bool(table.get("rows")),
           f"a table comes back structured: {len(table.get('headers', []))} columns, "
           f"{len(table.get('rows', []))} rows")
    # The prose copy of a grid is the same content unusably flattened; sending
    # both filled the budget twice and truncated the useful half.
    record("A-12", len(found.get("text", "")) <= 800,
           f"prose is trimmed when a table is present ({len(found.get('text',''))} chars)")
    # A cap that looks like the whole truth makes a model state a wrong total
    # with complete confidence.
    record("A-13", table.get("total", 0) >= len(table.get("rows", [])),
           f"the real row count is reported ({table.get('total')}) not just what fits")
    await page.close()

    print("\nRecovery and limits")
    bad = ScriptedPlanner([{"action": "click", "ref": 999, "note": "deliberately wrong ref"},
                           {"action": "done", "note": "checked recovery"}])
    out2 = await run_task(pool, "test recovery", f"{ACME}/payments/new", bad, max_steps=5)
    failed = [t for t in out2["transcript"] if str(t.get("result", "")).startswith("failed")]
    record("A-07", len(failed) == 1 and out2["status"] == "done",
           "a bad ref is fed back, not fatal")

    # Circularity: the same action over and over. Caught before the step limit,
    # because burning the budget on a repeating cycle is the failure mode that
    # actually costs money on a live system.
    spinning = ScriptedPlanner([{"action": "wait", "note": "spin"} for _ in range(50)])
    out3 = await run_task(pool, "test circularity", f"{ACME}/payments/new",
                          spinning, max_steps=30)
    record("A-08", out3["status"] == "stuck" and out3["steps"] < 30,
           f"repetition stopped after {out3['steps']} steps, not 30")

    # Step limit: distinct actions each turn, so circularity never fires and the
    # hard ceiling is what stops it.
    varied = ScriptedPlanner([{"action": "type", "ref": r, "text": f"x{r}",
                               "note": "distinct"} for r in (1, 2, 3, 5, 1, 2)])
    out4 = await run_task(pool, "test limit", f"{ACME}/payments/new",
                          varied, max_steps=4)
    record("A-09", out4["status"] == "step_limit" and out4["steps"] == 4,
           f"step limit honoured ({out4['steps']} steps, then stop)")

    # The rail that matters most: a submit that already worked is never repeated.
    before_dup = await payments_count()
    tag2 = "".join(random.choices(string.ascii_uppercase, k=4))
    dup_plan = [
        ("Supplier invoice reference", {"action": "type", "text": f"SUP-DUP-{tag2}"}),
        ("Remittance reference",       {"action": "type", "text": f"REM-DUP-{tag2}"}),
        ("Amount paid",                {"action": "type", "text": "11.00"}),
        ("Payment method",             {"action": "select", "value": "BACS"}),
        ("Payment date",               {"action": "type", "text": "2026-12-01"}),
        ("Record payment",             {"action": "click"}),
        ("Record payment",             {"action": "click"}),   # the dangerous one
        ("Record payment",             {"action": "click"}),
    ]
    out5 = await run_task(pool, "duplicate submit", f"{ACME}/payments/new",
                          NamePlanner(dup_plan), max_steps=14)
    refused = [t for t in out5["transcript"]
               if str(t.get("result", "")).startswith("refused")]
    after_dup = before_dup
    for _ in range(15):
        after_dup = await payments_count()
        if after_dup > before_dup:
            break
        await asyncio.sleep(0.4)
    record("A-10", len(refused) >= 1 and after_dup == before_dup + 1,
           f"repeat submits refused ({len(refused)}), exactly one record entered")

    # Deliberately NOT pool.close(): the browser belongs to the user and is
    # shared with the running service — see BrowserPool.close().

    print("\n" + "=" * 62)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    print(f"  {passed}/{len(results)} passed")
    for tid, st, note in results:
        if st == "FAIL":
            print(f"  FAILED {tid}: {note}")
    print("=" * 62)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

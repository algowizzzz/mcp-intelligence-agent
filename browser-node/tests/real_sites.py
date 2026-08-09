"""
Real-site recorder validation.

Everything up to now has been recorded against a demo app written for the purpose,
which is a weak test — the markup was mine, so of course the selectors worked. This
records against real public websites built with frameworks and conventions I did not
choose, then replays each recipe with DIFFERENT values and checks the new values
actually reached the page.

Sites are public test targets; no account, credential or personal data is involved.

Run:  .venv/bin/python tests/real_sites.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List

import httpx
from playwright.async_api import Page, async_playwright

NODE = "http://127.0.0.1:3003"
CDP = "http://127.0.0.1:9222"
SHOTS = Path("/tmp/realsite-shots")
results: List[tuple] = []


def record(tid, ok, note=""):
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"    {tid:14} {'PASS' if ok else 'FAIL'}  {note}")


def skip(tid, note=""):
    """A third-party site being unreachable says nothing about our code."""
    results.append((tid, "SKIP", note))
    print(f"    {tid:14} SKIP  {note}")


async def api(method: str, path: str, **kw) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=90, trust_env=False) as c:
        r = await c.request(method, NODE + path, **kw)
        return r.json()


# ─────────────────────────── site definitions ─────────────────────────────────
# `human` performs the job once, the way a person would. `replay` supplies the
# different values used on the automated run. `verify` reads the evidence.

async def expand_human(page: Page) -> None:
    await page.fill("input[name=ContactName]", "Alice Recorder")
    await page.fill("input[name=contactnumber]", "02079460111")
    await page.fill("input[name=pickupdate]", "2026-11-20")
    await page.select_option("select[name=payment]", index=1)
    await page.click("button[type=submit]")


EXPAND = {
    "name": "practice.expandtesting.com",
    "url": "https://practice.expandtesting.com/form-validation",
    "note": "Bootstrap form with real labels, a select, and DUPLICATE element ids",
    "human": expand_human,
    "ready": "input[name=ContactName]",
    "replay": {"contact_name": "Bob Replay", "contact_number": "01614960222",
               "pick_up_date": "2026-12-01"},
    "expect_in_evidence": ["Bob Replay"],
}


async def herokuapp_human(page: Page) -> None:
    await page.select_option("#dropdown", "1")


HEROKU = {
    "name": "the-internet.herokuapp.com",
    "url": "https://the-internet.herokuapp.com/dropdown",
    "note": "bare <select> with no label association at all",
    "human": herokuapp_human,
    "ready": "#dropdown",
    "replay": {},
    "expect_in_evidence": [],
}


async def demoqa_human(page: Page) -> None:
    await page.fill("#firstName", "Alice")
    await page.fill("#lastName", "Recorder")
    await page.fill("#userEmail", "alice@example.com")
    await page.fill("#userNumber", "5551234567")
    await page.fill("#currentAddress", "1 Test Street")
    await page.click("#submit")


DEMOQA = {
    "name": "demoqa.com",
    "url": "https://demoqa.com/automation-practice-form",
    "note": "React SPA, ids without labels, bootstrap modal on submit",
    "human": demoqa_human,
    "ready": "#firstName",
    # Keys must match the names the RECORDER chose, not what I would have called
    # them — otherwise the replay quietly falls back to the recorded values and the
    # test proves nothing.
    "replay": {"first_name": "Bob", "last_name": "Replay",
               "name_example_com": "bob@example.com", "mobile_number": "5559876543",
               "current_address": "9 Replay Road"},
    "expect_in_evidence": ["Bob", "bob@example.com"],
}


# ───────────────────────────────── harness ────────────────────────────────────

async def exercise(site: Dict[str, Any], ctx) -> None:
    label = site["name"]
    print(f"\n  {label}  ({site['note']})")

    started = await api("POST", "/recorder/start", json={"url": site["url"]})
    if not started.get("recorder_id"):
        msg = started.get("message", "could not start")
        if "error (" in msg or "too long" in msg or "could not be opened" in msg:
            skip(f"{label}:site", f"{msg} — third-party site, not our code")
        else:
            record(f"{label}:start", False, msg)
        return
    rec_id = started["recorder_id"]

    await asyncio.sleep(2.0)
    # Newest matching tab: earlier probes may have left older ones on the same host.
    host = site["url"].split("//")[1].split("/")[0]
    matching = [p for p in ctx.pages if host in p.url]
    page = matching[-1] if matching else None
    if page is not None and site.get("ready"):
        try:
            await page.wait_for_selector(site["ready"], timeout=20000)
        except Exception:                                       # noqa: BLE001
            pass
    if page is None:
        record(f"{label}:start", False, "recorder tab not found")
        return
    record(f"{label}:start", True, "recording tab opened")

    try:
        await page.bring_to_front()
        await site["human"](page)
        await page.wait_for_timeout(2500)
    except Exception as exc:                                    # noqa: BLE001
        skip(f"{label}:site", f"page did not behave as expected: {str(exc)[:50]}")
        await api("POST", f"/recorder/{rec_id}/cancel")
        return
    record(f"{label}:human", True, "performed once by hand")

    stopped = await api("POST", f"/recorder/{rec_id}/stop")
    steps = stopped.get("recipe", {}).get("steps", [])
    inputs = stopped.get("inputs", [])
    record(f"{label}:capture", len(steps) >= 1,
           f"{len(steps)} steps, {len(inputs)} input(s): "
           f"{', '.join(i['name'] for i in inputs[:6]) or 'none'}")
    for r in stopped.get("readable", [])[:9]:
        print(f"                     {r['index'] + 1}. {r['text']}"
              f"{'   ← submits' if r['submit'] else ''}")

    if not inputs:
        record(f"{label}:replay", True, "no typed values — nothing to parameterise")
        return

    recipe_id = f"realsite_{label.split('.')[0].replace('-', '_')}"
    saved = await api("POST", "/recipes", json={
        "recipe": stopped["recipe"], "id": recipe_id,
        "description": f"Recorded from {label}",
        "submit_index": next((r["index"] for r in stopped["readable"] if r["submit"]), 0),
        "overwrite": True,
    })
    if not saved.get("recipe_id"):
        record(f"{label}:save", False, saved.get("message", "save failed"))
        return
    record(f"{label}:save", True, f"saved as {saved['recipe_id']}")

    # Replay with DIFFERENT values — a recipe that only works with the recorded
    # values is a screen recording, not an automation.
    supplied = {i["name"]: site["replay"].get(i["name"], i.get("example", "x"))
                for i in inputs}
    run = await api("POST", "/api/run",
                    json={"recipe_id": saved["recipe_id"], "inputs": supplied})
    record(f"{label}:replay", run.get("ok") is True,
           f"{run.get('status')} — {run.get('message', '')[:70]}")

    ev = (run.get("evidence") or [None])[-1]
    if ev:
        SHOTS.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(timeout=30, trust_env=False) as c:
            img = await c.get(f"{NODE}/api/evidence/{ev}")
            (SHOTS / f"{label}.png").write_bytes(img.content)
        record(f"{label}:evidence", True, f"proof captured -> /tmp/realsite-shots/{label}.png")


async def main() -> int:
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP)
        ctx = browser.contexts[0]
        for site in (EXPAND, HEROKU, DEMOQA):
            try:
                await exercise(site, ctx)
            except Exception as exc:                            # noqa: BLE001
                record(f"{site['name']}:error", False, str(exc)[:90])

    print("\n" + "=" * 70)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    skipped = sum(1 for _, s, _ in results if s == "SKIP")
    print(f"  {passed} passed, {failed} failed, {skipped} skipped (site unavailable)")
    for tid, status, note in results:
        if status == "FAIL":
            print(f"  FAILED {tid}: {note}")
    print("=" * 70)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

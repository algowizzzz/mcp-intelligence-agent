"""
Schedule tests (REQ-20 Sprint 4).

The property that matters is not "it fires on a timer" — it is that a repeating job
enters only what is NEW. Per-batch idempotency cannot deliver that, because every
fire is a different batch, so this suite runs a schedule twice over a growing file
and checks nothing is entered twice.

Run:  .venv/bin/python tests/schedules.py
"""
from __future__ import annotations

import asyncio, random, string, sys
from pathlib import Path

import os
import httpx
from playwright.async_api import async_playwright

APP = os.getenv("UNDERSTUDY_APP", "http://127.0.0.1:8080")
ACME, CDP = "http://127.0.0.1:8900", "http://127.0.0.1:9222"
SHOTS = Path("/tmp/understudy-shots")
DATA = Path(__file__).resolve().parent.parent / "testdata"
PWD = "understudy-2026"
results = []


def record(tid, ok, note=""):
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"  {tid:6} {'PASS' if ok else 'FAIL'}  {note}")


async def body(page): return (await page.inner_text("body")).lower()
async def shot(page, n):
    SHOTS.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(SHOTS / f"{n}.png"), full_page=True)


async def invoices():
    async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
        return (await c.get(f"{ACME}/api/records")).json()["count"]


async def wait_done(page):
    for _ in range(90):
        await page.wait_for_timeout(1000)
        if (await page.inner_text("#headline")).startswith(("All done", "Finished", "Stopped")):
            return await page.inner_text("#headline")
    return await page.inner_text("#headline")


async def main() -> int:
    tag = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    owner = f"owner.sc{tag}@acme.test"

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP)
        page = await browser.contexts[0].new_page()
        await page.set_viewport_size({"width": 1360, "height": 950})

        print("\nSetup")
        await page.goto(APP + "/register", wait_until="networkidle")
        if "set up" in await body(page):
            await page.fill("input[name=org_name]", "Acme Corporation")
        await page.fill("input[name=name]", "Dana Owner")
        await page.fill("input[name=email]", owner)
        await page.fill("input[name=password]", PWD)
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("D-00", ("/guide" in page.url or "/home" in page.url), "org ready")

        # two rows to begin with
        csv_path = DATA / f"sched-{tag}.csv"
        rows = ["invoice_ref,customer_id,amount,currency,due_date"]
        for i in (1, 2):
            rows.append(f"INV-SCH-{tag.upper()}-{i},CUS-100{i},{200 + i * 25}.00,USD,2026-11-0{i}")
        csv_path.write_text("\n".join(rows) + "\n")
        before = await invoices()

        print("\nCreate")
        await page.goto(APP + "/schedules", wait_until="networkidle")
        opts = await page.locator("select[name=automation_id] option").all_text_contents()
        idx = next((i for i, t in enumerate(opts) if "Create invoice" in t), 0)
        await page.select_option("select[name=automation_id]", index=idx)
        await page.fill("input[name=name]", "Daily invoice load")
        await page.set_input_files("form[action='/schedules'] input[type=file]", str(csv_path))
        await page.click("form[action='/schedules'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("D-01", "daily invoice load" in await body(page), "schedule created")
        await shot(page, "40-schedules")

        print("\nFirst fire")
        await page.click("button:has-text('Run now')")
        await page.wait_for_load_state("networkidle")
        record("D-02", "/runs/" in page.url, "run now started a run")
        head = await wait_done(page)
        record("D-03", "all done" in head.lower(), head)
        after_first = await invoices()
        record("D-04", after_first == before + 2, f"{before} -> {after_first} (2 entered)")

        print("\nSecond fire, same file — must enter nothing")
        await page.goto(APP + "/schedules", wait_until="networkidle")
        await page.click("button:has-text('Run now')")
        await page.wait_for_load_state("networkidle")
        await page.wait_for_timeout(2500)
        after_second = await invoices()
        record("D-05", after_second == after_first,
               f"re-run entered nothing ({after_first} -> {after_second})")
        record("D-06", "nothing new" in await body(page),
               "told the user why nothing happened")

        print("\nReplace the file with a longer export — only the new row goes in")
        rows.append(f"INV-SCH-{tag.upper()}-3,CUS-1003,999.00,USD,2026-11-03")
        csv_path.write_text("\n".join(rows) + "\n")
        await page.goto(APP + "/schedules", wait_until="networkidle")
        await page.set_input_files("form[action$='/replace'] input[type=file]", str(csv_path))
        await page.wait_for_load_state("networkidle")
        await page.click("button:has-text('Run now')")
        await page.wait_for_load_state("networkidle")
        head = await wait_done(page)
        after_third = await invoices()
        record("D-07", after_third == after_first + 1,
               f"only the new row entered ({after_first} -> {after_third})")
        record("D-08", "1 of 1" in head or "all done" in head.lower(), head)
        await shot(page, "41-schedule-incremental")

        print("\nPause")
        await page.goto(APP + "/schedules", wait_until="networkidle")
        await page.click("button:has-text('Pause')")
        await page.wait_for_load_state("networkidle")
        record("D-09", "paused" in await body(page), "schedule can be paused")

        await page.close()

    print("\n" + "=" * 62)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    print(f"  {passed}/{len(results)} passed")
    for tid, status, note in results:
        if status == "FAIL":
            print(f"  FAILED {tid}: {note}")
    print("=" * 62)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

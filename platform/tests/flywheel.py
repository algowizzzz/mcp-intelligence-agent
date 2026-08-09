"""
Flywheel test — the loop that makes this a platform rather than a tool (REQ-20 §2).

Proves the whole chain end to end, in a real browser:

    a catalogue entry marked "Not recorded"
      -> a person performs the job once
        -> we capture it
          -> they review and publish it
            -> it is "Ready" and runs as a deterministic batch
              -> records land in the target system

If this passes, an ordinary user can add automations without an engineer, which is
the difference between a product and a consulting engagement.

Run:  .venv/bin/python tests/flywheel.py
"""
from __future__ import annotations

import os
import asyncio
import random
import string
import sys
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

APP = os.getenv("UNDERSTUDY_APP", "http://127.0.0.1:8080")
ACME = "http://127.0.0.1:8900"
CDP = "http://127.0.0.1:9222"
SHOTS = Path("/tmp/understudy-shots")
DATA = Path(__file__).resolve().parent.parent / "testdata"
PWD = "understudy-2026"

results: list[tuple[str, str, str]] = []


def record(tid: str, ok: bool, note: str = "") -> None:
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"  {tid:6} {'PASS' if ok else 'FAIL'}  {note}")


async def shot(page, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)


async def body(page):
    return (await page.inner_text("body")).lower()


async def payments_count() -> int:
    async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
        return (await c.get(f"{ACME}/api/payment-records")).json()["count"]


async def main() -> int:
    tag = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    baseline = await payments_count()
    owner = f"owner.fw{tag}@acme.test"

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP)
        ctx = browser.contexts[0]
        page = await ctx.new_page()
        await page.set_viewport_size({"width": 1360, "height": 950})

        # ── set up an org ────────────────────────────────────────────────────
        print("\nSetup")
        await page.goto(APP + "/register", wait_until="networkidle")
        if "set up" in await body(page):
            await page.fill("input[name=org_name]", "Acme Corporation")
        await page.fill("input[name=name]", "Dana Owner")
        await page.fill("input[name=email]", owner)
        await page.fill("input[name=password]", PWD)
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("F-00", ("/guide" in page.url or "/home" in page.url), "signed in as owner")

        # ── the catalogue entry starts unbuilt ───────────────────────────────
        await page.goto(APP + "/catalog?search=supplier payment", wait_until="networkidle")
        await page.click(".tile")
        await page.wait_for_load_state("networkidle")
        target_url = page.url
        record("F-01", "not recorded" in await body(page),
               "'Record supplier payment' starts as Not recorded")
        await shot(page, "20-before-unbuilt")

        # ── start recording ──────────────────────────────────────────────────
        print("\nRecording")
        await page.goto(APP + "/assistant?tab=record", wait_until="networkidle")
        await page.fill("input[name=url]", f"{ACME}/payments/new")
        opts = await page.locator("select[name=automation_id] option").all_text_contents()
        idx = next((i for i, t in enumerate(opts) if "Record supplier payment" in t), 0)
        await page.select_option("select[name=automation_id]", index=idx)
        await shot(page, "21-assistant")
        # Scope to the form: the sidebar's Sign out button is the first
        # button[type=submit] in the DOM on every signed-in page.
        await page.click("form[action='/assistant/record'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("F-02", "/assistant/recording/" in page.url, "recording started")

        # ── the human does the job once, in the tab that opened ──────────────
        await asyncio.sleep(1.5)
        rec_page = next((pg for pg in ctx.pages if "/payments/new" in pg.url), None)
        if rec_page is None:
            record("F-03", False, "recorder tab did not open")
            return 1
        await rec_page.bring_to_front()
        # Dismiss the consent banner if this profile hasn't seen it.
        banner = rec_page.get_by_text("Accept all cookies")
        if await banner.count():
            try:
                await banner.first.click(timeout=2000)
            except Exception:                                   # noqa: BLE001
                pass
        await rec_page.fill("#supplier_ref", f"SUP-{tag.upper()}-1")
        await rec_page.fill("#remittance", f"REM-{tag.upper()}-1")
        await rec_page.fill("#paid_amount", "1250.00")
        await rec_page.select_option("#method", "BACS")
        await rec_page.fill("#paid_date", "2026-10-15")
        await rec_page.click("[data-testid=save-payment]")
        await rec_page.wait_for_timeout(1800)
        landed_once = await payments_count() - baseline
        record("F-03", landed_once == 1, f"human's own run entered {landed_once} record")

        # ── stop and review ──────────────────────────────────────────────────
        await page.bring_to_front()
        await page.wait_for_timeout(1800)
        await shot(page, "22-recording")
        seen = await body(page)
        record("F-04", "action(s)" in seen, "actions captured live")

        await page.click("button:has-text('Stop and review')")
        await page.wait_for_load_state("networkidle")
        record("F-05", "/assistant/review/" in page.url, "review screen reached")

        text = await body(page)
        record("F-06", "supplier invoice reference" in text or "supplier_ref" in text,
               "captured fields became named inputs")
        steps = await page.locator("input[name=submit_index]").count()
        record("F-07", steps >= 5, f"{steps} steps captured")
        await shot(page, "23-review")

        # ── publish ──────────────────────────────────────────────────────────
        print("\nPublishing")
        await page.fill("input[name=name]", "Record supplier payment")
        await page.fill("input[name=summary]",
                        "Mark supplier invoices as paid and attach the remittance reference.")
        await page.fill("input[name=target_system]", "Acme Billing")
        await page.click("button:has-text('Publish automation')")
        await page.wait_for_load_state("networkidle")
        published = await body(page)
        record("F-08", "ready" in published and "record supplier payment" in published,
               "automation published and marked Ready")
        await shot(page, "24-published")
        new_url = page.url

        # ── it now runs, deterministically, with no AI ───────────────────────
        print("\nRunning the newly taught automation")
        csv_path = DATA / f"payments-{tag}.csv"
        # The columns hint is a sibling of the form, not inside it.
        header = await page.locator(".card-pad p strong").first.inner_text()
        cols = [c.strip() for c in header.split(",")]
        rows = [",".join(cols)]
        for i in range(2, 5):
            values = []
            for c in cols:
                if "supplier" in c:      values.append(f"SUP-{tag.upper()}-{i}")
                elif "remittance" in c:  values.append(f"REM-{tag.upper()}-{i}")
                elif "amount" in c:      values.append(f"{900 + i * 111}.00")
                elif "method" in c:      values.append("SWIFT")
                elif "date" in c:        values.append(f"2026-10-2{i}")
                else:                    values.append("x")
            rows.append(",".join(values))
        csv_path.write_text("\n".join(rows) + "\n")
        print(f"  columns: {cols}")

        await page.goto(new_url, wait_until="networkidle")
        await page.set_input_files("form[action$='/batch'] input[type=file]", str(csv_path))
        await page.click("form[action$='/batch'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        for _ in range(90):
            await page.wait_for_timeout(1000)
            head = await page.inner_text("#headline")
            if head.startswith(("All done", "Finished", "Stopped")):
                break
        head = await page.inner_text("#headline")
        record("F-09", "all done" in head.lower(), head)
        await shot(page, "25-taught-run")

        final = await payments_count() - baseline
        record("F-10", final == 4,
               f"{final} payments added by this run (1 human + 3 automated)")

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

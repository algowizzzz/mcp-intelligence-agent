"""
Approval-gate tests (REQ-20 §5, Sprint 3).

Separation of duties is the control an auditor will actually test, so this suite
checks the property that matters: a person with run rights alone cannot cause a
record to be written to the target system without a second person releasing it —
and cannot release it themselves.

Run:  .venv/bin/python tests/approvals.py
"""
from __future__ import annotations

import os
import asyncio
import random
import re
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


def record(tid, ok, note=""):
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"  {tid:6} {'PASS' if ok else 'FAIL'}  {note}")


async def body(page):
    return (await page.inner_text("body")).lower()


async def shot(page, name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)


async def invoices() -> int:
    async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
        return (await c.get(f"{ACME}/api/records")).json()["count"]


async def main() -> int:
    tag = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    owner = f"owner.ap{tag}@acme.test"
    member = f"ops.ap{tag}@acme.test"

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP)
        ctx = browser.contexts[0]
        page = await ctx.new_page()
        await page.set_viewport_size({"width": 1360, "height": 950})

        async def sign_out():
            await page.goto(APP + "/home", wait_until="networkidle")
            if await page.locator('form[action="/signout"]').count():
                await page.evaluate(
                    """document.querySelector('form[action="/signout"]').submit()""")
                await page.wait_for_load_state("networkidle")

        async def sign_in(email):
            await page.goto(APP + "/signin", wait_until="networkidle")
            await page.fill("input[name=email]", email)
            await page.fill("input[name=password]", PWD)
            await page.click("button[type=submit]")
            await page.wait_for_load_state("networkidle")

        # ── set up: owner, invited member, run-only grant ────────────────────
        print("\nSetup")
        await page.goto(APP + "/register", wait_until="networkidle")
        if "set up" in await body(page):
            await page.fill("input[name=org_name]", "Acme Corporation")
        await page.fill("input[name=name]", "Dana Owner")
        await page.fill("input[name=email]", owner)
        await page.fill("input[name=password]", PWD)
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")

        await page.goto(APP + "/admin", wait_until="networkidle")
        await page.fill("input[name=email]", member)
        await page.click("form[action='/admin/invite'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        token = re.search(r"/register\?token=([A-Za-z0-9_\-]+)",
                          await page.inner_text("body")).group(1)

        await page.goto(APP + "/catalog?search=create invoice", wait_until="networkidle")
        await page.click(".tile")
        await page.wait_for_load_state("networkidle")
        auto_url = page.url.split("?")[0]

        # turn the gate on
        await page.goto(auto_url + "?tab=about", wait_until="networkidle")
        await page.check("input[name=requires_approval]")
        await page.click("form[action$='/settings'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("S-01", "needs sign-off" in await body(page),
               "automation marked as needing sign-off")
        await shot(page, "30-approval-setting")

        # member joins, granted run only (no approve)
        await sign_out()
        await page.goto(f"{APP}/register?token={token}", wait_until="networkidle")
        await page.fill("input[name=name]", "Sam Operator")
        await page.fill("input[name=password]", PWD)
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")

        await sign_out()
        await sign_in(owner)
        await page.goto(APP + "/admin", wait_until="networkidle")
        await page.select_option("select[name=user_id]", index=0)
        opts = await page.locator("select[name=automation_id] option").all_text_contents()
        idx = next((i for i, t in enumerate(opts) if "Create invoice" in t), 0)
        await page.select_option("select[name=automation_id]", index=idx)
        await page.click("form[action='/admin/grants'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        print("  member granted run-only on Create invoice")

        # ── the gate ─────────────────────────────────────────────────────────
        print("\nThe gate")
        csv_path = DATA / f"gated-{tag}.csv"
        rows = ["invoice_ref,customer_id,amount,currency,due_date"]
        for i in range(1, 3):
            rows.append(f"INV-GATE-{tag.upper()}-{i},CUS-100{i},{300 + i * 50}.00,USD,2026-11-1{i}")
        csv_path.write_text("\n".join(rows) + "\n")

        before = await invoices()

        await sign_out()
        await sign_in(member)
        await page.goto(auto_url, wait_until="networkidle")
        label = await page.locator("form[action$='/batch'] button[type=submit]").inner_text()
        record("S-02", "approval" in label.lower(), f"member's button reads “{label.strip()}”")

        await page.set_input_files("form[action$='/batch'] input[type=file]", str(csv_path))
        await page.click("form[action$='/batch'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("S-03", "/approvals" in page.url and "sent for approval" in await body(page),
               "real run held for approval")
        await shot(page, "31-approval-requested")

        mid = await invoices()
        record("S-04", mid == before, f"nothing entered while waiting ({before} -> {mid})")

        # requester must not be able to release their own request
        can_self_approve = await page.locator("button:has-text('Approve and run')").count()
        record("S-05", can_self_approve == 0, "requester cannot approve their own request")

        # ── practice runs are never gated ────────────────────────────────────
        await page.goto(auto_url, wait_until="networkidle")
        await page.set_input_files("form[action$='/batch'] input[type=file]", str(csv_path))
        await page.check("form[action$='/batch'] input[name=dry_run]")
        await page.click("form[action$='/batch'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("S-06", "/runs/" in page.url, "practice run bypasses the gate")
        for _ in range(60):
            await page.wait_for_timeout(1000)
            if (await page.inner_text("#headline")).startswith(("All done", "Finished", "Practice")):
                break
        after_dry = await invoices()
        record("S-07", after_dry == before, "practice run entered nothing")

        # ── approver releases it ─────────────────────────────────────────────
        print("\nRelease")
        await sign_out()
        await sign_in(owner)
        await page.goto(APP + "/approvals", wait_until="networkidle")
        await shot(page, "32-approvals-queue")
        record("S-08", await page.locator("button:has-text('Approve and run')").count() == 1,
               "approver sees the request")

        await page.click("button:has-text('Approve and run')")
        await page.wait_for_load_state("networkidle")
        record("S-09", "/runs/" in page.url, "approval starts the run")
        for _ in range(90):
            await page.wait_for_timeout(1000)
            head = await page.inner_text("#headline")
            if head.startswith(("All done", "Finished", "Stopped")):
                break
        record("S-10", "all done" in (await page.inner_text("#headline")).lower(),
               await page.inner_text("#headline"))

        final = await invoices()
        record("S-11", final == before + 2, f"records {before} -> {final} after release")

        # ── the run belongs to the requester, the release to the approver ────
        await page.goto(APP + "/runs", wait_until="networkidle")
        record("S-12", "sam operator" in await body(page),
               "run history attributes the work to the requester")

        await page.goto(APP + "/admin/audit", wait_until="networkidle")
        audit = await body(page)
        record("S-13", "approval.requested" in audit and "approval.granted" in audit,
               "both sides of the gate are in the audit log")
        await shot(page, "33-approval-audit")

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

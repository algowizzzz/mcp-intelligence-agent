"""
End-to-end test — drives the product exactly as a user would (REQ-20 §9).

Not API assertions: a real browser, clicking real buttons, reading what a person
would read on screen. Anything that only passes via curl doesn't count.

Run:  .venv/bin/python tests/e2e.py
"""
from __future__ import annotations

import os
import asyncio
import random
import re
import string
import sys
from pathlib import Path

from playwright.async_api import async_playwright

APP = os.getenv("UNDERSTUDY_APP", "http://127.0.0.1:8080")
CDP = "http://127.0.0.1:9222"
SHOTS = Path("/tmp/understudy-shots")
DATA = Path(__file__).resolve().parent.parent / "testdata"

results: list[tuple[str, str, str]] = []


def record(tid: str, ok: bool, note: str = "") -> None:
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"  {tid:6} {'PASS' if ok else 'FAIL'}  {note}")


def suffix() -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=5))


async def shot(page, name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)


async def text(page) -> str:
    """Rendered body text, lowercased.

    inner_text() applies CSS, so a `text-transform: uppercase` label reads back
    uppercased. Comparing case-insensitively keeps assertions about copy honest
    without coupling them to styling.
    """
    return (await page.inner_text("body")).lower()


async def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    tag = suffix()
    owner_email = f"owner.{tag}@acme.test"
    member_email = f"ops.{tag}@acme.test"
    pwd = "understudy-2026"

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(CDP)
        ctx = browser.contexts[0]
        page = await ctx.new_page()
        await page.set_viewport_size({"width": 1360, "height": 950})

        # ── marketing ────────────────────────────────────────────────────────
        print("\nMarketing site")
        await page.goto(APP + "/", wait_until="networkidle")
        body = await text(page)
        record("M-01", "never see your passwords" in body, "positioning present")
        await shot(page, "01-landing")
        await page.goto(APP + "/pricing", wait_until="networkidle")
        record("M-02", "$49" in await text(page), "pricing renders")
        await shot(page, "02-pricing")
        await page.goto(APP + "/security", wait_until="networkidle")
        record("M-03", "no credential storage" in await text(page), "security renders")
        await shot(page, "03-security")

        # ── T-01 first registration becomes owner ────────────────────────────
        print("\nRegistration and auth")
        await page.goto(APP + "/register", wait_until="networkidle")
        first_time = "set up" in await text(page)   # text() is lowercased
        if first_time:
            await page.fill("input[name=org_name]", "Acme Corporation")
        await page.fill("input[name=name]", "Dana Owner")
        await page.fill("input[name=email]", owner_email)
        await page.fill("input[name=password]", pwd)
        await shot(page, "04-register")
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
        # A new account lands on the guide, not the dashboard — an empty dashboard
        # teaches nothing, and this is the one moment someone will read how it works.
        record("T-01", "/guide" in page.url, f"landed on {page.url.split('/')[-1]}")

        if not first_time:
            print("  ! An org already exists — re-run against a fresh data/ dir "
                  "for the full owner path.")
            return 1

        body = await text(page)
        record("T-01b", "dana" in body, "greeted by name")
        await shot(page, "05-home")

        # ── T-04 wrong password rejected ─────────────────────────────────────
        # Sign out the way a user does — the button, not a GET to /signout.
        await page.goto(APP + "/home", wait_until="networkidle")
        await page.evaluate("document.querySelector('form[action=\"/signout\"]').submit()")
        await page.wait_for_load_state("networkidle")
        await page.goto(APP + "/signin", wait_until="networkidle")
        await page.fill("input[name=email]", owner_email)
        await page.fill("input[name=password]", "wrong-password-here")
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("T-04", "don't match" in await text(page), "bad password rejected")

        await page.fill("input[name=email]", owner_email)
        await page.fill("input[name=password]", pwd)
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("T-04b", "/home" in page.url, "correct password signs in")

        # ── T-07 catalog ─────────────────────────────────────────────────────
        print("\nCatalog")
        await page.goto(APP + "/catalog", wait_until="networkidle")
        body = await text(page)
        tiles = await page.locator(".tile").count()
        record("T-07a", tiles >= 20, f"{tiles} automations listed")
        await shot(page, "06-catalog")

        await page.goto(APP + "/catalog?category=Finance", wait_until="networkidle")
        fin = await page.locator(".tile").count()
        record("T-07b", 0 < fin < tiles, f"Finance filter -> {fin}")

        await page.goto(APP + "/catalog?search=invoice", wait_until="networkidle")
        found = await page.locator(".tile").count()
        record("T-07c", found >= 1, f"search 'invoice' -> {found}")
        await shot(page, "07-catalog-search")

        # ── open the runnable automation ─────────────────────────────────────
        await page.click(".tile")
        await page.wait_for_load_state("networkidle")
        auto_url = page.url
        record("T-08a", "create invoice" in await text(page), "automation detail opens")
        await shot(page, "08-automation")

        # ── T-09 dry run ─────────────────────────────────────────────────────
        print("\nRunning")
        ref_dry = f"INV-E2E-{tag.upper()}-D"
        await page.fill("input[name=invoice_ref]", ref_dry)
        await page.fill("input[name=customer_id]", "CUS-1001")
        await page.fill("input[name=amount]", "123.00")
        await page.fill("input[name=currency]", "USD")
        await page.fill("input[name=due_date]", "2026-12-31")
        await page.check("form[action$='/run'] input[name=dry_run]")
        await page.click("form[action$='/run'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        await page.wait_for_timeout(2500)
        record("T-09", "practice" in await text(page), "dry run reported as practice")
        await shot(page, "09-run-dry")

        # ── T-08 real single run ─────────────────────────────────────────────
        await page.goto(auto_url, wait_until="networkidle")
        ref_one = f"INV-E2E-{tag.upper()}-1"
        await page.fill("input[name=invoice_ref]", ref_one)
        await page.fill("input[name=customer_id]", "CUS-1002")
        await page.fill("input[name=amount]", "456.00")
        await page.fill("input[name=currency]", "EUR")
        await page.fill("input[name=due_date]", "2026-11-30")
        await page.click("form[action$='/run'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        await page.wait_for_timeout(2500)
        body = await text(page)
        record("T-08", "all done" in body or "1 of 1" in body, "single record entered")
        await shot(page, "10-run-single")

        # ── T-10 batch ───────────────────────────────────────────────────────
        csv_path = DATA / f"batch-{tag}.csv"
        rows = ["invoice_ref,customer_id,amount,currency,due_date"]
        for i in range(1, 5):
            rows.append(f"INV-E2E-{tag.upper()}-B{i},CUS-100{i},{500+i*77}.00,USD,2026-1{i%2}-1{i}")
        csv_path.write_text("\n".join(rows) + "\n")

        await page.goto(auto_url, wait_until="networkidle")
        await page.set_input_files("form[action$='/batch'] input[type=file]", str(csv_path))
        await page.click("form[action$='/batch'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        run_url = page.url
        for _ in range(90):
            await page.wait_for_timeout(1000)
            head = await page.inner_text("#headline")
            if head.startswith(("All done", "Finished", "Stopped")):
                break
        head = await page.inner_text("#headline")
        record("T-10", "All done" in head, head)
        await shot(page, "11-run-batch")

        # ── T-11 resume must not duplicate ───────────────────────────────────
        before = await _acme_count()
        resume = page.locator("button:has-text('Resume')")
        if await resume.count():
            await resume.click()
            await page.wait_for_load_state("networkidle")
            await page.wait_for_timeout(4000)
        else:
            await page.goto(run_url, wait_until="networkidle")
        after = await _acme_count()
        record("T-11", after == before, f"records {before} -> {after} (no duplicates)")

        # ── T-12 insights ────────────────────────────────────────────────────
        print("\nInsights and history")
        await page.goto(APP + "/insights", wait_until="networkidle")
        body = await text(page)
        record("T-12", "records processed" in body and "hours given back" in body,
               "insights render with real data")
        await shot(page, "12-insights")

        await page.goto(APP + "/runs", wait_until="networkidle")
        run_rows = await page.locator("tbody tr").count()
        record("T-12b", run_rows >= 3, f"{run_rows} runs listed")
        await shot(page, "13-runs")

        # ── T-14 admin: invite + grant ───────────────────────────────────────
        print("\nAdmin")
        await page.goto(APP + "/admin", wait_until="networkidle")
        await page.fill("input[name=email]", member_email)
        await page.click("form[action='/admin/invite'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        # Raw text, not text(): the invite token is case-sensitive base64url and
        # lowercasing it would silently produce a token that never matches.
        raw = await page.inner_text("body")
        m = re.search(r"/register\?token=([A-Za-z0-9_\-]+)", raw)
        record("T-14a", bool(m), "invitation created")
        await shot(page, "14-admin")
        token = m.group(1) if m else ""

        # ── T-13 audit ───────────────────────────────────────────────────────
        await page.goto(APP + "/admin/audit", wait_until="networkidle")
        body = await text(page)
        record("T-13", "signin" in body and "automation.run" in body,
               "audit records sign-in and runs")
        await shot(page, "15-audit")

        # ── T-03 invited user registers, T-05/T-06 restricted ────────────────
        print("\nSecond user (member)")
        # (member reuses `page` — see note below)

        # Two users are exercised SEQUENTIALLY in one page, not in parallel tabs.
        # A CDP-attached browser shares one cookie jar across tabs, so a second tab
        # signing in silently replaces the first tab's session — which looks exactly
        # like a permissions bug and isn't one.
        async def sign_out():
            await page.goto(APP + "/home", wait_until="networkidle")
            if await page.locator('form[action="/signout"]').count():
                await page.evaluate(
                    "document.querySelector('form[action=\"/signout\"]').submit()")
                await page.wait_for_load_state("networkidle")

        async def sign_in(email: str):
            await page.goto(APP + "/signin", wait_until="networkidle")
            await page.fill("input[name=email]", email)
            await page.fill("input[name=password]", pwd)
            await page.click("button[type=submit]")
            await page.wait_for_load_state("networkidle")

        await sign_out()
        await page.goto(f"{APP}/register?token={token}", wait_until="networkidle")
        await page.fill("input[name=name]", "Sam Operator")
        await page.fill("input[name=password]", pwd)
        await page.click("button[type=submit]")
        await page.wait_for_load_state("networkidle")
        record("T-03", "/guide" in page.url or "/home" in page.url,
               "invited user joined")

        await page.goto(APP + "/catalog", wait_until="networkidle")
        member_tiles = await page.locator(".tile").count()
        record("T-05", member_tiles == 0, f"member sees {member_tiles} (none granted yet)")
        await shot(page, "16-member-empty")

        await page.goto(APP + "/admin", wait_until="networkidle")
        record("T-06", "403" in await text(page) or "admin access" in await text(page),
               "member blocked from admin")

        # ── T-14b owner grants access, member gains it ───────────────────────
        await sign_out()
        await sign_in(owner_email)
        await page.goto(APP + "/admin", wait_until="networkidle")
        await page.select_option("select[name=user_id]", index=0)
        opts = await page.locator("select[name=automation_id] option").all_text_contents()
        idx = next((i for i, t in enumerate(opts) if "Create invoice" in t), 0)
        await page.select_option("select[name=automation_id]", index=idx)
        await page.click("form[action='/admin/grants'] button[type=submit]")
        await page.wait_for_load_state("networkidle")
        await shot(page, "17-admin-grants")

        await sign_out()
        await sign_in(member_email)
        await page.goto(APP + "/catalog", wait_until="networkidle")
        member_tiles2 = await page.locator(".tile").count()
        record("T-14b", member_tiles2 == 1, f"member now sees {member_tiles2} automation")
        await shot(page, "18-member-granted")

        # ── T-15 logout ──────────────────────────────────────────────────────
        await sign_out()
        await page.goto(APP + "/home", wait_until="networkidle")
        record("T-15", "/signin" in page.url, "signed-out user redirected")

        await page.close()

    print("\n" + "=" * 62)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    print(f"  {passed}/{len(results)} passed")
    for tid, status, note in results:
        if status == "FAIL":
            print(f"  FAILED {tid}: {note}")
    print("=" * 62)
    return 0 if passed == len(results) else 1


async def _acme_count() -> int:
    import httpx
    async with httpx.AsyncClient(timeout=10, trust_env=False) as c:
        r = await c.get("http://127.0.0.1:8900/api/records")
        return r.json()["count"]


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

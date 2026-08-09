"""
Run the whole platform suite against a THROWAWAY instance.

The suites register the first account, invite people and publish automations —
all of which are one-way. Pointed at the live app they pass exactly once and then
fail on their own leftovers, which reads as a regression and is not one. So this
starts a private server on its own port with its own database, runs everything
against that, and throws it away.

Usage:  ../browser-node/.venv/bin/python tests/run_suite.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.getenv("UNDERSTUDY_TEST_PORT", "8085"))
APP = f"http://127.0.0.1:{PORT}"
PY_BIN = str(ROOT.parent / "browser-node" / ".venv" / "bin" / "python")
SUITES = ["e2e", "flywheel", "approvals", "schedules", "authoring"]


def wait_for(url: str, seconds: int = 30) -> bool:
    for _ in range(seconds * 2):
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:                                      # noqa: BLE001
            time.sleep(0.5)
    return False


def ensure_target_signed_in() -> None:
    """Sign the automation browser in to the demo system if it is not already.

    Restarting the demo SaaS drops its in-memory sessions, after which every
    recipe halts with "You are signed out of the target system" and four suites
    fail for a reason that has nothing to do with the code under test. The suites
    should establish the state they depend on rather than inherit it from
    whatever happened to be running earlier.
    """
    script = """
import asyncio, sys
sys.path.insert(0, %r)
from playwright.async_api import async_playwright
async def main():
    async with async_playwright() as p:
        b = await p.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=40000)
        page = await b.contexts[0].new_page()
        try:
            await page.goto("http://127.0.0.1:8900/invoices/new", wait_until="networkidle")
            if "/login" in page.url:
                await page.fill("input[name=username]", "demo")
                await page.fill("input[name=password]", "demo123")
                await page.click("button[type=submit]")
                await page.wait_for_load_state("networkidle")
                print("   signed the automation browser in to the demo system")
        finally:
            await page.close()
asyncio.run(main())
""" % str(ROOT.parent / "browser-node")
    try:
        r = subprocess.run([PY_BIN, "-c", script], capture_output=True, text=True, timeout=90)
        if r.stdout.strip():
            print(r.stdout.strip())
    except Exception as exc:                                   # noqa: BLE001
        print(f"   could not verify the target sign-in ({exc}) — suites may fail")


def main() -> int:
    # Every suite claims the first account, so each needs its own database and
    # its own server. Sharing one across all four means whichever runs second
    # finds registration already closed.
    ensure_target_signed_in()

    failures: list = []
    for suite in SUITES:
        print(f"── {suite} ──")
        workdir = tempfile.mkdtemp(prefix=f"understudy-{suite}-")
        env = {**os.environ,
               "UNDERSTUDY_DB": str(Path(workdir) / "test.db"),
               "UNDERSTUDY_APP": APP,
               # A real install starts with two automations; the suites need the
               # volume catalogue to prove search, category filters and grouping
               # hold up at scale. That is what the opt-in seed is for.
               "UNDERSTUDY_DEMO_CATALOGUE": "1"}
        server = subprocess.Popen(
            [PY_BIN, "-m", "uvicorn", "app.main:app", "--port", str(PORT),
             "--host", "127.0.0.1", "--log-level", "warning"],
            cwd=str(ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            if not wait_for(f"{APP}/health"):
                err = (server.stderr.read() or b"").decode()[-600:]
                print(f"  server never came up on {PORT}\n{err}")
                failures.append(suite)
                continue
            r = subprocess.run([PY_BIN, f"tests/{suite}.py"], cwd=str(ROOT), env=env,
                               capture_output=True, text=True)
            tail = [ln for ln in r.stdout.splitlines() if "passed" in ln]
            print("  " + (tail[-1].strip() if tail else "no summary — see below"))
            if r.returncode != 0:
                failures.append(suite)
                print((r.stdout or "")[-1500:])
                print((r.stderr or "")[-500:])
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
            shutil.rmtree(workdir, ignore_errors=True)
            time.sleep(0.6)          # let the port come free before the next one

    print("\n" + "=" * 62)
    print(f"  {len(SUITES) - len(failures)}/{len(SUITES)} suites passed"
          + (f" — failed: {', '.join(failures)}" if failures else ""))
    print("=" * 62)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

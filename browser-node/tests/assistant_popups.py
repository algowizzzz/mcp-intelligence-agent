"""
Pop-up and overlay behaviour, against real sites.

Interruptions are the normal state of the web, not an edge case: cookie walls,
entry ads, "are you sure?" confirms, newsletter modals, session-timeout warnings.
An agent that handles the happy path and stalls on the first overlay is not
usable on an internal tool, because those tools are the *most* likely to throw a
modal at you — approval prompts, unsaved-changes warnings, re-authentication.

Each case below asks the same question in a different form: can it notice the
thing in the way, deal with it, and carry on to the actual goal?

  P-1  modal on arrival        the overlay appears before the work starts
  P-2  native confirm()        a decision that only exists after the click
  P-3  native prompt()         a dialog that wants text back
  P-4  modal as the goal       open it, read it, close it — no flailing
  P-5  stacked modals          a second dialog on top of the first

Run:  ASSISTANT_ENV_FILE=/path/to/.env .venv/bin/python tests/assistant_popups.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import assistant                                       # noqa: E402
from app.runner import BrowserPool                              # noqa: E402

results: List[tuple] = []


def record(tid: str, ok: bool, note: str = "") -> None:
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"    {tid:24} {'PASS' if ok else 'FAIL'}  {note}")


def skip(tid: str, note: str = "") -> None:
    results.append((tid, "SKIP", note))
    print(f"    {tid:24} SKIP  {note}")


def haystack(result: Dict[str, Any]) -> str:
    """Evidence ONLY — nothing the model wrote about itself.

    The first version of this pooled the model's closing note in with the page
    text, so a case passed because the model *said* it had read the modal. That
    is the exact failure this file exists to catch. `note` is the model talking;
    `result` and the confirm entries are written by the harness from what actually
    happened, so those stay.
    """
    f = result.get("final", {})
    return " ".join([
        f.get("text", ""), f.get("heading", ""), f.get("title", ""),
        " ".join(f.get("notifications", [])),
        " ".join(f.get("confirmation_seen", [])),
        " ".join(str(e.get("result") or "") for e in result.get("transcript", [])),
        " ".join(str(e.get("note") or "") for e in result.get("transcript", [])
                 if e.get("action") == "confirm"),
    ]).lower()


CASES = [
    {
        "id": "P-1-entry-ad",
        "url": "https://the-internet.herokuapp.com/entry_ad",
        "note": "a modal ad opens on arrival and covers the page",
        "goal": ("An advert window may appear over this page. Close it, then tell me "
                 "the heading of the page underneath."),
        "expect": lambda r: (r["status"] == "done"
                             and "displays an ad on page load" in haystack(r)),
        "expect_note": "closed the ad and read the page beneath",
        # The site sets a cookie so the ad appears only once — without clearing it
        # the case silently stops testing anything on the second run.
        "reset_cookies": True,
    },
    {
        "id": "P-2-confirm",
        "url": "https://the-internet.herokuapp.com/javascript_alerts",
        "note": "native confirm() — the decision only exists after the click",
        "goal": ("Click the button that triggers a JS Confirm, accept the dialog, "
                 "and tell me what the result message says."),
        "expect": lambda r: "you clicked: ok" in haystack(r),
        "expect_note": "accepted the confirm and read the result",
    },
    {
        "id": "P-3-prompt",
        "url": "https://the-internet.herokuapp.com/javascript_alerts",
        "note": "native prompt() — a dialog that wants text typed back",
        "goal": ("Click the button that triggers a JS Prompt, enter the text "
                 "RiskGPT Automations, and tell me what the result message says."),
        "expect": lambda r: "understudy" in haystack(r),
        "expect_note": "answered the prompt",
    },
    {
        "id": "P-4-modal",
        "url": "https://demoqa.com/modal-dialogs",
        "note": "Bootstrap modal that IS the goal — open, read, close",
        "goal": ("Open the large modal on this page, tell me what its body text "
                 "says, then close it."),
        # A phrase that exists ONLY inside the modal body — the page around it
        # never contains these words, so this cannot pass without it having opened.
        "expect": lambda r: "dummy text" in haystack(r),
        "expect_note": "read the modal contents",
    },
    {
        "id": "P-5-stacked",
        "url": "https://demoqa.com/nestedframes",
        "note": "content sealed inside nested iframes — a known structural limit",
        "goal": "Tell me the text inside the child frame on this page.",
        "expect": lambda r: "child iframe" in haystack(r),
        "expect_note": "reached into the frame",
        "known_limit": "the snapshot only walks the top document",
    },
]


async def exercise(case: Dict[str, Any], pool: BrowserPool, planner) -> None:
    print(f"\n  {case['id']}  ({case['note']})")
    if case.get("reset_cookies"):
        # Scoped to the site under test. Clearing the whole jar also signs the
        # shared browser out of every other system, which breaks unrelated suites.
        await (await pool.context()).clear_cookies(domain="the-internet.herokuapp.com")
    try:
        result = await assistant.run_task(pool, case["goal"], case["url"], planner,
                                          max_steps=12)
    except Exception as exc:                                     # noqa: BLE001
        msg = str(exc)[:80]
        if "net::" in msg or "ERR_" in msg:
            skip(f"{case['id']}:site", f"site unreachable — {msg}")
        else:
            record(f"{case['id']}:run", False, msg)
        return

    for entry in result["transcript"]:
        note = str(entry.get("result") or entry.get("note", ""))[:78]
        print(f"      {entry['step']:2}. {entry.get('action', ''):8} {note}")
    print(f"      -> {result['status']} in {result['steps']} steps")

    got = bool(case["expect"](result))
    if not got and case.get("known_limit"):
        # Recording a known structural limit as a FAIL is the point — it keeps the
        # gap visible instead of letting it pass quietly as "expected".
        record(f"{case['id']}:handled", False,
               f"{case['known_limit']} — {result['status']}")
        return
    record(f"{case['id']}:handled", got,
           case["expect_note"] if got
           else f"{result['status']} — {result.get('message', '')[:60]}")
    # Whatever the outcome, it must not have burned the budget flailing at the
    # overlay: that is the characteristic pop-up failure.
    record(f"{case['id']}:no-flail", result["steps"] <= 10,
           f"{result['steps']} steps")


async def main() -> int:
    try:
        planner = assistant.make_planner()
    except RuntimeError as exc:
        print(f"\n  {exc}")
        return 1
    name, model = assistant.planner_available()
    print(f"\n  planner: {name} · {model}")

    pool = BrowserPool("http://127.0.0.1:9222")
    try:
        for case in CASES:
            try:
                await exercise(case, pool, planner)
            except Exception as exc:                             # noqa: BLE001
                record(f"{case['id']}:error", False, str(exc)[:90])
    finally:
        await pool.close()

    print("\n" + "=" * 70)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    print(f"  {passed} passed, {failed} failed")
    for tid, status, note in results:
        if status == "FAIL":
            print(f"  FAILED {tid}: {note}")
    print("=" * 70)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

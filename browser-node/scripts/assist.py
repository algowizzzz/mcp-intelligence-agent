#!/usr/bin/env python
"""
Talk to the free-flow assistant from the command line.

The assistant is built and tested but has no HTTP endpoint yet, so there is no
chat tab in the web app. This is the way to actually use it in the meantime —
and it is also the quickest way to try a goal before deciding whether it is worth
recording as a proper automation.

    ./scripts/assist.py "search for the FCA handbook and tell me the first result"
    ./scripts/assist.py "close the cookie banner and tell me the headline" --url https://bbc.co.uk

It drives the Data Entry Browser, so whatever you are signed into, it is signed
into. That cuts both ways: it can reach anything you can. Read the goal you typed
before pressing enter.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import assistant                                       # noqa: E402
from app.runner import BrowserPool                              # noqa: E402

# So it finds the model key without anyone having to remember the variable.
os.environ.setdefault("ASSISTANT_ENV_FILE",
                      "/Users/saadahmed/Desktop/openoffice/.env")


async def main() -> int:
    parser = argparse.ArgumentParser(description="Ask the assistant to do something.")
    parser.add_argument("goal", help="What you want done, in plain English.")
    parser.add_argument("--url", default="https://www.google.com",
                        help="Where to start (default: Google).")
    parser.add_argument("--steps", type=int, default=assistant.MAX_STEPS,
                        help=f"Step limit (default {assistant.MAX_STEPS}).")
    args = parser.parse_args()

    try:
        planner = assistant.make_planner()
    except RuntimeError as exc:
        print(f"\n  {exc}\n  Point ASSISTANT_ENV_FILE at a .env holding a key.")
        return 1
    _, model = assistant.planner_available()
    print(f"\n  {model}\n  goal: {args.goal}\n  from: {args.url}\n")

    def show(entry):
        """Print each step as it happens — a silent agent is an untrustworthy one."""
        detail = str(entry.get("result") or entry.get("note", ""))[:96]
        print(f"   {entry['step']:2}. {entry.get('action', ''):8} {detail}")

    pool = BrowserPool("http://127.0.0.1:9222")
    try:
        result = await assistant.run_task(pool, args.goal, args.url, planner,
                                          max_steps=args.steps, on_step=show)
    finally:
        await pool.close()

    final = result.get("final", {})
    print(f"\n  → {result['status']} in {result['steps']} steps")
    print(f"  {result.get('message', '')}")
    if final.get("url"):
        print(f"  ended at: {final['url']}")
    if final.get("evidence"):
        print(f"  screenshot: browser-node/data/evidence/{final['evidence']}")
    # `done` is the model's own verdict. Everything above this line is what the
    # page actually did, which is the part worth trusting.
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

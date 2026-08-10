"""What the recorder turns a click into.

The recorder's own translation step has never been tested, and it is where a
whole class of bug lives: the recording looks right, the recipe reads
plausibly, and it fails on the first real row. This suite replays event streams
and asserts on the recipe that comes out — no browser needed.

Run:  .venv/bin/python tests/recorder_build.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import recorder                                         # noqa: E402

ENTRY = "http://127.0.0.1:8900/invoices/new"
results: List[tuple] = []


def record(tid: str, ok: bool, note: str = "") -> None:
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"    {tid:22} {'PASS' if ok else 'FAIL'}  {note}")


def built(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    return recorder.build_recipe(events, ENTRY)


def row_of(recipe: Dict[str, Any]) -> Dict[str, Any]:
    for step in recipe["steps"]:
        if "click_row" in step:
            return step["click_row"]
    return {}


FILL_REF = {"verb": "fill", "target": {"label": "Invoice reference"},
            "value": "bmbm", "label": "Invoice reference"}
OPEN_PICKER = {"verb": "click", "target": {"testid": "find-customer"}, "text": "Find…"}


def main() -> int:
    print("\n  What the recorder builds")

    # The failure this suite was written for. A five-row lookup is quicker to
    # read than to search, so people click the row they can already see. No fill
    # is recorded for the search box, and the row binding used to attach itself
    # to whatever field was typed in last — the invoice reference — so every run
    # hunted the customer list for an invoice number and halted.
    recipe = built([FILL_REF, OPEN_PICKER,
                    {"verb": "click_row", "within": "customer-results",
                     "containing": "CUS-1002"}])
    row = row_of(recipe)
    record("R-1", row.get("containing") == "CUS-1002",
           f"a row picked by hand keeps the text it matched: {row.get('containing')!r}")
    record("R-2", "{invoice_reference}" != row.get("containing"),
           "it does NOT bind to the last field typed in")

    # Search first, then click — the binding is real and should be used.
    recipe = built([FILL_REF, OPEN_PICKER,
                    {"verb": "fill", "target": {"testid": "customer-search"},
                     "value": "CUS-1002", "label": "Customer search"},
                    {"verb": "click_row", "within": "customer-results",
                     "containing": "CUS-1002"}])
    row = row_of(recipe)
    record("R-3", row.get("containing", "").startswith("{"),
           f"a searched-for row becomes a placeholder: {row.get('containing')!r}")
    record("R-4", "invoice_reference" not in row.get("containing", ""),
           "and the placeholder is the search field, not the reference")

    # A partial match still counts: you type a name, the row also carries an id
    # and a region, and the row text contains what you typed.
    recipe = built([FILL_REF, OPEN_PICKER,
                    {"verb": "fill", "target": {"testid": "customer-search"},
                     "value": "Contoso", "label": "Customer search"},
                    {"verb": "click_row", "within": "customer-results",
                     "containing": "CUS-1002 Contoso Manufacturing Inc AMER"}])
    row = row_of(recipe)
    record("R-5", row.get("containing", "").startswith("{"),
           f"a value found inside a longer row still binds: {row.get('containing')!r}")

    # The container must survive, or the step matches rows anywhere on the page.
    record("R-6", row.get("within") == "customer-results",
           "the row stays scoped to its own table")

    print("\n" + "=" * 62)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    print(f"  {passed} passed, {failed} failed")
    print("=" * 62)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

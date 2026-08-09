"""
Authoring routes: upload, export, version history, retirement (REQ-21).

The claim being tested is narrow and important: **nothing an automation has ever
been is destroyed.** Publishing a change keeps the old body, retiring keeps
everything, and the recipe that any past version ran can still be produced on
demand. A version number that increments while the thing it numbers is
overwritten is worse than no versioning at all, because it looks like a record.

Also tested: a hand-written YAML is a first-class way in, held to exactly the
same validation as a recorded one — no weaker, so a bad file cannot enter the
catalogue and fail later in front of a user.

Run:  ../browser-node/.venv/bin/python tests/authoring.py
"""
from __future__ import annotations

import os
import re
import sys

import httpx

APP = os.getenv("UNDERSTUDY_APP", "http://127.0.0.1:8080")
ACME = "http://127.0.0.1:8900"
results: list = []


def record(tid: str, ok: bool, note: str = "") -> None:
    results.append((tid, "PASS" if ok else "FAIL", note))
    print(f"  {tid:8} {'PASS' if ok else 'FAIL'}  {note}")


GOOD_RECIPE = """
id: uploaded_payment
description: Record a supplier payment, written by hand
entry_url: {acme}/payments/new
key: supplier_ref
category: Finance
target_system: Acme Billing
minutes_saved: 3
inputs:
  - name: supplier_ref
    example: SUP-9001
  - name: amount_paid
    example: '250.00'
steps:
  - goto: '{{{{ entry_url }}}}'
  - fill:
      selector: '#supplier_ref'
      value: '{{supplier_ref}}'
  - fill:
      selector: '#paid_amount'
      value: '{{amount_paid}}'
  - click:
      testid: save-payment
    submit: true
""".format(acme=ACME)

# Two ways to be invalid, both of which must be caught BEFORE the catalogue:
# no submit step at all, and a key that isn't one of the declared inputs.
NO_SUBMIT = GOOD_RECIPE.replace("    submit: true\n", "")
BAD_KEY = GOOD_RECIPE.replace("key: supplier_ref", "key: not_a_column")


def main() -> int:
    with httpx.Client(base_url=APP, timeout=60, follow_redirects=True,
                      trust_env=False) as c:
        print("\nSetup")
        email = f"author.{os.urandom(3).hex()}@acme.test"
        r = c.post("/register", data={"name": "Ada Author", "email": email,
                                      "password": "understudy-2026",
                                      "org_name": "Acme Corporation"})
        if "signin" in str(r.url) or r.status_code >= 400:
            record("V-00", False, f"could not register ({r.status_code})")
            return 1
        record("V-00", True, "signed in as the first user")

        print("\nUploading a hand-written recipe")
        r = c.post("/assistant/upload", data={"pasted": GOOD_RECIPE})
        aid = None
        m = re.search(r"/automations/(aut_[A-Za-z0-9]+)", str(r.url))
        if m:
            aid = m.group(1)
        record("V-01", bool(aid), f"published without recording — {str(r.url)[-40:]}")
        if not aid:
            return 1

        body = c.get(f"/automations/{aid}").text
        record("V-02", "Uploaded payment" in body or "uploaded" in body.lower(),
               "appears in the catalogue")

        print("\nValidation is not weaker for uploads")
        r = c.post("/assistant/upload", data={"pasted": NO_SUBMIT})
        record("V-03", "/automations/aut_" not in str(r.url),
               "a recipe with no submit step is refused")
        r = c.post("/assistant/upload", data={"pasted": BAD_KEY})
        record("V-04", "/automations/aut_" not in str(r.url),
               "a key that isn't in the data is refused")
        r = c.post("/assistant/upload", data={"pasted": "this: [is not: valid"})
        record("V-05", "/automations/aut_" not in str(r.url), "malformed YAML is refused")
        r = c.post("/assistant/upload", data={"pasted": ""})
        record("V-06", "/automations/aut_" not in str(r.url), "an empty upload is refused")

        print("\nExport")
        r = c.get(f"/automations/{aid}/versions/1/recipe.yaml")
        yaml_text = r.text
        record("V-07", r.status_code == 200 and "supplier_ref" in yaml_text,
               f"v1 recipe downloads ({len(yaml_text)} bytes)")
        record("V-08", "attachment" in r.headers.get("content-disposition", ""),
               "served as a download, not a page")

        print("\nA second version keeps the first")
        improved = GOOD_RECIPE.replace("minutes_saved: 3", "minutes_saved: 7")
        r = c.post("/assistant/upload", data={"pasted": improved, "automation_id": aid})
        record("V-09", f"/automations/{aid}" in str(r.url), "re-uploaded over the same automation")

        hist = c.get(f"/automations/{aid}/versions").text
        record("V-10", "v2" in hist and "v1" in hist, "both versions listed")

        v1 = c.get(f"/automations/{aid}/versions/1/recipe.yaml").text
        v2 = c.get(f"/automations/{aid}/versions/2/recipe.yaml").text
        # This is the assertion the whole feature exists for: v1's body survived
        # v2 being published, and the two are genuinely different documents.
        record("V-11", v1 != v2 and "minutes_saved: 3" in v1,
               "v1 still returns its ORIGINAL body, not v2's")
        record("V-12", "minutes_saved: 7" in v2, "v2 returns the new body")

        print("\nSample files")
        r = c.get(f"/automations/{aid}/sample.csv")
        lines = [ln for ln in r.text.strip().splitlines() if ln]
        record("V-18", r.status_code == 200 and lines[0].startswith("supplier_ref"),
               f"columns match the recipe: {lines[0] if lines else 'none'}")
        keys = [ln.split(",")[0] for ln in lines[1:]]
        # A sample whose rows share a key would be skipped as a duplicate on the
        # user's very first upload — the opposite of what it is there to teach.
        record("V-19", len(keys) == len(set(keys)),
               f"example rows carry distinct keys: {keys}")

        print("\nAuthor-supplied sample files")
        good = ("supplier_ref,amount_paid\n"
                "SUP-9001,250.00\nSUP-9002,410.00\n")
        r = c.post("/assistant/upload",
                   data={"pasted": GOOD_RECIPE, "automation_id": aid},
                   files={"sample_file": ("sample.csv", good, "text/csv")})
        served = c.get(f"/automations/{aid}/sample.csv").text
        record("V-20", "SUP-9001" in served and "SUP-9002" in served,
               "the author's file is served, not a generated one")

        # A sample whose columns don't match the recipe is worse than none: every
        # new user downloads a file guaranteed to fail on their first attempt.
        r = c.post("/assistant/upload",
                   data={"pasted": GOOD_RECIPE, "automation_id": aid},
                   files={"sample_file": ("bad.csv", "nope,wrong\n1,2\n", "text/csv")})
        record("V-21", "error=" in str(r.url) or "missing these columns" in r.text,
               "a sample with the wrong columns is refused")
        still = c.get(f"/automations/{aid}/sample.csv").text
        record("V-22", "SUP-9001" in still, "the good sample survived the bad upload")

        print("\nRetirement keeps everything")
        r = c.post(f"/automations/{aid}/retire", data={"reason": "Replaced by the portal"})
        page = c.get(f"/automations/{aid}").text
        record("V-13", "Retired" in page and "Replaced by the portal" in page,
               "shown as retired, with the reason")

        cat = c.get("/catalog").text
        record("V-14", "Uploaded payment" not in cat, "gone from the catalogue")

        r = c.post(f"/automations/{aid}/run", data={"supplier_ref": "X", "amount_paid": "1"})
        record("V-15", r.status_code >= 400 or "retired" in r.text.lower(),
               "cannot be run while retired")

        still = c.get(f"/automations/{aid}/versions/1/recipe.yaml")
        record("V-16", still.status_code == 200 and "supplier_ref" in still.text,
               "every version still downloadable after retirement")

        r = c.post(f"/automations/{aid}/restore")
        page = c.get(f"/automations/{aid}").text
        record("V-17", "Retired" not in page.split("<div class=\"tabs\">")[0],
               "can be put back")

        print("\nBuild with chat")
        page = c.get("/assistant?tab=chat").text
        record("V-23", "Build with chat" in page and "Build with recording" in page,
               "both sub-tabs are on the Assistant page")
        # "Start from" is deliberately gone — see V-31. What makes this a
        # conversation is the running thread plus a composer, not an entry point.
        record("V-24", "Conversation" in page and 'id="composer"' in page,
               "the chat tab is a conversation with a message box")
        rec = c.get("/assistant?tab=record").text
        record("V-25", "Record it" in rec and "Conversation" not in rec,
               "the recording tab shows recording, not chat")
        # People paste credentials into chat boxes. Say so before they do.
        record("V-26", "Don't paste passwords here" in page,
               "the chat tab warns against pasting passwords")
        # The URL box is gone on purpose: "enter an address first" is our
        # plumbing showing through. Nobody thinks in entry points.
        record("V-31", 'id="url"' not in page and "Try one of these" in page,
               "no URL field; suggestions are in the empty conversation")

        # Opening with NO url — it should work out where to go from what is said.
        blank = c.post("/api/chat", json={})
        blank_id = blank.json().get("chat_id") if blank.status_code == 200 else None
        record("V-32", bool(blank_id), "a conversation opens with no starting page")
        if blank_id:
            opener = [m for m in blank.json().get("messages", [])
                      if m["who"] == "assistant"]
            text = opener[-1]["text"] if opener else ""
            # It should say what it already knows about, from the catalogue —
            # grounded in our data rather than the model's guess at an address.
            record("V-33", "know about" in text and "Create invoice" in text,
                   "it opens by naming the systems we actually hold")
            c.post(f"/api/chat/{blank_id}/close")

        started = c.post("/api/chat", json={"url": f"{ACME}/invoices"})
        chat_id = started.json().get("chat_id") if started.status_code == 200 else None
        record("V-28", bool(chat_id), f"a conversation opens ({started.status_code})")
        if chat_id:
            said = c.post(f"/api/chat/{chat_id}/say",
                          json={"message": "What is the heading of this page?"})
            msgs = said.json().get("messages", [])
            reply = [m for m in msgs if m["who"] == "assistant"][-1]["text"] if msgs else ""
            record("V-29", "invoice" in reply.lower(),
                   f"it answers a question about the live page: {reply[:60]!r}")
            # The page must still be there for the NEXT message — that is the
            # whole difference between a conversation and a one-shot task.
            again = c.post(f"/api/chat/{chat_id}/say",
                           json={"message": "What is the URL you are on?"})
            record("V-30", again.status_code == 200
                   and len(again.json().get("messages", [])) > len(msgs),
                   "the session survives to a second message")
            c.post(f"/api/chat/{chat_id}/close")

        # Free-flow is gated on `author`, not `run`. An open-ended agent pointed at
        # a browser signed in to a finance system is not the same thing as running
        # a reviewed recipe, and must not be handed to everyone who can press Start.
        with httpx.Client(base_url=APP, timeout=30, follow_redirects=True,
                          trust_env=False) as guest:
            member_email = f"member.{os.urandom(3).hex()}@acme.test"
            invited = c.post("/admin/invite",
                             data={"email": member_email, "role": "member"})
            m = re.search(r"/register\?token=([A-Za-z0-9_\-]+)", invited.text)
            if not m:
                record("V-27", False, "could not issue an invite to test the gate")
            else:
                token = m.group(1)
                # Register with the SAME address the invite was issued to, or the
                # token is rejected, the client is never signed in, and the gate
                # test silently measures a redirect to the sign-in page instead.
                guest.post(f"/register?token={token}",
                           data={"name": "Mo Member", "email": member_email,
                                 "password": "understudy-2026", "token": token})
                who = guest.get("/home").text
                signed_in = "Mo" in who
                r = guest.post("/assistant/chat",
                               data={"goal": "read the page",
                                     "url": "http://127.0.0.1:8900/"})
                blocked = r.status_code == 403 or "author" in r.text.lower()
                record("V-27", signed_in and blocked,
                       "a member without 'author' cannot start a free-flow task"
                       if signed_in else "the member was never signed in — test setup")

    print("\n" + "=" * 62)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    print(f"  {passed}/{len(results)} passed")
    for tid, status, note in results:
        if status == "FAIL":
            print(f"  FAILED {tid}: {note}")
    print("=" * 62)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

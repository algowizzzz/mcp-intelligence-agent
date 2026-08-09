# platform/tests/e2e.py — 24 assertions

**Proves:** the product works end to end for a real person in a real browser —
marketing, sign-up, catalogue, running an automation, permissions, admin.

Driven with Playwright against a running server. Takes screenshots as it goes
(`/tmp/understudy-shots`), which is how the `.hero` CSS collision was caught —
the HTML was valid and every assertion passed, but the page looked wrong.

```bash
cd platform && ../browser-node/.venv/bin/python tests/run_suite.py     # all suites
```

| Id | What it proves |
|---|---|
| M-01…M-03 | Marketing, pricing and security pages render, and the positioning line is present |
| T-01 | A new account lands on the **guide**, not an empty dashboard |
| T-02 | Catalogue is reachable and grouped |
| T-04 | A wrong password is rejected; the right one signs in |
| T-05, T-06 | A member sees only what they are granted; an admin sees everything |
| T-07a, T-07b | Catalogue lists at volume and the category filter narrows it |
| T-08 | An automation page shows its inputs and run controls |
| T-09 | A practice run is recorded and labelled as practice |
| T-10 | A real run enters records and reports per-row results |
| T-11… | Run history, evidence links, admin console, invite flow, audit log |

## Notable

**T-07 needs the volume catalogue.** A real install seeds two automations; the
suite sets `UNDERSTUDY_DEMO_CATALOGUE=1` so search, filters and grouping are
proven at ~29 entries. Handing a customer 27 automations that don't exist reads
as a broken product, so that seed is opt-in.

**T-01 changed** when new accounts started landing on `/guide?welcome=1`. The
assertion was updated deliberately, not relaxed: a dashboard of zeroes teaches a
new user nothing.

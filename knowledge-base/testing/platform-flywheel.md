# platform/tests/flywheel.py — 11 assertions

**Proves:** somebody who is not an engineer can teach the product a new job, and
the thing they taught then actually runs.

This is the suite that matters most commercially. The catalogue only fills if
non-technical people can add to it; if this breaks, the product is a fixed set of
automations somebody has to build for you.

| Id | What it proves |
|---|---|
| F-00 | Signed in as owner |
| F-01 | *Record supplier payment* starts as **Not recorded** |
| F-02 | Recording starts and a browser tab opens on the target |
| F-03 | The human's own run enters exactly **one** record |
| F-04 | Actions are captured live while the person works |
| F-05 | The review screen is reached |
| F-06 | Values typed became **named inputs**, so it works for a spreadsheet |
| F-07 | The step list was captured |
| F-08 | Publishing marks it Ready and writes a version |
| F-09 | The newly taught automation runs a 3-row file |
| F-10 | Exactly 4 records added by this run (1 human + 3 automated) |

## Notable

**"Record supplier payment" is deliberately left unbuilt** in the seed. It is
this suite's subject and the best live demo there is. Seeding it as Ready was
tried and reverted — a working demonstration is worth more than one extra
catalogue row.

**F-03 and F-10 count deltas, not totals.** The demo system is long-lived; a test
that demands it start empty either fails on its own history or has to destroy
data to pass.

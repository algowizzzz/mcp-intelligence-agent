# Known issues — what is failing, and why

Current as of the last full run. Nothing here is hidden behind a skipped test or
a relaxed assertion; a failing case stays failing until it is fixed.

## Failing

### `chat_journeys` J-4 — starting a YouTube video, 8/9

The assistant cannot get the video playing within a turn's 12 actions.

**It was passing for the wrong reason.** In the run where it went green, the
transcript shows the assistant *also* ran out of steps — YouTube had simply
autoplayed. Autoplay depends on the browser's engagement score for the domain, so
the assertion was measuring Chrome's autoplay policy rather than anything we did.
Once autoplay stopped kicking in, the truth showed.

That makes it a genuine gap, not a regression: it has never actually started a
video. Likely fixes, in order of appeal: allow `press` to send Space or `k`
(YouTube's own play shortcut) rather than only Enter/Escape/Tab; or raise the
per-turn budget for media pages, which are click-heavy before anything happens.

Worth remembering: **a test that passes because of something you did not control
is not passing.** This is the third time in this repo an assertion has been green
for a reason unrelated to the code — see
[test-integrity.md](test-integrity.md).

The rest pass: 92 platform assertions, 55 browser-node, 8 of 9 journeys.

The two long-standing failures documented here (demoqa typing into an `<a>`, and
the P-4 modal) were **one bug**, found on 2026-08-09:

`SNAPSHOT_JS` ended with `})()` — an immediately-invoked function expression. It
called itself with no arguments, so Playwright's argument was silently discarded
and the per-frame `off` offset **never applied**. Every document numbered its
elements from 1, refs collided across frames, and a ref could resolve to an
element in a different document — which is exactly the "duplicate `data-bn-ref`"
symptom that resisted two earlier fixes.

Removing the trailing `()` fixed it. Lesson worth keeping: an argument that is
silently ignored produces behaviour that looks like a race condition. If a value
you pass never arrives, check that the thing receiving it is actually being
called with it.

## Flaky, not failing


- **The shared Chrome profile.** All browser-node suites drive one browser. A
  suite that clears cookies signs another out. Cookie clearing is now scoped to a
  single domain, and `assistant_loop` establishes its own session.
- **A killed run can wedge Chrome.** If `connect_over_cdp` hangs, kill the
  browser (`pkill -f remote-debugging-port=9222`), relaunch, close restored tabs.
- **The demo SaaS drops sessions on restart.** Every recipe then halts with "You
  are signed out of the target system". `run_suite.py` signs the browser back in
  before starting.

## Not tested at all

Stated plainly, because an untested area that nobody names becomes an area
everybody assumes is covered.

- **The free-flow assistant has no HTTP endpoint**, so it is not browser-tested.
  Exercised in-process and via `scripts/assist.py` only.
- **No load or concurrency testing.** Nobody has run two batches at once.
- **The Postgres path is untested.** SQLite only.
- **No self-healing check** — when a target page changes, a recipe breaks.
  Loudly, but it breaks.
- **No security testing** beyond design. No pen test, no dependency audit.
- **No real authenticated business system.** Every target is either a public
  practice site or the demo app in this repo. Nothing behind SSO or MFA, which is
  the product's own positioning.
- **Chrome only**, by design.

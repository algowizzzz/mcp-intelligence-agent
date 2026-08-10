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

### YouTube's search box, through the chat only

Unresolved, and worth writing down properly because the shape of it is unusual.

Ask the chat to search YouTube and every `type` and `click` on the search input
times out — seven attempts, on a freshly restarted browser with one tab open.
The run ends safely (nothing is entered) but the job cannot be done.

The same element, in the same browser, in the same context, filled by hand from
a script, works **every time**. Six hypotheses were tested and all six were
wrong:

| Hypothesis | Result |
|---|---|
| Stale `data-bn-pass`, so the locator matches nothing | Matched 1, filled fine |
| The model call between snapshot and action lets the page re-render | Tested at 0s, 3s, 8s — all fine |
| The tab is backgrounded, so the stability wait never settles | Filled fine backgrounded |
| A duplicate or detached clone carries the same ref | Exactly one node, connected, visible, 515×24 |
| `DIALOG_JS` (the session page has it, a plain page does not) | Four alternating trials, all fine |
| The browser was loaded (30+ tabs) | Same failure on a clean browser, one tab |

`force=True` was added as a last resort for both verbs and **still** times out,
which is the strangest part: force skips the actionability waits entirely, so
what remains is not a busy page.

What is NOT ruled out: something about the page as the conversation loop drives
it that a standalone script does not reproduce. The next thing to try is
capturing a Playwright trace from inside a live turn rather than reasoning about
it from outside.

**Workaround that works today:** skip the search box — "open
https://www.youtube.com/results?search_query=mrbeast" navigates straight to
results, and `goto` has never been the problem.

## Flaky, not failing

### `assistant_popups` scores 7–9/10 on a loaded machine

Five consecutive runs on 2026-08-10 gave 8, 7, 7, 9 and 8 out of 10, with a
different test failing each time and the same message every time: *"Stopped: the
action was carried out once and the page shows no error"* — the repeat-refusal
rail.

**One of those runs had the code under test removed** (`git stash`) and scored
the same 7/10, which is the only reason to trust the diagnosis: this is the
machine, not the change. Chrome was at 28 tabs, browser-node had died, and
several suites plus ad-hoc scripts had been driving one browser all evening.

The shape is worth understanding, because it will come back. Under load a page
responds slowly, the action lands but the page has not visibly moved, the model
tries the same thing again, the rail refuses it as "already worked", and the run
escalates to stuck. The rail is right in principle and the run is still safe —
nothing is double-entered — but a busy browser turns a recoverable step into a
dead run.

**Before trusting any number from a model-driven suite, restart the automation
Chrome and check the tab count.** A suite result from a loaded browser measures
the browser.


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

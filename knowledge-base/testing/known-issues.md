# Known issues — what is failing, and why

Current as of the last full run. Nothing here is hidden behind a skipped test or
a relaxed assertion; a failing case stays failing until it is fixed.

## Failing

### `assistant_real_sites` — demoqa form, 15/17

```
FAILED demoqa-form:finished: stuck — tried to type 'First Name' 4 times
```

**Symptom.** The snapshot lists ref 3 as `input:text` named "First Name". By the
time the action executes, `document.querySelector('[data-bn-ref="3"]')` in the
same frame returns an `<a>`. `fill()` refuses, the model retries the same ref,
and the circularity guard stops the run.

**Diagnosis so far.** Two elements end up carrying the same `data-bn-ref`, so the
locator picks whichever comes first in document order. Two fixes were applied and
neither closed it:

1. Refs are now cleared in **every frame** before any are assigned — clearing
   only within each pass let a number exist twice across documents.
2. `type` resolves only to fillable tags
   (`input`/`textarea`/`[contenteditable]`), so a collision cannot land text in a
   link.

Still reproduces, which means the duplicate is created *after* the snapshot —
most likely demoqa's React tree re-rendering under advertising load between the
snapshot and the action.

**Severity: low, but real.** It fails safely — the run halts, nothing is entered,
and the operator gets a clear reason. No data is at risk. It is contained to one
ad-heavy third-party page.

**Next step.** Stamp each snapshot with a pass token
(`data-bn-ref="7:a41f"`) and have `_perform` require the token to match. A ref
from a stale pass then resolves to nothing and is reported as stale, instead of
silently resolving to whatever inherited the number.

### `assistant_popups` — P-4 large modal, 9/10

```
FAILED P-4-modal:handled: stuck — the action was carried out once…
```

**Intermittent.** Two consecutive runs gave 8/10 then 9/10 with different cases
failing. demoqa reflows continuously under ads, so a click target is never
"stable" for Playwright's actionability check. There is one scroll-and-retry
before giving up.

**Severity: low.** Internal admin tools do not carry advertising, which is the
whole cause. Worth remembering when reading a red result on this suite: check
whether it reproduces before treating it as a regression.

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

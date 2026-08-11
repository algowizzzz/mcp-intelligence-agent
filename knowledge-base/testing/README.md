# Testing — index

**12 suites, 176 assertions.** Platform 92, browser-node 84.

Every suite is integration or end-to-end: driven through the real HTTP surface or
a real browser against a real page. There are no unit tests, deliberately — the
risky parts of this system are the seams (browser ↔ runner, platform ↔ node,
model ↔ page), not the functions.

## The one rule

**Verify against the page, never against the code's own account of itself.**

A test that asserts on what the harness reported, or on what a model claimed it
did, proves nothing. This has been got wrong here twice, and both times a suite
was passing while the thing it tested was broken. See
[test-integrity.md](test-integrity.md) — read it before writing a new assertion.

## Suites

| Suite | Doc | Count | Proves |
|---|---|---|---|
| `platform/tests/e2e.py` | [platform-e2e.md](platform-e2e.md) | 24 | The whole product as a user in a browser |
| `platform/tests/flywheel.py` | [platform-flywheel.md](platform-flywheel.md) | 11 | Record → review → publish → run what you just taught |
| `platform/tests/approvals.py` | [platform-approvals.md](platform-approvals.md) | 13 | Separation of duties |
| `platform/tests/schedules.py` | [platform-schedules.md](platform-schedules.md) | 10 | Recurring runs, no double entry across fires |
| `platform/tests/authoring.py` | [platform-authoring.md](platform-authoring.md) | 34 | Upload, export, versions, retirement, samples |
| `browser-node/tests/assistant_loop.py` | [assistant-loop.md](assistant-loop.md) | 14 | The agent loop, no API key needed |
| `browser-node/tests/real_sites.py` | [recorder-real-sites.md](recorder-real-sites.md) | 17 | The recorder, on sites we did not build |
| `browser-node/tests/assistant_real_sites.py` | [assistant-real-sites.md](assistant-real-sites.md) | 17 | The live model doing real jobs, honestly |
| `browser-node/tests/assistant_popups.py` | [assistant-popups.md](assistant-popups.md) | 10 | Overlays, native dialogs, modals, frames |
| `browser-node/tests/chat_journeys.py` | [chat-journeys.md](chat-journeys.md) | 9 | Whole jobs, in conversation, on real sites |
| `browser-node/tests/recorder_build.py` | [bugs-found.md](bugs-found.md) | 6 | What the recorder turns a click into |
| `browser-node/tests/speech.py` | [../11-dictation.md](../11-dictation.md) | 11 | Dictation and live partials, on speech this suite generates itself |

Also: [known-issues.md](known-issues.md) — what is currently failing or flaky,
and why. [bugs-found.md](bugs-found.md) — the defects testing actually caught,
which is the argument for all of it.

## Running everything

**Platform** — five suites, each against a throwaway database and its own server:

```bash
cd platform && ../browser-node/.venv/bin/python tests/run_suite.py
```

**browser-node** — needs `:3003`, the demo SaaS on `:8900`, and Chrome on `:9222`:

```bash
cd browser-node
export ASSISTANT_ENV_FILE=/Users/saadahmed/Desktop/openoffice/.env
.venv/bin/python tests/assistant_loop.py
.venv/bin/python tests/real_sites.py
.venv/bin/python tests/assistant_real_sites.py
.venv/bin/python tests/assistant_popups.py
.venv/bin/python tests/chat_journeys.py
.venv/bin/python tests/recorder_build.py     # no browser, no key
.venv/bin/python tests/speech.py             # macOS only (uses `say`)
```

Only `assistant_loop` runs without a model key — it uses a scripted planner, on
purpose, because the loop is the part most likely to have bugs and it would be
silly to be unable to test it just because no provider is configured.

## Why each suite is isolated

`run_suite.py` gives every platform suite **its own database and its own server**,
and signs the automation browser in to the demo system before starting.

Both were learned the hard way. Every suite claims the first account
(registration is invite-only afterwards), so a shared database meant whichever
ran second found sign-up gone. And restarting the demo SaaS drops its in-memory
sessions, after which every recipe halts with *"You are signed out of the target
system"* and four suites fail for a reason that has nothing to do with the code.

**A suite should establish the state it depends on rather than inherit it from
whatever happened to be running earlier.**

## House style

- One `record(id, ok, note)` per assertion. No asserts that stop the run — a
  suite should report everything it found, not the first thing that broke.
- Printed summary, exit non-zero on failure.
- A third-party site being unreachable is **SKIP**, not FAIL. It says nothing
  about our code.
- Say what the test *proves*, not what it does.
- If a capability is added, test it somewhere you did not write the HTML.

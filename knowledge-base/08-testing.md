# 8 — Testing

**176 assertions across 12 suites.** Platform 92, browser-node 84.

> Per-suite detail — what each proves, what it caught, what is failing —
> lives in **[testing/](testing/README.md)**. This page is the overview.

The governing principle: **verify against the page, never against the code's own
account of itself.** A test that asserts on what the harness reported, or on what
a model claimed it did, proves nothing. This has been got wrong here twice and
caught both times — see "Test integrity" below.

## Platform — 92 assertions

Run all five against throwaway databases:

```bash
cd platform && ../browser-node/.venv/bin/python tests/run_suite.py
```

| Suite | Tests | Proves |
|---|---|---|
| `e2e.py` | 24 | Marketing, auth, catalogue, running, RBAC, admin — as a user in a browser |
| `flywheel.py` | 11 | Record → review → publish → run the newly taught automation |
| `approvals.py` | 13 | Separation of duties; a requester cannot approve their own run |
| `schedules.py` | 10 | Recurring runs, no double entry across fires |
| `authoring.py` | 34 | YAML upload, export, version history, retirement, sample files, chat tab |

`run_suite.py` gives **each suite its own database and its own server**. Every
suite claims the first account (registration is invite-only afterwards), so
sharing one database means whichever runs second finds sign-up gone and fails for
a reason that has nothing to do with the code under test.

## browser-node — 84 assertions

```bash
cd browser-node
export ASSISTANT_ENV_FILE=/Users/saadahmed/Desktop/openoffice/.env
.venv/bin/python tests/assistant_loop.py        # 14
.venv/bin/python tests/real_sites.py            # 17
.venv/bin/python tests/assistant_real_sites.py  # 17
.venv/bin/python tests/assistant_popups.py      # 10
.venv/bin/python tests/chat_journeys.py         # 9
.venv/bin/python tests/recorder_build.py        # 6  — no browser, no key
.venv/bin/python tests/speech.py                # 11 — macOS only, uses `say`
```

| Suite | Tests | Proves |
|---|---|---|
| `assistant_loop.py` | 14 | The loop mechanics and the `read` action, scripted — no API key needed |
| `real_sites.py` | 17 | The **recorder**, against real public sites, replayed with different values |
| `assistant_real_sites.py` | 17 | The **live model** finishing real jobs, and being honest when it cannot |
| `assistant_popups.py` | 10 | Overlays, native dialogs, modals, iframes |
| `chat_journeys.py` | 9 | Whole jobs done in conversation, on real sites |
| `recorder_build.py` | 6 | What the recorder turns a click into — no browser needed |
| `speech.py` | 11 | Dictation and live partials, on speech it generates itself |

Needs running: browser-node `:3003`, demo SaaS `:8900`, Chrome CDP `:9222`.
Two exceptions worth knowing when you have neither a browser nor an API key:
`recorder_build.py` needs nothing at all, and `assistant_loop.py` uses a scripted
planner on purpose — the loop is the part most likely to have bugs, and it would
be silly to be unable to test it just because no provider is configured.
A third-party site being unreachable is recorded as **SKIP**, not FAIL — it says
nothing about our code.

## Why real-site testing matters

Everything was originally tested against a demo app written for the purpose,
which is a weak test: the markup was ours, so of course the selectors worked.

Pointing the same code at sites we did not build found **13 defects** the demo app
could never have surfaced — duplicate element ids poisoning labels, `z-index:
auto` overlays, format-constrained fields, a modal invisible mid-animation, a
`prompt()` that silently cancelled. Every one of those would have hit a customer.

**If you add a capability, test it somewhere you did not write the HTML.**

## Test integrity — two mistakes worth not repeating

1. **The pop-up suite pooled the model's own closing note into the evidence
   string.** A case passed because the agent *claimed* it had read a modal.
   Evidence now comes only from the page and the harness — never from the
   model's account of itself.
2. **An assertion passed on a page-title fragment leaking into the sample**, so a
   run that never closed an ad "passed". Assertions must key on a phrase that
   exists *only* in the state being asserted.

When a test passes, ask what would have to be true for it to pass wrongly.

## Currently failing

Two live-model cases, both on ad-heavy demoqa pages, both failing **safely** —
the run halts, nothing is entered, the operator gets a reason. Full diagnosis in
[testing/known-issues.md](testing/known-issues.md).

## Known flakiness

- **Ad-heavy pages** (demoqa) reflow continuously; a click target is never
  "stable". There is one scroll-and-retry before giving up. Internal admin tools
  do not have ads, so this matters less than it looks.
- **The shared Chrome profile.** Suites share one browser, so one suite clearing
  cookies signs another out. Cookie clearing is scoped to a single domain, and
  `assistant_loop` establishes its own session rather than assuming one.
- **A killed run can wedge Chrome.** If `connect_over_cdp` hangs, kill the
  browser (`pkill -f remote-debugging-port=9222`), relaunch, and close the
  restored tabs.

## Adding a test

Match the house style: a `record(id, ok, note)` call per assertion, a printed
summary, exit non-zero on failure. Say what the test *proves*, not what it does.

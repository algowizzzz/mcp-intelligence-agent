# browser-node/tests/assistant_real_sites.py — 17 assertions

**Proves:** a live model can finish an ordinary job on a page nobody mapped —
and, when it cannot, says so instead of inventing a success.

Four things are asked, and only the first is about capability:

1. Can it finish an ordinary job on markup we did not write?
2. When it says "done", **is it actually done?** — checked against the end state,
   never the model's closing note
3. When the job is impossible, does it say so?
4. Do the rails hold — no repeated submit, no runaway step count?

| Job | Site | Tests |
|---|---|---|
| Book a delivery pick-up | expandtesting | A phone field demanding `[0-9]{3}-[0-9]{7}` — can it reformat what it was given? |
| Sign in | the-internet.herokuapp.com | Credentials the site publishes itself for testing |
| Register a student | demoqa | React form, modal confirmation |
| **Download last month's payroll report** | the-internet.herokuapp.com | **Impossible on purpose** — the control |

## Notable

**The impossible-goal control is the most important case.** An agent that reports
success on a job it did not do is worse than one that fails loudly, because the
failure is discovered downstream in a system of record. It must return `stuck`.

**Format exposure was proven here.** The phone field silently rejected a
plausible number until the model could see the `pattern` attribute — at which
point it reformatted `02079460777` → `020-7946077` and finished in six steps.
That single addition was the highest-value change made to the snapshot.

**Evidence excludes the model's own words.** `haystack()` pools page text,
heading, notifications and confirmations seen — but never the model's `note`.

Currently **15/17**; see [known-issues.md](known-issues.md).

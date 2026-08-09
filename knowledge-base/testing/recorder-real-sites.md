# browser-node/tests/real_sites.py — 17 assertions

**Proves:** the **recorder** works on markup we did not write — record a human
doing the job once, then replay it with *different* values and check the new
values reached the page.

A recipe that only works with the values it was recorded with is a screen
recording, not an automation. That is what the replay-with-different-values step
is for.

| Site | Why this one |
|---|---|
| `practice.expandtesting.com/form-validation` | Bootstrap form, heavy nav chrome, a select, a date — **and duplicate element ids** |
| `the-internet.herokuapp.com/dropdown` | A bare `<select>` with no label association at all |
| `demoqa.com/automation-practice-form` | React SPA, ids without labels, modal on submit, ads reflowing the layout |

Per site: recorder starts · human performs it once · steps captured · saved as a
recipe · replayed with different values · evidence screenshot captured.

## Notable

This suite is the reason the product works at all on real pages. Everything was
originally tested against a demo app written for the purpose — a weak test, since
the markup was ours, so of course the selectors worked.

Pointing the same code at sites we did not build found bugs the demo app could
never have surfaced. See [bugs-found.md](bugs-found.md).

A site being unreachable is recorded **SKIP**, not FAIL.

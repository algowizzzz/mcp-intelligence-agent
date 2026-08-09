# Test integrity — read before writing an assertion

Two suites in this repo have passed while the thing they tested was broken. Both
mistakes are easy to make and neither is visible in a green summary.

## Mistake 1 — trusting the model's own account

The pop-up suite built its evidence string like this:

```python
# WRONG
return " ".join([
    final["text"], final["heading"],
    result["message"],                                    # the model's summary
    " ".join(e.get("note", "") for e in result["transcript"]),   # the model talking
]).lower()
```

A case then passed because the agent **said** it had read the modal. The words it
was checked against were words it had written itself.

```python
# RIGHT — evidence only, nothing the model wrote about itself
return " ".join([
    f["text"], f["heading"], f["title"],
    " ".join(f["notifications"]),
    " ".join(f["confirmation_seen"]),
    " ".join(str(e.get("result") or "") for e in transcript),   # harness-written
    " ".join(str(e.get("note") or "") for e in transcript
             if e.get("action") == "confirm"),                  # harness-written
]).lower()
```

`note` is the model. `result` and the `confirm` entries are written by the
harness from what actually happened.

## Mistake 2 — asserting on a phrase that exists elsewhere on the page

The entry-ad case checked for `"entry ad"` in the page text. That phrase is in
the page **title**, which is present whether or not the ad was ever closed. A run
that flailed for 25 steps and never closed anything passed.

The fix was to assert on a phrase that exists **only** in the state being
asserted — text from beneath the ad, plus `status == "done"`.

The same trap caught the modal case: `"large modal"` is a button label on the
page, so it was present before the modal ever opened. Changed to `"dummy text"`,
which appears only inside the modal body.

## The rule

> **When a test passes, ask what would have to be true for it to pass wrongly.**

If the answer is "nothing much", the assertion is too loose.

## Practical checks

- **Does the string I'm asserting on exist before the action?** If yes, it proves
  nothing.
- **Who wrote the text I'm searching?** If the model wrote it, it isn't evidence.
- **Would this pass on an empty page?** Several early assertions would have.
- **Does a cap or truncation make the result look complete?** A model told it has
  40 rows when there are 80 reports a wrong total confidently. Say what was left
  out.
- **Am I asserting on a disabled button, or on the server refusing?** A control
  hidden in the UI is not a control. POST the request directly.

## Why there are no unit tests

Deliberate. The risky parts of this system are seams, not functions:

- browser ↔ runner (CDP, dialogs, timing, animation)
- platform ↔ browser-node (two processes, one of them holding a live browser)
- model ↔ page (a component that is allowed to be wrong)

A unit test of `render()` or `normalise_reason()` would pass forever while any of
those broke. Every defect in [bugs-found.md](bugs-found.md) lived in a seam.

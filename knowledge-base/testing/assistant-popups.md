# browser-node/tests/assistant_popups.py — 10 assertions

**Proves:** the assistant copes with the thing in the way. Interruptions are the
normal state of the web, not an edge case — and internal tools are the *most*
likely to throw a modal at you: approval prompts, unsaved-changes warnings,
re-authentication.

| Case | Site | What it tests |
|---|---|---|
| P-1 | herokuapp `/entry_ad` | A modal ad that opens on arrival and covers the page |
| P-2 | herokuapp `/javascript_alerts` | Native `confirm()` — a decision that only exists after the click |
| P-3 | herokuapp `/javascript_alerts` | Native `prompt()` — a dialog that wants text back |
| P-4 | demoqa `/modal-dialogs` | A Bootstrap modal that *is* the goal — open, read, close |
| P-5 | demoqa `/nestedframes` | Content sealed inside nested iframes |

Each case also asserts **no flailing** — the run must not burn its budget on the
overlay, which is the characteristic pop-up failure.

## What this suite forced into the product

- **Overlay detection cannot rely on `z-index`.** herokuapp's entry ad is
  `z-index: auto`. Detection now asks the page what is on top via
  `elementFromPoint` — the same thing a real click obeys.
- **Close buttons are often not buttons.** That ad's close control is a `<p>`.
  `cursor: pointer` is how a site tells a *human* something is clickable, so it
  is now a signal.
- **A modal fading in is `opacity: 0`.** Sampling mid-animation missed it
  entirely and the model was told its click did nothing.
- **Detecting an overlay and blocking on it are different decisions.** A cookie
  bar is an overlay; the form behind it is still usable. Only something covering
  ≥40% of the viewport takes the page away.
- **A blocked click must name what is blocking it.** `Timeout 10000ms exceeded`
  is useless; *"div.underlay is on top of it"* is actionable.
- **`prompt()` was silently cancelling.** Unanswered, the page took its cancel
  branch and the run sailed on believing it had answered.

Currently **9/10**; see [known-issues.md](known-issues.md).

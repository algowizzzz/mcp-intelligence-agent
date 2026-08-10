# Bugs testing actually caught

The argument for all of it. Every one of these was live in code that looked
finished, and every one would have reached a customer.

## Found by pointing it at sites we did not build

The demo app in this repo was written for the purpose, so its markup was ours and
the selectors of course worked. Real sites broke things a demo never could.

| # | Defect | How it presented |
|---|---|---|
| 1 | **Duplicate element ids poisoned field labels** | `label[for=id]` returns the first match in the document, so two different fields both came back named "Contact number". The agent typed a phone number into the name field |
| 2 | **Format rules were invisible to the model** | A phone field demanding `[0-9]{3}-[0-9]{7}` silently rejected a plausible number. Exposing `pattern` let it reformat and finish in six steps — the highest-value snapshot change made |
| 3 | **Overlay detection keyed on `z-index`** | herokuapp's entry ad is `z-index: auto`, so it was never detected. Every click hit the covered page beneath and timed out |
| 4 | **Close buttons are often not buttons** | That ad's close control is a `<p>`. No tag-based selector could find it, so the overlay was uncloseable |
| 5 | **A modal fading in is `opacity: 0`** | Sampled mid-animation, the dialog was missed entirely; the model was told its click did nothing, so it clicked again |
| 6 | **`prompt()` silently cancelled** | Unanswered, the page took its cancel branch and the run reported success for work never done |
| 7 | **Cross-origin iframe content invisible** | Structural; documented as a limit rather than fixed |
| 8 | **The duplicate-submit rail could not tell "clicked" from "accepted"** | On a rejected form the click looked successful, so every correction attempt was blocked and the run burned its budget while the operator assumed something was entered |
| 9 | **Refusing without escalating was a livelock** | 19 refusals, 19 model calls, no progress |
| 10 | **The rail keyed on ref number, which is reassigned every snapshot** | `click 11` on a form and `click 11` inside the modal over it shared an identity |
| 11 | **Dismissing a confirmation erased the only proof** | A run succeeded, clicked "Close" on its own receipt, then reported itself stuck |
| 12 | **History said `clicked ref 2`** | A fact about a number that means nothing three steps later. Changing it to `clicked 'Close'` fixed three failing cases at once |
| 13 | **A blocked click said only "Timeout"** | Now names what is on top of the element |

## Found by looking at the screen

Not one of these would have been caught by an assertion.

| # | Defect |
|---|---|
| 14 | **`.hero` CSS collision** — marketing hero padding landed on dashboard stat cards. HTML valid, every test green, page wrecked |
| 15 | **A catalogue card truncated mid-word** — "and that dialo". The upload route cut descriptions at 200 characters blindly |
| 16 | **Step 6 read "Pick the matching row for"** with nothing after it — `click_row` uses `containing`/`within`, not the generic keys |
| 17 | **A practice run left nothing to inspect** — it filled the form, closed the tab, and captured no screenshot, because `capture` sits after the submit step and a dry run stops before it. The entire point of a practice run is for a human to check the form |

## Found by a test written the same hour

| # | Defect |
|---|---|
| 18 | **Upload defaulted `submit_index` to 0** when no submit step was declared — silently marking the opening `goto` as the moment of submission |
| 19 | **The generated sample CSV had two identical rows**, key column included. The file whose whole job is to demonstrate the product would have tripped the duplicate guard on first upload |
| 20 | **Publishing overwrote the recipe in place** while incrementing `version` — a version number counting up while the thing it numbered was destroyed |

## Found by the user, in the UI

Worth recording separately, because these are the ones that got past everything
above.

| # | Defect |
|---|---|
| 21 | **Two published automations were broken** — *Register a Student* never selected the required Gender; *Book a Delivery Pick-up* never filled the required date. Both had **no success check**, so both would have reported "Submitted successfully" while saving nothing. They were published without ever being run |
| 22 | **The Assistant page hardcoded "Not configured"** while a model provider was configured and working |
| 23 | **Every upload silently duplicated the recipe** — the display name was sent as the recipe id, so browser-node slugified it into a second file and the catalogue pointed at the copy |

The lesson from 21 is now enforced: an automation whose recipe has no
`assert_text` shows a warning banner above its Start button, and that banner
found a second broken automation immediately.

## The rule that came out of all this

**When a test passes, ask what would have to be true for it to pass wrongly.**

Two suites here have lied. The pop-up suite pooled the model's own closing note
into the evidence string, so a case passed because the agent *claimed* it had
read a modal. And an assertion passed on a page-title fragment leaking into the
text sample, so a run that never closed an ad "passed". See
[test-integrity.md](test-integrity.md).

## The recorder bound a row click to the wrong field

Found 2026-08-10, from a user's own recording, not from a test.

A recorded "create invoice" halted on every row with:

    Could not find or act on row containing 'bmbm' in customer-results within 10s

`bmbm` was the invoice reference. It was being looked for in the **customer**
list, which contains customer ids and company names and never an invoice number.

The recorder built the row step like this:

```python
ref = inputs[-1]["name"] if inputs else None      # the last field typed in
steps.append({"click_row": {"containing": "{%s}" % ref}})
```

The comment above it said "the value that was searched for becomes the thing to
match on" — but nothing checked that. It took whichever field had been typed in
most recently and assumed that was the search term.

That assumption holds only if you type in the search box. The lookup here shows
five customers; reading five rows is quicker than typing, so the user clicked the
one they wanted. No `fill` was recorded for the search box, `inputs[-1]` was
still the invoice reference from two steps earlier, and the binding attached
itself to that.

**Nothing was wrong with the recording.** The recorder mistranslated it, and the
recipe read plausibly enough to publish.

Now the row matches on the text it actually contained, and becomes a placeholder
only when that text really is one of the recorded values. A row picked by hand
keeps its literal text — which is at least what happened, and is visible in
review, where a wrong placeholder only fails at run time.

Worth naming: **the recorder's translation step had no tests at all.** Every
recorder test drove a browser and checked that events were captured; none
checked what the events were turned into. That is where this lived.
`tests/recorder_build.py` covers it now.

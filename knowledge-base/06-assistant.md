# 6 — The free-flow assistant

`browser-node/app/assistant.py`. This is the part that genuinely needs a model:
handling a task nobody has recorded, on a page nobody has mapped.

## How it decides the next step

A plain loop. Nothing clever:

1. **Snapshot** the page → a numbered list of the things you can interact with
2. Send the **goal + that list + what has happened so far** to the model
3. The model picks exactly **one** action (`click ref 7` / `type into ref 3` / `done`)
4. **Execute**, snapshot again, repeat

The model never sees raw HTML and never invents a CSS selector — it can only pick
a `ref` from the list just handed to it. That single constraint removes most of
the ways a browser agent goes wrong: it cannot hallucinate an element that is not
on the page, and every action it takes is one we already know how to perform.

Actions: `click` · `type` · `select` · `goto` · `wait` · `read` · `done` ·
`stuck`. Small on purpose — most map to something a recipe can also express,
which is what lets a successful run be saved as a recipe afterwards.

**The action menu is built per snapshot**, not fixed. `allowed_actions()` offers
`read` only when the page summary was actually truncated. The whole safety model
here is that the model chooses from what we hand it — it cannot invent a selector
because we only offer numbered refs — and the verb list deserves the same
treatment. Offering `read` on a page whose text was already complete had the
model reaching for it by reflex: it read the same page three times and the run
died on the circularity guard having already done the job.

## Planners

Pluggable. `ScriptedPlanner` returns a fixed sequence so the **loop itself** can
be tested with no API key — the loop is the part most likely to have bugs.
`AnthropicPlanner` (claude-opus-5, adaptive thinking) and `DeepSeekPlanner`
(OpenAI-compatible function calling) are the real ones. `make_planner()` picks by
`ASSISTANT_PROVIDER`, else whichever key is present.

The key is read via `ASSISTANT_ENV_FILE` so the user's existing `.env` is not
duplicated. Currently: `/Users/saadahmed/Desktop/openoffice/.env`, key `deepseek`.

## What the snapshot gives the model

Every element: `ref`, `kind`, `name`, `value`, and — added after real-site
testing — `format` (the `pattern` attribute), `example` (placeholder),
`max_length`, `readonly`, `rejected` (the browser's own validation verdict), and
`field_name`.

Exposing `format` was the single highest-value addition: a phone field demanding
`[0-9]{3}-[0-9]{7}` silently rejected a plausible number until the model could
see the rule, at which point it reformatted `02079460777` → `020-7946077` and
finished in six steps.

Page-level: `url`, `title`, `heading`, `text`, `errors`, `notifications`,
`dialog_open`, `confirmations_accepted`.

## `read` — detail on demand

The page summary is deliberately short (1500 characters) — enough to tell a
confirmation from an error. That is fine for a headline and useless for a data
grid. Dumping the whole DOM instead would cost a fortune per step and let the
model start writing selectors.

So detail is fetched **on request, for one region**:

- With a `ref`, it climbs to the nearest container that actually holds content —
  a table, a panel, a list — because the ref usually points at a control while
  what is wanted is the thing around it.
- **Tables come back structured**: headers, then numbered rows.
- When a table is present the prose copy is trimmed to 700 characters. The
  innerText of a grid *is* the grid, just unusable; sending both filled the
  budget twice and truncated the useful half.
- **Rows are numbered.** Without numbers the model counts them itself and gets it
  wrong — asked for the 25th row it answered with the 26th, having confused table
  position with ref numbering, and reported the wrong customer confidently.
- **A cap never looks like the whole truth**: `[showing 40 of 80 rows]`. A model
  told it has 40 when there are 80 states a wrong total with complete confidence.
- An identical re-read is short-circuited with a pointed message rather than the
  same wall of text, and only the newest read stays at full length in the
  history.

Asked "the customer name and amount on row 25 of the invoice table", it now
answers correctly in two steps against an 80-row grid.

## The safety rails

These exist because each one failed in a real run.

**Never repeat a succeeded action.** Re-clicking Save is how an agent puts a
duplicate record into a system of record. The refusal sits in the harness, not
the prompt.

**…unless the page rejected it.** "The click executed" is not "the record was
created". A form the site rejects leaves the click looking perfectly successful;
blanket-refusing the retry strands the run — it can never fix the bad field and
reports a step limit while the operator assumes something was entered. The rail
lifts when the page shows validation errors, or when the browser itself considers
a field invalid.

**Escalate rather than spin.** After two refusals of the same action, stop and
say so. Refusing without escalating is a livelock: 19 refusals, 19 model calls,
no progress.

**Identity, not ref number.** Refs are reissued on every snapshot, so `click 11`
on a form and `click 11` inside the modal that opens over it are different
controls. Signatures key on what the element *is*.

**Circularity guard.** Repeating the same action four times with no progress
halts the run. Keyed on the action, not on the page shape — typing into five
fields in a row leaves the page unchanged and is perfectly good progress.

**Step limit** (`ASSISTANT_MAX_STEPS`, default 25).

**Typing is checked against the live element.** Elements are marked `click_only`
when they are not fillable, and before a `type` the harness re-reads the actual
tag. On an ad-heavy page a ref can resolve to something that was not there when
the list was built; the model gets a message naming fillable refs instead of
three identical failures.

**Confirmations are remembered.** A confirmation is often the only proof the work
landed, and the model will cheerfully click "Close" on it a step later. It is
captured — text and screenshot — the moment it appears and kept in the history.

**Evidence on every exit.** `final` carries the end URL, heading, notifications,
page text, any confirmation seen, and a screenshot. The model's closing note is a
*claim*; this is the evidence.

## Pop-ups and overlays

Tested against real sites in `tests/assistant_popups.py`.

| Type | Behaviour |
|---|---|
| Entry ad / interstitial | Detected, closed |
| Native `confirm()` / `alert()` | Answered in-page and recorded |
| Native `prompt()` | Answered from `prompt_answer` supplied with the action |
| Bootstrap / custom modal | Detected by shape; only its controls are offered |
| Cookie bar | Detected, but **does not** hide the page behind it |
| Same-origin iframe | Walked and included |
| Cross-origin iframe | **Cannot be reached.** Browser security |

Things that were wrong and are worth knowing:

- **Overlay detection cannot rely on `z-index`.** Plenty of real overlays leave
  it unset. It now asks the page what is on top via `elementFromPoint` — the same
  thing a real click obeys.
- **Close buttons are often not buttons.** They are `<p>` or `<span>` with a JS
  handler. `cursor: pointer` is how a site tells a *human* something is
  clickable, so that is now a signal.
- **A modal fading in is `opacity: 0`.** Sampling mid-animation misses it
  entirely and the model is told its click did nothing. The snapshot waits for
  animations to settle.
- **Detecting an overlay and blocking on it are different decisions.** A cookie
  bar is an overlay; the form behind it is still usable. Only something covering
  ≥40% of the viewport takes the page away.
- **A blocked click must say what is blocking it.** `Timeout 10000ms exceeded` is
  useless; *"div.underlay is on top of it — deal with that first"* is actionable.
- **History must name the element.** `clicked ref 2` is a fact about a number
  that means nothing three steps later. `clicked 'Close'` took one test case from
  stuck to done in two steps and fixed two others as a side effect.

## Two shapes: conversation and one-shot

**Conversation** (`app/conversation.py`) is what the UI uses. A session owns a
browser tab and **keeps it between messages**. There is no URL to enter — it
works out where to go from what you say:

    "what do you see?"                 → it tells you
    "open the new invoice page"        → it navigates
    "put INV-1001 in the reference"    → it fills it
    "now click submit"                 → it submits

Each message runs the loop until *that instruction* is finished — not until the
whole job is — and leaves the tab exactly where it is. Twelve actions per turn,
lower than a one-shot budget on purpose: the person is right there, and coming
back to ask beats grinding on.

The turn is framed as a conversation, which matters more than it sounds. Given a
bare goal the model answered "what fields are there?" with *"the user wants to
know what fields there are"* — restating the instruction as a status line. Told
explicitly that its note is read by a person, it lists the fields.

**Where the conversation lives: browser-node, on the user's machine.** Never the
platform database. People paste credentials into chat boxes — "here are my login
details, go log in" is the first thing anyone tries — and if those messages were
stored on the shared service the product's one real claim would be false, in a
database with a backup. The UI says so before you type.

Sessions are in memory, expire after 30 minutes idle, and the tab closes with
them.

**Working out where to go.** Navigation is justified three ways, in this order:
the person named the site (by address *or* by the name anyone would use —
"Google" counts), it is a system we already hold in the catalogue or the
credential store, or we are already on that site. Anything else **stops and asks**
before opening.

That gate exists because an agent that invents destinations is a phishing vector
with extra steps: say "log into my bank", let it pick a plausible-but-wrong
domain, and the person types their password in *because our product took them
there*. Equally, a gate that fires on "search Google" teaches people to click
through confirmations without reading them — which is why a plainly-named site
passes without one.

**Three ways a turn can end**: `done` with the answer, `stuck` with the reason,
or `ask` with a question. `ask` is what stops it picking one of five matching
links on your behalf.

**One-shot** (`run_task`) is still there for a single stated goal, and is what
several test suites drive.

## From the command line

```bash
cd browser-node
./scripts/assist.py "close the cookie banner and tell me the headline" --url https://bbc.co.uk
```

It prints each step as it happens and ends with a screenshot. `--steps N` changes
the limit.

The Assistant page reports the truth about this: browser-node's `/api/status`
returns whether a provider is configured, and the page shows **"Ready — no screen
yet"** with the command. It previously hardcoded "Not configured" while DeepSeek
was configured and working.

## Building the tab

When it is built: `POST /api/assist` streaming step events, a Free-flow page
showing the transcript live and the evidence at the end. Two things to insist on
— it should have **its own permission** (not everyone with `run` should get an
open-ended agent) and it should **default to practice mode**.

## Known issues

Two live-model cases fail on ad-heavy demoqa pages, both **safely** — the run
halts, nothing is entered. See [testing/known-issues.md](testing/known-issues.md).

# 5 — Authoring automations

**Read this first if you came to add a new automation.**

## There is no class to write

An automation is **data**: a validated YAML file. `browser-node/app/recipes.py`
loads and validates; `runner.py` is the only thing that executes, and it already
knows every verb. Adding the 50th automation adds **zero lines of Python**.

There is also **no new MCP tool per automation**. browser-node exposes one small
generic tool surface at `POST /mcp`; a recipe is a *parameter*. One tool per
automation would make `tools/list` a hundred entries deep.

## Three ways in

1. **Record it** — for someone who knows the target system but not YAML. Do the
   job once while recording; the recorder writes the YAML.
2. **Write the YAML** — for a developer who already knows the steps. Upload it at
   `/assistant`, or drop the file in `browser-node/recipes/` (`load_all()` globs
   the directory on every call, so no restart is needed — but see the note on the
   catalogue below).
3. **Record, then hand-tune** — record a rough cut, download the YAML from the
   review screen, fix it properly, upload the corrected version. This is usually
   the fastest route for anything non-trivial.

> **The catalogue seam.** Dropping a file in `recipes/` makes it *runnable* but
> does not create the catalogue entry (name, category, permissions). Use
> `POST /assistant/upload` — it validates the recipe **and** writes the catalogue
> row and version history in one step.

## Anatomy of a recipe

```yaml
id: acme_create_invoice          # required — unique
description: Raise a new invoice from a spreadsheet of billing lines
entry_url: https://acme.example.com/invoices/new    # required
key: invoice_ref                 # required — MUST be one of the inputs
category: Finance
target_system: Acme Billing
minutes_saved: 4                 # used to compute time saved

inputs:                          # every column the automation needs
  - name: invoice_ref            # the FIRST one identifies the record
    example: INV-1001
    required: true
    note: Must be unique.
  - name: amount
    example: '1500.00'

login:                           # optional
  site: acme                     # names a SAVED credential — never the password
  steps:
    - fill: { label: "Username", value: "secret:username" }
    - fill: { label: "Password", value: "secret:password" }
    - click: { button: "Sign in" }

steps:
  - goto: '{{ entry_url }}'
  - fill: { label: "Invoice reference", value: "{invoice_ref}" }
  - fill: { label: "Amount", value: "{amount}" }
  - expect_dialog: { action: accept }     # ABOVE the click that raises it
  - click: { button: "Save" }
    submit: true                          # exactly one, ever
  - assert_text: "Invoice created"
  - capture: {}
```

### Verbs

`goto` · `wait_for` · `dismiss` · `fill` · `select` · `click` · `click_row` ·
`expect_dialog` · `assert_text` · `capture`

Anything else is a **load-time** error, so a typo surfaces when the recipe is
saved rather than mid-run.

### Targeting an element

Resolution order — prefer the top of this list:

`testid` → `selector` → `label` → `placeholder` → `button` → `text`

`testid` survives a redesign. `text` does not.

**On a site with duplicate element ids, use `selector`, not `label`.**
`get_by_label` resolves through `label[for=id]`, which returns the first match in
the document — on expandtesting that put a pick-up date into the phone field.
Name attributes (`input[name=pickupdate]`) were unique there even though the ids
were not.

## The five rules that bite

These are where hand-written recipes go wrong. All are enforced at load time.

1. **Exactly one step marked `submit: true`.** Zero or two is an error. It is how
   a practice run knows where to stop.
   *Do not let it be inferred.* Defaulting to step 0 silently marks the opening
   `goto` as the submit step: a practice run stops before doing anything and a
   real run reports a record as entered the instant it navigated. Upload refuses
   a recipe with no declared submit step for exactly this reason.
2. **`key` must be one of the declared inputs.** Row identity comes from the
   data, never a row index, so rows stay identifiable across re-exports. This is
   what lets a stopped run resume without entering anything twice.
3. **`expect_dialog` goes *above* the click that triggers it.** A `confirm()`
   fires *after* the click, but replaying it in that order deadlocks the run
   (REQ-19 C-7). The recorder hoists it automatically; a human writing YAML must
   do it by hand.
4. **Passwords never appear in a recipe.** `login.site` names a stored credential
   and `fill` uses `secret:username` / `secret:password`, resolved at run time
   from the machine-local store. The file stays safe to commit and review.
5. **`assert_text` is not optional in practice.** Without a success check the
   automation reports a record as entered the moment it clicks submit — even if
   the system silently rejected it. The review screen warns when it cannot find a
   confirmation message; take the warning seriously.

## Versions

Publishing over an existing automation **adds a version**. The previous body is
kept verbatim in `automation_versions` and stays downloadable at
`/automations/{id}/versions/{v}/recipe.yaml`.

The edit loop is: **download → edit → upload**. There is no in-place edit,
deliberately — every change is a new version with an author and a timestamp.

## Intake spec — what to ask a VA or analyst

For someone who will never see YAML, collect this. The last two are the ones
people forget and the ones that break runs.

1. What is the **web address** you start from?
2. How do you **sign in**? Is there MFA?
3. What are the **columns** in your spreadsheet, exactly as headed?
4. **Which column identifies the record** — the one you would use to tell if it
   was already entered?
5. Walk through the steps: what you type, click, and choose.
6. **What does the screen say when it worked?** (exact words)
7. **What pop-ups appear** — confirmations, cookie banners, "are you sure?"

## Sample data

`browser-node/sample_data/` holds curated demo files — a clean run, one with a
deliberate duplicate, and one with bad rows. See its README; the two "bad" files
are the more convincing demo, because what an operations manager is buying is
what happens when the data is wrong.

**Every automation offers a sample file** at `/automations/{id}/sample.csv`:

- If the author supplied one at publish time, that is served. Its columns are
  **checked against the recipe** at upload — a sample that doesn't match is worse
  than none, because every new user downloads a file guaranteed to fail.
- Otherwise one is generated from the declared inputs, so a freshly published
  automation always has a template. The identifying column varies between the two
  example rows: a sample whose rows share a key would be skipped as a duplicate
  on the user's very first upload.

Supply one. A generated file has example values; the author knows what a *real*
row looks like and nobody else does.

## Editing: clone, never in place

`/automations/{id}/clone` opens the recipe in a browser textarea, suffixed
`_copy`, and publishes it as a **new** automation. The original keeps working and
nobody silently changes a process other people run.

There is no in-place edit, deliberately. Every change is a version with an author
and a timestamp.

## Two mistakes worth not repeating

Both were published automations that had never been run.

**A recording only captures what the person did.** *Register a Student* never
selected the required Gender, because nobody clicked it while recording. *Book a
Delivery Pick-up* never filled the required date. Both submitted nothing.

**Neither had an `assert_text`**, so both reported "Submitted successfully" while
saving nothing. That is now visible: an automation whose recipe has no success
check shows a **warning banner** above its Start button — and that banner found
the second broken one immediately.

**Run a new automation for real before publishing it.** A practice run plus one
real record plus a look at the evidence screenshot.

## Testing a new recipe

```bash
cd browser-node && .venv/bin/python -c "from app import recipes; print(recipes.get('your_id'))"
```

Then a practice run from the UI (fills everything in, submits nothing), then one
real record, and check the evidence screenshot before running a batch.

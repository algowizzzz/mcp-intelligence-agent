# 10 — Decisions, and things that were tried and rejected

Why the code looks the way it does. Most of these cost a debugging session to
learn; changing one without reading the entry will re-cost it.

## Architecture

**The browser runs on the user's machine, not ours.**
The alternative (a cloud browser) needs the customer's credentials or a service
account. That fails a security review, and the security review *is* the sales
cycle. Everything awkward about this design — the local service, the CDP attach,
the "is your browser open?" checks — is the price of the thing that makes it
sellable.

**browser-node is a separate process.**
Forced by REQ-19 C-1: the upstream agent calls `execute()` synchronously inside
an async route, and Playwright is async. The HTTP boundary sidesteps a loop
inside a loop — and turned out to be what lets the browser sit on the user's
desk.

**Never close the user's Chrome.**
`BrowserPool.close()` does not call `browser.close()`. An early version did, which
closed the shared browser *and* left the pool holding a dead handle — the service
stayed broken until restarted.

**Prove the connection, do not assume it.**
`is_connected()` and `.contexts` are answered from cached local state, so a
handle whose transport died still looks healthy. `context()` now does one cheap
round trip before handing it out. Without that, a Chrome restart broke the
service until someone restarted it — which is not something a non-technical user
can be asked to do.

## Recipes

**A recipe is data, not code.**
Adding the 50th automation adds zero Python. This is what lets a recipe be
recorded, diffed, reviewed and version-bumped by someone who is not a programmer.

**One generic MCP tool surface, not one tool per automation.**
A hundred automations would mean a hundred entries in `tools/list` and a blown
context for every agent that connected.

**The submit step is declared, never inferred.**
Defaulting to step 0 silently marks the opening `goto` as the submit step: a
practice run stops before doing anything, and a real run reports a record as
entered the instant it navigated. Caught by a test.

**Row identity comes from the data, never a row index.**
Re-exported spreadsheets reorder. An index-keyed run re-enters records.

**`in_flight` is written before the submit, not after.**
So a crash yields `needs_review` and a human decision, never a blind retry.
Getting paid twice is worse than stopping.

## Dialogs

**Native dialogs are answered in-page, not via Playwright's event (REQ-19 C-7).**
Against a real Chrome over CDP, the browser routinely disposes of the dialog
before an async handler can answer it — `Protocol error
(Page.handleJavaScriptDialog): No dialog is showing` — which silently turns every
`confirm()` into a Cancel. `bring_to_front()` did **not** fix it. The fix is
overriding `window.confirm` for the armed action.

**`expect_dialog` is hoisted above the click that raises it.**
A `confirm()` fires *after* the click, but replaying it in that order deadlocks.
The recorder hoists automatically; hand-written YAML must do it manually.

## The assistant

**The model picks a `ref` from a list we handed it. It never writes a selector.**
It cannot hallucinate an element that is not on the page, and every action it can
name is one we already know how to perform.

**Rails live in the harness, not the prompt.**
A form that resets after saving looks unsaved, so the model *will* genuinely try
again. A prompt asking nicely does not stop a duplicate record.

**But "the click executed" is not "the record was created".**
Blanket-refusing a retry stranded runs on forms the site had rejected. The rail
lifts when the page is visibly refusing the input.

**Refusing without escalating is a livelock.** 19 refusals, 19 model calls, no
progress. Two strikes, then stop.

**History names the element, not the ref number.**
Refs are reissued every snapshot, so `clicked ref 2` is a fact about a number
that means nothing three steps later. Changing it to `clicked 'Close'` fixed
three failing cases at once — the highest-leverage change in the whole assistant.

**Overlay detection cannot rely on `z-index`, and controls are not always tags.**
Real overlays leave `z-index` unset; close buttons are frequently a styled `<p>`.
Detection uses the page's own hit test, and `cursor: pointer` as the signal for
"a human would click this".

## Product

**Deterministic first, AI second.**
Anything touching a system of record should be a recorded recipe: exact, free to
run, identical every time, with a named author. A model in the loop on every run
is slower, costs more, and can quietly do something unintended. The assistant is
for work nobody has recorded — genuinely useful, deliberately secondary.

**Nothing is deleted.**
Runs that already happened must stay explainable. Retire, never delete; versions
accumulate; the audit log is append-only.

**Never report success you cannot prove.**
Without an `assert_text`, an automation reports a record as entered the moment it
clicks submit — even if the system rejected it. The review screen warns when it
cannot find a confirmation message.

**Plain language everywhere.**
"Nothing entered twice", not "idempotent". The buyer is an operations manager.

## Later decisions

**The action menu is per-snapshot, like the refs.** Offering a verb the model
cannot use productively invites reflexive misuse — it read the same complete page
three times and died on the circularity guard having already succeeded.

**Detail is fetched on demand, never dumped.** Raw DOM is 100k–1M tokens per step
and lets the model start writing selectors, which is the constraint that keeps it
honest. `read` fetches one region when asked.

**A cap must never look like the whole truth.** Whether it is table rows or a
truncated list, say what was left out. A model told it has 40 rows when there are
80 reports a wrong total with complete confidence.

**Runs leave their tab open; batches keep only the last.** The operator reviews
and closes it. One tab per row would leave 400 tabs on a 400-row file. The runner
tracks the pages *it* opened and never touches one the user opened.

**A sample file must match its recipe.** Checked at upload. A mismatched sample
is worse than none — every new user downloads a file guaranteed to fail.

**New parameters go on the END of a signature.** Slotting `keep_open` ahead of
`secrets` silently rebound every positional caller.

## Rejected

| Considered | Why not |
|---|---|
| Cloud-hosted browser | Needs the customer's credentials. Fails the security review that decides the deal |
| Playwright-launched Chromium | Fresh profile, no cookies — back to "give us your password", plus ~500 MB |
| One MCP tool per automation | `tools/list` becomes unusable at scale |
| Per-run pricing | Punishes the customer for succeeding; turns every renewal into a haggle |
| A JavaScript front end | Server-rendered pages cannot show a stale total, and this product lives on its numbers being right |
| Hard-deleting automations | Destroys the explanation for runs that already happened |
| In-place recipe editing | Every change should be a version with an author and a timestamp |

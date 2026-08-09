**Status:** Sprints 1–6 complete — 132/132 tests passing. Two authoring routes
(record or upload YAML), immutable version history, and retire-not-delete are
live. Full documentation in `knowledge-base/`.

**Known limits (pop-ups):** an overlay served inside a *cross-origin* iframe
cannot be read or clicked — the browser forbids it. Same-origin frames are
handled. CAPTCHA is out of scope by design.

**Version:** 1.0
**Author:** Saad Ahmed
**Depends on:** [REQ-19](REQ-19_Browser_Automation_Playwright.md) (Set A shipped and verified)

> **Working product name: Understudy.** An understudy watches how you do the job, then performs it for you. Rename freely — it appears in one config constant.

---

## 1. Market position

### What exists

| Player | Model | Pricing | Weakness we exploit |
|---|---|---|---|
| **Skyvern** | Cloud browser + vision LLM | $29 / $149 / Enterprise, credit-based | Cloud browser ⇒ must hold customer credentials; fights CAPTCHAs and bot detection |
| **Browser Use** | OSS framework, 89.1% WebVoyager | OSS + cloud | Developer tool, not a product; no catalog, RBAC, or run governance |
| **Browserbase / Bright Data** | Hosted browser infrastructure | Usage-based | Infrastructure, not an end-user product |
| **UiPath / Automation Anywhere** | Classic RPA + AI agents | $45–95K/yr for 10–20 bots; $2–3M at 200 bots | Enormous cost, months of consulting, brittle desktop recorders |
| **Zapier / Workato / Make** | API integrations | Per-task / per-seat | Only work where an API exists — useless on internal tools that have none |

### The wedge

**Every competitor runs the browser in their cloud.** That forces three problems on the customer: hand over credentials, defeat bot detection, and re-solve MFA headlessly.

Understudy runs in the **user's own browser, on their own machine, using the session they already signed into**. Consequences:

1. **Zero credentials stored.** There is no credential vault to breach, because there are no credentials. This is the single strongest enterprise security claim in the category.
2. **No bot detection.** It is a real browser with real history on a corporate network.
3. **Works behind SSO, MFA and VPN** — the exact internal admin tools cloud agents cannot reach, and the ones with no API for Zapier to use.
4. **Data never leaves the building.**

**Positioning line:** *Automation that runs in your browser, with your login. We never see your passwords.*

**Beachhead:** internal enterprise admin tools behind SSO with no public API — the long tail that RPA is too expensive for and iPaaS cannot reach.

### Pricing hypothesis

| Tier | Price | For |
|---|---|---|
| Team | $49 / user / mo | Up to 10 published automations |
| Business | $99 / user / mo | Unlimited automations, approvals, SSO, analytics |
| Enterprise | Custom | On-prem, audit export, SCIM, custom retention |

Per-seat, not per-bot or per-credit. Deliberate contrast with RPA's bot licences and Skyvern's credits: buyers cannot forecast credit spend, and finance hates it. Per-seat is predictable and it scales with the value (people freed from data entry).

## 2. Product thesis

**The Assistant is the factory; Automations are the product.**

A user asks the Assistant to do something novel. It works it out live in the browser. When it succeeds, they press **Save as automation** and it becomes a deterministic recipe anyone with access can run forever, at no LLM cost.

This solves the cold-start problem (an empty catalog on day one) and makes every ad-hoc request compound into reusable inventory. Without it, we ship a chatbot plus a folder of YAML that only engineers can write — which is where these products die.

## 3. Personas

- **Operator** (majority) — runs automations with their data. Non-technical. Needs: find the right one, upload a file, watch it work, understand failures.
- **Author** — creates automations, usually via the Assistant then Save-as. Semi-technical.
- **Approver** — clears gated actions and works the needs-review queue. Often a team lead.
- **Admin** — invites users, grants access, reads the audit log. IT or ops manager.

## 4. Object model

```
Organisation
  └ User          role: owner | admin | member
  └ Automation
       type       deterministic | assisted
       category   Finance · Procurement · HR · IT · Compliance · Sales
       target     which system it drives
       inputs     declared fields (drives the run form and CSV mapping)
       version    immutable history
       state      draft → in_review → published → deprecated
       grants     per-user/role: run | author | approve
  └ Run
       mode       single | batch
       rows       per-record status + evidence
       triggered_by, started_at, finished_at
       outcome    submitted | failed | needs_review
  └ AuditEvent    immutable, exportable
```

**Automation ≈ the unit the user thinks about.** Everything else hangs off it.

## 5. Permissions — three verbs, not one

| | run | author | approve |
|---|---|---|---|
| Member (granted) | ✓ | | |
| Author | ✓ | ✓ | |
| Approver | ✓ | | ✓ |
| Admin | ✓ | ✓ | ✓ |
| Owner | ✓ | ✓ | ✓ |

The person who *runs* payroll must not be able to silently *change* what it does. Auditors ask for exactly this separation and retrofitting it later is painful.

**Versioning is an audit control, not a nicety.** "Which version entered that record in March?" must be answerable, so published versions are immutable.

## 6. Screens

1. **Sign in / Register** — invite-based registration; first user becomes owner.
2. **Home** — greeting, your automations, recent runs, anything needing attention.
3. **Catalog** — cards grouped by category, search, access badges, favourites.
4. **Automation detail** — Run · History · About.
5. **Run view** — live progress, per-row status, evidence, resume.
6. **Assistant** — chat + live browser pane + approval bar + Save-as-automation.
7. **Insights** — records processed, time saved, success-rate trend, top failure reasons, needs-review queue, utilisation.
8. **Admin** — users, invites, grants, audit log export.
9. **Marketing site** — positioning, how it works, security, pricing.

### Metrics that matter (and those that don't)

Headline: **records processed** and **estimated time saved** (records × manual minutes). That is what renews the budget.

Also real: success-rate trend per automation (a falling line means a vendor changed their UI and the recipe is rotting — our early-warning system); top failure reasons grouped ("customer not found — 43%" tells someone to fix master data); needs-review queue.

Vanity: raw run counts, runs-by-weekday. Keep in a small utilisation panel; never the headline.

## 7. Non-functional

- Catalog must stay usable at **100+ automations** — search, category filter, and favourites are load-bearing, not decoration.
- Audit log immutable and CSV/JSON exportable.
- Sessions httpOnly; passwords hashed (PBKDF2-SHA256, per-user salt).
- Platform binds locally for now; browser-node stays `127.0.0.1`-only.
- Every destructive or outward action gated by approval where configured.

## 8. Sprint plan

| Sprint | Deliverable | Status |
|---|---|---|
| **1** | Platform core: DB, auth, registration, RBAC, catalog, run experience, history, analytics, admin, marketing site | **Done — 24/24 tests** |
| **2** | The flywheel: recorder, review-and-publish, save-as-automation | **Done — 11/11 tests** |
| **3** | Approval gates, needs-review resolution, version bump on republish | **Done — 13/13 tests** |
| **4** | Scheduled runs, incremental "only what's new", shared-runner story | **Done — 10/10 tests** |
| **5** | Saved sign-ins (auto-login) + the free-flow assistant loop | **Done — 10/10 tests** |
| **6** | SSO/SCIM, self-healing recipes, retention policy | Next |

### Sprint 5 addendum: the assistant, verified against a live model

Wired to **DeepSeek** (OpenAI-compatible, so a second planner rather than a config
change — the loop is provider-agnostic; only the planner differs, and
`make_planner()` picks whichever key is present). Verified end to end: it filled a
form, navigated a modal customer lookup, chose the right customer, saved, read the
confirmation banner, and stopped — 10 steps, 13 seconds, correct record.

Given an impossible goal (a customer that does not exist) it tried, saw the field
was still empty with no confirmation, and called `stuck`. **It invented nothing.**
That is the property that decides whether this can point at a live system.

Four real defects surfaced only by putting a live model in the loop, and every one
is now regression-covered:

1. **Duplicate submits — the dangerous one.** After a successful save the form
   resets, so the page looks unsaved and the model clicked Save again, twice. A
   warning was not enough: the harness now **refuses to repeat an action that
   already succeeded**. This has to live in the harness, not the prompt — it is
   the same failure that per-row idempotency exists to prevent on the recipe side.
2. **Stale element refs.** Refs were assigned per snapshot but never cleared, so
   once a modal narrowed the list, older numbers still pointed at elements behind
   it — surfacing as baffling click timeouts rather than an obvious error.
3. **No circularity guard.** It opened a dialog, dismissed it, reopened it, five
   times, burning the whole step budget. Keyed on the repeated *action*, not on a
   static page — typing into five fields in turn leaves the page shape unchanged
   and is perfectly good progress.
4. **Modals were invisible.** Detecting them by `role=dialog` / `.modal` missed
   this app entirely; they are now detected by shape (positioned, high z-index,
   large, contains controls), and while one is open only its contents are offered.

Also surfaced: read-only fields are now flagged (typing into one wasted a
ten-second timeout), and the app's own success/error banners are passed to the
model separately — a form that clears itself after saving is otherwise
indistinguishable from one never filled in.

### Sprint 5: two things that needed saying out loud

**Saved sign-ins weaken the core claim, so the weakening is scoped.** Credentials
live in browser-node **on the user's own machine** and are never sent to the
platform — the shared, networked service still holds nothing, so there is no
central vault to breach. Encrypted at rest, never rendered into a recipe, trace,
log, error or screenshot, and there is no endpoint that reads a password back.
The honest limit: a stored password gets past a password page and stops. It
cannot answer MFA, and the UI says so rather than letting someone discover it
during an overnight run.

**The assistant is the only part that genuinely needs AI.** The recorder was never
"Option B without AI" — it is a third thing, a cheaper way to fill the catalogue.
The free-flow assistant loop is: snapshot the page into a numbered list of
interactive elements → send goal + list + history to the model → it picks exactly
ONE action by `ref` → execute → repeat. The model never sees raw HTML and can only
choose a ref from the list it was just given, so it cannot hallucinate an element
or invent a selector.

The planner is pluggable. `AnthropicPlanner` (Claude Opus 5, tool use, adaptive
thinking) is the real one; `ScriptedPlanner` lets the loop be tested without a
provider — which mattered, because this install has no API key and the loop is
where the bugs actually were. Testing it found two: the loop had **no dialog
handling** (a `confirm()` silently ate every submit, exactly like REQ-19 C-7), and
`done` returned before in-flight submissions landed.

**A production bug found the same way:** the pool cached a browser handle and never
recovered from it dying, so closing the Data Entry Browser broke every subsequent
run until the service was restarted — not something a non-technical user can be
asked to do. It now reconnects. Related: `BrowserPool.close()` no longer calls
`browser.close()`, because a CDP-attached Chrome belongs to the user and may have
their own tabs open.

### Sprint 4: scheduling without giving up the wedge

The obvious way to schedule unattended work is a server-side headless browser — which
is exactly what forces every competitor to hold customer credentials. We did not do
that. A schedule fires against a browser that is **already signed in**; if none is
open it waits and says so, and runs as soon as one is. For genuine 24/7 processing the
answer is a **shared runner**: one always-on machine the customer's IT owns, signed in
once. Still their browser, still their login, still no vault in our product.

Two behaviours make this a workflow rather than a timer:

* the CSV is **re-read on every fire**, so "drop today's export in this file" is the
  entire user workflow
* rows a schedule has already entered are skipped, so a daily job enters **only what
  is new**

Per-batch idempotency cannot deliver that second property, because every fire is a
different batch — hence a separate `schedule_keys` ledger. Testing surfaced the sharp
edge: `remember_submitted` originally ran only on the 30s tick, so two fires in quick
succession both saw an empty ledger and re-entered the same rows. A schedule now
settles its previous run *before* deciding what is new, and refuses to overlap itself.

### Sprint 3 note: the gate has to bind the requester

An approval a requester can grant themselves is a speed bump, not a control, so
`/approvals/{id}/decide` refuses when `requested_by == user.id` even for an owner.
The released run is attributed to the **requester** in run history while the
approver is recorded separately in the audit log — an auditor needs both names, and
collapsing them into one loses the thing they are checking for.

Practice runs are deliberately never gated: they submit nothing, and gating them
would only train people to skip practising.

### Sprint 2 decision: record, don't guess

The Assistant was specified as an LLM that works the page out live. Built instead as a
**recorder**: the user performs the job once and we capture it. This is better for the
core use case on every axis that matters here — it is exact rather than inferred, costs
nothing per run forever, has a named human author for audit, and works with no model
provider at all. An LLM path remains valuable for genuine one-offs and is stubbed in the
UI, clearly marked as not configured rather than faked.

Two real defects were found only by running the recorded output, and both are now
regression-covered:

* **Dialog ordering.** A `confirm()` fires *after* the click that raises it, so that is
  the order recording observes — but replaying it that way deadlocks (REQ-19 C-7). The
  builder now hoists `expect_dialog` above the triggering click.
* **Missing success check.** A naive recording submits and reports success immediately,
  so a server-rejected record would be counted as entered. The recorder now captures the
  app's own success message and appends an `assert_text` step after submit.

## 9. Test catalogue (Sprint 1)

| ID | Test | Expected |
|---|---|---|
| T-01 | First-ever registration | Becomes owner, org created |
| T-02 | Second registration without invite | Rejected |
| T-03 | Invited user registers | Joins org as member |
| T-04 | Login with wrong password | Rejected, no session |
| T-05 | Member sees only granted automations | Catalog filtered |
| T-06 | Member cannot open admin | 403 |
| T-07 | Catalog search + category filter | Correct subset |
| T-08 | Run single record | Record created, run logged |
| T-09 | Dry run | Nothing submitted |
| T-10 | Batch from CSV | Per-row status, evidence |
| T-11 | Resume completed batch | No duplicates |
| T-12 | Analytics reflect real runs | Counts match run table |
| T-13 | Audit log records login + run | Entries present, exportable |
| T-14 | Admin invites + grants | User gains access |
| T-15 | Logout clears session | Protected pages redirect |

# REQ-19 — Playwright Browser Automation Tools for SAJHA

**Status:** Pending — Analysis & Planning (verified 2026-08-06)
**Version:** 1.0
**Author:** Saad Ahmed
**Priority:** High — unblocks SaaS data-entry automation for non-technical end users
**Depends on:** [REQ-17](REQ-17_SAJHA_Upstream_Sync.md) (complete — tools-pack loading model)

> **Directive:** Add two complementary sets of browser tools to the MCP layer: (1) **deterministic recipes** that replay a known sequence of steps for SaaS data entry, and (2) **agentic tools** that let the model explore and drive a page on the fly, equivalent in surface area to Microsoft's `playwright-mcp`. The browser must also be drivable **without the agent** — directly from any MCP client.
>
> **Decision (2026-08-06):** The browser runs on the **end user's own machine** (Option B in §3), attached to a real Chrome they are already logged into. Server-side headless is deferred to Phase 2. Rationale in §3.

---

## 1. Current State

There is **no browser automation anywhere in the active codebase.** A grep for `playwright|selenium|puppeteer` across `agent/`, `agent_server.py`, `tools-pack/`, and `sajhamcpserver-upstream/` returns nothing. The only hits are historical:

- `archive/uat-plans/UI_Audit_Playwright_Results.md` — Playwright used once to test *our own* UI, not as a product capability.
- `archive/data-ingestion-scripts/download_regulatory_browser.py` — a dead ingestion script.

Playwright appears in none of the three requirements files (`requirements.txt`, `tools-pack/requirements.txt`, `sajhamcpserver-upstream/requirements.txt`).

**What we can build on (post-REQ-17):**

| Capability | Where | Status |
|---|---|---|
| Tool overlay onto unmodified upstream | `tools-pack/configs/` + `tools-pack/impl/` (84 configs, 95 modules) | Working |
| MCP JSON-RPC endpoint | `POST /mcp` + `POST /api/mcp` → `sajha/core/mcp_handler.py` (`initialize`, `tools/list`, `tools/call`) | Working — this is what makes agent-free use a config task, not a build task |
| Human-in-the-loop approval gates | `agent/middlewares/hitl.py`, fnmatch on tool names, wired to `POST /api/chat/hitl-response` | Working, unused — every worker in `workers.json` has empty `hitl_triggers` |
| Credential storage | `/api/super/connectors`, Postgres-primary with JSON fallback, per-worker `connector_scope` | Working, but only 2 hardcoded types |
| Worker-scoped data layers | `tools_pack_lib.worker_ctx.get_data_layers()`, `_worker_context` injected into tool args | Working — batch input files can come from here |
| Screenshot/visual delivery channel | SSE `canvas` event, `_chart_ready` flag (`agent/tools.py:_truncate_result`) | Working for charts; reusable for screenshots |

## 2. Constraints Discovered During Analysis

These are specific to this codebase and drive the architecture in §3. Each was verified against source.

### C-1 — Playwright's sync API cannot run inside a SAJHA tool (blocking)

`sajha/routes/api_routes.py:84` calls `tool.execute_with_tracking(arguments)` — a **synchronous** method on `BaseMCPTool` — directly inside an `async def` FastAPI route. Two consequences:

1. Playwright's **sync API raises immediately** when it detects a running asyncio loop (`It looks like you are using Playwright Sync API inside the asyncio loop`).
2. The async API is unusable too, because upstream never `await`s the tool result.
3. Even if it worked, a 20-second browser step would **block the entire event loop**, stalling every other tool call on the server.

**This constraint alone forces the browser into a separate process.** It is not a preference.

### C-2 — Agent→SAJHA calls are stateless with a 30s default timeout

`agent/tools.py:283` — `timeout = _TOOL_TIMEOUTS.get(tool_name, 30.0)`. A browser session must survive across dozens of tool calls, so every browser tool needs an explicit `session_id` handle, and browser tools need entries in `_TOOL_TIMEOUTS` (60–120s).

### C-3 — The agent discovers tools once, at import time

`agent/tools.py:506` — `DYNAMIC_TOOLS = discover_sajha_tools()` executes at module load. SAJHA hot-reload picks up new tool configs within ~5s, but **the agent will not see them until it restarts.** Document this prominently; it is a guaranteed time-sink otherwise.

### C-4 — Tool output is truncated at 12,000 chars

An accessibility snapshot of a dense SaaS page will exceed this and be silently cut, degrading exactly the input the model needs to act correctly. Snapshots must be filtered/scoped **at the source** (interactive elements only, optional subtree selector), never truncated at the edge.

### C-5 — The production image cannot run a browser

`Dockerfile.upstream` is `python:3.11-slim` with only `nginx supervisor gettext-base git`. Chromium plus `playwright install --with-deps` adds ~500MB and a hard RAM floor. **Not required for Phase 1** (browser is local), but blocks Phase 2.

### C-7 — Real Chrome disposes of JS dialogs before a handler can answer them

**Discovered during the Phase 1b build, not analysis.** Attached over CDP to a genuine
Chrome, Playwright's `page.on("dialog")` handler routinely loses the race and
`dialog.accept()` fails with `Protocol error (Page.handleJavaScriptDialog): No dialog
is showing`. The effect is that every `confirm()` is silently answered **Cancel**: the
form fills perfectly, nothing is submitted, and the failure surfaces later as an
unrelated-looking timeout on whatever step waits for the result.

It is intermittent and sensitive to tab focus, so it passes a single manual test and
then fails partway through a batch. `bring_to_front()` alone does **not** fix it.

The runner therefore answers armed dialogs **in-page** — temporarily overriding
`window.confirm`/`window.alert` — scoped to the single armed action and restored
immediately afterwards, so genuinely unexpected dialogs still reach the handler and
still halt the run. This is a real behavioural difference between headless Chromium
and a CDP-attached real browser, and it is a direct consequence of choosing Option B.

### C-6 — Credential storage is whitelisted to two connector types

`agent_server.py:3597` rejects any `connector_type` outside `_CONNECTOR_DEFAULTS` (`microsoft_azure`, `atlassian`). Storing SaaS logins requires a new generic type. **Phase 1 avoids this entirely** — the user is already logged in, so we store no credentials at all.

## 3. Architecture Decision — Where the browser runs

### Option A — Server-side headless (deferred to Phase 2)

Chromium runs headless on the Hetzner box, invisible to the user.

**Pros:** Fully unattended; schedulable overnight; no per-machine install; scales past one user.
**Cons, weighted for a non-technical end user:**
- **Session expiry and MFA are unrecoverable by the user.** There is no screen on which to type a code. Every expiry becomes a support ticket.
- **No visibility means no trust.** Invisible automation is hard to sell to non-technical users, and impossible to spot-check.
- **Bot detection.** Headless browsers get flagged, CAPTCHA'd, and blocked — an open-ended per-vendor fight.
- HITL approval prompts degrade to a wall of text with no picture of the page.
- Triggers C-5 (image size, RAM) and C-6 (credential storage, our largest new security surface).

### Option B — User's own browser via CDP (SELECTED)

Playwright attaches over the Chrome DevTools Protocol to a real Chrome running on the end user's machine, in a **dedicated Chrome profile** launched by a one-click shortcut.

**Pros:**
- **Authentication is solved for free.** The user logged in this morning as usual; MFA is already satisfied. This removes the single largest failure mode, and means Phase 1 stores **zero credentials**.
- **The user watches it work.** Fields populate, buttons click. This builds trust faster than any explanation, and lets them catch errors themselves.
- **Not fingerprinted as a bot** — it is a genuine browser with genuine history.
- HITL approvals are meaningful: the form is on screen next to the prompt.
- No server-side browser at all — sidesteps C-5 and C-6 entirely.

**Cons (accepted):**
- Laptop must be open and awake; no overnight runs.
- A dedicated profile is required so automation does not fight the user's own browsing.
- A small helper must be installed on the user's machine, and kept updated.
- Serves one user's machine at a time.

**Decision:** Option B for Phase 1. The deciding factor is failure recovery: when Option A breaks, the non-technical user is helpless and calls support; when Option B breaks, they simply see it and can retry. Option A's strength (unattended runs) is an optimisation; Option A's weakness is a support burden that will kill adoption.

Phase 2 revisits Option A for scheduled batches, **only** for SaaS tools that turn out to have automation-friendly auth (API keys or long-lived sessions rather than aggressive MFA).

### Selected topology

```
User's Mac/PC                             Server (Hetzner)
┌────────────────────────────┐            ┌──────────────────────────────┐
│ Chrome (dedicated profile) │            │ SAJHA upstream :3002         │
│   --remote-debugging-port  │◄──CDP──┐   │   tools-pack/impl/browser_*  │
│   launched by shortcut     │        │   │        │ HTTP                │
└────────────────────────────┘        │   └────────┼─────────────────────┘
┌────────────────────────────┐        │            │
│ browser-node  :3003        │◄───────┴────────────┘
│  Playwright + session reg. │
│  own process, own loop     │◄──── MCP JSON-RPC (agent-free use)
└────────────────────────────┘
```

`browser-node` is a standalone FastAPI process owning all Playwright state. SAJHA tools are thin HTTP clients to it. This satisfies C-1 by construction, and simultaneously delivers the "drive it without the agent" requirement — an MCP client points straight at `browser-node`.

## 4. Functional Requirements

### R-19.1 — `browser-node` service

- New top-level directory `browser-node/`, its own process, default port 3003, own `requirements.txt` pinning `playwright>=1.4x`.
- Owns a session registry: `session_id → {context, page, created_at, last_used_at, mode}`.
- Idle sessions reaped after a configurable TTL (default 30 min).
- Two connection modes:
  - `cdp` — `connect_over_cdp(endpoint)` against the user's Chrome. **Phase 1 default.**
  - `persistent` — `launch_persistent_context(user_data_dir)` for a service-owned profile. Implemented but not the default; needed for Phase 2.
- Exposes both a plain REST surface (for tools-pack) and an **MCP JSON-RPC endpoint** (for agent-free use).
- Never returns raw page HTML. Snapshots are structured and filtered (see R-19.4).

### R-19.2 — One-click launcher (day-one deliverable, not an afterthought)

- A shortcut the end user double-clicks, labelled in plain language (e.g. "Data Entry Browser").
- Starts Chrome with a **dedicated profile directory** and `--remote-debugging-port`, then starts `browser-node` if not already running.
- Must not disturb the user's normal Chrome profile, bookmarks, or open tabs.
- The user's entire required workflow is: double-click, log into the SaaS tool once, leave the window open. **No terminal, no config file, no flags.**
- Ships for macOS first; Windows `.bat`/shortcut equivalent tracked as a follow-up.

### R-19.3 — Set B: agentic browser tools (build first)

Tools-pack tools proxying to `browser-node`, mirroring `playwright-mcp`'s surface:

`browser_open`, `browser_close`, `browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type`, `browser_select_option`, `browser_press_key`, `browser_hover`, `browser_wait_for`, `browser_file_upload`, `browser_screenshot`, `browser_console_messages`, `browser_network_requests`, `browser_tabs`

- **Ref-based, not coordinate-based.** `browser_snapshot` returns an accessibility tree where each interactive element carries a stable `ref` id; actions take that `ref`. Coordinate clicking is materially less reliable and cannot support R-19.5.
- Screenshots ride the existing SSE `canvas` channel — **never** returned as base64 into the LLM context.
- Build this set *before* Set A: you cannot author a deterministic recipe for a form nobody has explored, and these tools are the exploration mechanism.

### R-19.4 — Snapshot scoping (satisfies C-4)

- `browser_snapshot` accepts an optional CSS selector to scope to a subtree, and defaults to interactive elements plus their labels.
- Output must fit comfortably under the 12,000-char ceiling for a typical SaaS form. If a page genuinely exceeds it, return a paginated/sectioned result with an explicit marker — never a silent cut.

### R-19.5 — Set A: deterministic recipes

- A recipe is a versioned YAML/JSON document of steps (`navigate`, `fill`, `click`, `select`, `assert`, `wait`) with named inputs, stored per-worker alongside the existing `workflows/verified/` convention.
- Tools: `browser_recipe_list`, `browser_recipe_run(name, inputs, dry_run)`, `browser_recipe_run_batch(name, source_file)`, `browser_recipe_save`.
- **Recipes execute with no LLM in the loop** — deterministic, fast, cheap, auditable.
- `dry_run` fills every field but stops before the final submit.
- **Unexpected state halts the run and reports.** A recipe must never guess on a live form. A robot that stops is vastly preferable to one that improvises.

### R-19.6 — Batch data entry (the actual business value)

- `browser_recipe_run_batch` reads a CSV/XLSX **already in the worker's data layer** (via `tools_pack_lib.worker_ctx`), maps columns to recipe inputs, and iterates rows.
- Returns per-row status plus an evidence screenshot reference.
- **Row-level idempotency and resume:** persist per-row state so a failed or interrupted run resumes rather than double-submitting. Duplicate submissions into a SaaS system of record are the worst realistic failure mode of this feature.

### R-19.7 — Bridge: record and self-heal (the payoff)

- After a successful agentic exploration, `browser_recipe_save` persists the successful path as a recipe.
- When a recipe step fails because the vendor changed their DOM, fall back to agentic mode **for that step only**, repair the recipe, and continue.
- Cheap to add once R-19.3 and R-19.5 both exist; this is what makes the feature worth building rather than buying.

### R-19.8 — Approval gates

- Set per-worker `hitl_triggers` to cover submit-class actions, e.g. `["browser_recipe_run*", "browser_click"]`.
- The approval prompt must include the current screenshot. Visual confirmation is what earns a non-technical user's trust (R-19.2 rationale).
- Plumbing already exists in `agent/middlewares/hitl.py` — this is configuration plus a screenshot attachment, not new middleware.

### R-19.9 — Agent-free operation

- Document pointing an MCP client (Claude Desktop, Claude Code) directly at `browser-node`'s MCP endpoint.
- Must work with SAJHA and the agent server both stopped.

### R-19.10 — Wiring and hygiene

- Add browser tools to `_TOOL_TIMEOUTS` in `agent/tools.py` at 60–120s (C-2).
- Document the agent-restart requirement for tool discovery (C-3) in `tools-pack/README.md`.
- Correct `CLAUDE.md`: the body still describes the retired Flask fork (`sajhamcpserver/`, 122 tools, port 3002 Flask). Active is upstream FastAPI + `tools-pack/` with 84 configs. This will mislead whoever implements REQ-19.

## 5. Security Requirements

- **Phase 1 stores no SaaS credentials.** The user's own authenticated session is used. This is a deliberate design advantage of Option B and must not be quietly eroded.
- If credentials ever become necessary (Phase 2), tools reference them **by alias only**; `browser-node` resolves them server-side. Secrets must never appear in tool arguments — those land in LangGraph checkpoints, the audit log, and the LLM context. Note that `agent/tools.py:318` redaction only matches keys containing `password`/`api_key`/`token`/`secret`.
- `browser_evaluate` (arbitrary JS execution) is **out of scope for Phase 1.** It is a large surface with no Phase-1 use case.
- `browser-node` binds to `127.0.0.1` only. It holds a live authenticated browser; it must not be network-reachable.
- Recipes are worker-scoped and subject to the same path-traversal validation as existing worker data.

## 6. Out of Scope (Phase 1)

- Server-side headless execution and scheduled/unattended runs (Phase 2, §3).
- Generic credential connector type (C-6) — not needed while using the user's session.
- Windows launcher (follow-up to R-19.2; macOS first).
- CAPTCHA handling — recipes halt and hand control to the user (R-19.5).
- Multi-user concurrent browser sessions on one machine.
- `browser_evaluate`.

## 7. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| User clicks in the automation window mid-run | Run breaks confusingly | Dedicated profile + distinct window; recipes halt on unexpected state (R-19.5) |
| Duplicate submissions on retry | Corrupt system of record | Row-level idempotency + resume (R-19.6) — treat as a correctness requirement, not a nicety |
| SaaS vendor changes DOM | Recipes rot | Self-heal via agentic fallback (R-19.7); recipes are versioned |
| Snapshot exceeds 12k truncation | Model acts on partial page | Scope at source (R-19.4) |
| Playwright sync/async misuse | Server-wide event loop stall | Separate process by construction (C-1, R-19.1) |
| Chrome auto-updates break CDP attach | Automation stops | Pin Playwright; CI check against current stable Chrome |
| Helper install/update burden on non-technical user | Adoption drag | Single shortcut, self-starting `browser-node` (R-19.2) |

## 8. Acceptance Criteria

1. End user double-clicks one shortcut, logs into a SaaS tool once, and does nothing else technical.
2. The agent explores that SaaS form via Set B tools and successfully submits one record, with a HITL approval showing a screenshot before submit.
3. That successful path is saved as a recipe (R-19.7) and replays deterministically with no LLM involvement.
4. A 20-row CSV from the worker's data layer is entered via `browser_recipe_run_batch`, with per-row status; killing the run mid-way and restarting it does **not** double-submit any row.
5. A deliberately broken selector causes the recipe to **halt and report**, not guess.
6. An MCP client drives the browser with SAJHA and the agent server both stopped (R-19.9).
7. `git status` inside `sajhamcpserver-upstream/` is clean — upstream remains unmodified (REQ-17 invariant).

## 9. Phasing

| Phase | Content | Rough size |
|---|---|---|
| **1a** | `browser-node` + CDP attach + launcher + Set B agentic tools | ~1.5 weeks |
| **1b** | Recipe format + run + batch + idempotency (Set A) | ~1.5 weeks |
| **1c** | Record/self-heal bridge + HITL screenshots + hardening | ~1 week |
| **2** | Server-side headless, credential connector, scheduling, Windows launcher | TBD, gated on Phase 1 adoption |

See [REQ-19_Jr_Dev_Stories.md](REQ-19_Jr_Dev_Stories.md) for the sequenced backlog.

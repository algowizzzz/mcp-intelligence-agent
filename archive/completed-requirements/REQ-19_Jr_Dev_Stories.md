# REQ-19 — Jr Dev Stories: Playwright Browser Automation

**Status:** Pending — Awaiting approval of [REQ-19 technical requirements](REQ-19_Browser_Automation_Playwright.md)
**Date:** 2026-08-06

A sequenced backlog of 14 stories across three sub-phases. Most are 1 day or less. Written for someone new to the codebase — each story has **Where to look first** and **How to verify**.

**Read before starting anything:** REQ-19 §2 (Constraints). Three of them (C-1, C-3, C-4) will waste a day each if you discover them yourself.

**Repo root** for all paths: `~/Desktop/durga_agent/mcp-intelligence-agent/`

---

## PHASE 1a — browser-node + agentic tools

### Story 0 — Spike: prove Playwright cannot run inside a SAJHA tool (½ day)

**Goal:** Confirm C-1 firsthand so the separate-process design is understood, not just accepted. **This story is expected to FAIL — that is the point.**

**Steps:**
1. Read `sajhamcpserver-upstream/sajha/routes/api_routes.py:57-100`. Note that `tool.execute_with_tracking(arguments)` at line 84 is a *sync* call inside an `async def` route.
2. Read `sajhamcpserver-upstream/sajha/tools/base_mcp_tool.py:132` — `execute_with_tracking` is sync and never awaited.
3. Write a throwaway tool in `tools-pack/impl/spike_browser.py` that calls Playwright's **sync** API (`sync_playwright().start()`).
4. Register it with a config in `tools-pack/configs/spike_browser.json`, start upstream, call it via `POST /api/tools/execute`.
5. Observe the error: `It looks like you are using Playwright Sync API inside the asyncio loop`.
6. Delete both spike files.

**Verify:** You can explain in one sentence why the browser must live in its own process. Write that sentence in the PR description.

**Where to look first:** `sajhamcpserver-upstream/sajha/routes/api_routes.py`, `base_mcp_tool.py`.

---

### Story 1 — Scaffold `browser-node` (1 day)

**Goal:** A standalone FastAPI service that owns all Playwright state.

**Steps:**
1. `mkdir -p browser-node/{app,tests}`.
2. `browser-node/requirements.txt`: `fastapi`, `uvicorn`, `playwright>=1.4x` (pin the minor version — see Risks table, Chrome updates).
3. `browser-node/app/sessions.py` — a session registry: `session_id → {context, page, created_at, last_used_at, mode}`. Include a background reaper for idle sessions (TTL default 30 min, configurable).
4. `browser-node/app/main.py` — FastAPI app, binds **`127.0.0.1` only** (REQ-19 §5 — it holds a live authenticated browser), default port 3003. Health endpoint at `GET /health`.
5. `browser-node/README.md` — how to run it standalone.

**Verify:** `uvicorn app.main:app --port 3003` starts; `curl localhost:3003/health` returns ok; `curl <LAN-IP>:3003/health` is refused.

---

### Story 2 — CDP attach to a real Chrome (1 day)

**Goal:** Attach Playwright to a Chrome the user is already logged into. This is the core of the Option B decision.

**Steps:**
1. Launch Chrome manually with a dedicated profile dir and `--remote-debugging-port=9222`.
2. Add `POST /session/open` to browser-node accepting `mode: "cdp" | "persistent"`. For `cdp`, use `connect_over_cdp(endpoint)`; for `persistent`, `launch_persistent_context(user_data_dir)`.
3. Return a `session_id`. Add `POST /session/close`.
4. Implement `persistent` mode too — it is unused in Phase 1 but required for Phase 2, and it is far cheaper to write now than to retrofit.

**Verify:** Log into any site in that Chrome by hand. Open a session over CDP, navigate to a logged-in page, confirm you are **still authenticated** — no login prompt. This is the whole thesis of Option B; do not move on until it works.

**Where to look first:** Playwright docs for `connect_over_cdp`. REQ-19 §3 topology diagram.

---

### Story 3 — Snapshot with stable refs (1 day)

**Goal:** `POST /snapshot` returning an accessibility tree where each interactive element has a stable `ref` id.

**Steps:**
1. Build the tree from Playwright's accessibility snapshot plus locators. Assign each interactive element a `ref` (e.g. `ref_12`) and keep a per-session `ref → locator` map.
2. Accept an optional CSS selector to scope to a subtree; default to interactive elements plus their labels (**C-4** — the 12,000-char truncation in `agent/tools.py`).
3. If output would still exceed ~10k chars, return sectioned output with an explicit `truncated: true` marker and a hint to scope. **Never cut silently.**

**Verify:** Snapshot a dense real SaaS form. Output is under 10k chars and every field you would need to fill has a `ref`. Compare against `_truncate_result` in `agent/tools.py:175` to confirm it will not be cut.

**Where to look first:** `agent/tools.py:170-200` (truncation logic), REQ-19 R-19.4.

---

### Story 4 — Action endpoints (1 day)

**Goal:** The verbs that act on a `ref` from Story 3.

**Steps:**
1. Add: `/navigate`, `/click`, `/type`, `/select_option`, `/press_key`, `/hover`, `/wait_for`, `/file_upload`, `/screenshot`, `/console_messages`, `/network_requests`, `/tabs`.
2. All element-targeting endpoints take `session_id` + `ref`. **No coordinate-based clicking** — it is less reliable and cannot support recipe recording (Story 12).
3. Screenshots return a file path/URL, never base64 (REQ-19 R-19.3).
4. `browser_evaluate` is explicitly **out of scope** (REQ-19 §6).

**Verify:** By hand via curl, drive a real form end to end: navigate → snapshot → type → click → screenshot. Nothing touches SAJHA or the agent yet.

---

### Story 5 — MCP JSON-RPC endpoint on browser-node (1 day)

**Goal:** Satisfy "control it without the agent."

**Steps:**
1. Add `POST /mcp` to browser-node implementing `initialize`, `tools/list`, `tools/call`.
2. Model the handler on upstream's — read `sajhamcpserver-upstream/sajha/core/mcp_handler.py:116-140` for the method dispatch shape.
3. Map each Story 4 endpoint to an MCP tool with a proper `inputSchema`.
4. Document the client config in `browser-node/README.md`.

**Verify:** Point an MCP client (Claude Desktop or Claude Code) at browser-node. Drive the browser **with SAJHA and the agent server both stopped** (REQ-19 acceptance #6).

**Where to look first:** `sajhamcpserver-upstream/sajha/core/mcp_handler.py`.

---

### Story 6 — One-click launcher (1 day)

**Goal:** The end user's *entire* technical workflow: double-click one icon. Nothing else. See REQ-19 R-19.2 — this is a day-one deliverable, not polish.

**Steps:**
1. Script that (a) starts Chrome with a **dedicated profile directory** + `--remote-debugging-port`, (b) starts browser-node if not already running.
2. Wrap as a macOS `.app` or `.command` shortcut named in plain language — e.g. "Data Entry Browser".
3. Must not touch the user's normal profile, bookmarks, or open tabs.
4. Handle the already-running case gracefully — double-clicking twice must not break anything.
5. Windows equivalent is a tracked follow-up, not this story.

**Verify:** Hand a colleague the shortcut with **no instructions beyond "double-click this, then log into the SaaS tool."** If they need any further help, the story is not done.

---

### Story 7 — Set B tools in tools-pack (1 day)

**Goal:** Expose Story 4's endpoints as SAJHA tools so the agent can use them.

**Steps:**
1. For each verb, add `tools-pack/configs/browser_<verb>.json` + `tools-pack/impl/browser_<verb>.py`. Copy the structure from any existing pair, e.g. `tools-pack/configs/bm25_search.json` and `tools-pack/impl/bm25_search.py`.
2. Each impl is a **thin HTTP client** to browser-node (`BROWSER_NODE_URL`, default `http://127.0.0.1:3003`). No Playwright import in tools-pack at all — that is the C-1 firewall.
3. Extend `BaseMCPTool` as usual; read worker scope from `_worker_context` via `tools_pack_lib.worker_ctx`.
4. Add every browser tool to `_TOOL_TIMEOUTS` in `agent/tools.py:152` at 60–120s (**C-2** — the 30s default will time out mid-form).

**Verify:** Tools appear in `GET /api/tools/list`. **Restart the agent server** — `DYNAMIC_TOOLS` is computed at import time (`agent/tools.py:506`), so SAJHA hot-reload alone is not enough (**C-3**). Then ask the agent in chat to open a page and describe the form.

**Where to look first:** `tools-pack/README.md` ("Adding a new tool"), `agent/tools.py:152` and `:506`.

---

### Story 8 — HITL approval with screenshot (½ day)

**Goal:** Before any submit-class action, show the user what is about to happen.

**Steps:**
1. Set `hitl_triggers` on the target worker to `["browser_recipe_run*", "browser_click"]`.
2. Attach the current screenshot to the approval payload. Reuse the SSE `canvas` channel that charts already use — see `_HTML_OUTPUT_TOOLS` / `_chart_ready` in `agent/tools.py:170`.
3. Confirm the frontend renders it in the approval prompt.

**Verify:** Trigger a click; the approval prompt shows the actual page. A non-technical user can tell what they are approving without reading a selector.

**Where to look first:** `agent/middlewares/hitl.py` (plumbing is done — this is config plus an attachment), `agent_server.py` `POST /api/chat/hitl-response`.

---

## PHASE 1b — deterministic recipes

### Story 9 — Recipe format + runner (1 day)

**Goal:** Replay a fixed sequence with **no LLM in the loop**.

**Steps:**
1. Define the recipe schema (YAML or JSON): versioned, named inputs, steps of `navigate` / `fill` / `click` / `select` / `assert` / `wait`.
2. Store per-worker alongside the existing `workflows/verified/` convention — reuse the path resolution in `tools_pack_lib.worker_ctx`.
3. Implement `browser_recipe_run(name, inputs, dry_run)`. `dry_run` fills every field but stops before the final submit.
4. **On any unexpected state, halt and report.** Never guess on a live form (REQ-19 R-19.5). A robot that stops beats one that improvises.
5. Add `browser_recipe_list`.

**Verify:** Hand-write a recipe for a real form. `dry_run=true` fills it and stops. `dry_run=false` submits. Break a selector deliberately — it halts with a clear message naming the failed step.

---

### Story 10 — Batch entry from worker data (1.5 days)

**Goal:** The actual business value — a CSV becomes N submitted records.

**Steps:**
1. `browser_recipe_run_batch(name, source_file)` reads a CSV/XLSX **already in the worker's data layer** via `tools_pack_lib.worker_ctx.get_data_layers()`. Do not invent a new upload path.
2. Map columns to recipe inputs; iterate rows.
3. Return per-row status plus an evidence screenshot reference per row.
4. Long batches will exceed any single HTTP timeout — return a `batch_id` immediately and add a `browser_batch_status(batch_id)` tool to poll (**C-2**).

**Verify:** 20-row CSV, 20 records submitted, per-row status returned.

---

### Story 11 — Idempotency and resume (1 day)

**Goal:** Never double-submit. Treat this as a **correctness requirement**, not a nicety — duplicate rows in a customer's system of record is the worst realistic failure of this whole feature.

**Steps:**
1. Persist per-row state (`pending` / `submitted` / `failed`) keyed by batch + row identity. Row identity comes from a configurable key column, not row index — re-exported CSVs reorder.
2. On resume, skip rows already `submitted`.
3. Write state **before** the submit fires, not after, so a crash mid-submit is treated as suspect rather than silently retried.

**Verify:** Start a 20-row batch, `kill -9` it at row 8, restart. Rows 1–7 are skipped; row 8 is flagged for review; 9–20 process. Confirm in the target SaaS tool that **no row was entered twice** (REQ-19 acceptance #4).

---

## PHASE 1c — bridge and hardening

### Story 12 — Record a recipe from a successful run (1.5 days)

**Goal:** The agent explores once; every run after that is deterministic and free.

**Steps:**
1. Log every action browser-node performs against a session (verb, `ref`, resolved selector, value placeholder).
2. `browser_recipe_save(session_id, name)` converts that log into a recipe.
3. Values the agent typed become **named inputs**, not hardcoded literals — otherwise the recipe replays one row forever.
4. Prefer stable selectors (label, role, `data-testid`) over brittle CSS paths when converting.

**Verify:** Agent fills a form via Set B. Save it. Replay with different inputs — no LLM calls in the run (check the audit log at `data/audit/tool_calls.jsonl`).

---

### Story 13 — Self-healing fallback (1 day)

**Goal:** When a vendor changes their DOM, repair instead of failing.

**Steps:**
1. On a step failure, escalate **that step only** to agentic mode: snapshot, let the model locate the equivalent element, continue.
2. Write the repaired selector back to the recipe as a new version, keeping the old one.
3. Emit a clear notice that a repair happened — silent self-modification is worse than a visible failure.
4. Cap repairs per run (e.g. 2) to avoid an agent slowly rewriting a recipe into nonsense.

**Verify:** Change a form's field id, rerun. It repairs, completes, and reports the repair. Recipe file shows both versions.

---

### Story 14 — Docs and cleanup (½ day)

**Steps:**
1. Update `CLAUDE.md` — the body still describes the retired Flask fork (`sajhamcpserver/`, 122 tools, Flask on 3002). Active is upstream FastAPI + `tools-pack/` (84 configs). Add a `browser-node/` section.
2. Add to `tools-pack/README.md`: **new tools require an agent restart**, SAJHA hot-reload is not enough (C-3). This will save the next person a day.
3. Write a one-page, non-technical user guide for the launcher — screenshots, no jargon.
4. Confirm `git status` in `sajhamcpserver-upstream/` is clean (REQ-17 invariant, REQ-19 acceptance #7).

**Verify:** A new dev sets the whole thing up from docs alone.

---

## Sequencing notes

- **Stories 0–2 are the risky ones.** If Story 2 (CDP attach preserving login) does not work against the target SaaS tools, escalate before building anything else — the Option B decision rests on it.
- Stories 3–5 can be parallelised across two devs (snapshot vs actions).
- **Do not start Phase 1b before Phase 1a is demoed.** You cannot author a recipe for a form nobody has explored, and Set B is the exploration mechanism.
- Story 11 (idempotency) is not optional and should not be deferred to "later hardening."

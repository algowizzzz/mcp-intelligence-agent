# 2 — Architecture

## Two processes, and why

```mermaid
flowchart TB
    subgraph shared["Shared — hosted, multi-user"]
        P["platform/  :8080<br/>FastAPI + Jinja2<br/>catalogue · runs · approvals<br/>schedules · users · audit"]
        PDB[("understudy.db<br/>SQLite (WAL)")]
        P --- PDB
    end

    subgraph machine["The user's own machine"]
        BN["browser-node/  :3003<br/>127.0.0.1 only<br/>runner · recorder · assistant"]
        BDB[("jobs.db + credentials.json<br/>encrypted, machine-local")]
        CH["Chrome<br/>--remote-debugging-port=9222<br/>dedicated profile"]
        BN --- BDB
        BN -->|CDP| CH
    end

    U["Operator"] -->|HTTPS| P
    P -->|"HTTP: run this recipe<br/>with these rows"| BN
    CH -->|"the user's own session"| T["Target system<br/>(no API, behind SSO)"]

    style shared fill:#eef2ff,stroke:#4338ca
    style machine fill:#f0fdf4,stroke:#15803d
```

The split is not incidental — it is the product.

**Why browser-node is a separate process (REQ-19 C-1).** The upstream agent calls
`execute()` synchronously inside an async route. Playwright is async. Running the
browser in-process would mean an event loop inside an event loop. Rather than
rewrite someone else's call convention, the browser lives behind an HTTP boundary.
That firewall turned out to be worth far more than the problem it solved: it is
also what puts the browser on the user's desk instead of on a server.

**Why it binds to `127.0.0.1` only.** It holds a live, authenticated browser. Any
process that can reach it can act as the user. Nothing but localhost gets to.

**Why Chrome is attached over CDP, not launched by Playwright.** A Playwright-
launched Chromium is a fresh browser with no cookies, which puts us back at
"please give us your password". Attaching to the browser the user already signed
in with is the entire security story. It also saves shipping a ~500 MB Chromium.

`BrowserPool.close()` deliberately never calls `browser.close()` — that Chrome
belongs to the user.

## What each process owns

| | platform (shared) | browser-node (local) |
|---|---|---|
| Who can reach it | The whole org, over the network | Only this machine |
| Holds target passwords | **Never** | Optionally, encrypted at rest |
| Knows about users, roles, approvals | Yes | No — it has no concept of a user |
| Executes anything in a browser | No | Yes, all of it |
| Source of truth for recipes | Yes (`automation_versions`) | Working copy (`recipes/*.yaml`) |

browser-node is deliberately **stateless from the caller's point of view**: one
call opens a tab and does the work. There is no session handle to leak.

The tab is **left open** so the operator can read what actually landed and close
it themselves — a screenshot is the durable record, but it is not a page you can
scroll or copy a reference out of. A batch keeps only its **last** tab: each row
closes the one the previous row left, because one tab per row means a 400-row
file leaves 400 tabs. The runner tracks the pages *it* opened and closes only
those; it never touches a tab the user opened.

## A batch run, end to end

```mermaid
sequenceDiagram
    participant O as Operator
    participant P as platform :8080
    participant N as browser-node :3003
    participant C as Chrome
    participant T as Target system

    O->>P: upload CSV, press Start
    P->>P: check permission · approval gate
    P->>N: POST /api/batch {recipe_id, rows}
    N->>N: claim row (in_flight) BEFORE submitting
    N->>C: fill the form
    C->>T: submit
    T-->>C: "Invoice created — INV-1001"
    N->>N: assert_text + screenshot
    N-->>P: row done (evidence id)
    P-->>O: live progress, then a per-row record
```

The ordering that matters: **`in_flight` is written before the submit, not
after.** If the machine dies mid-row, that row comes back as `needs_review` — a
human decides. It is never blindly retried, because a blind retry is how you get
paid twice.

## Failure behaviour

| What breaks | What happens |
|---|---|
| Chrome closed or restarted | The pool proves the connection with a cheap round trip and reconnects. The service does not need restarting. |
| Target page changed | The step fails loudly, the row is marked failed with a screenshot. Nothing silently succeeds. |
| browser-node not running | The platform says so in plain language and disables Start. |
| Run interrupted | Rows already done are remembered; resume skips them. |
| A native dialog appears | Answered in-page and **recorded**, so a human can see what was agreed to on their behalf. |

## The MCP surface

browser-node exposes `POST /mcp` (JSON-RPC: `initialize`, `tools/list`,
`tools/call`) with a **small, generic** set of verbs. A new automation is a
*parameter*, not a new tool. One tool per automation would make `tools/list` a
hundred entries deep and blow up the context of every agent that connected.

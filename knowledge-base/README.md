# RiskGPT Automations — knowledge base

Everything a developer or a coding agent needs to work on this codebase without
reading all of it first.

RiskGPT Automations automates the internal admin systems a team fills in by hand. It drives
**the user's own browser, under their own login**, so it works on systems with no
API, behind SSO and MFA, without anyone handing over a password.

## Read these in order

| # | Document | Answers |
|---|---|---|
| 1 | [Product](01-product.md) | What is this, who buys it, why does it win |
| 2 | [Architecture](02-architecture.md) | The two processes, why they are separate, how a run flows |
| 3 | [Data model](03-data-model.md) | Every table, what is immutable, what is retained forever |
| 4 | [Web application](04-web-app.md) | Routes, page flows, templates, front-end conventions |
| 5 | [Authoring automations](05-authoring-automations.md) | Recording, YAML upload, recipe schema, the rules that bite |
| 6 | [The assistant](06-assistant.md) | The AI loop, how it decides, the safety rails, pop-ups |
| 7 | [Security & credentials](07-security-and-credentials.md) | Trust model, RBAC, **all account details** |
| 8 | [Testing](08-testing.md) | How testing works here — then [testing/](testing/) for every suite in detail |
| 9 | [Operations](09-operations.md) | Ports, running locally, Postgres migration path |
| 10 | [Decisions](10-decisions.md) | Why things are the way they are, and what was tried and rejected |
| 11 | [Dictation](11-dictation.md) | Talking instead of typing — whisper.cpp, 31 MB, on this machine only |

Plus **[testing/](testing/)** — one document per suite: what it proves, what it
caught, and what is currently failing. Start at
[testing/README.md](testing/README.md).

## The 60-second version

Two processes, deliberately separate:

- **`platform/`** (port 8080) — the multi-user web app. Catalogue, runs, approvals,
  schedules, users, audit. This is the shared, networked service. It holds **no
  passwords for target systems** — that is the whole security wedge.
- **`browser-node/`** (port 3003, `127.0.0.1` only) — a small service on the
  user's own machine that drives their Chrome over CDP. Holds the recipes, the
  recorder, the AI assistant, and any saved sign-ins (encrypted, machine-local).

An automation is **data, not code**: a validated YAML recipe. Adding the 50th
automation adds zero lines of Python. There is no class to write and no new MCP
tool per automation — see [Authoring](05-authoring-automations.md) first if that
is what you came for.

## Where things live

```
platform/          the web app          → app/main.py is the whole routing surface
  app/db.py        schema + migrations
  app/versions.py  immutable version history + plain-English recipe rendering
  tests/           5 suites, 92 assertions → tests/run_suite.py runs them all

browser-node/      the machine-local service
  app/runner.py    executes a recipe, step by step
  app/recorder.py  captures a human doing it once → a recipe
  app/assistant.py the free-flow AI loop
  app/conversation.py  one chat session, one tab, kept between messages
  app/speech.py    dictation — whisper.cpp, machine-local
  app/recipes.py   recipe loading + validation (data, not code)
  app/credentials.py  machine-local sign-ins, encrypted, never sent anywhere
  recipes/*.yaml   the automations themselves
  stt/             whisper binary + 31 MB model, committed on purpose
  sample_data/     curated demo CSVs (clean, duplicate, and broken rows)
  scripts/assist.py   drive the free-flow assistant from the command line
  tests/           7 suites, 84 assertions

requirements/pending/REQ-19*, REQ-20*   the specs this was built from
```

## Ground rules this codebase follows

1. **Never enter the same record twice.** Idempotency is keyed on a column from
   the data, never a row index, and `in_flight` is written *before* submit so a
   crash yields `needs_review` rather than a blind retry.
2. **Never report success you cannot prove.** A run reports what the page said,
   with a screenshot, not what the code hoped.
3. **Nothing is deleted.** Automations retire; versions accumulate; the audit log
   is append-only.
4. **The shared service never holds a target-system password.**

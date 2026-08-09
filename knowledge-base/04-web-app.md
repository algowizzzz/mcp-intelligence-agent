# 4 — The web application

FastAPI + Jinja2, server-rendered. No SPA, no build step, no JavaScript framework.
A page that renders on the server cannot show a stale total, and this product's
credibility rests on its numbers being right.

All routing is in `platform/app/main.py`. Templates are in `app/templates/`, one
stylesheet at `app/static/app.css`.

## Route map

### Public — marketing
| Route | Page |
|---|---|
| `GET /` | Landing: positioning, the problem, how it works |
| `GET /pricing` | Three tiers |
| `GET /security` | The trust model, written for a security reviewer |

### Auth
| Route | Notes |
|---|---|
| `GET POST /signin` | |
| `GET POST /register` | **Invite-only after the first account.** Open registration on an internal tool is an access-control hole, not a growth feature |
| `POST /signout` | POST only — a link would let a page sign you out |

### The application
| Route | Page |
|---|---|
| `GET /guide` | How it works — the pre-sign-up explanation, kept for signed-in users. New accounts land here (`?welcome=1`) rather than on an empty dashboard |
| `GET /home` | What is running, what needs you |
| `GET /catalog` | Browse and search; grouped by category |
| `GET /automations/{id}` | Tabs: Run · History · About |
| `POST /automations/{id}/run` | One record |
| `POST /automations/{id}/batch` | CSV upload |
| `POST /automations/{id}/settings` | Approval requirement |
| `POST /automations/{id}/favourite` | |
| `GET /automations/{id}/sample.csv` | A ready-to-fill CSV. Serves the **author's** file when one was supplied; otherwise generated from the declared inputs |
| `GET /automations/{id}/clone` | Edit a copy of the recipe in the browser and publish it as a **new** automation |
| `GET /runs`, `GET /runs/{id}` | Run history, per-row detail. Filters: `status`, `category`, `automation`, `q` (name or source file) |
| `POST /runs/{id}/resume` | Skips rows already entered |
| `POST /runs/{id}/rows/{key}/resolve` | Human decision on a `needs_review` row |
| `GET /insights` | Trends, grouped failure reasons. Filters: `days`, `category`, `automation` — **every figure on the page takes the same filter** |
| `GET /approvals`, `POST /approvals/{id}/decide` | Separation of duties |
| `GET /schedules` + `POST` toggle/run/replace/delete | Recurring runs |

### Authoring
| Route | Purpose |
|---|---|
| `GET /assistant?tab=chat` | **Build with chat** — an interactive conversation against a live page |
| `GET /assistant?tab=record` | **Build with recording** — record, or upload YAML |
| `POST /api/chat` · `/{id}/say` · `/{id}/close` | The conversation, proxied to browser-node. Gated on `author`, never on `run` alone |
| `POST /assistant/record` → `/recording/{id}` → `/stop` | The recorder |
| `GET /assistant/review/{draft}` | Review before publishing — steps, inputs, **and the generated YAML** |
| `GET /assistant/review/{draft}/recipe.yaml` | Download the draft recipe |
| `POST /assistant/review/{draft}/publish` | Publish; writes a version row |
| `POST /assistant/upload` | Publish a hand-written YAML. Accepts an optional **sample file**, whose columns are checked against the recipe |
| `GET /automations/{id}/versions` | Every version, with author and source |
| `GET /automations/{id}/versions/{v}/recipe.yaml` | Download any past version |
| `POST /automations/{id}/retire` · `/restore` | Retire without deleting |

### Admin
`GET /admin`, `POST /admin/invite`, `/admin/users/{id}/role`,
`/admin/users/{id}/status`, `/admin/grants`, `GET /admin/audit`, `/admin/audit.csv`

### Machine
`GET /health`, `GET /api/runs/{id}/status`, `GET /api/recording/{id}/status`,
`GET /evidence/{name}`

### The Run tab's review panel

The automation page fetches the live recipe from browser-node
(`GET /api/recipes/{id}`) and renders it two ways: **every step in plain English**
via `versions.readable()`, and the raw YAML behind a disclosure. "Review it first"
is only advice if reviewing means reading a database.

An automation whose recipe has **no `assert_text`** shows a warning above the
Start button — it will count a record as entered the moment it clicks submit,
even if the target system rejects it. That banner found a broken automation the
day it was added.

## The two authoring flows

```mermaid
flowchart LR
    A["/assistant"] -->|record| B["browser opens<br/>you do the job once"]
    B --> C["/review/{draft}<br/>steps · inputs · YAML"]
    C -->|publish| D[("automation<br/>+ version row")]
    C -->|download YAML| E["edit by hand"]
    A -->|upload YAML| F["validate via browser-node"]
    E --> F
    F -->|rejected| A
    F -->|accepted| D
    D --> G["/automations/{id}"]
```

Both routes converge on the **identical artefact** and the **identical
validation**. An uploaded recipe is held to exactly the same rules as a recorded
one — a missing submit step or a key that is not in the data is rejected at
upload, where somebody can fix it, rather than half way through row 47.

## Front-end conventions

- **Server-rendered Jinja2.** Progress polls a JSON endpoint; that is all the
  JavaScript there is.
- **One stylesheet**, hand-written, CSS custom properties for colour. No
  framework, no utility classes.
- **Plain language, always.** "Nothing entered twice", not "idempotent". Error
  messages say what happened and what to do next.
- **Never invent a number.** If a value is unknown, the UI says so rather than
  showing a zero that reads as a fact.

### Watch out: CSS class collisions

`.hero` was used both as the marketing hero and as a modifier on dashboard stat
cards. The marketing padding landed on the stat cards and wrecked them. Renamed
to `.stat.key`. **This was only ever visible in a screenshot** — the HTML was
valid and every test passed. Look at the rendered page, not just the markup.

## Templates

`layout.html` is the shell (nav, user block, flash area). Everything else extends
it: `marketing`, `pricing`, `security`, `signin`, `register`, `home`, `catalog`,
`automation`, `run`, `runs`, `insights`, `approvals`, `schedules`, `assistant`,
`recording`, `review`, `versions`, `guide`, `admin`, `audit`, `public`, `error`.

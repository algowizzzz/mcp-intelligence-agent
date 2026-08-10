# 7 — Security, permissions and credentials

## The trust model in one line

**The shared, networked service never holds a password to a target system.**

That is what a security review is actually asking about, and it is why the
browser runs on the user's own machine rather than ours.

| | Where it lives | Who can reach it |
|---|---|---|
| Target-system session | The user's own Chrome | That machine only |
| Saved sign-ins (optional) | browser-node, encrypted at rest | That machine only |
| RiskGPT Automations account passwords | platform DB, PBKDF2-SHA256 240k | Hashed, never recoverable |
| Recipes | platform DB + local YAML | Contain **no** secrets by design |

browser-node binds to `127.0.0.1` only. It holds a live authenticated browser;
anything that can reach it can act as the user.

## Saved credentials — the deliberate compromise

Storing sign-ins weakens the core claim, so the weakening is kept as small as
possible (`browser-node/app/credentials.py`):

- Credentials live **on the user's machine**, never sent to the platform. There
  is no central vault to breach.
- Encrypted at rest with a key derived from a per-install random secret in
  `data/.credkey` (mode 0600). Not derived from a typed password — this protects
  a copied file, not a compromised account, and pretending otherwise would be
  security theatre.
- Never rendered into a recipe, a trace, a log line, an error message, or an
  evidence screenshot. They exist only inside the login step.
- `list()` returns usernames only. **There is no read-back path for a password.**
- `redact()` scrubs secret values from anything user-visible, in case a target
  system echoes a submitted value back in an error.

**What this does not solve:** MFA. A stored password gets past the password page
and then stops. Say so plainly rather than letting someone discover it on their
first overnight run.

## Permissions

Three verbs, granted **separately**, per automation:

| Verb | Means |
|---|---|
| `run` | Execute it |
| `author` | Change the steps, retire it |
| `approve` | Release someone else's run |

Separated so that whoever executes a process cannot silently change it. Approval
gates are enforced **server-side**, and a requester cannot approve their own run.

Roles: `owner` · `admin` · `member`. Admins see everything in their org; members
see only what they have been granted.

Registration is **invite-only after the first account**. Open registration on an
internal tool is an access-control hole, not a growth feature.

The `audit` table is append-only — never updated, never deleted — and exportable
at `/admin/audit.csv`.

---

## Accounts and credentials in this installation

> ⚠️ **Actual passwords are NOT in this file.** This repository is public, so the
> values live in `CREDENTIALS.local.md` at the repo root, which is gitignored.
> This page documents *what accounts exist and how they work*; the secrets stay
> on the machine.
>
> Everything referenced here is a local development credential. Rotate or delete
> all of them before any real deployment.

### RiskGPT Automations platform — master account

| | |
|---|---|
| URL | `http://127.0.0.1:8080/signin` |
| Email | `owner.scz6uw@acme.test` |
| Password | see `CREDENTIALS.local.md` in the repo root (gitignored) |
| Name / role | Dana Owner — **owner** (run + author + approve, plus admin) |
| Org | Acme Corporation |

This is the only account in `platform/data/understudy.db`. It was created by an
early end-to-end test run against the live database, before the suites were moved
onto throwaway databases — hence the random email suffix.

There is **no change-password screen** (no `/settings` or `/account` route). To
change it, either invite a fresh account from Users & access and set the password
via the invite link, or reset the hash directly in the database.

To add users: sign in as the owner → **Users & access** → invite. That issues a
token link (`/register?token=…`).

### Demo SaaS — the practice target

A deliberately awkward internal tool used by the tests: cookie banner, session
login, a modal lookup, and a native `confirm()` on save.

| | |
|---|---|
| URL | `http://127.0.0.1:8900` |
| Username | `demo` |
| Password | see `CREDENTIALS.local.md` |
| Reset | `POST /api/reset` |

### Test-suite account

Suites register their own first account on a throwaway database:

- a fixed password and a random email per run (see `platform/tests/e2e.py`)

### Public test sites (no accounts of ours)

`the-internet.herokuapp.com` publishes `tomsmith` / `SuperSecretPassword!` on its
own login page for testing. It is not our account and not a real one.
`practice.expandtesting.com` and `demoqa.com` need no sign-in.

### Model API key

DeepSeek, read from `/Users/saadahmed/Desktop/openoffice/.env` under the key name
`deepseek`, via the `ASSISTANT_ENV_FILE` environment variable. It is deliberately
**not copied** into this repository. `ANTHROPIC_API_KEY` is also supported and
takes precedence when present.

### Automation browser profile

Chrome runs with a **dedicated profile** at `~/.acme-data-entry-profile`, launched
by `browser-node/scripts/launch-chrome.sh` on port 9222. It is separate from the
user's real Chrome and is not signed into their personal accounts.

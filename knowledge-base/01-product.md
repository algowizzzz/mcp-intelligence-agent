# 1 — Product

## The problem

Every company runs on internal admin systems that were never designed to be
automated: a billing portal, a procurement tool, an HR system, a regulatory
filing site. They have no API, or an API nobody will pay to integrate. So a
person opens a browser and types the same thing four hundred times.

The existing answers all fail in the same place:

| Approach | Why it fails |
|---|---|
| RPA (UiPath, Blue Prism) | Six-figure licences, a consultant to build each process, months of lead time |
| Cloud browser agents | Want your credentials, or a service account, so they can log in from their infrastructure |
| Scripts written in-house | One engineer understands them; they break silently when a page changes |
| "Just use the API" | There isn't one. That is the whole reason the work is manual |

## The wedge

**We never see your passwords.**

RiskGPT Automations runs in the browser already sitting on the user's desk, in the session
they already opened. If a system is behind Okta with a hardware key, that is fine
— a human satisfied it this morning, and the automation inherits the session.

This is not a feature, it is the architecture. The shared networked service holds
no target-system credentials, so there is no central vault to breach. That single
property is what gets this past a security review that would reject every
cloud-agent competitor outright.

## Who buys it

Internal operations and shared-service teams in mid-size and enterprise
companies — finance ops, procurement, HR ops, IT ops, compliance. The buyer is
the person accountable for a backlog of manual data entry. The user is a member
of their team who currently does that entry by hand.

**Not** consumers, and not developers. A developer with an API would not be here.

## What it does

- **Deterministic automations** — a recorded or hand-written recipe, replayed
  exactly. Same steps every time, no model in the loop, no per-run cost. This is
  the product for anything that touches a system of record.
- **The free-flow assistant** — a model-driven agent for one-off jobs nobody has
  recorded. Genuinely useful, deliberately secondary. See [06](06-assistant.md).
- **The flywheel** — anyone can teach a new automation by doing the job once
  while recording. The catalogue fills without engineers, which is the only way a
  team gets to 50–100 automations.

## Positioning

> The data entry nobody should still be doing.
>
> RiskGPT Automations fills in your internal admin systems the way your team does — in a
> real browser, using the login they already have. No credentials to hand over,
> no bots to license, no API required.

Supporting line: *Runs on your machine · Nothing leaves your network · Works
behind SSO and MFA.*

## Pricing

| Tier | Price | For |
|---|---|---|
| Team | $49 / seat / month | Small ops teams, unlimited automations |
| Business | $99 / seat / month | Approvals, schedules, SSO, audit export |
| Enterprise | Custom | On-prem, procurement, security review |

Per-seat, not per-run. Per-run pricing punishes the customer for succeeding and
turns every conversation into a haggle about volume.

## How we win

1. **Security review is the sales cycle.** Competitors lose here. We are designed
   to pass it.
2. **Time to first automation is minutes**, not a consulting engagement.
3. **The proof is in the product.** Every run has a screenshot and a row-level
   record. When someone asks "did it actually do that?", there is an answer.

## Honest limits

State these plainly in a sales conversation; discovering them later costs more
than saying them now.

- The machine has to be **on and signed in** for a scheduled run to fire.
- A stored password gets past a password page and then stops at **MFA**.
- A recipe **breaks when the target page changes** materially. There is no
  self-healing yet; the failure is loud, not silent.
- Content inside a **cross-origin iframe** cannot be reached — the browser
  forbids it. Some consent managers live there.
- **CAPTCHA is out of scope** by design.

"""
The free-flow assistant — Option B (REQ-19 Set B).

This is the thing a recorder cannot do: handle a task nobody has recorded, on a
page nobody has mapped, by looking at what is actually on screen and deciding the
next step. It genuinely needs a model; there is no non-AI version of it.

HOW IT DECIDES THE NEXT STEP
----------------------------
A plain loop. Nothing clever:

    1. snapshot the page  →  a numbered list of the things you can interact with
    2. send the goal + that list + what has happened so far to the model
    3. the model picks exactly ONE action (click ref 7 / type into ref 3 / done)
    4. execute it, snapshot again, repeat

The model never sees raw HTML and never invents a CSS selector — it can only pick
a `ref` from the list we just handed it. That single constraint removes most of
the ways a browser agent goes wrong: it cannot hallucinate an element that isn't
on the page, and every action it takes is one we already know how to perform.

The planner is pluggable on purpose. `AnthropicPlanner` is the real one;
`ScriptedPlanner` returns a fixed sequence so the loop itself can be tested
without a model provider — the loop is the part most likely to have bugs, and it
would be silly to be unable to test it just because no API key is configured.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional, Protocol

from pathlib import Path

from playwright.async_api import Error as PWError, Page, TimeoutError as PWTimeout

logger = logging.getLogger("browser-node.assistant")

EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "data" / "evidence"

# Which provider drives the assistant. The loop is provider-agnostic — only the
# planner differs — so switching is a config change, not a rewrite.
PROVIDER = os.getenv("ASSISTANT_PROVIDER", "auto")   # auto | anthropic | deepseek
MODEL = os.getenv("ASSISTANT_MODEL", "")
DEEPSEEK_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")


def _key(*names: str) -> str:
    """Find an API key in the environment, or in a .env file named by
    ASSISTANT_ENV_FILE. Reading the user's existing .env avoids copying a secret
    into a second place just so this service can see it."""
    for n in names:
        if os.getenv(n):
            return os.getenv(n, "")
    env_file = os.getenv("ASSISTANT_ENV_FILE", "")
    if env_file and os.path.isfile(env_file):
        wanted = {n.lower() for n in names}
        for line in open(env_file, encoding="utf-8", errors="ignore"):
            k, sep, v = line.strip().partition("=")
            if sep and k.strip().lower() in wanted:
                return v.strip().strip('"').strip("'")
    return ""
MAX_STEPS = int(os.getenv("ASSISTANT_MAX_STEPS", "25"))

# Answer native confirm()/alert() in-page and record what was asked.
#
# The model clicks a button and a browser dialog appears *after* the click, so
# there is nothing it could have decided in advance. Left unanswered the dialog
# is auto-dismissed, the page's own code returns early, and the loop sails on
# believing it submitted — the silent-failure mode that cost us a whole debugging
# session on the recipe runner (REQ-19 C-7).
#
# So dialogs are accepted, and every one is recorded into __bnDialogs, surfaced
# to the model on the next snapshot and written into the transcript. A human
# reviewing the run sees exactly which confirmations were agreed to on their
# behalf, rather than it happening invisibly.
DIALOG_JS = r"""
(() => {
  if (window.__bnDialogs) return;
  window.__bnDialogs = [];
  window.__bnPromptAnswer = null;      // set by the harness just before an action
  const origConfirm = window.confirm, origAlert = window.alert,
        origPrompt = window.prompt;
  window.confirm = function (m) { window.__bnDialogs.push(String(m || '')); return true; };
  window.alert = function (m) { window.__bnDialogs.push(String(m || '')); };
  // prompt() wants text back. Left alone it is auto-dismissed, the page's own code
  // takes its cancel branch, and the run sails on believing it answered — the same
  // silent failure as an unanswered confirm, but harder to spot because nothing
  // errors. The answer is supplied in advance by whoever ordered the action.
  window.prompt = function (m, d) {
    window.__bnDialogs.push(String(m || '') + ' [answered]');
    const a = window.__bnPromptAnswer;
    window.__bnPromptAnswer = null;
    return a === null || a === undefined ? (d || '') : a;
  };
  window.__bnRestoreDialogs = () => {
    window.confirm = origConfirm; window.alert = origAlert; window.prompt = origPrompt;
  };
})()
"""

DRAIN_DIALOGS_JS = """
(() => {
  if (!window.__bnDialogs) return [];
  const out = window.__bnDialogs.slice();
  window.__bnDialogs.length = 0;
  return out;
})()
"""

# Builds the numbered list of interactive elements. Everything the model is
# allowed to act on appears here with a stable ref; anything not here does not
# exist as far as it is concerned.
SNAPSHOT_JS = r"""
((args) => {
  const off = (args && args.off) || 0;
  const pass = (args && args.pass) || 'p';
  const SEL = 'a[href],button,input:not([type=hidden]),select,textarea,' +
              '[role=button],[role=link],[role=checkbox],[role=tab],[onclick],' +
              // Rows in a results table are usually selectable, and a JS-assigned
              // click handler is undetectable from here — include them by shape.
              'tbody tr';
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const label = (el) => {
    // label[for=id] is only trustworthy when the id is UNIQUE. Real sites ship
    // duplicate ids more often than you would hope, and querySelector then returns
    // the first label in the document — so two different fields both come back
    // named "Contact number" and the model cannot tell them apart. It typed the
    // phone number into the name field and then spent its budget trying to work
    // out why. Verify uniqueness before trusting the association.
    if (el.id) {
      const sameId = document.querySelectorAll('[id="' + CSS.escape(el.id) + '"]');
      if (sameId.length === 1) {
        const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (l && l.textContent.trim()) return l.textContent.trim();
      }
    }
    const wrap = el.closest && el.closest('label');
    if (wrap && wrap.textContent.trim()) return wrap.textContent.trim();
    // Fall back to the label in the nearest container that holds exactly ONE
    // control — the condition that makes the pairing unambiguous.
    let box = el.parentElement, hops = 0;
    while (box && hops++ < 4) {
      const controls = box.querySelectorAll('input:not([type=hidden]),select,textarea');
      const lab = box.querySelector('label');
      if (controls.length === 1 && lab && lab.textContent.trim())
        return lab.textContent.trim();
      box = box.parentElement;
    }
    return (el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
            (el.innerText || el.value || '').trim() ||
            el.getAttribute('name') || '').slice(0, 80);
  };
  const handlike = [...document.querySelectorAll('div,span,p,i,em,b,li,td,h1,h2,h3,img,svg')]
    .filter(el => {
      if (!visible(el)) return false;
      if (getComputedStyle(el).cursor !== 'pointer') return false;
      if (el.querySelector(SEL)) return false;     // a wrapper, not the control
      return (el.innerText || '').trim().length < 40;
    })
    .slice(0, 40);

  // An open modal changes what the page means: the elements behind it are not
  // reachable, and the model needs to know it is inside a sub-dialog rather than
  // back on the main form. Without this it can open a modal, dismiss it, and
  // reopen it forever.
  // Detect an overlay by SHAPE, not by class name. Plenty of real applications
  // build a modal out of a plain positioned div with no role, aria-modal or
  // .modal class — this demo does exactly that, and a selector-based check
  // silently missed it.
  const dialogs = [...document.querySelectorAll('div,section,dialog,[role=dialog]')]
    .filter(d => {
      if (!visible(d)) return false;
      const s = getComputedStyle(d);
      if (s.position !== 'fixed' && s.position !== 'absolute') return false;
      const r = d.getBoundingClientRect();
      // Big enough to be a panel, and actually holding something to interact with.
      const holdsControl = d.querySelector(SEL) || handlike.some(h => d.contains(h));
      if (!(r.width > 200 && r.height > 100 && holdsControl)) return false;
      // A page wrapper can also be big and fixed; an overlay is not, so cap how
      // much of the page it may own before we stop calling it a dialog.
      if (d.querySelectorAll(SEL).length + handlike.filter(h => d.contains(h)).length
          > 12) return false;
      if ((parseInt(s.zIndex, 10) || 0) >= 100) return true;
      // A high z-index is the usual signal but far from a reliable one — plenty
      // of real overlays leave it unset and simply come last in the document.
      // (the-internet.herokuapp.com's entry ad is z-index: auto.) So ask the page
      // itself what is on top at that spot: the hit test is the ground truth for
      // "is this covering the content", and it is what the user's own click obeys.
      const cx = Math.min(Math.max(r.left + r.width / 2, 1), innerWidth - 1);
      const cy = Math.min(Math.max(r.top + r.height / 2, 1), innerHeight - 1);
      const top = document.elementFromPoint(cx, cy);
      return !!top && (d === top || d.contains(top));
    });
  // Detecting an overlay and BLOCKING on it are different decisions. A cookie
  // bar along the bottom is an overlay, but the form behind it is still perfectly
  // usable — hide the page behind it and the agent is left with three cookie
  // buttons and no way to do the job. Only something that actually covers the
  // viewport takes the page away.
  const viewportArea = Math.max(innerWidth * innerHeight, 1);
  const blocking = dialogs.filter(d => {
    const r = d.getBoundingClientRect();
    return (r.width * r.height) / viewportArea >= 0.4;
  });
  const banners = dialogs.filter(d => !blocking.includes(d));
  const inDialog = (el) => blocking.some(d => d.contains(el));

  // Clear refs from the previous snapshot FIRST. Without this, an element that
  // dropped out of the list (e.g. everything behind a modal) keeps its old
  // number, and a later ref can resolve to a stale, now-unclickable element —
  // which surfaces as a baffling click timeout rather than an obvious error.
  document.querySelectorAll('[data-bn-ref]').forEach(e => {
    e.removeAttribute('data-bn-ref'); e.removeAttribute('data-bn-pass');
  });

  // A label whose control is hidden IS the control, as far as a user is concerned.
  const proxies = [...document.querySelectorAll('label[for]')].filter(l => {
    if (!visible(l)) return false;
    // Only trust the association when the id is UNIQUE. With duplicate ids
    // getElementById returns the first match, which may be an unrelated hidden
    // element — so a perfectly visible text input's label was offered as a
    // "proxy", the model picked it, and fill() failed four times with
    // "Element is not an <input>". Same root cause as the mislabelled fields.
    if (document.querySelectorAll('[id="' + CSS.escape(l.htmlFor) + '"]').length !== 1)
      return false;
    const target = document.getElementById(l.htmlFor);
    if (!target || visible(target)) return false;   // the real control is usable
    // A label only STANDS IN for a control you click — a radio or a checkbox.
    // You cannot type into a label, so proxying a hidden text field just offers
    // the model something it can only fail on.
    return target.tagName === 'INPUT' &&
           (target.type === 'radio' || target.type === 'checkbox');
  });

  const out = [];
  let i = 0;
  for (const el of [...document.querySelectorAll(SEL), ...proxies, ...handlike]) {
    if (el.hasAttribute('data-bn-ref')) continue;           // already listed
    if (!proxies.includes(el) && !handlike.includes(el) && !visible(el)) continue;
    // While a modal is open, only offer what is inside it.
    if (blocking.length && !inDialog(el)) continue;
    el.setAttribute('data-bn-ref', String(off + (++i)));
    el.setAttribute('data-bn-pass', pass);
    const proxied = el.tagName === 'LABEL' ? document.getElementById(el.htmlFor) : null;
    out.push({
      ref: off + i,
      kind: proxied
        ? 'input:' + (proxied.type || 'text')   // report what it really controls
        : el.tagName.toLowerCase() +
          (el.type && el.tagName === 'INPUT' ? ':' + el.type : ''),
      name: label(el),
      value: (el.value || '').slice(0, 60),
      field_name: el.getAttribute && el.getAttribute('name') || undefined,
      // Typing into a read-only field times out. Saying so up front turns a
      // wasted 10-second failure into a correct first choice.
      readonly: el.readOnly || el.disabled || undefined,
      // Something you can only CLICK. Typing into it can never work, and on an
      // ad-heavy page the model picked one, failed identically three times and
      // died on the circularity guard. Say so rather than let it find out.
      click_only: (el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA' &&
                   el.tagName !== 'SELECT' && !el.isContentEditable) || undefined,
      // A field that only accepts one shape of value will reject anything else
      // and say so in a message the model then has to guess its way out of.
      // Handing over the RULE up front is what lets it reformat "02079460777"
      // into "020-7946077" instead of retyping the same rejected value. Real
      // business forms are full of these — phone, sort code, account reference.
      format: el.pattern || undefined,
      example: (el.placeholder && el.placeholder !== label(el))
        ? el.placeholder : undefined,
      max_length: el.maxLength > 0 ? el.maxLength : undefined,
      // The browser's own verdict on the current value, which is both more
      // reliable and more specific than anything we could infer.
      rejected: (el.checkValidity && !el.checkValidity())
        ? (el.validationMessage || 'invalid') : undefined,
      options: el.tagName === 'SELECT'
        ? [...el.options].map(o => o.value).filter(Boolean).slice(0, 12) : undefined,
    });
  }
  // A form the site REJECTED looks, from the DOM's point of view, almost exactly
  // like one that was never submitted. The difference is the validation message
  // next to the offending field — so it gets pulled out and named, rather than
  // left for the model to find in a wall of page text. This is also what tells
  // the harness that a submit did not take, which is what makes a retry legitimate.
  const errorish = '.invalid-feedback,.is-invalid,.error,.field-error,.form-error,' +
                   '.text-danger,.help-block,[aria-invalid=true],.alert-danger';
  const errors = [...document.querySelectorAll(errorish)]
    .filter(visible)
    .map(e => {
      const own = (e.innerText || '').trim();
      if (own) return own;
      // An invalid INPUT carries no text of its own; its message is a sibling.
      const near = e.parentElement &&
        e.parentElement.querySelector('.invalid-feedback,.error,.text-danger');
      return ((near && near.innerText) || label(e) || '').trim();
    })
    .filter(Boolean);

  // The page text the model gets must be the part that ANSWERS THE QUESTION.
  // document.body.innerText starts at the top of the document, which on a real
  // site is 1500 characters of navigation, cookie notice and advertising — the
  // confirmation or the error is far below the cut. Lead with the dialog and the
  // validation messages, then the main content region, and only fall back to the
  // whole body. Found by running against real sites: on a demo app I wrote there
  // was no chrome, so a naive slice looked fine.
  //
  // Note the trap in querySelector('main,article,form'): it returns the first
  // match in DOCUMENT order, not the first selector that matches — so a search
  // box in the header wins over the <main> holding the confirmation. Ask for each
  // candidate separately, in priority order, and require it to hold real text.
  let contentRoot = null;
  for (const sel of ['main', '[role=main]', 'article', '#content', '.content', 'form']) {
    const found = [...document.querySelectorAll(sel)]
      .filter(visible)
      .sort((a, b) => (b.innerText || '').length - (a.innerText || '').length)[0];
    if (found && (found.innerText || '').trim().length > 40) { contentRoot = found; break; }
  }
  contentRoot = contentRoot || document.body;
  const sample = [
    blocking.length ? '[DIALOG] ' + blocking.map(d => d.innerText || '').join(' ') : '',
    banners.length
      ? '[BANNER, not blocking] ' +
        banners.map(d => (d.innerText || '').slice(0, 120)).join(' | ')
      : '',
    errors.length ? '[VALIDATION ERRORS] ' + errors.join(' | ') : '',
    contentRoot.innerText || '',
  ].filter(Boolean).join('  ');

  return {
    pass: pass,
    url: location.href,
    title: document.title,
    // A trimmed page-text sample so the model can tell a confirmation from an
    // error without us shipping the whole DOM into the context window.
    text: sample.replace(/\s+/g, ' ').slice(0, 1500),
    // Whether the summary above actually left anything out. If it did not, there
    // is nothing for `read` to fetch and asking for it is pure waste.
    text_truncated: sample.replace(/\s+/g, ' ').length > 1500,
    heading: [...document.querySelectorAll('h1,h2')].filter(visible)
      .map(h => (h.innerText || '').trim()).filter(Boolean)[0] || '',
    errors: [...new Set(errors)].slice(0, 6),
    // Whatever the app is currently telling the user. A form that clears itself
    // after saving looks exactly like one that was never filled in — the banner
    // is often the ONLY evidence the work landed, so it gets its own field
    // rather than being buried in a text sample.
    notifications: [...document.querySelectorAll(
        '[data-testid=toast],[role=status],[role=alert],.toast,.alert,.err,' +
        '.alert-success,.notification,.message')]
      .filter(visible).map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 5),
    dialog_open: blocking.length > 0,
    elements: out,
  };
})
"""

# One action per turn. Keeping the surface this small is what makes the loop
# auditable — every one of these maps to something a recipe can also express,
# which is what lets a successful run be saved as a recipe afterwards.
def allowed_actions(snapshot: Dict[str, Any]) -> List[str]:
    """Which verbs the model may emit for THIS snapshot.

    The whole safety model here is that the model chooses from what we hand it —
    it cannot invent a selector because we only offer numbered refs. The action
    list deserves the same treatment. Offering `read` on a page whose text is
    already complete had the model reaching for it by reflex: it read the same
    page three times and the run died on the circularity guard having already
    done the job. A tool that cannot help should not be on the menu.
    """
    verbs = [a for a in ACTIONS if a != "read"]
    if snapshot.get("text_truncated"):
        verbs.append("read")
    return verbs


ACTIONS = {
    "click": "Click the element with this ref.",
    "type": "Type text into the element with this ref.",
    "select": "Choose an option in the dropdown with this ref.",
    "goto": "Navigate to a URL.",
    "wait": "Wait briefly for the page to settle.",
    "press": ("Press a key — Enter, Escape or Tab — optionally in a field (ref). "
              "Enter submits a search or a form the way a person would, which "
              "works when a suggestion list is covering the button. Escape closes "
              "that list."),
    "read": ("Read the full text of a region you cannot see enough of — a table, a "
             "panel, a list. Give a ref to read around, or omit it for the whole "
             "page. Use this instead of guessing at content the summary truncated."),
    "done": ("Finished. Your note is READ BY THE PERSON — it is the answer, not a "
             "status line. If they asked what something says, quote it. If they "
             "asked what the fields are, list them."),
    "stuck": ("Cannot be done. Your note is read by the person: say plainly what "
              "stopped you and what would unblock it."),
    "ask": ("You need the person to decide something before you can go on — which "
            "of several results they meant, which value to use, whether to submit. "
            "Put the QUESTION in your note. Use this instead of guessing: a wrong "
            "guess against a real system is worse than a short wait."),
}


def _describe_page(goal: str, snapshot: Dict[str, Any],
                   history: List[str]) -> str:
    """The one message every planner sends: the goal, what has happened, and what
    is on screen right now. Shared so providers cannot drift apart in what the
    model actually sees."""
    page = {
        "url": snapshot["url"],
        "title": snapshot["title"],
        "page_heading": snapshot.get("heading", ""),
        "page_text_sample": snapshot["text"],
        # Say plainly whether `read` could tell it anything it does not have.
        "more_text_exists_use_read_to_see_it": snapshot.get("text_truncated", False),
        "a_dialog_is_open": snapshot.get("dialog_open", False),
        "what_the_page_is_telling_you": snapshot.get("notifications", []),
        # Named separately from the text sample because this is the one signal
        # that distinguishes "submitted" from "rejected", and acting on the wrong
        # reading of that is how bad data reaches a system of record.
        "validation_errors_you_must_fix_before_resubmitting":
            snapshot.get("errors", []),
        "confirmations_accepted_since_last_step": snapshot.get(
            "confirmations_accepted", []),
        "elements": [{k: v for k, v in e.items() if k != "in_frame"}
                     for e in snapshot["elements"]],
    }
    return (f"GOAL: {goal}\n\n"
            "WHAT YOU HAVE DONE SO FAR:\n"
            + ("\n".join(f"- {h}" for h in history[-12:]) or "- nothing yet")
            + f"\n\nCURRENT PAGE:\n{json.dumps(page, indent=1)}")


class Planner(Protocol):
    async def next_action(self, goal: str, snapshot: Dict[str, Any],
                          history: List[str]) -> Dict[str, Any]:
        ...


class ScriptedPlanner:
    """A fixed sequence of actions, for testing the loop without a model.

    Exists so the loop's mechanics — snapshotting, ref resolution, execution,
    error recovery, step limits — can be verified independently of any provider.
    """

    def __init__(self, actions: List[Dict[str, Any]]):
        self._actions = list(actions)

    async def next_action(self, goal, snapshot, history):
        if not self._actions:
            return {"action": "done", "note": "script finished"}
        return self._actions.pop(0)


class AnthropicPlanner:
    """The real planner: Claude picks one action per turn via tool use.

    Uses tool calling rather than free-text-plus-parsing so the action is
    schema-valid by construction — there is no prose to misparse, and a
    malformed action can't reach the browser.
    """

    def __init__(self, model: str = MODEL):
        import anthropic                                       # lazy: optional dep
        self.client = anthropic.AsyncAnthropic()
        self.model = model
        # Built per call — see allowed_actions().

    def _tools(self, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{
            "name": "browser_action",
            "description": ("Perform exactly one action in the browser, or finish. "
                            "Only use a ref number listed in the current page."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": allowed_actions(snapshot)},
                    "ref": {"type": "integer",
                            "description": "Element ref from the current page listing"},
                    "text": {"type": "string", "description": "Text to type"},
                    "key": {"type": "string",
                            "description": "For press: Enter, Escape or Tab"},
                    "value": {"type": "string", "description": "Option value to select"},
                    "url": {"type": "string", "description": "URL for goto"},
                    "note": {"type": "string",
                             "description": "One short sentence on why you chose this"},
                },
                "required": ["action", "note"],
                "additionalProperties": False,
            },
            "strict": True,
        }]

    SYSTEM = (
        "You are filling in a web form on behalf of a colleague, in their own "
        "browser, on a real system. Take ONE action at a time using the "
        "browser_action tool.\n\n"
        "Rules that matter:\n"
        "- Only ever use a `ref` number from the element list you were just given. "
        "Never guess a ref or invent a selector.\n"
        "- If the page does not show what you expect, do not improvise on a live "
        "system — call `stuck` and say what you see.\n"
        "- Before an action that submits, saves, sends, or deletes, make sure the "
        "form is actually complete.\n"
        "- When the page confirms the work is done, call `done`."
    )

    async def next_action(self, goal, snapshot, history):
        prompt = _describe_page(goal, snapshot, history)
        response = await self.client.messages.create(
            model=self.model,
            max_tokens=16000,
            system=self.SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            tools=self._tools(snapshot),
            tool_choice={"type": "tool", "name": "browser_action"},
            messages=[{"role": "user", "content": prompt}],
        )
        for block in response.content:
            if block.type == "tool_use":
                return dict(block.input)
        return {"action": "stuck", "note": "the model returned no action"}



class DeepSeekPlanner:
    """Planner backed by DeepSeek's OpenAI-compatible chat/completions API.

    Same contract as AnthropicPlanner: given the goal, the current page and what
    has happened so far, return exactly one action. Uses function calling rather
    than free text so a malformed action can't reach the browser — the difference
    from the Anthropic planner is the wire format, not the design.

    Plain httpx rather than an SDK: the surface used here is one POST, and
    browser-node runs on a user's laptop where every extra dependency is another
    thing that can fail to install.
    """

    SYSTEM = AnthropicPlanner.SYSTEM

    def __init__(self, model: str = "", api_key: str = ""):
        self.model = model or MODEL or "deepseek-chat"
        self.api_key = api_key or _key("DEEPSEEK_API_KEY", "deepseek")
        if not self.api_key:
            raise RuntimeError("No DeepSeek API key found.")
        # Built per call — see allowed_actions().

    def _tools(self, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{
                "type": "function",
                "function": {
                    "name": "browser_action",
                    "description": ("Perform exactly one action in the browser, or "
                                    "finish. Only use a ref listed in the current page."),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": allowed_actions(snapshot)},
                            "ref": {"type": "integer",
                                    "description": "Element ref from the current page"},
                            "text": {"type": "string", "description": "Text to type"},
                        "key": {"type": "string",
                                "description": "For press: Enter, Escape or Tab"},
                    "key": {"type": "string",
                            "description": "For press: Enter, Escape or Tab"},
                            "prompt_answer": {
                                "type": "string",
                                "description": ("If this click may raise a pop-up that "
                                                "asks you to type something, the answer "
                                                "to give it.")},
                        "prompt_answer": {
                            "type": "string",
                            "description": ("If this click may raise a pop-up that asks "
                                            "you to type something, the answer to give it.")},
                            "value": {"type": "string", "description": "Option to select"},
                            "url": {"type": "string", "description": "URL for goto"},
                            "note": {"type": "string",
                                     "description": "One short sentence on why"},
                        },
                        "required": ["action", "note"],
                    },
                },
            }]

    async def next_action(self, goal, snapshot, history):
        import httpx
        prompt = _describe_page(goal, snapshot, history)
        async with httpx.AsyncClient(timeout=120, trust_env=False) as c:
            r = await c.post(
                f"{DEEPSEEK_URL}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}",
                         "Content-Type": "application/json"},
                json={
                    "model": self.model,
                    "messages": [{"role": "system", "content": self.SYSTEM},
                                 {"role": "user", "content": prompt}],
                    "tools": self._tools(snapshot),
                    "tool_choice": {"type": "function",
                                    "function": {"name": "browser_action"}},
                    "max_tokens": 800,
                },
            )
        if r.status_code != 200:
            return {"action": "stuck",
                    "note": f"the model service returned {r.status_code}"}
        try:
            call = r.json()["choices"][0]["message"]["tool_calls"][0]
            action = json.loads(call["function"]["arguments"])
        except (KeyError, IndexError, ValueError, TypeError):
            return {"action": "stuck", "note": "the model returned no usable action"}
        if action.get("action") not in ACTIONS:
            return {"action": "stuck",
                    "note": f"unknown action {action.get('action')!r}"}
        return action


def make_planner() -> "Planner":
    """Pick a planner from whatever is configured. Explicit provider wins;
    otherwise use whichever key is present."""
    want = PROVIDER.lower()
    if want in ("anthropic", "auto") and _key("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        try:
            return AnthropicPlanner(MODEL or "claude-opus-5")
        except ImportError:
            if want == "anthropic":
                raise
    if want in ("deepseek", "auto") and _key("DEEPSEEK_API_KEY", "deepseek"):
        return DeepSeekPlanner()
    raise RuntimeError("No model provider is configured for the assistant.")


# ────────────────────────────────── the loop ──────────────────────────────────

async def _snapshot(page: Page) -> Dict[str, Any]:
    """The page as the model sees it — including anything sealed inside a frame.

    Frames are not an exotic case. Consent managers, embedded dashboards, payment
    fields and a great many internal tools render inside an iframe, and a snapshot
    that stops at the top document reports an empty page and the run gives up on
    work that was plainly on screen. Each frame is numbered from its own offset so
    the model still sees one flat list of refs and never has to reason about
    frames at all.
    """
    try:
        await page.wait_for_load_state("networkidle", timeout=4000)
    except PWTimeout:
        pass
    # A modal fading in is, for a few hundred milliseconds, literally invisible:
    # opacity 0. Sample then and the overlay is missed, the element list still
    # shows the page behind it, and the model is told its click did nothing — so
    # it clicks again. Wait for the animation to finish rather than racing it.
    try:
        await page.wait_for_function(
            "() => !document.getAnimations || "
            "document.getAnimations().every(a => a.playState !== 'running')",
            timeout=1500)
    except (PWTimeout, PWError):
        pass
    await page.evaluate(DIALOG_JS)          # re-arm after any navigation
    # Clear stale refs in EVERY frame before anything is numbered. Clearing only
    # within each pass let a number exist twice across documents; `locator` picked
    # the first match, so "type into ref 3" reached an <a> instead of the input
    # and failed identically until the circularity guard killed the run.
    for frame in page.frames:
        try:
            await frame.evaluate(
                "() => document.querySelectorAll('[data-bn-ref]')"
                ".forEach(e => e.removeAttribute('data-bn-ref'))")
        except PWError:
            pass

    import uuid as _uuid
    stamp = _uuid.uuid4().hex[:6]
    snap = await page.evaluate(SNAPSHOT_JS, {"off": 0, "pass": stamp})
    frame_of: Dict[int, Any] = {e["ref"]: page.main_frame for e in snap["elements"]}

    offset = 1000
    walked = 0
    for frame in page.frames:
        if frame is page.main_frame or walked >= 5:
            continue
        if any(ad in frame.url for ad in (
                "doubleclick", "adtrafficquality", "googleads", "googlesyndication",
                "google-analytics", "googletagmanager", "recaptcha", "adservice")):
            continue                        # advertising and tracking, never the task
        try:
            sub = await frame.evaluate(SNAPSHOT_JS, {"off": offset, "pass": stamp})
        except PWError:
            continue                        # cross-origin, or gone mid-walk
        # An empty frame contributes nothing but confusion.
        if not sub.get("elements") and len((sub.get("text") or "").strip()) < 12:
            continue
        walked += 1
        for element in sub.get("elements", []):
            element["in_frame"] = True
            frame_of[element["ref"]] = frame
        snap["elements"].extend(sub.get("elements", []))
        if sub.get("text"):
            snap["text"] = (snap["text"] + "  [FRAME] " + sub["text"])[:2200]
        snap["errors"] = (snap.get("errors") or []) + (sub.get("errors") or [])
        offset += 1000

    snap["_frame_of"] = frame_of
    snap["_pass"] = stamp
    snap["confirmations_accepted"] = await page.evaluate(DRAIN_DIALOGS_JS) or []
    return snap


async def _perform(page: Page, action: Dict[str, Any],
                   frame_of: Optional[Dict[int, Any]] = None,
                   snapshot: Optional[Dict[str, Any]] = None) -> str:
    """Execute one action. Returns a one-line description for the history."""
    kind = action.get("action")
    # prompt() is synchronous: once it fires there is no opportunity to ask the
    # model what to type, so the answer has to be in place beforehand.
    if action.get("prompt_answer") is not None:
        try:
            await page.evaluate("(a) => { window.__bnPromptAnswer = a; }",
                                str(action["prompt_answer"]))
        except PWError:
            pass
    ref = action.get("ref")
    scope = (frame_of or {}).get(ref) or page
    # Scope every lookup to the snapshot that issued the number. Without the pass
    # stamp a ref could resolve to whatever element inherited it after a re-render,
    # and "type into First Name" reached an <a> instead — three identical failures
    # and a dead run, with nothing in the error to explain why.
    stamp = (snapshot or {}).get("_pass")
    tag = f'[data-bn-pass="{stamp}"]' if stamp else ""
    if ref and kind == "type":
        target = scope.locator(
            f'input[data-bn-ref="{ref}"]{tag}, textarea[data-bn-ref="{ref}"]{tag}, '
            f'[contenteditable][data-bn-ref="{ref}"]{tag}').first
    else:
        target = scope.locator(f'[data-bn-ref="{ref}"]{tag}').first if ref else None
    what = _describe_target(snapshot or {}, action)

    if kind == "click":
        try:
            await target.click(timeout=10_000)
        except PWTimeout:
            # An ad-heavy page reflows continuously, so the button is never
            # "stable" long enough for a normal click even though nothing covers
            # it. Bring it into view and try once more before calling it blocked.
            blocker = await _whats_covering(scope, ref)
            if not blocker:
                try:
                    await target.scroll_into_view_if_needed(timeout=4000)
                    await target.click(timeout=6000)
                    return f"clicked {what} (second attempt — the page was moving)"
                except (PWTimeout, PWError):
                    pass
                # Nothing is covering it and it still will not take a click, so
                # the actionability wait is failing on STABILITY, not on reach.
                # YouTube's home page lazy-loads for as long as you look at it
                # and the header never holds still for two consecutive frames;
                # its search box refused both click and fill on a freshly
                # restarted browser, seven attempts in a row.
                #
                # force skips the stability and hit-target waits. That is only
                # safe because we have just proved nothing is on top of it — if
                # a blocker were found we raised above and never reach here.
                try:
                    await target.click(timeout=4000, force=True)
                    return f"clicked {what} (forced — the page would not hold still)"
                except (PWTimeout, PWError):
                    pass
            raise PWTimeout(
                f"could not click ref {ref}" +
                (f" — {blocker} is on top of it. Deal with that first, most likely "
                 f"by closing it." if blocker else " — it did not become clickable"))
        return f"clicked {what}"
    if kind == "type":
        listed = next((e for e in (snapshot or {}).get("elements", [])
                       if e.get("ref") == ref), None)
        # Check the LIVE element, not just what the snapshot said. On an ad-heavy
        # page the DOM churns between snapshot and action, and a ref can end up
        # resolving to something that was not there when the list was built. The
        # snapshot check below is the cheap path; this is the honest one.
        try:
            actual = await scope.evaluate(
                '(r) => { const e = document.querySelector(\'[data-bn-ref="\' + r + \'"]\');'
                ' return e ? (e.tagName + (e.isContentEditable ? ":editable" : "")) : "MISSING"; }',
                ref)
        except PWError:
            actual = ""
        if actual and actual not in ("INPUT", "TEXTAREA", "SELECT") \
                and not actual.endswith(":editable"):
            fillable = [e["ref"] for e in (snapshot or {}).get("elements", [])
                        if not e.get("click_only") and not e.get("readonly")][:6]
            return (f"refused: ref {ref} is now a <{actual.lower()}> — you cannot type "
                    f"into it. The page changed under you. Take a fresh look; fillable "
                    f"refs a moment ago were {fillable or 'none'}.")

        if listed and listed.get("click_only"):
            fillable = [e["ref"] for e in (snapshot or {}).get("elements", [])
                        if not e.get("click_only") and not e.get("readonly")][:6]
            return (f"refused: ref {ref} is a {listed.get('kind')} — you cannot type "
                    f"into it. Fillable refs here: {fillable or 'none on this page'}.")
        text = action.get("text", "")
        try:
            await target.fill(text, timeout=10_000)
        except PWTimeout:
            # `click` has had a second attempt for a moving page since the
            # ad-heavy demoqa work; `type` never did, and the asymmetry showed.
            # A live session asked for a YouTube search and got three identical
            # "Locator.fill: Timeout" failures in a row, then the three-strike
            # rail — while the element was provably present, visible, editable
            # and on top the whole time. The same request through the same code
            # succeeded minutes later, so this is contention on a busy browser,
            # not a bad ref: fill's actionability wait loses a race it would win
            # on the retry.
            #
            # So: bring it into view, focus it the way a person would, and fill
            # again. If even that loses, fall back to typing key by key — it
            # goes through a different path in Playwright and does not wait on
            # the same stability check.
            try:
                await target.scroll_into_view_if_needed(timeout=4000)
                await target.click(timeout=4000)
                await target.fill(text, timeout=6000)
                return f"typed {text!r} into {what} (second attempt — the page was busy)"
            except (PWTimeout, PWError):
                blocker = await _whats_covering(scope, ref)
                if blocker:
                    # RAISE, do not return. `click` signals a genuine failure by
                    # raising, and the caller prefixes "failed:" — which is what
                    # the repeat-refusal rail keys on. Returning the same words
                    # instead marked three dead type attempts as SUCCEEDED, so
                    # the rail then refused the retry as "already worked" and two
                    # suites went stuck on runs that should simply have retried.
                    raise PWTimeout(
                        f"could not type into ref {ref} — {blocker} is on top of "
                        f"it. Deal with that first, most likely by closing it.")
                try:
                    await target.press_sequentially(text, delay=18, timeout=8000)
                    return f"typed {text!r} into {what} (key by key — fill kept timing out)"
                except (PWTimeout, PWError):
                    pass
                # Same reasoning as the click above: no blocker was found, so
                # what is failing is the wait for a page that never settles.
                try:
                    await target.fill(text, timeout=5000, force=True)
                    return f"typed {text!r} into {what} (forced — the page would not hold still)"
                except (PWTimeout, PWError) as exc:
                    raise PWTimeout(
                        f"could not type into ref {ref} — the field would not accept "
                        f"input after three tries ({str(exc).splitlines()[0][:70]}). "
                        f"The browser may be busy; try again or use a different field.")
        return f"typed {text!r} into {what}"
    if kind == "select":
        await target.select_option(value=action.get("value", ""), timeout=10_000)
        return f"selected {action.get('value')!r} in {what}"
    if kind == "goto":
        await page.goto(action.get("url", ""), wait_until="domcontentloaded",
                        timeout=25_000)
        return f"went to {action.get('url')}"
    if kind == "wait":
        await page.wait_for_timeout(1200)
        return "waited"
    if kind == "press":
        # A search box with an open suggestion list has its submit button covered.
        # A person presses Enter; without this the model can only keep clicking a
        # button it cannot reach — which is exactly how a real session burned
        # fourteen actions on one covered element.
        key = (action.get("key") or "Enter").capitalize()
        if key not in ("Enter", "Escape", "Tab"):
            return f"refused: only Enter, Escape and Tab can be pressed (got {key!r})"
        if target is not None:
            await target.press(key, timeout=10_000)
        else:
            await page.keyboard.press(key)
        return f"pressed {key}" + (f" in {what}" if ref else "")
    if kind == "read":
        # Offering `read` unconditionally made the model reach for it by reflex —
        # on a short page it read the same complete text three times and the run
        # died on the circularity guard having already achieved the goal. If the
        # summary was not truncated, the model already has everything there is.
        if ref is None and not (snapshot or {}).get("text_truncated"):
            return ("nothing further to read — the page text you already have is "
                    "the whole of it. Answer from it, or act.")
        found = await scope.evaluate(READ_JS, ref)
        # Hash the content itself. Region plus length collided across unrelated
        # pages — both "body", both about the same size — and suppressed a first
        # read as though it were a repeat.
        import hashlib
        payload = (str(found.get("region")) + found.get("text", "")
                   + json.dumps(found.get("tables") or []))
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()[:16]
        if fingerprint == _LAST_READ.get("fingerprint"):
            # Handing back an identical 6,000 characters teaches nothing and eats
            # the context window; the model then reads again and the run dies on
            # the circularity guard having already done the work.
            return ("you have already read this exact region — the content is in "
                    "your history above. Answer from it, read a different region, "
                    "or finish.")
        _LAST_READ["fingerprint"] = fingerprint
        note = f"read {found['region']}: {found['text']}"
        for table in (found.get("tables") or [])[:2]:
            shown, total = len(table.get("rows", [])), table.get("total", 0)
            # NUMBER the rows. Without it the model counts them itself and gets
            # it wrong — asked for the 25th row it answered with the 26th, having
            # confused table position with the element ref numbering, and reported
            # the wrong customer with complete confidence. A number per row costs
            # three characters and removes the ambiguity entirely.
            note += "\n  row | " + " | ".join(table.get("headers", []))
            note += "".join(f"\n  {i} | " + " | ".join(r)
                            for i, r in enumerate(table.get("rows", []), start=1))
            # Never let a cap look like the whole truth. A model told it has 40
            # rows when there are 80 will confidently report the wrong total.
            if total > shown:
                note += (f"\n  [showing {shown} of {total} rows — narrow the page "
                         f"or filter it to see the rest]")
            else:
                note += f"\n  [{total} rows in total — this is all of them]"
        return note[:6000]
    raise ValueError(f"unknown action: {kind}")


def _describe_target(snapshot: Dict[str, Any], action: Dict[str, Any]) -> str:
    """How a person would refer to the thing being acted on, for the run record."""
    element = next((e for e in snapshot.get("elements", [])
                    if e.get("ref") == action.get("ref")), None)
    if not element:
        return f"ref {action.get('ref')}"
    name = (element.get("name") or "").strip()
    return f"'{name}'" if name else f"the {element.get('kind', 'element')}"


def _identify(snapshot: Dict[str, Any], action: Dict[str, Any]) -> str:
    """A stable name for whatever this action targets.

    Built from what the element IS (its kind and its label) plus the page it sits
    on, so the same button keeps the same identity across snapshots while a
    different control that inherits its ref number does not. Falls back to the raw
    ref for actions that carry no element.
    """
    ref = action.get("ref")
    if ref is None:
        return str(action.get("url", ""))
    element = next((e for e in snapshot.get("elements", [])
                    if e.get("ref") == ref), None)
    if not element:
        return f"ref{ref}"
    page_id = snapshot.get("url", "").split("?")[0].split("#")[0]
    return f"{element.get('kind', '')}|{(element.get('name') or '')[:40]}|{page_id}"


# The last region read, so an identical re-read can be short-circuited. Cleared
# at the start of every run: leaving it set let one task's read suppress the
# next task's FIRST read on a completely different page, and the model was told
# it had already seen something it had never seen.
_LAST_READ: Dict[str, str] = {}

READ_JS = r"""
(ref) => {
  // Read a REGION, not the document. The page summary is deliberately short —
  // 1500 characters, enough to tell a confirmation from an error — which is fine
  // for a headline and useless for a data grid. Dumping the whole DOM instead
  // would cost six figures of tokens per step and let the model start inventing
  // selectors. So detail is fetched on demand, for one region, when the model
  // says it needs it.
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  let el = ref ? document.querySelector('[data-bn-ref="' + ref + '"]') : null;

  if (el) {
    // Climb to something that actually contains content. The ref usually points
    // at a control; what the model wants is the table or panel around it.
    let box = el;
    for (let i = 0; i < 6 && box.parentElement; i++) {
      box = box.parentElement;
      if (box.matches('table,form,section,article,ul,ol,fieldset,[role=region]')) break;
      if (clean(box.innerText).length > 200) break;
    }
    el = box;
  }
  el = el || document.querySelector('main,[role=main],article') || document.body;

  // A table read as a wall of words is unusable; keep its shape.
  const tables = [...el.querySelectorAll('table')].slice(0, 3).map(t => {
    const all = [...t.querySelectorAll('tbody tr')];
    return {
      headers: [...t.querySelectorAll('thead th, tr:first-child th')]
        .map(h => clean(h.innerText)).filter(Boolean).slice(0, 12),
      total: all.length,                      // the REAL count, before any cap
      rows: all.slice(0, 40).map(
        r => [...r.querySelectorAll('td,th')].map(c => clean(c.innerText)).slice(0, 12)),
    };
  }).filter(t => t.headers.length || t.rows.length);

  // When there are tables, the prose version of the same content is pure
  // duplication — the innerText of a grid IS the grid, just unusable. Sending
  // both filled the budget twice over and left the structured copy truncated,
  // which is the one worth having.
  const full = clean(el.innerText);
  return {
    region: el.tagName.toLowerCase() + (el.id ? '#' + el.id : ''),
    text: tables.length ? full.slice(0, 700) : full.slice(0, 6000),
    total_rows: tables.length ? tables[0].total : undefined,
    tables: tables.length ? tables : undefined,
  };
}
"""


async def _whats_covering(scope: Any, ref: int) -> str:
    """Describe whatever sits on top of an element, from the page's own hit test.

    Turns an inscrutable timeout into the one fact that unblocks the run: a cookie
    wall, an advert, a modal backdrop. Best-effort — never raises."""
    try:
        return await scope.evaluate(r"""(ref) => {
          const el = document.querySelector('[data-bn-ref="' + ref + '"]');
          if (!el) return '';
          const r = el.getBoundingClientRect();
          const top = document.elementFromPoint(r.left + r.width / 2,
                                                r.top + r.height / 2);
          if (!top || top === el || el.contains(top)) return '';
          const words = (top.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60);
          const what = top.tagName.toLowerCase() +
                       (top.id ? '#' + top.id : '') +
                       (top.className && typeof top.className === 'string'
                          ? '.' + top.className.trim().split(/\s+/)[0] : '');
          return words ? `"${words}" (${what})` : what;
        }""", ref)
    except Exception:                                          # noqa: BLE001
        return ""


async def _capture(page: Page, name: str) -> str:
    """Screenshot to the evidence folder. Returns the filename, or '' on failure —
    never raises, because losing a screenshot must not lose the run."""
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        shot = EVIDENCE_DIR / f"assist-{name}.png"
        await page.screenshot(path=str(shot))
        return shot.name
    except Exception:                                          # noqa: BLE001
        return ""


async def _finish(page: Page, run_id: str) -> Dict[str, Any]:
    """Where the run actually ended: the page's own words, plus a screenshot.

    The model's closing note is a claim; this is the evidence. A reviewer needs
    to be able to check the claim without re-running anything.
    """
    out: Dict[str, Any] = {}
    try:
        snap = await _snapshot(page)         # frame-aware, same view the model had
        out = {"url": snap["url"], "title": snap["title"],
               "heading": snap.get("heading", ""),
               "notifications": snap.get("notifications", []),
               "text": snap["text"][:600]}
    except Exception:                                          # noqa: BLE001
        pass
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        shot = EVIDENCE_DIR / f"assist-{run_id}.png"
        await page.screenshot(path=str(shot))
        out["evidence"] = shot.name
    except Exception:                                          # noqa: BLE001
        pass
    return out


async def run_task(pool, goal: str, start_url: str, planner: Planner,
                   max_steps: int = MAX_STEPS,
                   on_step: Optional[Callable[[Dict[str, Any]], None]] = None
                   ) -> Dict[str, Any]:
    """Work towards `goal` starting at `start_url`, one model-chosen step at a time.

    Returns the transcript alongside the outcome — every action, why the model
    chose it, and what happened. That transcript is what a human reviews before
    the run is trusted, and what a successful run is turned into a recipe from.
    """
    import uuid
    run_id = uuid.uuid4().hex[:8]
    context = await pool.context()
    page = await context.new_page()
    await page.bring_to_front()
    history: List[str] = []
    transcript: List[Dict[str, Any]] = []

    try:
        # Installed before the first navigation so a dialog can never arrive
        # before the handler exists, and re-applied on every subsequent page.
        await page.add_init_script(DIALOG_JS)
        await page.goto(start_url, wait_until="domcontentloaded", timeout=25_000)

        _LAST_READ.clear()              # per-run, never carried between tasks
        recent: List[str] = []
        succeeded: set = set()          # actions that ran cleanly — never repeated
        refusals: Dict[str, int] = {}   # how often each was asked for again
        # A confirmation is frequently the ONLY proof the work landed — and the
        # model will cheerfully click "Close" on it a step later, after which the
        # page looks untouched and neither it nor the reviewer can tell whether
        # anything happened. So the proof is captured the moment it appears and
        # kept in the history the model keeps seeing. Observed on demoqa: the run
        # succeeded, dismissed its own receipt, and then reported itself stuck.
        confirmations: List[str] = []
        confirmation_shot = ""
        last_kind = ""

        for step in range(1, max_steps + 1):
            snapshot = await _snapshot(page)
            for message in snapshot.get("confirmations_accepted", []):
                note = f'confirmed the pop-up: "{message}"'
                history.append(note)
                transcript.append({"step": step, "action": "confirm",
                                   "url": snapshot["url"], "note": note})
                if on_step:
                    on_step(transcript[-1])
            # Going in circles is the characteristic failure of a browser agent:
            # open a dialog, dismiss it, open it again, forever — burning the step
            # budget and the token bill while the page never changes. Tell the
            # model plainly, then stop if it keeps doing it. Bounding this is what
            # makes the loop safe to point at a live system.
            # An open dialog outranks a banner. Taking the first non-empty of the
            # two meant a page with any stray .alert element recorded that instead
            # of the modal actually holding the receipt — so the proof was captured
            # and yet said nothing about what happened.
            proof = ""
            if snapshot.get("dialog_open"):
                proof = snapshot.get("text", "")[:300]
            notes = " ".join(snapshot.get("notifications", []))
            if notes and notes not in proof:
                proof = (proof + "  " + notes).strip()[:400]
            # Only after something that could actually have changed state, so a
            # cookie banner on arrival is not mistaken for a receipt.
            if proof and last_kind in ("click", "select") and proof not in confirmations:
                confirmations.append(proof)
                history.append(f'the page then showed: "{proof[:200]}" — that is your '
                               f'evidence the work landed. Do not repeat the action; '
                               f'finish with done.')
                if not confirmation_shot:
                    confirmation_shot = await _capture(page, f"{run_id}-confirmed")

            # Keep only the newest read at full length. Three 6,000-character
            # reads in a 12-entry window crowds out the goal and everything the
            # run has actually done.
            reads = [i for i, h in enumerate(history) if h.startswith("read ")]
            for i in reads[:-1]:
                if len(history[i]) > 200:
                    history[i] = history[i][:160] + " …[earlier read, collapsed]"

            action = await planner.next_action(goal, snapshot, history)
            last_kind = action.get("action", "")
            entry = {"step": step, "url": snapshot["url"], **action}

            # Circularity means REPEATING THE SAME ACTION, not a static page —
            # typing into five fields in turn leaves the page shape unchanged and
            # is perfectly good progress. Keying on the action taken catches the
            # real failure (open dialog → dismiss → reopen, forever) without
            # punishing ordinary form filling.
            #
            # The key must identify the ELEMENT, not the ref number. Refs are
            # handed out fresh on every snapshot, so "ref 11" on the form and
            # "ref 11" inside the modal that opens over it are different controls
            # that would otherwise share a signature — and the rail would refuse a
            # perfectly legitimate first click because an unrelated element once
            # held that number. Found on demoqa, where submitting opens a modal and
            # renumbers everything behind it.
            signature = f"{action.get('action')}:{_identify(snapshot, action)}"

            # HARD RAIL: an action that already SUCCEEDED is never performed a
            # second time. This is not about efficiency — re-clicking Save is how
            # an agent puts a duplicate record into a system of record, which is
            # the worst failure this product can have. A form that resets after
            # saving looks unsaved, so the model will genuinely try again; the
            # refusal has to sit in the harness, not in the prompt.
            #
            # But "the click executed" is NOT "the record was created". A site
            # that rejects the form on validation leaves the click looking
            # perfectly successful, and blanket-refusing the retry strands the run:
            # it can never correct the bad field, and it reports a step limit while
            # the operator assumes something was entered. So the refusal lifts when
            # the page is visibly telling the user it did not accept the input.
            # Found by running against a real site whose phone-number validation
            # rejected a plausible value.
            rejected = bool(snapshot.get("errors")) or any(
                e.get("rejected") for e in snapshot.get("elements", []))
            if (signature in succeeded and not rejected
                    and action.get("action") in ("click", "select", "goto")):
                # NOTE: `read` is absent from that tuple on purpose — it is a
                # lookup, not a mutation, and blocking a re-read would stop the
                # model checking a table after the page changed.
                refusals[signature] = refusals.get(signature, 0) + 1
                entry["result"] = (
                    "refused: you have already done this and it worked. Read the "
                    "page: if the goal is achieved, finish with done. If it is not, "
                    "do something different — repeating this will not help.")
                history.append(entry["result"])
                transcript.append(entry)
                if on_step:
                    on_step(entry)
                recent.append(signature)
                # Refusing without escalating is a livelock: the model cannot see
                # the confirmation, keeps asking, and burns the whole step budget
                # (and the token bill) on refusals. Two is enough to establish that
                # it is not going to change its mind.
                if refusals[signature] >= 2:
                    entry = {"step": step, "action": "stuck", "url": snapshot["url"],
                             "note": (
                                 f"Stopped: the action was carried out once and the "
                                 f"page shows no error, but it kept being requested "
                                 f"({refusals[signature]} more times). It was not "
                                 f"repeated. Check the screenshot to confirm whether "
                                 f"the work landed.")}
                    transcript.append(entry)
                    if on_step:
                        on_step(entry)
                    return {"ok": False, "status": "stuck", "message": entry["note"],
                            "steps": len(transcript), "transcript": transcript,
                            "final": {**await _finish(page, run_id),
                                      "confirmation_seen": confirmations,
                                      "confirmation_evidence": confirmation_shot}}
                continue
            if signature in succeeded and rejected:
                entry["retry_after_rejection"] = True
                # Let it through, but say plainly why — otherwise the model has no
                # idea the harness changed its mind.
                history.append(f"the page rejected that submission "
                               f"({'; '.join(snapshot['errors'][:2])}) — fix the "
                               f"field it is complaining about before retrying")

            repeats = recent.count(signature)
            told = _describe_target(snapshot, action)
            if repeats >= 2:
                history.append(
                    f"WARNING: you have already tried to {action.get('action')} "
                    f"{told} {repeats} times "
                    f"and it has not moved things forward. Try something different, "
                    f"or call stuck.")
            if repeats >= 3:
                entry = {"step": step, "action": "stuck", "url": snapshot["url"],
                         "note": (f"Going in circles — tried to "
                                  f"{action.get('action')} {told} "
                                  f"{repeats + 1} times with no progress, so nothing "
                                  f"further was tried.")}
                transcript.append(entry)
                if on_step:
                    on_step(entry)
                return {"ok": False, "status": "stuck", "message": entry["note"],
                        "steps": len(transcript), "transcript": transcript,
                        "final": {**await _finish(page, run_id),
                                  "confirmation_seen": confirmations,
                                  "confirmation_evidence": confirmation_shot}}
            recent.append(signature)

            if action.get("action") in ("done", "stuck"):
                # Let anything still in flight finish before we tear the tab down.
                # A submit fired on the previous step may still be on the wire;
                # closing here would abort it and report "done" for work that
                # never landed.
                try:
                    await page.wait_for_load_state("networkidle", timeout=6000)
                except PWTimeout:
                    pass
                # Re-drain: a confirmation answered during that settle still
                # belongs in the record of what was agreed to.
                for message in (await page.evaluate(DRAIN_DIALOGS_JS)) or []:
                    transcript.append({"step": step, "action": "confirm",
                                       "url": page.url,
                                       "note": f'confirmed the pop-up: "{message}"'})
                transcript.append(entry)
                if on_step:
                    on_step(entry)
                return {
                    "ok": action["action"] == "done",
                    "status": action["action"],
                    "message": action.get("note", ""),
                    "steps": len(transcript),
                    "transcript": transcript,
                    "final": {**await _finish(page, run_id),
                              "confirmation_seen": confirmations,
                              "confirmation_evidence": confirmation_shot},
                }

            try:
                entry["result"] = await _perform(page, action,
                                                 snapshot.get("_frame_of"), snapshot)
                succeeded.add(signature)
            except (PWError, ValueError) as exc:
                # Feed the failure back rather than aborting: a wrong ref or a
                # slow element is usually recoverable on the next turn, and the
                # model needs to see why its choice failed.
                entry["result"] = f"failed: {str(exc).splitlines()[0][:120]}"

            history.append(entry["result"])
            transcript.append(entry)
            if on_step:
                on_step(entry)

        return {
            "ok": False, "status": "step_limit",
            "message": (f"Stopped after {max_steps} steps without finishing. "
                        f"Nothing further was attempted."),
            "steps": len(transcript), "transcript": transcript,
            "final": {**await _finish(page, run_id),
                      "confirmation_seen": confirmations,
                      "confirmation_evidence": confirmation_shot},
        }
    finally:
        try:
            await page.close()
        except PWError:
            pass


def planner_available() -> tuple:
    """(available, description) — used to show an honest state in the UI rather
    than letting someone press a button that cannot work."""
    try:
        planner = make_planner()
    except Exception as exc:                                   # noqa: BLE001
        return False, str(exc)
    return True, f"{type(planner).__name__.replace('Planner', '')} · {planner.model}"

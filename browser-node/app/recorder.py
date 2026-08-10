"""
Recorder — turns one human run-through into a deterministic automation (REQ-20 §2).

This is the flywheel. A person does the job once, in their own browser, exactly as
they always do. We watch and write down what they touched, then convert that into a
recipe that runs forever with no AI in the loop.

Why recording rather than an LLM figuring it out live:
  * precise — the user showed us exactly what they meant, so there is nothing to
    infer and nothing to hallucinate
  * free to run — a recorded recipe costs nothing per execution, forever
  * auditable — a named human authored it, and the steps are readable
  * works air-gapped, with no model provider involved at all

The captured selectors are ranked by durability, not convenience: a data-testid or a
visible label survives a redesign that an nth-child path will not.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# Injected into the page under recording. Kept dependency-free and defensive: it
# runs inside someone's real, signed-in application and must never break it.
CAPTURE_JS = r"""
(() => {
  if (window.__usRec) { window.__usRec.active = true; return 'already'; }

  const rec = { events: [], active: true, seq: 0 };
  window.__usRec = rec;

  const push = (e) => { if (rec.active) { e.seq = ++rec.seq; rec.events.push(e); } };

  // A real label and a placeholder look the same to a human and completely
  // different to a locator: get_by_label does NOT match placeholder text. Recording
  // a placeholder as a "label" produces a recipe that replays into thin air, so the
  // two are kept apart from the moment of capture.
  function labelFor(el) {
    try {
      if (el.id) {
        const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (l && l.textContent.trim()) return l.textContent.trim();
      }
      const wrap = el.closest && el.closest('label');
      if (wrap && wrap.textContent.trim()) return wrap.textContent.trim();
      const aria = el.getAttribute && el.getAttribute('aria-label');
      if (aria) return aria.trim();
    } catch (_) {}
    return '';
  }

  function placeholderFor(el) {
    const ph = el.getAttribute && el.getAttribute('placeholder');
    return ph ? ph.trim() : '';
  }

  // Human-readable name for a field, for the review screen and for naming inputs.
  function fieldName(el) {
    return labelFor(el) || placeholderFor(el) || el.name || el.id || '';
  }

  function cssPath(el) {
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && parts.length < 5) {
      let part = node.tagName.toLowerCase();
      if (node.id) { parts.unshift('#' + CSS.escape(node.id)); break; }
      const parent = node.parentNode;
      if (parent) {
        const sibs = [...parent.children].filter(c => c.tagName === node.tagName);
        if (sibs.length > 1) part += ':nth-of-type(' + (sibs.indexOf(node) + 1) + ')';
      }
      parts.unshift(part);
      node = node.parentNode;
    }
    return parts.join(' > ');
  }

  // Ranked most-durable first. A testid or a visible label survives a redesign;
  // a positional path does not.
  function target(el) {
    if (!el || el.nodeType !== 1) return { selector: 'body' };
    const testid = el.getAttribute('data-testid');
    if (testid) return { testid: testid };

    const tag = el.tagName;
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') {
      const lbl = labelFor(el);
      if (lbl) return { label: lbl };
      const ph = placeholderFor(el);
      if (ph) return { placeholder: ph };
      if (el.name) return { selector: tag.toLowerCase() + '[name="' + el.name + '"]' };
      if (el.id) return { selector: '#' + CSS.escape(el.id) };
    }
    if (tag === 'BUTTON' || (tag === 'INPUT' && (el.type === 'submit' || el.type === 'button'))) {
      const name = (el.innerText || el.value || '').trim();
      if (name) return { button: name };
    }
    if (tag === 'A') {
      const t = (el.innerText || '').trim();
      if (t) return { text: t };
    }
    if (el.id) return { selector: '#' + el.id };
    return { selector: cssPath(el) };
  }

  function containerTestid(el) {
    let n = el;
    while (n && n.nodeType === 1) {
      const t = n.getAttribute && n.getAttribute('data-testid');
      if (t) return t;
      n = n.parentNode;
    }
    return '';
  }

  document.addEventListener('click', (ev) => {
    const el = ev.target;
    if (!el || el.nodeType !== 1) return;

    // Clicking a table row is nearly always "pick this result", not "click here" —
    // record it by the text it contains so the step still works when the list
    // re-orders or the row moves.
    const row = el.closest && el.closest('tr');
    if (row && row.closest('tbody')) {
      const within = containerTestid(row.parentNode);
      const cellText = (row.querySelector('td') || {}).innerText || row.innerText || '';
      if (within || cellText.trim()) {
        push({ verb: 'click_row', within: within,
               containing: cellText.trim().split('\n')[0].slice(0, 60) });
        return;
      }
    }
    const t = el.closest('button, a, [role=button], input[type=submit], input[type=button]') || el;
    push({ verb: 'click', target: target(t), text: (t.innerText || '').trim().slice(0, 60) });
  }, true);

  document.addEventListener('change', (ev) => {
    const el = ev.target;
    if (!el || el.nodeType !== 1) return;
    const tag = el.tagName;
    if (tag === 'SELECT') {
      push({ verb: 'select', target: target(el), value: el.value,
             label: fieldName(el) });
    } else if (tag === 'INPUT' || tag === 'TEXTAREA') {
      if (el.type === 'checkbox' || el.type === 'radio') {
        if (el.checked) push({ verb: 'click', target: target(el), text: fieldName(el) });
      } else if (el.value) {
        push({ verb: 'fill', target: target(el), value: el.value, label: fieldName(el) });
      }
    }
  }, true);

  // Answer dialogs during recording AND note that they happen, so the recipe knows
  // to arm one at the same point. Restored when recording stops.
  rec.origConfirm = window.confirm;
  rec.origAlert = window.alert;
  window.confirm = function (msg) {
    push({ verb: 'expect_dialog', action: 'accept', message: String(msg || '') });
    return true;
  };
  window.alert = function (msg) {
    push({ verb: 'expect_dialog', action: 'accept', message: String(msg || '') });
  };

  return 'installed';
})();
"""

# Drains AND clears, so a poll never returns the same event twice. The page's
# own seq resets on navigation, so arrival order is re-stamped server-side.
DRAIN_JS = """
(() => {
  if (!window.__usRec) return [];
  const out = window.__usRec.events.slice();
  window.__usRec.events.length = 0;
  return out;
})()
"""

# Read just before the tab closes. Whatever the app showed to say "done" becomes
# the recipe's success check — without one, a recipe would report success the moment
# it clicked submit, even if the server rejected the record.
SUCCESS_PROBE_JS = r"""
(() => {
  const sel = '[data-testid=toast],[role=status],[role=alert],[role=dialog],'
    + '.toast,.alert-success,.success,.modal.show,.modal-content,.swal2-popup,'
    + '.notification,.confirmation';
  const el = [...document.querySelectorAll(sel)]
    .find(e => e.offsetParent !== null && (e.innerText || '').trim());
  if (!el) return '';
  // Keep the stable prefix, drop the record-specific tail after an em dash so the
  // check works for every row rather than only the one that was recorded.
  return (el.innerText || '').trim().split('\u2014')[0].trim().slice(0, 60);
})()
"""

STOP_JS = r"""
(() => {
  if (!window.__usRec) return [];
  const r = window.__usRec;
  r.active = false;
  if (r.origConfirm) window.confirm = r.origConfirm;
  if (r.origAlert) window.alert = r.origAlert;
  return r.events;
})()
"""


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s or "value"


def _input_name(event: Dict[str, Any], used: set) -> str:
    target = event.get("target") or {}
    base = _slug(event.get("label") or target.get("label") or
                 target.get("placeholder") or target.get("testid") or
                 # last resort: the id or name out of a bare selector, which still
                 # reads better in a CSV header than "value"
                 re.sub(r"[^a-zA-Z0-9_]+", " ", target.get("selector", "")).strip() or
                 "value")
    name, n = base, 2
    while name in used:
        name, n = f"{base}_{n}", n + 1
    used.add(name)
    return name


def build_recipe(events: List[Dict[str, Any]], entry_url: str,
                 name: str = "Recorded automation",
                 success_text: str = "") -> Dict[str, Any]:
    """Convert a raw capture log into a proposed recipe.

    Two judgement calls are made here and both are surfaced for the human to confirm
    rather than applied silently:
      * every typed or selected value becomes a named INPUT, not a hardcoded literal —
        otherwise the recipe would replay one record forever
      * the last click is proposed as the submit step, because that is what it almost
        always is; the review screen lets the user move it
    """
    steps: List[Dict[str, Any]] = []
    labels: List[str] = []          # what the person saw, parallel to steps
    inputs: List[Dict[str, Any]] = []
    used: set = set()

    # Later edits to the same field win — people correct typos while recording.
    collapsed: List[Dict[str, Any]] = []
    for ev in sorted(events, key=lambda e: e.get("seq", 0)):
        if ev.get("verb") in ("fill", "select"):
            key = str(ev.get("target"))
            for prior in reversed(collapsed):
                if prior.get("verb") == ev["verb"] and str(prior.get("target")) == key:
                    prior["value"] = ev["value"]
                    break
            else:
                collapsed.append(dict(ev))
            continue
        collapsed.append(dict(ev))

    for ev in collapsed:
        verb = ev.get("verb")

        if verb in ("fill", "select"):
            field = _input_name(ev, used)
            inputs.append({
                "name": field,
                "label": ev.get("label") or field.replace("_", " ").title(),
                "required": True,
                "example": ev.get("value", ""),
            })
            steps.append({verb: {**(ev.get("target") or {}), "value": "{%s}" % field}})
            labels.append("")

        elif verb == "click_row":
            # Match on what the row ACTUALLY said, and turn it into a placeholder
            # only when that text really is one of the values typed in.
            #
            # This used to take `inputs[-1]` — the most recent field, whatever it
            # happened to be — on the assumption that the last thing you typed
            # was the thing you searched for. That holds only if you type in the
            # search box. Click a row you can already see, as anybody does with a
            # five-row list, and no fill is recorded: the binding silently
            # attached to the previous field instead. One real recording ended up
            # hunting the CUSTOMER list for an INVOICE REFERENCE, and every run
            # halted on "could not find a row containing 'bmbm'".
            literal = (ev.get("containing") or "").strip()
            ref = None
            if literal:
                for candidate in reversed(inputs):
                    value = str(candidate.get("example") or "").strip()
                    if value and value.lower() in literal.lower():
                        ref = candidate["name"]
                        break
            steps.append({"click_row": {
                "within": ev.get("within", ""),
                # No match means this row was picked by hand rather than searched
                # for. Keep the literal text: it is at least what happened, and
                # review flags it, where a wrong placeholder just fails at run time.
                "containing": "{%s}" % ref if ref else literal,
            }})
            labels.append("")

        elif verb == "click":
            steps.append({"click": ev.get("target") or {}})
            labels.append((ev.get("text") or "").strip())

        elif verb == "expect_dialog":
            steps.append({"expect_dialog": {"action": ev.get("action", "accept")}})
            labels.append("")

    # A confirm() fires AFTER the click that raises it, so that is the order we
    # observe — but replaying it that way deadlocks the run, because a native dialog
    # blocks the page until answered and the handler must already be armed
    # (REQ-19 C-7). Hoist each dialog above the action that triggered it.
    hoisted: List[tuple] = []
    for step, label in zip(steps, labels):
        if "expect_dialog" in step:
            j = next((k for k in range(len(hoisted) - 1, -1, -1)
                      if "click" in hoisted[k][0] or "click_row" in hoisted[k][0]), None)
            if j is not None:
                hoisted.insert(j, (step, label))
                continue
        hoisted.append((step, label))
    steps = [h[0] for h in hoisted]
    labels = [h[1] for h in hoisted]

    # Propose the final click as the submit boundary.
    submit_idx = next((i for i in range(len(steps) - 1, -1, -1) if "click" in steps[i]), None)
    if submit_idx is not None:
        steps[submit_idx]["submit"] = True

    # Verify the target system actually accepted it. Without this a recipe reports
    # success the instant it clicks submit, and a rejected record looks entered.
    if success_text and submit_idx is not None:
        steps.insert(submit_idx + 1, {"assert_text": {
            "text": success_text, "timeout": 20,
            "error_from": "[data-testid=form-error], #form-error, .err",
        }})
        labels.insert(submit_idx + 1, "")

    # Always finish with proof. Every recorded automation should produce a screenshot
    # of the state it left behind — it is what makes a run auditable rather than
    # merely reported, and it is the only evidence available when a target system
    # gives no success message of its own to assert on.
    if submit_idx is not None:
        steps.append({"capture": {"name": "evidence"}})
        labels.append("")

    return {
        "id": _slug(name),
        "version": 1,
        "description": name,
        "entry_url": entry_url,
        "key": inputs[0]["name"] if inputs else "record",
        "inputs": inputs,
        "preamble": [],
        "steps": steps,
        "on_unexpected": "halt",
        "_submit_index": submit_idx,
        "_labels": labels,
        # No confirmation message was detectable, so this recipe will report
        # success the moment it clicks submit. The author needs to know.
        "_no_success_check": not bool(success_text),
    }


def describe_step(step: Dict[str, Any], label: str = "") -> str:
    """One readable line per step for the review screen. A non-technical author has
    to be able to check this, so it must not read like a selector dump."""
    verb = next((k for k in step if k not in ("submit", "optional", "timeout")), "?")
    spec = step.get(verb) or {}
    if not isinstance(spec, dict):
        spec = {"value": spec}
    who = (spec.get("label") or spec.get("placeholder") or spec.get("button")
           or spec.get("text") or spec.get("testid") or spec.get("selector") or "")

    if verb == "fill":
        return f"Type {spec.get('value', '')} into “{who}”"
    if verb == "select":
        return f"Choose {spec.get('value', '')} in “{who}”"
    if verb == "click":
        return f"Click “{label or who}”"
    if verb == "click_row":
        return f"Pick the row matching {spec.get('containing', '')}"
    if verb == "expect_dialog":
        return "Confirm the pop-up that appears next"
    if verb == "wait_for":
        return f"Wait for “{who}”"
    if verb == "assert_text":
        return f"Check the page says “{spec.get('text', '')}”"
    return f"{verb} {who}"

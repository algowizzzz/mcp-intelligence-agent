"""
Version history for automations (REQ-21).

One rule, and everything here exists to keep it: **nothing an automation has ever
been is thrown away.** Not when it is re-recorded, not when it is edited, not when
it is retired, not when someone decides it was a mistake.

That is not tidiness. Every run in the history says "automation X, version 4" — if
version 4's body has been overwritten by version 5, the run record is a receipt
for something nobody can produce any more. For work that writes into a system of
record, being unable to answer "what exactly did it do?" is the same as having no
audit trail at all.

Three things follow from the rule:

  * `record()` is INSERT-only. There is deliberately no update and no delete.
  * The recipe is stored as YAML text, not as a foreign key to a file on disk.
    Files get overwritten; this does not.
  * Retiring sets a state and a timestamp. `restore()` brings an automation back
    by publishing an OLD version forward as a NEW one, so even undoing a mistake
    is itself recorded rather than erased.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import yaml

from . import db

# What produced this version — worth knowing when a recipe misbehaves, because
# hand-written and recorded recipes fail in different ways.
SOURCES = ("recording", "yaml_upload", "restore", "seed")


def to_yaml(recipe: Dict[str, Any]) -> str:
    """Render a recipe as the YAML a person would have written.

    `sort_keys=False` matters: a recipe reads top-to-bottom as a sequence of
    steps, and alphabetising the keys turns a reviewable document into a puzzle.
    """
    body = {k: v for k, v in recipe.items() if not k.startswith("_")}
    return yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=100)


def from_yaml(text: str) -> Dict[str, Any]:
    """Parse an uploaded recipe. Raises ValueError with a readable message."""
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"That file isn't valid YAML. {str(exc)[:200]}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("A recipe must be a YAML mapping with keys like "
                         "'id', 'entry_url', 'key' and 'steps'.")
    return parsed


def record(automation: Dict[str, Any], recipe: Dict[str, Any], *,
           source: str = "recording", note: str = "",
           user: Optional[Dict[str, Any]] = None) -> str:
    """Write one immutable version row. Returns its id.

    Called AFTER the catalogue row has been written, so `automation["version"]`
    is already the number this body belongs to.
    """
    version_id = db.uid("ver")
    db.x(
        "INSERT OR IGNORE INTO automation_versions (id, automation_id, org_id, version,"
        " name, summary, category, target_system, recipe_id, recipe_yaml, inputs_json,"
        " minutes_saved, source, note, created_by, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (version_id, automation["id"], automation["org_id"], automation["version"],
         automation.get("name", ""), automation.get("summary", ""),
         automation.get("category", ""), automation.get("target_system", ""),
         automation.get("recipe_id"), to_yaml(recipe) if recipe else "",
         automation.get("inputs_json", "[]"), automation.get("minutes_saved", 3),
         source if source in SOURCES else "recording", note,
         (user or {}).get("id"), db.now()))
    return version_id


def history(automation_id: str) -> List[Dict[str, Any]]:
    """Newest first. Includes versions of a retired automation."""
    return db.q(
        "SELECT v.*, u.name AS author FROM automation_versions v"
        " LEFT JOIN users u ON u.id = v.created_by"
        " WHERE v.automation_id=? ORDER BY v.version DESC", (automation_id,))


def get(automation_id: str, version: int) -> Optional[Dict[str, Any]]:
    return db.q1("SELECT * FROM automation_versions WHERE automation_id=? AND version=?",
                 (automation_id, version))


def latest(automation_id: str) -> Optional[Dict[str, Any]]:
    return db.q1("SELECT * FROM automation_versions WHERE automation_id=?"
                 " ORDER BY version DESC LIMIT 1", (automation_id,))


def retire(automation: Dict[str, Any], user: Dict[str, Any], reason: str = "") -> None:
    """Take an automation out of use WITHOUT destroying it.

    Everything stays: the row, every version, every run that used it. It stops
    appearing in the catalogue and cannot be started, which is the whole of what
    "delete" ever needed to mean here.
    """
    db.x("UPDATE automations SET state='retired', retired_at=?, retired_by=?,"
         " retired_reason=? WHERE id=?",
         (db.now(), user["id"], reason.strip()[:400], automation["id"]))
    db.audit(automation["org_id"], user, "automation.retired", automation["name"],
             reason.strip()[:200])


def unretire(automation: Dict[str, Any], user: Dict[str, Any]) -> None:
    """Put a retired automation back into the catalogue in the state it was in."""
    state = "published" if automation.get("recipe_id") else "draft"
    db.x("UPDATE automations SET state=?, retired_at=NULL, retired_by=NULL,"
         " retired_reason='' WHERE id=?", (state, automation["id"]))
    db.audit(automation["org_id"], user, "automation.restored", automation["name"], "")


# ─────────────────────────── reading a recipe aloud ───────────────────────────

def readable(recipe: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Turn a recipe into sentences a non-programmer can check.

    The YAML is the truth, but "fill: {label: Invoice reference, value: {ref}}"
    is not something an operations manager can approve. They need to read what
    will happen to their system in the words they would use themselves — and the
    person who has to sign off on an automation is exactly the person who cannot
    read the YAML.
    """
    out: List[Dict[str, Any]] = []
    for step in recipe.get("steps", []):
        if not isinstance(step, dict):
            continue
        verb = next((k for k in step if k not in ("submit", "optional", "timeout")), "")
        spec = step.get(verb)
        if not isinstance(spec, dict):
            spec = {"text": spec} if isinstance(spec, str) else {}
        target = (spec.get("label") or spec.get("button") or spec.get("text")
                  or spec.get("placeholder") or spec.get("testid")
                  or spec.get("selector") or "")
        value = spec.get("value", "")

        if verb == "goto":
            text = "Open the page"
        elif verb == "fill":
            text = f"Type {value or 'a value'} into “{target}”"
        elif verb == "select":
            text = f"Choose {value or 'an option'} in “{target}”"
        elif verb == "click":
            text = f"Click “{target}”"
        elif verb == "click_row":
            # click_row has its own vocabulary — `containing`/`within`, not
            # `value`/`label`. Reading it with the generic keys produced "Pick the
            # matching row for" followed by nothing.
            match = spec.get("containing") or value or target
            where = spec.get("within")
            text = (f"In the results, pick the row for {match}" if match
                    else "Pick the matching row")
            if where:
                text += f" (in “{where}”)"
        elif verb == "dismiss":
            text = f"Dismiss “{target}”" if target else "Dismiss the banner if it appears"
        elif verb == "expect_dialog":
            text = ("Agree to the pop-up it raises"
                    if spec.get("action", "accept") == "accept"
                    else "Decline the pop-up it raises")
        elif verb == "assert_text":
            text = f"Check the page says “{target}” before counting it as done"
        elif verb == "wait_for":
            text = f"Wait for “{target}”"
        elif verb == "capture":
            text = "Take the proof screenshot"
        else:
            text = verb

        out.append({"text": text, "submit": bool(step.get("submit")),
                    "optional": bool(step.get("optional")), "verb": verb})
    return out

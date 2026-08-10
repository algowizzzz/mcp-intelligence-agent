"""
Recipe loading and validation (REQ-19 R-19.5).

A recipe is DATA, not code: a versioned list of declared steps. Nothing in here
executes anything — see runner.py for that. Keeping the two apart is what lets a
recipe be recorded, diffed, reviewed and version-bumped by someone who is not a
programmer.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# The catalogue that ships with the product. Read-only at runtime: these files are
# source, and are reviewed like source.
RECIPES_DIR = Path(__file__).resolve().parent.parent / "recipes"

# Recipes that arrive at runtime — recorded in the browser, or uploaded — are this
# install's own state, so they are written beside the database rather than into the
# shipped catalogue. Writing them in place meant a recording overwrote the source
# file: every flywheel run rewrote record_supplier_payment.yaml's example values
# with that run's random tag (SUP-KYTG-1 -> SUP-ME4D-1), so the file showed as
# modified forever and a real edit was indistinguishable from test residue.
WRITE_DIR = Path(os.getenv("BROWSER_NODE_RECIPES_DIR")
                 or Path(__file__).resolve().parent.parent / "data" / "recipes")

# Step verbs the runner understands. Anything else is a load-time error, so a
# typo surfaces when the recipe is saved rather than half way through row 47.
KNOWN_STEPS = {
    "goto", "wait_for", "dismiss", "fill", "select", "click",
    "click_row", "expect_dialog", "assert_text", "capture",
}

# Ways a step may point at an element, in resolution order.
TARGET_KEYS = ("testid", "selector", "label", "placeholder", "button", "text")


class RecipeError(ValueError):
    """Raised for a malformed recipe — always names the recipe and step index."""


def _validate(recipe: Dict[str, Any], source: str) -> Dict[str, Any]:
    for key in ("id", "entry_url", "key", "steps"):
        if key not in recipe:
            raise RecipeError(f"{source}: missing required top-level key '{key}'")

    if not isinstance(recipe["steps"], list) or not recipe["steps"]:
        raise RecipeError(f"{source}: 'steps' must be a non-empty list")

    inputs = recipe.setdefault("inputs", [])
    names = {i["name"] for i in inputs if isinstance(i, dict) and "name" in i}

    if recipe["key"] not in names:
        raise RecipeError(
            f"{source}: key column '{recipe['key']}' is not one of the declared "
            f"inputs ({', '.join(sorted(names)) or 'none'}). The key must come from "
            f"the data so rows stay identifiable across re-exports."
        )

    submit_steps = 0
    for i, step in enumerate(recipe["steps"]):
        if not isinstance(step, dict) or len(
                [k for k in step if k not in ("submit", "optional", "timeout")]) != 1:
            raise RecipeError(
                f"{source}: step {i + 1} must have exactly one verb "
                f"(one of: {', '.join(sorted(KNOWN_STEPS))})")
        verb = next(k for k in step if k not in ("submit", "optional", "timeout"))
        if verb not in KNOWN_STEPS:
            raise RecipeError(f"{source}: step {i + 1} has unknown verb '{verb}'")
        if step.get("submit"):
            submit_steps += 1

    if submit_steps == 0:
        raise RecipeError(
            f"{source}: no step is marked 'submit: true'. Exactly one step must be, "
            f"so dry_run knows where to stop.")
    if submit_steps > 1:
        raise RecipeError(f"{source}: {submit_steps} steps marked 'submit: true'; expected exactly 1")

    login = recipe.get("login")
    if login is not None:
        if not isinstance(login, dict) or not login.get("steps"):
            raise RecipeError(f"{source}: 'login' must have a 'steps' list")
        if not login.get("site"):
            raise RecipeError(
                f"{source}: 'login' needs a 'site' naming which saved sign-in to use. "
                f"Credentials are never written into a recipe.")

    recipe.setdefault("version", 1)
    recipe.setdefault("preamble", [])
    recipe.setdefault("on_unexpected", "halt")
    recipe.setdefault("description", "")
    return recipe


def _search_dirs() -> List[Path]:
    """Shipped catalogue first, this install's own recipes second.

    Order is load order, and the later one wins, so a recorded or uploaded recipe
    shadows a shipped one of the same id without the shipped file being touched.
    """
    return [RECIPES_DIR, WRITE_DIR]


def load_all() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for directory in _search_dirs():
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.y*ml")):
            raw = yaml.safe_load(path.read_text()) or {}
            recipe = _validate(raw, path.name)
            out[recipe["id"]] = recipe
    return out


def source_path(recipe_id: str) -> Optional[Path]:
    """The file a recipe id currently resolves to, or None if it is not installed.

    Checked in reverse load order so this names the file load_all() actually used.
    """
    for directory in reversed(_search_dirs()):
        path = directory / f"{recipe_id}.yaml"
        if path.exists():
            return path
    return None


def get(recipe_id: str) -> Dict[str, Any]:
    all_ = load_all()
    if recipe_id not in all_:
        known = ", ".join(sorted(all_)) or "none installed"
        raise KeyError(f"Unknown recipe '{recipe_id}'. Available: {known}")
    return all_[recipe_id]


def catalogue() -> List[Dict[str, Any]]:
    """The agent-facing summary — enough to choose a recipe and know what it needs."""
    return [
        {
            "id": r["id"],
            "version": r["version"],
            "description": r.get("description", ""),
            "entry_url": r["entry_url"],
            "key": r["key"],
            "inputs": [
                {
                    "name": i["name"],
                    "required": i.get("required", True),
                    "example": i.get("example", ""),
                    "note": i.get("note", ""),
                }
                for i in r.get("inputs", [])
            ],
            "steps": len(r["steps"]),
        }
        for r in load_all().values()
    ]


def missing_inputs(recipe: Dict[str, Any], provided: Dict[str, Any]) -> List[str]:
    return [
        i["name"] for i in recipe.get("inputs", [])
        if i.get("required", True) and not str(provided.get(i["name"], "")).strip()
    ]

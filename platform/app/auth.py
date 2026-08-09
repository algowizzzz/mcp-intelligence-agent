"""
Authentication and the three-verb permission model (REQ-20 §5).

Passwords: PBKDF2-SHA256, 240k iterations, per-user salt. Sessions are opaque
random tokens in an httpOnly cookie — nothing about the user is encoded client-side,
so revoking a session is a DELETE rather than a token blacklist.

The permission split that matters: run / author / approve. Whoever *runs* payroll
must not be able to silently *change* what it does.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request

from . import db

SESSION_COOKIE = "us_session"
SESSION_DAYS = 14
_ITERATIONS = 240_000


# ──────────────────────────────── passwords ───────────────────────────────────

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                 bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except (ValueError, AttributeError):
        return False


def password_problem(password: str) -> Optional[str]:
    """Returned to the user verbatim, so it must read as advice, not a regex."""
    if len(password) < 10:
        return "Use at least 10 characters."
    if password.isdigit() or password.isalpha():
        return "Mix letters with numbers or symbols."
    return None


# ───────────────────────────────── sessions ───────────────────────────────────

def start_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat(
        timespec="seconds")
    db.x("INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?,?,?,?)",
         (token, user_id, db.now(), expires))
    return token


def end_session(token: str) -> None:
    db.x("DELETE FROM sessions WHERE token=?", (token,))


def user_for_request(request: Request) -> Optional[Dict[str, Any]]:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    row = db.q1(
        "SELECT u.*, s.token AS session_token, s.expires_at FROM sessions s"
        " JOIN users u ON u.id = s.user_id WHERE s.token=?", (token,))
    if not row:
        return None
    if row["expires_at"] < db.now():
        end_session(token)
        return None
    if row["status"] != "active":
        return None
    return row


# ─────────────────────────────── authorisation ────────────────────────────────

def require_user(request: Request) -> Dict[str, Any]:
    user = user_for_request(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not signed in")
    return user


def require_admin(request: Request) -> Dict[str, Any]:
    user = require_user(request)
    if user["role"] not in ("owner", "admin"):
        raise HTTPException(status_code=403,
                            detail="You need admin access for this.")
    return user


def is_admin(user: Dict[str, Any]) -> bool:
    return user["role"] in ("owner", "admin")


def permissions(user: Dict[str, Any], automation_id: str) -> Dict[str, bool]:
    """Effective permissions for one automation.

    Admins and owners implicitly hold all three verbs — an explicit grant row is
    only needed for members.
    """
    if is_admin(user):
        return {"run": True, "author": True, "approve": True}
    g = db.q1("SELECT * FROM grants WHERE automation_id=? AND user_id=?",
              (automation_id, user["id"]))
    if not g:
        return {"run": False, "author": False, "approve": False}
    return {"run": bool(g["can_run"]), "author": bool(g["can_author"]),
            "approve": bool(g["can_approve"])}


def require_permission(user: Dict[str, Any], automation_id: str, verb: str) -> None:
    if not permissions(user, automation_id).get(verb):
        raise HTTPException(
            status_code=403,
            detail=f"You do not have permission to {verb} this automation.")


def visible_automations(user: Dict[str, Any]) -> str:
    """SQL fragment + params helper: admins see everything in the org, members see
    only what they have been granted."""
    if is_admin(user):
        return ""
    return (" AND a.id IN (SELECT automation_id FROM grants WHERE user_id = :uid"
            " AND can_run = 1)")


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""

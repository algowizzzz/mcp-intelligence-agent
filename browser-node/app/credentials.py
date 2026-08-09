"""
Sign-in details for target systems (REQ-20 Sprint 5).

The product's core claim is that we never see your passwords. Storing sign-ins
weakens that, so the design keeps the weakening as small as possible:

  * Credentials live HERE — in browser-node, on the user's own machine — and are
    never sent to the platform. The shared, networked service still holds nothing,
    so there is no central vault to breach. This is the same trust model as a
    password manager on your laptop.
  * Encrypted at rest with a key derived from a machine-local secret, so a stolen
    copy of the file alone is not enough.
  * Never rendered into a recipe, a trace, a log line, an error message, or an
    evidence screenshot. They exist only inside the login step.
  * `list()` returns usernames and never passwords — there is no read-back path.

What this does NOT solve: a target system with MFA. A stored password gets past
the password page and then stops. Say so plainly rather than letting someone
discover it on their first overnight run.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

STORE = Path(__file__).resolve().parent.parent / "data" / "credentials.json"
KEYFILE = Path(__file__).resolve().parent.parent / "data" / ".credkey"

REDACTED = "••••••••"


def _machine_key() -> bytes:
    """Derive the encryption key from a per-install random secret.

    Written once, readable only by the owning user. Deliberately NOT derived from
    a password the user types: this protects a copied file, not a compromised
    account, and pretending otherwise would be security theatre.
    """
    KEYFILE.parent.mkdir(parents=True, exist_ok=True)
    if not KEYFILE.exists():
        KEYFILE.write_bytes(os.urandom(32))
        os.chmod(KEYFILE, 0o600)
    seed = KEYFILE.read_bytes() + platform.node().encode()
    return hashlib.sha256(seed).digest()


def _crypt(data: bytes, nonce: bytes) -> bytes:
    """Keystream XOR over SHA-256 in counter mode.

    Deliberately dependency-free so browser-node stays installable on a locked-down
    laptop with no build toolchain. Adequate for "a copied file is not readable";
    if this ever moves off the user's own machine it must be replaced with AES-GCM.
    """
    key = _machine_key()
    out = bytearray()
    counter = 0
    while len(out) < len(data):
        out.extend(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(a ^ b for a, b in zip(data, out[:len(data)]))


def _load() -> Dict[str, Any]:
    if not STORE.exists():
        return {}
    try:
        raw = json.loads(STORE.read_text())
        nonce = base64.b64decode(raw["nonce"])
        blob = _crypt(base64.b64decode(raw["data"]), nonce)
        return json.loads(blob.decode())
    except Exception:                                          # noqa: BLE001
        # A key rotation or a corrupt file must not take the service down.
        return {}


def _save(store: Dict[str, Any]) -> None:
    nonce = os.urandom(16)
    blob = _crypt(json.dumps(store).encode(), nonce)
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps({
        "nonce": base64.b64encode(nonce).decode(),
        "data": base64.b64encode(blob).decode(),
    }))
    os.chmod(STORE, 0o600)


def save(site: str, username: str, password: str, label: str = "") -> Dict[str, Any]:
    site = (site or "").strip().lower()
    if not site or not username or not password:
        raise ValueError("Site, username and password are all required.")
    store = _load()
    store[site] = {
        "site": site,
        "username": username,
        "password": password,
        "label": label or site,
        "id": store.get(site, {}).get("id") or "cred_" + uuid.uuid4().hex[:8],
    }
    _save(store)
    return {"site": site, "username": username, "label": store[site]["label"]}


def list_sites() -> List[Dict[str, Any]]:
    """Usernames only. There is deliberately no endpoint that returns a password."""
    return [{"site": c["site"], "username": c["username"], "label": c.get("label", "")}
            for c in _load().values()]


def get(site: str) -> Optional[Dict[str, str]]:
    """Internal use only — never routed to an HTTP response."""
    return _load().get((site or "").strip().lower())


def delete(site: str) -> bool:
    store = _load()
    if (site or "").strip().lower() in store:
        del store[site.strip().lower()]
        _save(store)
        return True
    return False


def redact(text: Any, secrets: Dict[str, str]) -> Any:
    """Scrub secret values out of anything user-visible.

    Applied to every trace line, error message and note on the way out. Belt and
    braces: the login step already avoids putting secrets in the trace, but a
    target system that echoes a submitted value back in an error would otherwise
    leak it into run history.
    """
    if not isinstance(text, str) or not secrets:
        return text
    for value in secrets.values():
        if value and len(value) >= 3 and value in text:
            text = text.replace(value, REDACTED)
    return text

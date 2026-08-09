"""
Browser recipe tools — SAJHA-side proxies to browser-node (REQ-19 R-19.3 / Story 7).

These are deliberately THIN. Playwright is never imported here, and no browser
state lives in this process. That is the C-1 firewall: upstream SAJHA calls
`execute()` synchronously from inside an async route, where Playwright's sync API
raises and its async API is never awaited. All browser work happens in
browser-node, on the user's own machine, in its own event loop.

Everything here is stateless. One call in, one result out — there is no session to
open, hold or clean up. A single-record run blocks for a couple of seconds; for
volume use `browser_recipe_run_batch`, which returns a batch_id immediately.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict

from sajha.tools.base_mcp_tool import BaseMCPTool

BROWSER_NODE_URL = os.getenv("BROWSER_NODE_URL", "http://127.0.0.1:3003")

# Single-record runs walk a whole form; batch/status calls return immediately.
_TIMEOUTS = {"run": 180, "default": 30}


def _call(path: str, payload: Dict[str, Any] | None = None,
          method: str = "POST", timeout: int = 30) -> Dict[str, Any]:
    url = f"{BROWSER_NODE_URL.rstrip('/')}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode())
        except Exception:                                       # noqa: BLE001
            body = {}
        return {"ok": False, "status": "error",
                "message": body.get("message") or f"browser-node returned HTTP {exc.code}",
                "detail": body.get("detail", "")}
    except urllib.error.URLError as exc:
        return {
            "ok": False, "status": "no_browser_node",
            "message": "The data-entry helper is not running on this machine.",
            "detail": (f"Nothing is listening at {BROWSER_NODE_URL}. Ask the user to "
                       f"double-click the 'Data Entry Browser' shortcut. ({exc.reason})"),
        }


class _Base(BaseMCPTool):
    """Shared plumbing. Worker context is accepted and ignored: browser-node runs on
    the user's machine and is already scoped to that one person."""

    def get_input_schema(self) -> Dict:
        return self._input_schema or {"type": "object", "properties": {}}

    def get_output_schema(self) -> Dict:
        return self._output_schema or {"type": "object"}


class BrowserRecipeList(_Base):
    def execute(self, arguments: Dict[str, Any]) -> Any:
        return _call("/api/recipes", None, "GET", _TIMEOUTS["default"])


class BrowserRecipeRun(_Base):
    def execute(self, arguments: Dict[str, Any]) -> Any:
        recipe_id = arguments.get("recipe_id", "")
        if not recipe_id:
            return {"ok": False, "message": "recipe_id is required. "
                                            "Call browser_recipe_list first."}
        return _call("/api/run", {
            "recipe_id": recipe_id,
            "inputs": arguments.get("inputs") or {},
            "dry_run": bool(arguments.get("dry_run")),
        }, "POST", _TIMEOUTS["run"])


class BrowserRecipeRunBatch(_Base):
    def execute(self, arguments: Dict[str, Any]) -> Any:
        recipe_id = arguments.get("recipe_id", "")
        if not recipe_id:
            return {"ok": False, "message": "recipe_id is required."}
        if not (arguments.get("csv_path") or arguments.get("csv_text")):
            return {"ok": False, "message": "Provide either csv_path or csv_text."}
        # browser-node's MCP surface already handles both input shapes.
        return _call("/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "browser_recipe_run_batch", "arguments": {
                "recipe_id": recipe_id,
                "csv_path": arguments.get("csv_path", ""),
                "csv_text": arguments.get("csv_text", ""),
                "dry_run": bool(arguments.get("dry_run")),
            }},
        }, "POST", _TIMEOUTS["default"])


class BrowserBatchStatus(_Base):
    def execute(self, arguments: Dict[str, Any]) -> Any:
        batch_id = arguments.get("batch_id", "")
        if not batch_id:
            return {"ok": False, "message": "batch_id is required."}
        return _call(f"/api/batch/{batch_id}", None, "GET", _TIMEOUTS["default"])

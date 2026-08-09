"""
The stateless recipe runner (REQ-19 R-19.5).

One call in, one result out. A run opens a NEW TAB in the user's already-signed-in
Chrome, walks the declared steps, and closes the tab. The caller never holds a
session handle and never has to clean up — the browser session's lifetime is bounded
by the call. That is what makes these tools stateless, and it is why the same
function backs the REST endpoint, the MCP tool and (later) any scheduler.

Two rules do most of the safety work:

  * Every run starts by navigating to the recipe's entry_url. Nothing is assumed
    about where a previous run left the browser, so runs are order-independent
    and a failed run is safe to retry.

  * Anything unexpected HALTS. An unanticipated dialog, a missing element, a
    server-side validation error — the run stops and reports. A robot that stops
    is vastly preferable to one that improvises on a live form.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from playwright.async_api import (
    Browser,
    BrowserContext,
    Dialog,
    Error as PWError,
    Page,
    TimeoutError as PWTimeout,
    async_playwright,
)

from . import recipes as recipe_mod

logger = logging.getLogger("browser-node.runner")

EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "data" / "evidence"
DEFAULT_TIMEOUT_MS = 10_000
_PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_]+)\}")


class RecipeHalt(Exception):
    """A run stopped deliberately. Carries the step index so the UI can point at it."""

    def __init__(self, message: str, step_index: Optional[int] = None,
                 detail: str = "", unexpected: bool = False):
        super().__init__(message)
        self.message = message
        self.step_index = step_index
        self.detail = detail
        self.unexpected = unexpected


# ───────────────────────────── browser connection ─────────────────────────────

class BrowserPool:
    """Holds one CDP connection to the user's real Chrome.

    Caching the connection is an internal optimisation — it is not session state
    the caller can observe or depend on. If Chrome goes away we reconnect on the
    next run.
    """

    def __init__(self, cdp_url: str):
        self.cdp_url = cdp_url
        self._pw = None
        self._browser: Optional[Browser] = None
        self._lock = asyncio.Lock()

    async def _connect(self) -> Browser:
        if self._pw is None:
            self._pw = await async_playwright().start()
        try:
            return await self._pw.chromium.connect_over_cdp(self.cdp_url)
        except PWError as exc:
            raise RecipeHalt(
                "Could not reach the automation browser.",
                detail=(
                    f"No Chrome is listening at {self.cdp_url}. Double-click the "
                    f"'Data Entry Browser' shortcut, then try again. ({exc})"
                ),
            ) from exc

    async def context(self) -> BrowserContext:
        async with self._lock:
            for attempt in (1, 2):
                try:
                    if self._browser is None or not self._browser.is_connected():
                        self._browser = await self._connect()
                    # contexts[0] is the user's real profile — their cookies, their
                    # logins. This is the whole point of attaching over CDP instead
                    # of launching a fresh browser: authentication is already solved.
                    ctxs = self._browser.contexts
                    ctx = ctxs[0] if ctxs else await self._browser.new_context()
                    # Prove the connection before handing it out. is_connected()
                    # and .contexts are both answered from cached local state, so
                    # a handle whose transport died still looks perfectly healthy
                    # here and only fails in the CALLER's first real call — outside
                    # this retry, leaving the service broken until restarted.
                    # One cheap round trip is what makes the reconnect above real.
                    await ctx.cookies()
                    return ctx
                except RecipeHalt:
                    raise
                except Exception:                              # noqa: BLE001
                    # The user closed their browser, or the driver transport died.
                    # is_connected() does not catch every one of these, so the
                    # cached handle is discarded and we reconnect once. Without
                    # this the service stays broken until it is restarted — which
                    # is not something a non-technical user can be asked to do.
                    logger.warning("browser handle unusable; reconnecting")
                    self._browser = None
                    if self._pw is not None:
                        try:
                            await self._pw.stop()
                        except Exception:                      # noqa: BLE001
                            pass
                        self._pw = None
                    if attempt == 2:
                        raise RecipeHalt(
                            "Lost the connection to the automation browser.",
                            detail=("Reopen the Data Entry Browser from your desktop "
                                    "shortcut, then try again."))
            raise RecipeHalt("Lost the connection to the automation browser.")

    async def status(self) -> Dict[str, Any]:
        try:
            ctx = await self.context()
            return {
                "connected": True,
                "cdp_url": self.cdp_url,
                "open_tabs": len(ctx.pages),
            }
        except RecipeHalt as exc:
            return {"connected": False, "cdp_url": self.cdp_url, "detail": exc.detail}

    async def close(self) -> None:
        """Release OUR handle. Deliberately does not close the browser itself.

        The Chrome we attach to belongs to the user — it may have their own tabs
        open. `browser.close()` on a CDP attachment would shut it down, which is
        never ours to do.
        """
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:                                  # noqa: BLE001
                pass
        self._browser, self._pw = None, None


# ──────────────────────────────── templating ──────────────────────────────────

def render(value: Any, inputs: Dict[str, Any]) -> Any:
    """Substitute {placeholders} from inputs. Unknown placeholders are an error —
    silently leaving '{cusotmer_id}' in a form field is exactly the class of typo
    that must not reach a live system."""
    if not isinstance(value, str):
        return value
    unknown = [m for m in _PLACEHOLDER.findall(value) if m not in inputs]
    if unknown:
        raise RecipeHalt(
            f"Recipe refers to unknown input(s): {', '.join(unknown)}",
            detail=f"Available inputs: {', '.join(sorted(inputs)) or 'none'}",
        )
    return _PLACEHOLDER.sub(lambda m: str(inputs[m.group(1)]), value)


# ─────────────────────────── element resolution ───────────────────────────────

def _locator(page: Page, spec: Dict[str, Any], inputs: Dict[str, Any]):
    if "testid" in spec:
        return page.locator(f'[data-testid="{render(spec["testid"], inputs)}"]')
    if "selector" in spec:
        return page.locator(render(spec["selector"], inputs))
    if "label" in spec:
        return page.get_by_label(render(spec["label"], inputs), exact=False)
    if "placeholder" in spec:
        # Distinct from label on purpose — see recorder.labelFor.
        return page.get_by_placeholder(render(spec["placeholder"], inputs), exact=False)
    if "button" in spec:
        return page.get_by_role("button", name=render(spec["button"], inputs))
    if "text" in spec:
        return page.get_by_text(render(spec["text"], inputs), exact=False)
    raise RecipeHalt(
        "Step does not say which element to act on.",
        detail=f"Provide one of: {', '.join(recipe_mod.TARGET_KEYS)}. Got: {list(spec)}",
    )


def _describe(spec: Dict[str, Any], inputs: Optional[Dict[str, Any]] = None) -> str:
    """Human-readable name for the thing a step is acting on.

    Renders placeholders first: a failure message saying "row containing
    '{customer_id}'" tells the user nothing, whereas "row containing 'CUS-9999'"
    tells them exactly which value the site rejected.
    """
    inputs = inputs or {}

    def show(v: Any) -> Any:
        try:
            return render(v, inputs)
        except RecipeHalt:
            return v

    for k in recipe_mod.TARGET_KEYS:
        if k in spec:
            return f"{k}={show(spec[k])!r}"
    if "containing" in spec:
        return (f"row containing {show(spec['containing'])!r}"
                f" in {spec.get('within', 'the results list')}")
    return str(spec)


# ──────────────────────────────── run context ─────────────────────────────────

class _Run:
    """Per-run state. Created and discarded inside a single run_recipe() call."""

    def __init__(self, run_id: str, inputs: Dict[str, Any], dry_run: bool,
                 secrets: Optional[Dict[str, str]] = None):
        self.run_id = run_id
        self.inputs = inputs
        # Never rendered into steps, traces, errors or evidence — see
        # credentials.py. Present only for the duration of the sign-in.
        self.secrets = secrets or {}
        self.dry_run = dry_run
        self.armed_dialog: Optional[str] = None
        self.unexpected_dialog: Optional[str] = None
        self.dialog_error: Optional[str] = None
        self.trace: List[Dict[str, Any]] = []
        self.evidence: List[str] = []

    def log(self, verb: str, detail: str, ms: int, status: str = "ok") -> None:
        self.trace.append({"step": len(self.trace) + 1, "verb": verb,
                           "detail": detail, "ms": ms, "status": status})


async def _handle_dialog(run: _Run, dialog: Dialog) -> None:
    """Native alert/confirm handler.

    Registered when the tab opens, BEFORE any click can trigger a dialog. This
    ordering is not stylistic: a native dialog blocks the page until answered, so
    a handler registered after the triggering click deadlocks the run.

    The tab must also be FRONTMOST — real Chrome suppresses and auto-dismisses
    JavaScript dialogs in background tabs, which silently turns every confirm()
    into a "cancel". See bring_to_front() in run_recipe and the expect_dialog step.
    """
    armed, run.armed_dialog = run.armed_dialog, None
    try:
        if armed is None:
            run.unexpected_dialog = dialog.message
            await dialog.dismiss()
        elif armed == "accept":
            await dialog.accept()
        else:
            await dialog.dismiss()
    except PWError as exc:
        # Almost always "No dialog is showing" — Chrome killed it before we
        # answered. Recorded explicitly so it cannot be masked by the timeout of
        # whatever step waits for the result of the submit.
        run.dialog_error = (
            f'The browser closed the "{dialog.message}" dialog before it could be '
            f"answered. This happens when the automation tab is not the active tab."
        )
        logger.warning("dialog handling failed: %s", exc)


async def _disarm_dialog(page: Page, run: _Run) -> None:
    """Undo the in-page confirm/alert override installed by expect_dialog.

    Restored as soon as the armed action is done, so the page behaves normally
    again and any later, genuinely unexpected dialog still halts the run.
    """
    run.armed_dialog = None
    try:
        await page.evaluate(
            """() => {
                if (window.__bnConfirm) { window.confirm = window.__bnConfirm;
                                          delete window.__bnConfirm; }
                if (window.__bnAlert)   { window.alert   = window.__bnAlert;
                                          delete window.__bnAlert; }
            }"""
        )
    except PWError:
        # The page navigated after submitting — the override went with it.
        pass


# ──────────────────────────────── step verbs ──────────────────────────────────

async def _exec_step(page: Page, run: _Run, step: Dict[str, Any], index: int) -> bool:
    """Execute one step. Returns False if the run should stop cleanly (dry_run)."""
    verb = next(k for k in step if k not in ("submit", "optional", "timeout"))
    spec = step[verb]
    if not isinstance(spec, dict):
        spec = {"text": spec} if verb in ("dismiss", "click", "assert_text") else {"value": spec}
    timeout = int(step.get("timeout", spec.get("timeout", DEFAULT_TIMEOUT_MS / 1000)) * 1000)
    optional = bool(step.get("optional", spec.get("optional", False)))
    t0 = time.time()

    if run.dry_run and step.get("submit"):
        # Photograph the filled form BEFORE stopping. A practice run exists so a
        # human can check the form is right — and the tab is closed the moment
        # this returns, so without a screenshot there is nothing left to check
        # and the whole exercise proves nothing. `capture` steps sit after the
        # submit in every recipe, so they never run on a dry run.
        try:
            EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
            shot = EVIDENCE_DIR / f"{run.run_id}-practice.png"
            await page.screenshot(path=str(shot), full_page=True)
            run.evidence.append(shot.name)
        except PWError:
            pass
        run.log(verb, "dry run — filled in and photographed, not submitted", 0, "skipped")
        return False

    try:
        if verb == "goto":
            url = render(spec.get("url", ""), run.inputs)
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout)

        elif verb == "wait_for":
            if "text" in spec:
                await page.get_by_text(render(spec["text"], run.inputs), exact=False) \
                    .first.wait_for(state="visible", timeout=timeout)
            else:
                await _locator(page, spec, run.inputs).first.wait_for(
                    state="visible", timeout=timeout)

        elif verb == "dismiss":
            # Click if present; a no-op when absent. Consent banners come and go.
            loc = _locator(page, spec, run.inputs).first
            try:
                await loc.wait_for(state="visible", timeout=min(timeout, 3000))
                await loc.click()
            except PWTimeout:
                run.log(verb, f"{_describe(spec, run.inputs)} not present — skipped",
                        int((time.time() - t0) * 1000), "skipped")
                return True

        elif verb == "fill":
            if "secret" in spec:
                # A sign-in field. The value is taken straight from the local
                # credential store and never passes through render() — placeholder
                # substitution is how a secret would end up in a recipe or a trace.
                value = run.secrets.get(spec["secret"], "")
                if not value:
                    raise RecipeHalt(
                        "No saved sign-in for this system.",
                        step_index=index,
                        detail=("Add the username and password in the Data Entry "
                                "Browser's sign-ins page, then run this again."))
            else:
                value = render(spec.get("value", ""), run.inputs)
            await _locator(page, spec, run.inputs).first.fill(value, timeout=timeout)

        elif verb == "select":
            value = render(spec.get("value", ""), run.inputs)
            await _locator(page, spec, run.inputs).first.select_option(
                value=value, timeout=timeout)

        elif verb == "click":
            await _locator(page, spec, run.inputs).first.click(timeout=timeout)

        elif verb == "click_row":
            # Pick a row out of a results table — the modal-lookup pattern.
            within = render(spec.get("within", ""), run.inputs)
            containing = render(spec.get("containing", ""), run.inputs)
            row = page.locator(f'[data-testid="{within}"] tr', has_text=containing).first
            await row.wait_for(state="visible", timeout=timeout)
            await row.click()

        elif verb == "expect_dialog":
            # Arms the answer for the NEXT dialog. Must precede the click that
            # triggers it — a native dialog blocks the page until answered.
            #
            # We do NOT rely on Playwright's dialog event here. Against a REAL
            # Chrome over CDP (as opposed to headless), the browser routinely
            # disposes of the dialog before our async handler can answer it —
            # "Protocol error (Page.handleJavaScriptDialog): No dialog is showing"
            # — which silently turns every confirm() into a Cancel. Instead we
            # answer in-page, so no native dialog is ever opened and there is
            # nothing to race.
            #
            # The override is scoped to this one action and restored immediately
            # afterwards, so a genuinely unexpected dialog later in the run still
            # reaches the handler and still halts the run.
            action = spec.get("action", "accept")
            run.armed_dialog = action
            await page.bring_to_front()
            await page.evaluate(
                """(accept) => {
                    window.__bnConfirm = window.confirm;
                    window.__bnAlert = window.alert;
                    window.confirm = () => accept;
                    window.alert = () => undefined;
                }""",
                action == "accept",
            )

        elif verb == "assert_text":
            expected = render(spec.get("text", ""), run.inputs)
            try:
                await page.get_by_text(expected, exact=False).first.wait_for(
                    state="visible", timeout=timeout)
            except PWTimeout:
                detail = ""
                if spec.get("error_from"):
                    try:
                        err_loc = page.locator(render(spec["error_from"], run.inputs)).first
                        if await err_loc.is_visible():
                            detail = (await err_loc.inner_text()).strip()
                    except PWError:
                        pass
                raise RecipeHalt(
                    detail or f"Expected to see {expected!r} but it never appeared.",
                    step_index=index,
                    detail=("The target system reported an error." if detail
                            else "The page did not reach the expected state."),
                )

        elif verb == "capture":
            # Let the page settle first: a screenshot taken the instant after submit
            # shows the form, not the confirmation, which makes the evidence useless
            # for the one question anybody asks of it.
            try:
                await page.wait_for_load_state("networkidle", timeout=4000)
            except PWTimeout:
                pass
            await page.wait_for_timeout(600)
            name = render(spec.get("name", f"step{index}"), run.inputs)
            EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
            path = EVIDENCE_DIR / f"{run.run_id}-{name}.png"
            await page.screenshot(path=str(path))
            run.evidence.append(path.name)

        if run.dialog_error:
            msg, run.dialog_error = run.dialog_error, None
            raise RecipeHalt(
                "The confirmation dialog could not be answered.",
                step_index=index, detail=msg, unexpected=True,
            )

        if run.unexpected_dialog:
            msg, run.unexpected_dialog = run.unexpected_dialog, None
            raise RecipeHalt(
                "The page showed an unexpected dialog and the run was stopped.",
                step_index=index, detail=f'Dialog said: "{msg}"', unexpected=True,
            )

    except PWTimeout as exc:
        if optional:
            run.log(verb, f"{_describe(spec, run.inputs)} timed out but was optional",
                    int((time.time() - t0) * 1000), "skipped")
            return True
        raise RecipeHalt(
            f"Could not find or act on {_describe(spec, run.inputs)} within {timeout // 1000}s.",
            step_index=index,
            detail=("The value may not exist in the target system, or the page "
                    "changed, or it was slower than expected."),
        ) from exc
    except RecipeHalt:
        raise
    except PWError as exc:
        raise RecipeHalt(f"Step {index} ({verb}) failed.", step_index=index,
                         detail=str(exc).split("\n")[0]) from exc

    if verb != "expect_dialog" and run.armed_dialog is not None:
        await _disarm_dialog(page, run)

    shown = _describe(spec, run.inputs) if spec else ""
    if "secret" in spec:
        shown = f"{shown} (sign-in detail, not recorded)"
    run.log(verb, shown, int((time.time() - t0) * 1000))
    return True



def _looks_signed_out(page: Page, recipe: Dict[str, Any]) -> bool:
    """Did landing on entry_url bounce us to a sign-in page?

    Defaults to the near-universal '/login' in the URL, overridable per recipe
    for systems that use a different path.
    """
    marker = (recipe.get("login") or {}).get("signed_out_url_contains", "/login")
    return marker in page.url


async def _sign_in(page: Page, run: "_Run", recipe: Dict[str, Any],
                   login: Dict[str, Any]) -> None:
    """Perform the recipe's declared sign-in using locally stored details.

    Kept as its own function so it is obvious where secrets are in scope: they
    exist inside this call and nowhere else in a run.
    """
    if login.get("url"):
        await page.goto(login["url"], wait_until="domcontentloaded", timeout=20_000)
    for i, step in enumerate(login["steps"], start=1):
        await _exec_step(page, run, step, -i)      # negative index: sign-in phase
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except PWTimeout:
        pass


# ──────────────────────────────── public API ──────────────────────────────────

# Tabs this module opened and deliberately left up, so a later run can close
# exactly those and nothing else. The alternative — closing every tab that is not
# the first — reaches into the user's OWN browser and shuts pages they opened
# themselves. This is their everyday browser; we get to clean up after ourselves
# and nothing more.
_KEPT_PAGES: List[Page] = []


async def close_kept_pages() -> int:
    """Close tabs left open by previous runs. Returns how many were closed."""
    closed = 0
    while _KEPT_PAGES:
        page = _KEPT_PAGES.pop()
        try:
            if not page.is_closed():
                await page.close()
                closed += 1
        except PWError:
            pass
    return closed


async def run_recipe(pool: BrowserPool, recipe: Dict[str, Any],
                     inputs: Dict[str, Any], dry_run: bool = False,
                     secrets: Optional[Dict[str, str]] = None,
                     keep_open: bool = False) -> Dict[str, Any]:
    """Run one recipe for one record. Stateless: opens a tab, works, and — unless
    `keep_open` — closes it.

    New parameters go on the END. Slotting one in ahead of `secrets` silently
    rebound every existing positional caller, so `secrets` arrived as `keep_open`.
    """
    missing = recipe_mod.missing_inputs(recipe, inputs)
    if missing:
        return {
            "ok": False, "status": "invalid_input",
            "message": f"Missing required input(s): {', '.join(missing)}",
            "detail": "Nothing was entered — the run did not start.",
            "trace": [], "evidence": [],
        }

    run = _Run(uuid.uuid4().hex[:10], inputs, dry_run, secrets)
    context = await pool.context()
    page: Optional[Page] = None
    t0 = time.time()

    try:
        page = await context.new_page()          # a real new tab, in the real browser
        await page.bring_to_front()              # dialogs are suppressed in background tabs
        page.on("dialog", lambda d: asyncio.create_task(_handle_dialog(run, d)))

        # Known-state entry: never assume where a previous run left off.
        await page.goto(recipe["entry_url"], wait_until="domcontentloaded",
                        timeout=20_000)
        run.log("goto", recipe["entry_url"], int((time.time() - t0) * 1000))

        if _looks_signed_out(page, recipe):
            login = recipe.get("login")
            if not login:
                raise RecipeHalt(
                    "You are signed out of the target system.",
                    detail=("Sign in once in the automation browser window, then run "
                            "this again. Your session is reused — no password is "
                            "stored here."),
                )
            # The recipe declares a saved sign-in: use it, then return to the
            # entry_url so the run still starts from a known state.
            await _sign_in(page, run, recipe, login)
            await page.goto(recipe["entry_url"], wait_until="domcontentloaded",
                            timeout=20_000)
            if _looks_signed_out(page, recipe):
                raise RecipeHalt(
                    "The saved sign-in didn't work.",
                    detail=("Check the username and password, and whether the system "
                            "asks for a second factor — a stored password cannot "
                            "answer one. You can always sign in by hand in the "
                            "browser window instead."),
                )

        for step in recipe.get("preamble", []):
            await _exec_step(page, run, step, 0)

        for i, step in enumerate(recipe["steps"], start=1):
            if not await _exec_step(page, run, step, i):
                return {
                    "ok": True, "status": "dry_run",
                    "message": "Dry run complete — the form was filled but not submitted.",
                    "detail": "", "trace": run.trace, "evidence": run.evidence,
                    "duration_ms": int((time.time() - t0) * 1000),
                }

        return {
            "ok": True, "status": "submitted",
            "message": "Submitted successfully.",
            "detail": "", "trace": run.trace, "evidence": run.evidence,
            "duration_ms": int((time.time() - t0) * 1000),
        }

    except RecipeHalt as halt:
        if page is not None:
            try:
                EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
                shot = EVIDENCE_DIR / f"{run.run_id}-halt.png"
                await page.screenshot(path=str(shot))
                run.evidence.append(shot.name)
            except PWError:
                pass
        return {
            "ok": False,
            "status": "unexpected" if halt.unexpected else "halted",
            "message": halt.message,
            "detail": halt.detail,
            "step_index": halt.step_index,
            "trace": run.trace,
            "evidence": run.evidence,
            "duration_ms": int((time.time() - t0) * 1000),
        }
    finally:
        # Leaving the tab up is the point of a run you are watching: the operator
        # reads what actually landed on the screen and closes it themselves. The
        # screenshot is the durable record, but a screenshot is not a page you can
        # scroll, click into, or copy a reference out of.
        #
        # Batches are the exception, and not a small one: one tab per row means a
        # 400-row file leaves 400 tabs and an unusable browser. So a batch keeps
        # only its LAST tab — each row closes the one before it — which gives the
        # same "review it yourself" ending without the flood.
        if page is not None:
            if keep_open:
                _KEPT_PAGES.append(page)
            else:
                try:
                    await page.close()
                except PWError:
                    pass

"""
browser-node — the machine-local browser automation service (REQ-19 R-19.1).

Runs on the user's own machine, next to the Chrome it drives. Exposes the same
stateless recipe tools three ways:

    REST      /api/*    — for the demo UI and for tools-pack to proxy to
    MCP       /mcp      — JSON-RPC, so any MCP client drives it with no agent running
    Python    runner.run_recipe() — the one implementation all of the above call

Binds to 127.0.0.1 only. It holds a live, authenticated browser; it must never be
reachable from the network.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

import yaml

from . import assistant as assistant_mod
from . import conversation
from . import credentials, jobs, recipes, recorder, speech
from .runner import BrowserPool, RecipeHalt, close_kept_pages, run_recipe

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", force=True)

# force=True because uvicorn configures logging before it imports this module,
# so basicConfig finds handlers already installed and does nothing at all. The
# result was that no application log line had EVER reached the log file — the
# first live failure of dictation left a bare "503" in the access log and not
# one word about why. Access logs keep working; uvicorn's own loggers do not
# propagate to root.
logger = logging.getLogger("browser-node")

CDP_URL = os.getenv("BROWSER_NODE_CDP_URL", "http://127.0.0.1:9222")
STATIC = Path(__file__).resolve().parent / "static"
EVIDENCE = Path(__file__).resolve().parent.parent / "data" / "evidence"
SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"

app = FastAPI(title="browser-node")

# The dictation button posts audio here DIRECTLY from the page, rather than
# through the platform like every other call. That is deliberate: browser-node
# runs on this machine, the platform is the shared service, and audio of
# somebody saying a password out loud is a password. It should not travel
# through a process whose whole claim is that it holds nothing.
#
# The allowance is the platform's own origin and nothing else. A page on any
# other site cannot forge an Origin header, and this server already binds to
# 127.0.0.1 only.
_PLATFORM_ORIGINS = [
    o.strip() for o in os.getenv(
        "PLATFORM_ORIGINS",
        "http://127.0.0.1:8080,http://localhost:8080").split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_PLATFORM_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
pool = BrowserPool(CDP_URL)

# batch_id -> asyncio.Task, so a running batch can be observed and cancelled.
_running: Dict[str, asyncio.Task] = {}

# recorder_id -> {page, events, entry_url}. Recording sessions are short-lived and
# tied to a human sitting at the keyboard, so in-memory is the right scope.
_recorders: Dict[str, Dict[str, Any]] = {}


@app.on_event("startup")
async def _startup() -> None:
    jobs.init_db()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    logger.info("browser-node ready — CDP target %s", CDP_URL)
    # Whisper's first run after a boot spends about eighteen seconds compiling
    # Metal shaders, and every run after it takes half a second. Paying that on
    # startup instead of on somebody's first sentence is the difference between
    # "this is quick" and "this is broken".
    asyncio.create_task(speech.warm())


# ──────────────────────────────── run helpers ─────────────────────────────────

def _secrets_for(recipe: Dict[str, Any]) -> Dict[str, str]:
    """Look up the saved sign-in a recipe declares, if any. Local read only —
    these values never leave this process except as keystrokes in the browser."""
    site = (recipe.get("login") or {}).get("site")
    if not site:
        return {}
    cred = credentials.get(site)
    if not cred:
        return {}
    return {"username": cred["username"], "password": cred["password"]}


async def _close_leftover_tabs() -> None:
    """Close tabs left up by earlier rows of this batch — and only those.

    Delegates to the runner, which tracks the pages it opened. An earlier version
    closed every tab except the first, which also shut the pages the user had open
    themselves. This is their everyday browser.
    """
    try:
        await close_kept_pages()
    except Exception:                            # noqa: BLE001
        pass


async def _safe_run(recipe: Dict[str, Any], inputs: Dict[str, Any],
                    dry_run: bool, keep_open: bool = False) -> Dict[str, Any]:
    """run_recipe, with connection-level failures turned into a structured result.

    A missing browser is 'fatal': it will affect every row, so a batch stops rather
    than burning through the whole file producing identical failures.
    """
    secrets = _secrets_for(recipe)
    try:
        result = await run_recipe(pool, recipe, inputs, dry_run, secrets,
                                  keep_open=keep_open)
        # Belt and braces: a target system that echoes a submitted value back in
        # an error would otherwise write it into run history.
        result["message"] = credentials.redact(result.get("message"), secrets)
        result["detail"] = credentials.redact(result.get("detail"), secrets)
        for line in result.get("trace", []):
            line["detail"] = credentials.redact(line.get("detail"), secrets)
        return result
    except RecipeHalt as halt:
        return {"ok": False, "status": "no_browser", "fatal": True,
                "message": halt.message, "detail": halt.detail,
                "trace": [], "evidence": []}
    except Exception as exc:                                  # noqa: BLE001
        logger.exception("unexpected runner failure")
        return {"ok": False, "status": "error", "message": "Internal error in the runner.",
                "detail": str(exc), "trace": [], "evidence": []}


async def _run_batch(batch_id: str) -> None:
    """Work a batch row by row. Stateless per row: each is claimed, run, recorded."""
    batch = jobs.get_batch(batch_id)
    recipe = recipes.get(batch["recipe_id"])
    dry_run = batch["dry_run"]

    stale = jobs.promote_stale_in_flight(batch_id)
    if stale:
        logger.warning("batch %s: %d row(s) were mid-submit when the last run ended "
                       "— flagged needs_review", batch_id, stale)

    try:
        for row in jobs.pending_rows(batch_id):
            inputs = json.loads(row["inputs"])
            key = row["row_key"]

            # Close the tab the previous row left up before opening the next, so
            # a long file never accumulates more than one.
            await _close_leftover_tabs()

            # Claimed BEFORE the action, so a crash leaves evidence of an attempt.
            jobs.claim_row(batch_id, key)
            result = await _safe_run(recipe, inputs, dry_run, keep_open=True)
            evidence = (result.get("evidence") or [None])[-1]

            if result.get("fatal"):
                jobs.finish_row(batch_id, key, "pending", error=result["detail"])
                jobs.set_batch_state(batch_id, "halted")
                logger.error("batch %s halted: %s", batch_id, result["detail"])
                return

            if result["ok"]:
                jobs.finish_row(batch_id, key, "submitted", evidence=evidence)
            else:
                msg = result["message"]
                if result.get("detail"):
                    msg = f"{msg} — {result['detail']}"
                jobs.finish_row(batch_id, key, "failed", error=msg, evidence=evidence)

        jobs.set_batch_state(batch_id, "done")
    except asyncio.CancelledError:
        jobs.set_batch_state(batch_id, "cancelled")
        raise
    finally:
        _running.pop(batch_id, None)


def _parse_csv(text: str) -> List[Dict[str, str]]:
    rows = [
        {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        for r in csv.DictReader(io.StringIO(text))
    ]
    if not rows:
        raise ValueError("The CSV has a header row but no data rows.")
    return rows


def _start_batch(recipe_id: str, rows: List[Dict[str, str]], source_name: str,
                 dry_run: bool) -> Dict[str, Any]:
    recipe = recipes.get(recipe_id)
    key = recipe["key"]

    if rows and key not in rows[0]:
        raise ValueError(
            f"The file has no '{key}' column, which this recipe uses to identify rows. "
            f"Columns found: {', '.join(rows[0].keys())}")

    batch_id = "b-" + uuid.uuid4().hex[:8]
    jobs.create_batch(batch_id, recipe_id, key, rows, source_name, dry_run)
    _running[batch_id] = asyncio.create_task(_run_batch(batch_id))
    return jobs.get_batch(batch_id)


# ──────────────────────────────────── REST ────────────────────────────────────

@app.get("/health")
async def health() -> Dict[str, Any]:
    return {"status": "ok", "service": "browser-node"}


@app.get("/api/status")
async def status() -> Dict[str, Any]:
    # Whether a model provider is configured lives HERE, on the machine that
    # holds the key — the platform has no way to know and must not guess.
    try:
        available, model = assistant_mod.planner_available()
    except Exception:                                          # noqa: BLE001
        available, model = False, ""
    return {"browser": await pool.status(),
            "recipes": len(recipes.catalogue()),
            "assistant": {"available": bool(available), "model": model}}

@app.get("/api/recipes")
async def list_recipes() -> Dict[str, Any]:
    return {"recipes": recipes.catalogue()}


# ── free-flow assistant ───────────────────────────────────────────────────────
#
# A task can take a minute; HTTP request/response is the wrong shape for watching
# one happen. So a run is started, given an id, and polled — the same pattern as
# batches. The transcript grows as the model acts, which is the whole point: an
# agent you cannot watch is an agent you cannot trust.
ASSIST_RUNS: Dict[str, Dict[str, Any]] = {}


@app.post("/api/assist")
async def assist_start(request: Request) -> JSONResponse:
    body = await request.json()
    goal = (body.get("goal") or "").strip()
    url = (body.get("url") or "").strip()
    if not goal:
        return JSONResponse({"ok": False, "message": "Say what you want done."},
                            status_code=400)
    if not url:
        return JSONResponse({"ok": False, "message": "Give a page to start from."},
                            status_code=400)
    try:
        planner = assistant_mod.make_planner()
    except RuntimeError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=503)

    assist_id = "as_" + uuid.uuid4().hex[:10]
    state: Dict[str, Any] = {"id": assist_id, "goal": goal, "url": url,
                             "status": "running", "steps": [], "final": {},
                             "message": ""}
    ASSIST_RUNS[assist_id] = state

    def on_step(entry: Dict[str, Any]) -> None:
        state["steps"].append(entry)

    async def drive() -> None:
        try:
            result = await assistant_mod.run_task(
                pool, goal, url, planner,
                max_steps=int(body.get("max_steps") or assistant_mod.MAX_STEPS),
                on_step=on_step)
            state.update(status=result["status"], message=result.get("message", ""),
                         final=result.get("final", {}), ok=result.get("ok", False))
        except Exception as exc:                                   # noqa: BLE001
            # A crashed task must not leave the page polling for ever.
            state.update(status="error", message=str(exc)[:300], ok=False)

    asyncio.create_task(drive())
    return JSONResponse({"ok": True, "assist_id": assist_id})


@app.get("/api/assist/{assist_id}")
async def assist_status(assist_id: str) -> JSONResponse:
    state = ASSIST_RUNS.get(assist_id)
    if not state:
        return JSONResponse({"ok": False, "message": "No such task."}, status_code=404)
    return JSONResponse(state)


# ── interactive conversation ─────────────────────────────────────────────────

@app.post("/api/chat")
async def chat_start(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        planner = assistant_mod.make_planner()
    except RuntimeError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=503)
    try:
        session = await conversation.start(
            pool, planner, (body.get("url") or "").strip(),
            known=body.get("known") or [])
    except Exception as exc:                                       # noqa: BLE001
        return JSONResponse({"ok": False, "message": str(exc)[:200]}, status_code=502)
    return JSONResponse({"ok": True, "chat_id": session.id,
                         "messages": session.messages})


@app.post("/api/chat/{chat_id}/say")
async def chat_say(chat_id: str, request: Request) -> JSONResponse:
    session = conversation.SESSIONS.get(chat_id)
    if not session:
        return JSONResponse({"ok": False, "message": "That conversation has ended."},
                            status_code=404)
    if session.busy:
        return JSONResponse({"ok": False, "message": "Still working on the last one."},
                            status_code=409)
    body = await request.json()
    text = (body.get("message") or "").strip()
    if not text:
        return JSONResponse({"ok": False, "message": "Say something."}, status_code=400)
    await conversation.send(session, text)
    return JSONResponse({"ok": True, "messages": session.messages,
                         "page": await conversation.look(session)})


@app.get("/api/chat/{chat_id}")
async def chat_state(chat_id: str) -> JSONResponse:
    session = conversation.SESSIONS.get(chat_id)
    if not session:
        return JSONResponse({"ok": False, "message": "That conversation has ended."},
                            status_code=404)
    return JSONResponse({"ok": True, "busy": session.busy,
                         "doing": session.doing,
                         "messages": session.messages,
                         "page": await conversation.look(session)})


@app.get("/api/speech")
async def speech_status() -> JSONResponse:
    """Whether to offer a microphone at all. A mic button that fails when you
    press it is worse than no mic button."""
    return JSONResponse(speech.status())


@app.post("/api/transcribe")
async def transcribe(audio: UploadFile = File(...),
                     partial: str = Form("")) -> JSONResponse:
    """Spoken audio in, text out — on this machine, and no further.

    Nothing is written to disk beyond a temp file that dies with the request,
    and nothing is logged: the text of what somebody dictated gets the same
    treatment as the text they type, which is that we do not keep it.
    """
    data = await audio.read()
    suffix = Path(audio.filename or "clip.webm").suffix or ".webm"
    live = partial in ("1", "true", "yes")
    try:
        text = await speech.transcribe(data, suffix)
    except speech.SpeechUnavailable as exc:
        # One line per real failure, with the size and the reason and never the
        # words. The first live use of this feature failed and left nothing in
        # the log but "503", which is how you end up guessing at your own bug.
        if not live:
            logger.warning("transcribe: %d bytes rejected — %s", len(data), exc)
        # A partial is a snapshot of someone mid-sentence. Half of them arrive
        # before there is a decodable frame, and an error banner that flickers
        # while you are still talking is worse than showing nothing yet.
        if live:
            return JSONResponse({"ok": True, "text": "", "partial": True})
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=503)
    return JSONResponse({"ok": True, "text": text, "partial": live})


@app.post("/api/chat/{chat_id}/close")
async def chat_close(chat_id: str) -> JSONResponse:
    return JSONResponse({"ok": await conversation.close(chat_id)})


@app.get("/api/recipes/{recipe_id}")
async def get_recipe(recipe_id: str) -> JSONResponse:
    """The full body of one recipe.

    /api/recipes gives a summary — enough to choose one, not enough to reproduce
    it. The platform needs the whole thing to keep a version record, because a
    version that points at a file is not a record: files get overwritten.
    """
    try:
        return JSONResponse({"ok": True, "recipe": recipes.get(recipe_id)})
    except KeyError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)


@app.get("/api/samples")
async def list_samples() -> Dict[str, Any]:
    return {"samples": sorted(p.name for p in SAMPLE.glob("*.csv"))}


@app.post("/api/run")
async def api_run(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        recipe = recipes.get(body.get("recipe_id", ""))
    except KeyError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=404)
    result = await _safe_run(recipe, body.get("inputs", {}), bool(body.get("dry_run")),
                             keep_open=True)
    return JSONResponse(result)


@app.post("/api/batch")
async def api_batch(recipe_id: str = Form(...), dry_run: str = Form("false"),
                    sample: str = Form(""), file: Optional[UploadFile] = File(None)):
    try:
        if file is not None and file.filename:
            text = (await file.read()).decode("utf-8-sig")
            source = file.filename
        elif sample:
            path = SAMPLE / Path(sample).name
            if not path.is_file():
                return JSONResponse({"message": f"No such sample file: {sample}"},
                                    status_code=404)
            text, source = path.read_text(encoding="utf-8-sig"), path.name
        else:
            return JSONResponse({"message": "Provide a CSV file or choose a sample."},
                                status_code=400)

        rows = _parse_csv(text)
        batch = _start_batch(recipe_id, rows, source, dry_run.lower() == "true")
        return JSONResponse(batch, status_code=202)
    except (ValueError, KeyError) as exc:
        return JSONResponse({"message": str(exc)}, status_code=400)


@app.get("/api/batch/{batch_id}")
async def api_batch_status(batch_id: str):
    try:
        b = jobs.get_batch(batch_id)
    except KeyError as exc:
        return JSONResponse({"message": str(exc)}, status_code=404)
    b["running"] = batch_id in _running
    return JSONResponse(b)


@app.post("/api/batch/{batch_id}/resume")
async def api_batch_resume(batch_id: str):
    """Re-run only what is still outstanding. Rows already 'submitted' are skipped,
    rows left mid-submit become needs_review — never silently retried."""
    try:
        jobs.get_batch(batch_id)
    except KeyError as exc:
        return JSONResponse({"message": str(exc)}, status_code=404)
    if batch_id in _running:
        return JSONResponse({"message": "That batch is already running."}, status_code=409)
    jobs.set_batch_state(batch_id, "running")
    _running[batch_id] = asyncio.create_task(_run_batch(batch_id))
    return JSONResponse(jobs.get_batch(batch_id), status_code=202)


@app.get("/api/batches")
async def api_batches():
    return {"batches": jobs.list_batches()}


@app.get("/api/evidence/{name}")
async def api_evidence(name: str):
    path = EVIDENCE / Path(name).name          # basename only — no traversal
    if not path.is_file():
        return JSONResponse({"message": "Not found"}, status_code=404)
    return FileResponse(path, media_type="image/png")


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse((STATIC / "index.html").read_text())




# ══════════════════════════════ saved sign-ins ═══════════════════════════════
# Stored on THIS machine only — see credentials.py for why that boundary matters.

@app.get("/api/credentials")
async def credentials_list():
    """Usernames only. There is deliberately no endpoint that returns a password."""
    return {"credentials": credentials.list_sites()}


@app.post("/api/credentials")
async def credentials_save(request: Request):
    body = await request.json()
    try:
        saved = credentials.save(
            site=body.get("site", ""), username=body.get("username", ""),
            password=body.get("password", ""), label=body.get("label", ""))
    except ValueError as exc:
        return JSONResponse({"message": str(exc)}, status_code=400)
    # Deliberately not logged with the site's value — the log line names the site
    # only, never the username or password.
    logger.info("saved sign-in for %s", saved["site"])
    return JSONResponse(saved, status_code=201)


@app.delete("/api/credentials/{site}")
async def credentials_delete(site: str):
    return JSONResponse({"deleted": credentials.delete(site)})


# ═════════════════════════════════ recorder ══════════════════════════════════
# The flywheel: one human run-through becomes a permanent automation (REQ-20 §2).

@app.post("/recorder/start")
async def recorder_start(request: Request):
    body = await request.json()
    url = (body.get("url") or "").strip()
    if not url:
        return JSONResponse({"message": "Give the web address to start from."},
                            status_code=400)
    try:
        context = await pool.context()
    except RecipeHalt as halt:
        return JSONResponse({"message": halt.message, "detail": halt.detail},
                            status_code=503)

    page = await context.new_page()
    await page.bring_to_front()
    # Re-installed on every navigation, so a multi-page process still records.
    await page.add_init_script(recorder.CAPTURE_JS)
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        # Recording against an error page produces a recipe that looks fine and does
        # nothing. Refuse it here rather than let someone discover it at row 1.
        if response is not None and response.status >= 400:
            status = response.status
            try:
                await page.close()
            except Exception:                                  # noqa: BLE001
                pass
            return JSONResponse({
                "message": f"That page returned an error ({status}).",
                "detail": ("The site may be down or the address may be wrong. Open it "
                           "in the browser yourself to check, then start again."),
            }, status_code=502)
    except Exception as exc:                                   # noqa: BLE001
        # A slow or mistyped address is an ordinary user error, not a crash. Close
        # the orphan tab and say what to do about it.
        try:
            await page.close()
        except Exception:                                      # noqa: BLE001
            pass
        slow = "Timeout" in type(exc).__name__ or "Timeout" in str(exc)
        return JSONResponse({
            "message": ("That page took too long to open." if slow
                        else "That page could not be opened."),
            "detail": (f"Check the address is right and that you can reach it in the "
                       f"browser yourself: {url}"),
        }, status_code=502)
    try:
        await page.evaluate(recorder.CAPTURE_JS)
    except Exception:                                          # noqa: BLE001
        pass                       # add_init_script already installed it on load

    rec_id = "rec_" + uuid.uuid4().hex[:8]
    _recorders[rec_id] = {"page": page, "events": [], "entry_url": page.url}
    logger.info("recording %s at %s", rec_id, page.url)
    return JSONResponse({"recorder_id": rec_id, "url": page.url})


async def _drain(rec: Dict[str, Any]) -> None:
    """Pull whatever the page has buffered and re-stamp arrival order.

    The page-side counter restarts on navigation, so its seq is only valid within
    one document; server arrival order is the authority.
    """
    page = rec["page"]
    try:
        fresh = await page.evaluate(recorder.DRAIN_JS)
    except Exception:                                          # noqa: BLE001
        return                                                 # mid-navigation
    for ev in fresh or []:
        ev["seq"] = len(rec["events"]) + 1
        rec["events"].append(ev)


@app.get("/recorder/{rec_id}/status")
async def recorder_status(rec_id: str):
    rec = _recorders.get(rec_id)
    if not rec:
        return JSONResponse({"message": "That recording has ended."}, status_code=404)
    await _drain(rec)
    page = rec["page"]
    try:
        current, title = page.url, await page.title()
    except Exception:                                          # noqa: BLE001
        current, title = rec["entry_url"], ""
    return JSONResponse({
        "recorder_id": rec_id, "url": current, "title": title,
        "count": len(rec["events"]),
        "steps": [recorder.describe_step({e.get("verb", "?"): e.get("target") or e})
                  for e in rec["events"]],
    })


@app.post("/recorder/{rec_id}/stop")
async def recorder_stop(rec_id: str):
    rec = _recorders.pop(rec_id, None)
    if not rec:
        return JSONResponse({"message": "That recording has ended."}, status_code=404)
    await _drain(rec)
    page = rec["page"]
    success_text = ""
    try:
        success_text = await page.evaluate(recorder.SUCCESS_PROBE_JS) or ""
        await page.evaluate(recorder.STOP_JS)
        await page.close()
    except Exception:                                          # noqa: BLE001
        pass

    proposal = recorder.build_recipe(rec["events"], rec["entry_url"],
                                     success_text=success_text)
    return JSONResponse({
        "recipe": proposal,
        "readable": [{"index": i, "text": recorder.describe_step(
                          st, (proposal.get("_labels") or [""] * len(proposal["steps"]))[i]),
                      "submit": bool(st.get("submit"))}
                     for i, st in enumerate(proposal["steps"])],
        "inputs": proposal["inputs"],
        "entry_url": proposal["entry_url"],
        "no_success_check": proposal.get("_no_success_check", False),
    })


@app.post("/recorder/{rec_id}/cancel")
async def recorder_cancel(rec_id: str):
    rec = _recorders.pop(rec_id, None)
    if rec:
        try:
            await rec["page"].close()
        except Exception:                                      # noqa: BLE001
            pass
    return JSONResponse({"ok": True})


@app.post("/recipes")
async def save_recipe(request: Request):
    """Persist a reviewed recipe. Validated on load, so a bad one fails here rather
    than half way through row 47 tomorrow."""
    body = await request.json()
    proposal = body.get("recipe") or {}
    recipe_id = recorder._slug(body.get("id") or proposal.get("id") or "")
    if not recipe_id:
        return JSONResponse({"message": "The automation needs a name."}, status_code=400)

    proposal = dict(proposal)
    proposal["id"] = recipe_id
    proposal["description"] = body.get("description") or proposal.get("description", "")
    proposal.pop("_submit_index", None)
    proposal.pop("_labels", None)
    proposal.pop("_no_success_check", None)

    submit_index = body.get("submit_index")
    if submit_index is not None:
        for i, st in enumerate(proposal.get("steps", [])):
            st.pop("submit", None)
            if i == int(submit_index):
                st["submit"] = True

    # Always write to WRITE_DIR, never over the shipped catalogue — an overwrite
    # shadows the shipped recipe instead of editing it, so the file under review
    # stays as its author left it. The conflict check still spans both dirs, so
    # "already exists" means the same thing it always did.
    path = recipes.WRITE_DIR / f"{recipe_id}.yaml"
    if recipes.source_path(recipe_id) is not None and not body.get("overwrite"):
        return JSONResponse({"message": f"A recipe called {recipe_id} already exists."},
                            status_code=409)
    recipes.WRITE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(proposal, sort_keys=False, allow_unicode=True))

    try:
        recipes.get(recipe_id)
    except (recipes.RecipeError, KeyError) as exc:
        # Dropping the copy we just wrote uncovers the shipped recipe again, which
        # is the right state to fall back to.
        path.unlink(missing_ok=True)
        return JSONResponse({"message": f"That recording can't be saved yet: {exc}"},
                            status_code=400)

    logger.info("saved recipe %s (%d steps)", recipe_id, len(proposal.get("steps", [])))
    return JSONResponse({"recipe_id": recipe_id, "steps": len(proposal.get("steps", [])),
                         "inputs": proposal.get("inputs", [])})


# ═══════════════════════════════ MCP JSON-RPC ═══════════════════════════════

MCP_TOOLS = [
    {
        "name": "browser_recipe_list",
        "description": (
            "List the installed browser recipes — deterministic, pre-recorded click "
            "paths for a specific website form. Returns each recipe's id, the inputs "
            "it needs, and its key column. Call this first to choose a recipe_id."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "browser_recipe_run",
        "description": (
            "Run one recipe for ONE record. Opens a new tab in the user's signed-in "
            "browser, fills the form, handles popups and dialogs, submits, closes the "
            "tab, and reports. Stateless — no session to open or close. Set dry_run "
            "to fill the form but stop before submitting."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string", "description": "From browser_recipe_list"},
                "inputs": {"type": "object", "description": "Field values for this record"},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["recipe_id", "inputs"],
        },
    },
    {
        "name": "browser_recipe_run_batch",
        "description": (
            "Run a recipe for every row of a CSV. Returns a batch_id immediately; poll "
            "browser_batch_status for progress. Rows are keyed by the recipe's key "
            "column, so a re-run skips rows already submitted rather than duplicating "
            "them. Provide csv_path or csv_text."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string"},
                "csv_path": {"type": "string", "description": "Absolute path to a CSV"},
                "csv_text": {"type": "string", "description": "Raw CSV content incl. header"},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["recipe_id"],
        },
    },
    {
        "name": "browser_batch_status",
        "description": (
            "Progress and per-row outcome for a batch: counts by status and each row's "
            "result, including the error text the target system returned."),
        "inputSchema": {
            "type": "object",
            "properties": {"batch_id": {"type": "string"}},
            "required": ["batch_id"],
        },
    },
]


async def _mcp_call(name: str, args: Dict[str, Any]) -> Any:
    if name == "browser_recipe_list":
        return {"recipes": recipes.catalogue()}

    if name == "browser_recipe_run":
        recipe = recipes.get(args["recipe_id"])
        return await _safe_run(recipe, args.get("inputs", {}), bool(args.get("dry_run")))

    if name == "browser_recipe_run_batch":
        if args.get("csv_text"):
            text, source = args["csv_text"], "inline"
        elif args.get("csv_path"):
            p = Path(args["csv_path"]).expanduser()
            if not p.is_file():
                raise ValueError(f"No such file: {p}")
            text, source = p.read_text(encoding="utf-8-sig"), p.name
        else:
            raise ValueError("Provide either csv_path or csv_text.")
        rows = _parse_csv(text)
        batch = _start_batch(args["recipe_id"], rows, source, bool(args.get("dry_run")))
        return {
            "batch_id": batch["batch_id"],
            "total": batch["total"],
            "message": (f"Started {batch['total']} row(s). Poll browser_batch_status "
                        f"with batch_id {batch['batch_id']}."),
        }

    if name == "browser_batch_status":
        b = jobs.get_batch(args["batch_id"])
        b["running"] = args["batch_id"] in _running
        return b

    raise ValueError(f"Unknown tool: {name}")


@app.post("/mcp")
async def mcp_endpoint(request: Request):
    """MCP JSON-RPC 2.0. Deliberately mirrors upstream SAJHA's method dispatch
    (sajha/core/mcp_handler.py) so the two behave the same to a client."""
    try:
        req = await request.json()
    except Exception:                                          # noqa: BLE001
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "Parse error"}},
                            status_code=400)

    rpc_id, method, params = req.get("id"), req.get("method"), req.get("params") or {}

    try:
        if method == "initialize":
            result: Any = {
                "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "browser-node", "version": "0.1.0"},
            }
        elif method in ("notifications/initialized", "initialized"):
            return JSONResponse({}, status_code=202)
        elif method in ("tools/list", "api/tools/list"):
            result = {"tools": MCP_TOOLS}
        elif method in ("tools/call", "api/tools/call"):
            value = await _mcp_call(params.get("name", ""), params.get("arguments") or {})
            result = {
                "content": [{"type": "text", "text": json.dumps(value, indent=2, default=str)}],
                "isError": bool(isinstance(value, dict) and value.get("ok") is False),
            }
        else:
            return JSONResponse({"jsonrpc": "2.0", "id": rpc_id,
                                 "error": {"code": -32601,
                                           "message": f"Method not found: {method}"}})
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result})

    except (KeyError, ValueError) as exc:
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id,
                             "error": {"code": -32602, "message": str(exc)}})
    except Exception as exc:                                   # noqa: BLE001
        logger.exception("mcp call failed")
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id,
                             "error": {"code": -32603, "message": str(exc)}})

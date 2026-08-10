"""
RiskGPT Automations — the platform (REQ-20).

Server-rendered with Jinja2 plus small amounts of vanilla JS. Deliberate: the
product is an internal enterprise tool where reliability and a fast first paint
matter far more than client-side routing, and it keeps the whole thing debuggable
from the browser's View Source.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import re
import json
from urllib.parse import quote
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response, StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import analytics, auth, db, runs, scheduler, versions

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
logger = logging.getLogger("understudy")

BASE = Path(__file__).resolve().parent
PRODUCT_NAME = os.getenv("PRODUCT_NAME", "RiskGPT Automations")

app = FastAPI(title=PRODUCT_NAME)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.globals["product"] = PRODUCT_NAME
# The rail is 232px wide, and "RiskGPT Automations" does not fit on one line of
# it. Split at the first space so the wordmark can set the product name in full
# weight with the category quiet beneath — and so a one-word name still works,
# it just gets an empty second line.
# The dictation button posts audio straight to browser-node rather than through
# here — see speech.py for why — so the page needs its address.
templates.env.globals["node_url"] = runs.BROWSER_NODE_URL
templates.env.globals["product_mark"] = PRODUCT_NAME.split(" ")[0]
templates.env.globals["product_kind"] = PRODUCT_NAME.partition(" ")[2]


@app.on_event("startup")
async def _startup() -> None:
    db.init_db()
    asyncio.create_task(scheduler.loop())
    logger.info("%s ready — browser-node at %s", PRODUCT_NAME, runs.BROWSER_NODE_URL)


# ──────────────────────────────── view helpers ────────────────────────────────

def _asset_version() -> str:
    """Content hash of the stylesheet, so a change is never masked by a cache."""
    try:
        css = Path(__file__).resolve().parent / "static" / "app.css"
        return hashlib.sha256(css.read_bytes()).hexdigest()[:8]
    except OSError:
        return "dev"


def render(request: Request, template: str, **ctx) -> HTMLResponse:
    user = auth.user_for_request(request)
    base = {
        "request": request, "user": user,
        "is_admin": auth.is_admin(user) if user else False,
        "nav": ctx.pop("nav", ""),
        "asset_version": _asset_version(),
    }
    base.update(ctx)
    # Starlette's current signature is (request, name, context); the two-arg form
    # silently reads the dict as the template name.
    return templates.TemplateResponse(request, template, base)


def redirect(url: str, code: int = 303) -> RedirectResponse:
    return RedirectResponse(url, status_code=code)


def signed_in_or_redirect(request: Request) -> Optional[Dict[str, Any]]:
    return auth.user_for_request(request)


def automation_or_404(user: Dict[str, Any], automation_id: str) -> Dict[str, Any]:
    a = db.q1("SELECT * FROM automations WHERE id=? AND org_id=?",
              (automation_id, user["org_id"]))
    if not a:
        raise HTTPException(status_code=404, detail="Automation not found")
    a["inputs"] = json.loads(a["inputs_json"] or "[]")
    return a


# ═══════════════════════════════ marketing site ═══════════════════════════════

@app.get("/", response_class=HTMLResponse)
async def landing(request: Request):
    if auth.user_for_request(request):
        return redirect("/home")
    return render(request, "marketing.html")


@app.get("/security", response_class=HTMLResponse)
async def security_page(request: Request):
    return render(request, "security.html")


@app.get("/pricing", response_class=HTMLResponse)
async def pricing_page(request: Request):
    return render(request, "pricing.html")


# ═══════════════════════════════════ auth ════════════════════════════════════

@app.get("/signin", response_class=HTMLResponse)
async def signin_page(request: Request, next: str = "/home"):
    if auth.user_for_request(request):
        return redirect("/home")
    return render(request, "signin.html", next=next)


@app.post("/signin")
async def signin(request: Request, email: str = Form(""), password: str = Form(""),
                 next: str = Form("/home")):
    user = db.q1("SELECT * FROM users WHERE email=?", (email.strip().lower(),))
    if not user or not auth.verify_password(password, user["password_hash"]):
        db.audit(None, None, "signin.failed", email, "bad credentials",
                 auth.client_ip(request))
        return render(request, "signin.html", next=next,
                      error="That email and password don't match.", email=email)
    if user["status"] != "active":
        return render(request, "signin.html", next=next,
                      error="That account has been suspended. Contact your admin.")

    token = auth.start_session(user["id"])
    db.x("UPDATE users SET last_login_at=? WHERE id=?", (db.now(), user["id"]))
    db.audit(user["org_id"], user, "signin", user["email"], "", auth.client_ip(request))

    resp = redirect(next if next.startswith("/") else "/home")
    resp.set_cookie(auth.SESSION_COOKIE, token, httponly=True, samesite="lax",
                    max_age=auth.SESSION_DAYS * 86400)
    return resp


@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request, token: str = ""):
    first_user = not db.q1("SELECT id FROM users LIMIT 1")
    invite = db.q1("SELECT * FROM invites WHERE token=? AND accepted_at IS NULL",
                   (token,)) if token else None
    if not first_user and not invite:
        return render(request, "register.html", closed=True, first_user=False)
    return render(request, "register.html", first_user=first_user, invite=invite,
                  token=token)


@app.post("/register")
async def register(request: Request, name: str = Form(""), email: str = Form(""),
                   password: str = Form(""), org_name: str = Form(""),
                   token: str = Form("")):
    email = email.strip().lower()
    first_user = not db.q1("SELECT id FROM users LIMIT 1")
    invite = db.q1("SELECT * FROM invites WHERE token=? AND accepted_at IS NULL",
                   (token,)) if token else None

    def fail(msg: str):
        return render(request, "register.html", first_user=first_user, invite=invite,
                      token=token, error=msg, name=name, email=email, org_name=org_name)

    # Registration is invite-only after the first account. Open registration on an
    # internal tool is an access-control hole, not a growth feature.
    if not first_user and not invite:
        return fail("Registration is by invitation only. Ask your admin for an invite.")
    if not name.strip() or not email:
        return fail("Please give your name and email.")
    if db.q1("SELECT id FROM users WHERE email=?", (email,)):
        return fail("An account with that email already exists.")
    problem = auth.password_problem(password)
    if problem:
        return fail(problem)
    if invite and invite["email"].lower() != email:
        return fail(f"This invitation is for {invite['email']}.")

    if first_user:
        org_id = db.uid("org")
        db.x("INSERT INTO orgs (id, name, created_at) VALUES (?,?,?)",
             (org_id, org_name.strip() or "My organisation", db.now()))
        role = "owner"
    else:
        org_id, role = invite["org_id"], invite["role"]

    user_id = db.uid("usr")
    db.x("INSERT INTO users (id, org_id, email, name, password_hash, role, status,"
         " created_at) VALUES (?,?,?,?,?,?,?,?)",
         (user_id, org_id, email, name.strip(), auth.hash_password(password), role,
          "active", db.now()))
    if invite:
        db.x("UPDATE invites SET accepted_at=? WHERE token=?", (db.now(), token))

    user = db.q1("SELECT * FROM users WHERE id=?", (user_id,))
    if first_user:
        n = db.seed_automations(org_id, user_id)
        logger.info("seeded %d automations for new org", n)
    db.audit(org_id, user, "user.registered", email, f"role={role}",
             auth.client_ip(request))

    session = auth.start_session(user_id)
    # Land a brand-new account on the explanation, not on an empty dashboard. A
    # dashboard of zeroes teaches nothing; this is the one moment someone is
    # willing to read how the thing works.
    resp = redirect("/guide?welcome=1")
    resp.set_cookie(auth.SESSION_COOKIE, session, httponly=True, samesite="lax",
                    max_age=auth.SESSION_DAYS * 86400)
    return resp


@app.post("/signout")
async def signout(request: Request):
    user = auth.user_for_request(request)
    if user:
        auth.end_session(user["session_token"])
        db.audit(user["org_id"], user, "signout", user["email"], "",
                 auth.client_ip(request))
    resp = redirect("/")
    resp.delete_cookie(auth.SESSION_COOKIE)
    return resp


# ═══════════════════════════════════ app ═════════════════════════════════════

@app.get("/home", response_class=HTMLResponse)
async def home(request: Request):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin")

    mine = _visible_query(user, "AND a.state='published'")
    recent = db.q(
        "SELECT r.*, a.name AS automation_name FROM runs r"
        " JOIN automations a ON a.id = r.automation_id"
        " WHERE r.org_id=? ORDER BY r.started_at DESC LIMIT 6", (user["org_id"],))
    stats = analytics.overview(user["org_id"])
    review = analytics.needs_review(user["org_id"], limit=5)
    node = await runs.node_status()

    return render(request, "home.html", nav="home", automations=mine[:6],
                  recent=recent, stats=stats, review=review, node=node,
                  total_published=len(mine))


def _visible_query(user: Dict[str, Any], extra: str = "",
                   include_retired: bool = False) -> List[Dict[str, Any]]:
    """Automations this user may see. Admins: everything. Members: granted only.

    Retired ones are left out of listings by default — they are not choices any
    more. They stay reachable by direct link, because their run history has to
    remain readable long after they stop being used.
    """
    if not include_retired:
        extra = f"{extra} AND a.state != 'retired'"
    if auth.is_admin(user):
        return db.q(f"SELECT a.* FROM automations a WHERE a.org_id=? {extra}"
                    " ORDER BY a.category, a.name", (user["org_id"],))
    return db.q(
        f"SELECT a.* FROM automations a JOIN grants g ON g.automation_id = a.id"
        f" WHERE a.org_id=? AND g.user_id=? AND g.can_run=1 {extra}"
        " ORDER BY a.category, a.name", (user["org_id"], user["id"]))


@app.get("/guide", response_class=HTMLResponse)
async def guide(request: Request, welcome: str = ""):
    """The 'how it works' explanation, kept available after sign-up.

    Everyone reads this once before signing up and remembers none of it by the
    time they have a real file to run. Locking it behind the marketing site means
    the answer to "wait, what does practice run do?" is a colleague's shoulder
    rather than a page.
    """
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/guide")
    return render(request, "guide.html", nav="guide", user=user,
                  first_visit=welcome == "1")


@app.get("/catalog", response_class=HTMLResponse)
async def catalog(request: Request, search: str = "", category: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/catalog")

    items = _visible_query(user)
    if search:
        s = search.lower()
        items = [a for a in items
                 if s in a["name"].lower() or s in a["summary"].lower()
                 or s in a["target_system"].lower() or s in a["category"].lower()]
    if category:
        items = [a for a in items if a["category"] == category]

    favs = {f["automation_id"] for f in
            db.q("SELECT automation_id FROM favourites WHERE user_id=?", (user["id"],))}
    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    for a in items:
        a["is_favourite"] = a["id"] in favs
        by_cat.setdefault(a["category"], []).append(a)

    counts = {c: 0 for c in db.CATEGORIES}
    for a in _visible_query(user):
        counts[a["category"]] = counts.get(a["category"], 0) + 1

    return render(request, "catalog.html", nav="catalog", by_cat=by_cat,
                  search=search, category=category, counts=counts,
                  total=len(items), categories=db.CATEGORIES)


@app.post("/automations/{automation_id}/favourite")
async def toggle_favourite(request: Request, automation_id: str):
    user = auth.require_user(request)
    existing = db.q1("SELECT 1 AS x FROM favourites WHERE user_id=? AND automation_id=?",
                     (user["id"], automation_id))
    if existing:
        db.x("DELETE FROM favourites WHERE user_id=? AND automation_id=?",
             (user["id"], automation_id))
    else:
        db.x("INSERT INTO favourites (user_id, automation_id) VALUES (?,?)",
             (user["id"], automation_id))
    return JSONResponse({"favourite": not existing})


@app.get("/automations/{automation_id}", response_class=HTMLResponse)
async def automation_detail(request: Request, automation_id: str, tab: str = "run"):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect(f"/signin?next=/automations/{automation_id}")

    a = automation_or_404(user, automation_id)
    perms = auth.permissions(user, automation_id)
    if not perms["run"] and not auth.is_admin(user):
        raise HTTPException(status_code=403, detail="You don't have access to this automation.")

    history = db.q(
        "SELECT r.*, u.name AS user_name FROM runs r JOIN users u ON u.id = r.user_id"
        " WHERE r.automation_id=? ORDER BY r.started_at DESC LIMIT 30", (automation_id,))
    node = await runs.node_status()
    stats = [s for s in analytics.per_automation(user["org_id"]) if s["id"] == automation_id]

    # What this automation will actually do, fetched live so it cannot drift from
    # what is installed. Shown before the Start button, because "review it first"
    # is only advice if reviewing means reading a database.
    recipe = steps = None
    if a.get("recipe_id"):
        try:
            body = await runs._get(f"/api/recipes/{a['recipe_id']}")
            if body.get("ok"):
                recipe = body["recipe"]
                steps = versions.readable(recipe)
        except Exception:                                      # noqa: BLE001
            pass                                               # node down — page still works

    # An automation with no success check reports a record as entered the moment
    # it clicks submit — even if the system silently rejected it. That is the
    # single most dangerous shape a recipe can have, and it is invisible unless
    # somebody reads the YAML. So say it on the page, above the Start button.
    has_success_check = bool(recipe) and any(
        "assert_text" in st for st in recipe.get("steps", []) if isinstance(st, dict))

    return render(request, "automation.html", nav="catalog", a=a, perms=perms,
                  tab=tab, history=history, node=node,
                  can_author=perms.get("author", False) or auth.is_admin(user),
                  recipe_steps=steps, has_success_check=has_success_check,
                  recipe_yaml=versions.to_yaml(recipe) if recipe else "",
                  stat=stats[0] if stats else None)


@app.post("/automations/{automation_id}/run")
async def run_single(request: Request, automation_id: str):
    user = auth.require_user(request)
    a = automation_or_404(user, automation_id)
    auth.require_permission(user, automation_id, "run")
    if a["state"] == "retired":
        raise HTTPException(
            status_code=400,
            detail="This automation is retired and can no longer be run. Restore it "
                   "first if it is needed again.")
    if not a["recipe_id"]:
        raise HTTPException(status_code=400, detail="This automation has not been recorded yet.")

    form = await request.form()
    dry = form.get("dry_run") == "on"
    inputs = {f["name"]: str(form.get(f["name"], "")).strip() for f in a["inputs"]}

    try:
        result = await runs.run_single(user, a, inputs, dry)
    except runs.BrowserNodeDown as exc:
        return render(request, "automation.html", nav="catalog", a=a, tab="run",
                      perms=auth.permissions(user, automation_id),
                      history=[], node={"browser": {"connected": False}},
                      stat=None, error=exc.message)

    db.audit(user["org_id"], user, "automation.run_single", a["name"],
             f"dry_run={dry} status={result.get('status')}", auth.client_ip(request))
    return redirect(f"/runs/{result['run_id']}")


@app.post("/automations/{automation_id}/batch")
async def run_batch(request: Request, automation_id: str,
                    dry_run: str = Form("off"), file: Optional[UploadFile] = File(None)):
    user = auth.require_user(request)
    a = automation_or_404(user, automation_id)
    auth.require_permission(user, automation_id, "run")
    if a["state"] == "retired":
        raise HTTPException(
            status_code=400,
            detail="This automation is retired and can no longer be run. Restore it "
                   "first if it is needed again.")
    if not a["recipe_id"]:
        raise HTTPException(status_code=400, detail="This automation has not been recorded yet.")

    def back(msg: str):
        return render(request, "automation.html", nav="catalog", a=a, tab="run",
                      perms=auth.permissions(user, automation_id), history=[],
                      node={"browser": {"connected": True}}, stat=None, error=msg)

    if file is None or not file.filename:
        return back("Choose a CSV file first.")
    try:
        text = (await file.read()).decode("utf-8-sig")
        rows = runs.parse_csv(text)
        runs.check_columns(a, rows)

        # A practice run submits nothing, so it never needs sign-off. Requiring
        # approval for it would only teach people to skip practising.
        if a["requires_approval"] and dry_run != "on" and not auth.permissions(
                user, automation_id)["approve"]:
            req_id = db.uid("apr")
            db.x("INSERT INTO approvals (id, org_id, automation_id, requested_by,"
                 " status, source_name, rows_count, payload, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 (req_id, user["org_id"], automation_id, user["id"], "pending",
                  file.filename, len(rows), text, db.now()))
            db.audit(user["org_id"], user, "approval.requested", a["name"],
                     f"{len(rows)} rows from {file.filename}", auth.client_ip(request))
            return redirect(f"/approvals?requested={req_id}")

        run_id = await runs.start_batch(user, a, text, file.filename,
                                        dry_run == "on")
    except runs.BrowserNodeDown as exc:
        return back(exc.message)
    except ValueError as exc:
        return back(str(exc))

    db.audit(user["org_id"], user, "automation.run_batch", a["name"],
             f"file={file.filename} dry_run={dry_run == 'on'}", auth.client_ip(request))
    return redirect(f"/runs/{run_id}")


# ═══════════════════════════════════ runs ════════════════════════════════════

@app.get("/runs", response_class=HTMLResponse)
async def runs_list(request: Request, status: str = "", category: str = "",
                    automation: str = "", q: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/runs")
    sql = ("SELECT r.*, a.name AS automation_name, a.category, u.name AS user_name"
           " FROM runs r JOIN automations a ON a.id = r.automation_id"
           " JOIN users u ON u.id = r.user_id WHERE r.org_id=?")
    args: tuple = (user["org_id"],)
    if status:
        sql += " AND r.status=?"
        args = args + (status,)
    if category:
        sql += " AND a.category=?"
        args = args + (category,)
    if automation:
        sql += " AND a.id=?"
        args = args + (automation,)
    if q:
        # Searching by the source file is how somebody finds "that run of the
        # March export" — the thing they remember is the file, not the date.
        sql += " AND (a.name LIKE ? OR r.source_name LIKE ?)"
        args = args + (f"%{q}%", f"%{q}%")
    sql += " ORDER BY r.started_at DESC LIMIT 200"
    return render(request, "runs.html", nav="runs", items=db.q(sql, args),
                  status=status, category=category, automation=automation, q=q,
                  categories=db.CATEGORIES,
                  automations=db.q("SELECT id, name FROM automations WHERE org_id=?"
                                   " ORDER BY name", (user["org_id"],)))


@app.get("/runs/{run_id}", response_class=HTMLResponse)
async def run_detail(request: Request, run_id: str):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect(f"/signin?next=/runs/{run_id}")
    try:
        await runs.sync_run(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Run not found")
    run = db.q1("SELECT r.*, a.name AS automation_name, a.id AS aid, a.minutes_saved,"
                " u.name AS user_name FROM runs r JOIN automations a ON a.id=r.automation_id"
                " JOIN users u ON u.id=r.user_id WHERE r.id=? AND r.org_id=?",
                (run_id, user["org_id"]))
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return render(request, "run.html", nav="runs", run=run, rows=runs.run_rows(run_id))


@app.get("/api/runs/{run_id}/status")
async def run_status(request: Request, run_id: str):
    user = auth.require_user(request)
    await runs.sync_run(run_id)
    run = db.q1("SELECT * FROM runs WHERE id=? AND org_id=?", (run_id, user["org_id"]))
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    rows = runs.run_rows(run_id)
    run["rows"] = rows
    # `remaining` drives whether the run page offers a Resume button; it isn't stored
    # because it is derivable and would only drift.
    run["remaining"] = sum(1 for r in rows if r["status"] in ("pending", "in_flight"))
    if run["total"] and not rows:
        run["remaining"] = run["total"]
    return JSONResponse(run)


@app.post("/runs/{run_id}/resume")
async def resume(request: Request, run_id: str):
    user = auth.require_user(request)
    run = db.q1("SELECT * FROM runs WHERE id=? AND org_id=?", (run_id, user["org_id"]))
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    auth.require_permission(user, run["automation_id"], "run")
    try:
        await runs.resume_run(run_id)
    except runs.BrowserNodeDown as exc:
        raise HTTPException(status_code=503, detail=exc.message)
    db.audit(user["org_id"], user, "run.resumed", run_id, "", auth.client_ip(request))
    return redirect(f"/runs/{run_id}")


@app.get("/evidence/{name}")
async def evidence(request: Request, name: str):
    """Proxy screenshots from browser-node so they inherit the platform's session."""
    auth.require_user(request)
    try:
        async with httpx.AsyncClient(timeout=20.0, trust_env=False) as c:
            r = await c.get(f"{runs.BROWSER_NODE_URL}/api/evidence/{name}")
            r.raise_for_status()
            return Response(content=r.content, media_type="image/png")
    except httpx.HTTPError:
        raise HTTPException(status_code=404, detail="Evidence not available")


# ═════════════════════════════════ insights ══════════════════════════════════

@app.get("/insights", response_class=HTMLResponse)
async def insights(request: Request, days: int = 30, category: str = "",
                   automation: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/insights")
    org = user["org_id"]
    # Every figure on the page takes the same filter. A dashboard where the
    # headline is org-wide and the table is filtered is actively misleading.
    return render(request, "insights.html", nav="insights", days=days,
                  category=category, automation=automation,
                  categories=db.CATEGORIES,
                  automations=db.q("SELECT id, name FROM automations WHERE org_id=?"
                                   " ORDER BY name", (org,)),
                  stats=analytics.overview(org, days, category, automation),
                  per_auto=[a for a in analytics.per_automation(org, days, category,
                                                                automation) if a["runs"]],
                  reasons=analytics.failure_reasons(org, days, 8, category, automation),
                  review=analytics.needs_review(org),
                  util=analytics.utilisation(org, 28, category, automation))


# ═══════════════════════════════════ admin ═══════════════════════════════════

@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    user = auth.require_admin(request)
    users = db.q("SELECT * FROM users WHERE org_id=? ORDER BY created_at", (user["org_id"],))
    invites = db.q("SELECT * FROM invites WHERE org_id=? AND accepted_at IS NULL"
                   " ORDER BY created_at DESC", (user["org_id"],))
    autos = db.q("SELECT id, name, category, state FROM automations WHERE org_id=?"
                 " ORDER BY category, name", (user["org_id"],))
    grants = db.q("SELECT g.*, a.name AS automation_name, u.name AS user_name"
                  " FROM grants g JOIN automations a ON a.id=g.automation_id"
                  " JOIN users u ON u.id=g.user_id WHERE a.org_id=?", (user["org_id"],))
    return render(request, "admin.html", nav="admin", users=users, invites=invites,
                  automations=autos, grants=grants)


@app.post("/admin/invite")
async def admin_invite(request: Request, email: str = Form(""), role: str = Form("member")):
    user = auth.require_admin(request)
    email = email.strip().lower()
    if not email:
        return redirect("/admin")
    import secrets
    token = secrets.token_urlsafe(24)
    db.x("INSERT INTO invites (token, org_id, email, role, created_by, created_at)"
         " VALUES (?,?,?,?,?,?)",
         (token, user["org_id"], email, role if role in ("member", "admin") else "member",
          user["id"], db.now()))
    db.audit(user["org_id"], user, "user.invited", email, f"role={role}",
             auth.client_ip(request))
    return redirect("/admin?invited=" + token)


@app.post("/admin/users/{user_id}/role")
async def admin_set_role(request: Request, user_id: str, role: str = Form("member")):
    admin = auth.require_admin(request)
    target = db.q1("SELECT * FROM users WHERE id=? AND org_id=?", (user_id, admin["org_id"]))
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if target["role"] == "owner":
        raise HTTPException(status_code=400, detail="The owner's role cannot be changed.")
    if role not in ("member", "admin"):
        raise HTTPException(status_code=400, detail="Unknown role")
    db.x("UPDATE users SET role=? WHERE id=?", (role, user_id))
    db.audit(admin["org_id"], admin, "user.role_changed", target["email"],
             f"-> {role}", auth.client_ip(request))
    return redirect("/admin")


@app.post("/admin/users/{user_id}/status")
async def admin_set_status(request: Request, user_id: str, status: str = Form("active")):
    admin = auth.require_admin(request)
    target = db.q1("SELECT * FROM users WHERE id=? AND org_id=?", (user_id, admin["org_id"]))
    if not target or target["role"] == "owner":
        raise HTTPException(status_code=400, detail="That account cannot be changed.")
    db.x("UPDATE users SET status=? WHERE id=?", (status, user_id))
    if status != "active":
        db.x("DELETE FROM sessions WHERE user_id=?", (user_id,))
    db.audit(admin["org_id"], admin, "user.status_changed", target["email"], status,
             auth.client_ip(request))
    return redirect("/admin")


@app.post("/admin/grants")
async def admin_grant(request: Request, user_id: str = Form(""),
                      automation_id: str = Form(""), can_run: str = Form("off"),
                      can_author: str = Form("off"), can_approve: str = Form("off")):
    admin = auth.require_admin(request)
    if not user_id or not automation_id:
        return redirect("/admin")
    run_v, author_v, approve_v = (can_run == "on", can_author == "on", can_approve == "on")
    if not any((run_v, author_v, approve_v)):
        db.x("DELETE FROM grants WHERE user_id=? AND automation_id=?",
             (user_id, automation_id))
    else:
        db.x("INSERT OR REPLACE INTO grants (automation_id, user_id, can_run, can_author,"
             " can_approve) VALUES (?,?,?,?,?)",
             (automation_id, user_id, int(run_v), int(author_v), int(approve_v)))
    db.audit(admin["org_id"], admin, "grant.updated", automation_id,
             f"user={user_id} run={run_v} author={author_v} approve={approve_v}",
             auth.client_ip(request))
    return redirect("/admin")


@app.get("/admin/audit", response_class=HTMLResponse)
async def admin_audit(request: Request):
    user = auth.require_admin(request)
    events = db.q("SELECT * FROM audit WHERE org_id=? OR org_id IS NULL"
                  " ORDER BY id DESC LIMIT 250", (user["org_id"],))
    return render(request, "audit.html", nav="admin", events=events)


@app.get("/admin/audit.csv")
async def admin_audit_csv(request: Request):
    user = auth.require_admin(request)
    events = db.q("SELECT created_at, actor, action, target, detail, ip FROM audit"
                  " WHERE org_id=? ORDER BY id DESC", (user["org_id"],))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["timestamp", "actor", "action", "target", "detail", "ip"])
    for e in events:
        w.writerow([e["created_at"], e["actor"], e["action"], e["target"],
                    e["detail"], e["ip"]])
    db.audit(user["org_id"], user, "audit.exported", "", f"{len(events)} rows",
             auth.client_ip(request))
    return StreamingResponse(
        io.BytesIO(buf.getvalue().encode()), media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'})




# ═══════════════════════════════ schedules ═══════════════════════════════════
# Recurring runs against a browser that is already signed in — see scheduler.py for
# why this is not a server-side headless runner.

@app.get("/schedules", response_class=HTMLResponse)
async def schedules_page(request: Request, error: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/schedules")
    items = db.q(
        "SELECT s.*, a.name AS automation_name, a.category, u.name AS owner_name"
        " FROM schedules s JOIN automations a ON a.id = s.automation_id"
        " JOIN users u ON u.id = s.created_by"
        " WHERE s.org_id=? ORDER BY s.created_at DESC", (user["org_id"],))
    for it in items:
        it["when"] = scheduler.describe(it)
        it["entered"] = (db.q1("SELECT COUNT(*) AS n FROM schedule_keys WHERE schedule_id=?",
                               (it["id"],)) or {}).get("n", 0)
    runnable = [a for a in _visible_query(user, "AND a.recipe_id IS NOT NULL")]
    return render(request, "schedules.html", nav="schedules", items=items,
                  runnable=runnable, cadences=scheduler.CADENCES,
                  weekdays=scheduler.WEEKDAYS, node=await runs.node_status(),
                  error=error)


@app.post("/schedules")
async def schedules_create(request: Request, automation_id: str = Form(""),
                           name: str = Form(""), cadence: str = Form("daily"),
                           at_time: str = Form("09:00"), day_of_week: str = Form("0"),
                           day_of_month: str = Form("1"),
                           file: Optional[UploadFile] = File(None)):
    user = auth.require_user(request)
    a = automation_or_404(user, automation_id)
    auth.require_permission(user, automation_id, "run")

    if file is None or not file.filename:
        return redirect("/schedules?error=Attach+the+CSV+this+schedule+should+read")
    text = (await file.read()).decode("utf-8-sig")
    try:
        rows = runs.parse_csv(text)
        runs.check_columns(a, rows)
    except ValueError as exc:
        return redirect(f"/schedules?error={exc}")

    sid = db.uid("sch")
    nxt = scheduler.compute_next_due(cadence, at_time, int(day_of_week or 0),
                                     int(day_of_month or 1))
    db.x("INSERT INTO schedules (id, org_id, automation_id, created_by, name, cadence,"
         " at_time, day_of_week, day_of_month, source_name, payload, enabled, state,"
         " next_due_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (sid, user["org_id"], automation_id, user["id"],
          name.strip() or f"{a['name']} — {cadence}", cadence, at_time,
          int(day_of_week or 0), int(day_of_month or 1), file.filename, text, 1, "idle",
          nxt.isoformat(timespec="seconds"), db.now()))
    db.audit(user["org_id"], user, "schedule.created", name or a["name"],
             f"{cadence} at {at_time}, {len(rows)} row(s)", auth.client_ip(request))
    return redirect("/schedules")


@app.post("/schedules/{sid}/toggle")
async def schedules_toggle(request: Request, sid: str):
    user = auth.require_user(request)
    s = db.q1("SELECT * FROM schedules WHERE id=? AND org_id=?", (sid, user["org_id"]))
    if not s:
        raise HTTPException(status_code=404, detail="Schedule not found")
    db.x("UPDATE schedules SET enabled=? WHERE id=?", (0 if s["enabled"] else 1, sid))
    if not s["enabled"]:
        scheduler.reschedule(sid)
    db.audit(user["org_id"], user, "schedule.toggled", s["name"],
             "paused" if s["enabled"] else "resumed", auth.client_ip(request))
    return redirect("/schedules")


@app.post("/schedules/{sid}/run")
async def schedules_run_now(request: Request, sid: str):
    user = auth.require_user(request)
    s = db.q1("SELECT * FROM schedules WHERE id=? AND org_id=?", (sid, user["org_id"]))
    if not s:
        raise HTTPException(status_code=404, detail="Schedule not found")
    auth.require_permission(user, s["automation_id"], "run")
    outcome = await scheduler.fire(s, manual=True)
    # Only follow through to a run when one actually started — otherwise the user
    # lands on last week's run wondering why nothing changed.
    if outcome.get("run_id") and "Nothing new" not in outcome["note"]:
        return redirect(f"/runs/{outcome['run_id']}")
    return redirect(f"/schedules?error={outcome['note']}")


@app.post("/schedules/{sid}/delete")
async def schedules_delete(request: Request, sid: str):
    user = auth.require_user(request)
    s = db.q1("SELECT * FROM schedules WHERE id=? AND org_id=?", (sid, user["org_id"]))
    if s:
        db.x("DELETE FROM schedule_keys WHERE schedule_id=?", (sid,))
        db.x("DELETE FROM schedules WHERE id=?", (sid,))
        db.audit(user["org_id"], user, "schedule.deleted", s["name"], "",
                 auth.client_ip(request))
    return redirect("/schedules")


@app.post("/schedules/{sid}/replace")
async def schedules_replace(request: Request, sid: str,
                            file: Optional[UploadFile] = File(None)):
    """Swap in a fresh export. Rows already entered stay remembered, so the next fire
    picks up only what the new file adds."""
    user = auth.require_user(request)
    s = db.q1("SELECT * FROM schedules WHERE id=? AND org_id=?", (sid, user["org_id"]))
    if not s or file is None or not file.filename:
        return redirect("/schedules")
    a = automation_or_404(user, s["automation_id"])
    text = (await file.read()).decode("utf-8-sig")
    try:
        runs.check_columns(a, runs.parse_csv(text))
    except ValueError as exc:
        return redirect(f"/schedules?error={exc}")
    db.x("UPDATE schedules SET payload=?, source_name=? WHERE id=?",
         (text, file.filename, sid))
    db.audit(user["org_id"], user, "schedule.data_replaced", s["name"], file.filename,
             auth.client_ip(request))
    return redirect("/schedules")


# ═══════════════════════════════ approvals ═══════════════════════════════════
# Separation of duties in practice: whoever runs a sensitive process cannot also
# release it (REQ-20 §5).

@app.get("/approvals", response_class=HTMLResponse)
async def approvals_page(request: Request, requested: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/approvals")
    rows = db.q(
        "SELECT ap.*, a.name AS automation_name, a.category, u.name AS requester"
        " FROM approvals ap JOIN automations a ON a.id = ap.automation_id"
        " JOIN users u ON u.id = ap.requested_by"
        " WHERE ap.org_id=? ORDER BY ap.created_at DESC LIMIT 60", (user["org_id"],))
    for r in rows:
        r["can_decide"] = (auth.permissions(user, r["automation_id"])["approve"]
                           and r["requested_by"] != user["id"])
    return render(request, "approvals.html", nav="approvals", items=rows,
                  requested=requested)


@app.post("/approvals/{approval_id}/decide")
async def approvals_decide(request: Request, approval_id: str,
                           decision: str = Form(""), note: str = Form("")):
    user = auth.require_user(request)
    ap = db.q1("SELECT * FROM approvals WHERE id=? AND org_id=?",
               (approval_id, user["org_id"]))
    if not ap:
        raise HTTPException(status_code=404, detail="That request no longer exists.")
    if ap["status"] != "pending":
        return redirect("/approvals")
    auth.require_permission(user, ap["automation_id"], "approve")
    if ap["requested_by"] == user["id"]:
        raise HTTPException(
            status_code=403,
            detail="You can't approve your own request — that's the point of the gate.")

    if decision != "approve":
        db.x("UPDATE approvals SET status='declined', decided_by=?, decided_at=?, note=?"
             " WHERE id=?", (user["id"], db.now(), note, approval_id))
        db.audit(user["org_id"], user, "approval.declined", ap["automation_id"], note,
                 auth.client_ip(request))
        return redirect("/approvals")

    a = automation_or_404(user, ap["automation_id"])
    requester = db.q1("SELECT * FROM users WHERE id=?", (ap["requested_by"],))
    try:
        # Runs under the REQUESTER, not the approver — the run history must show who
        # asked for the work, with the approver recorded separately in the audit log.
        run_id = await runs.start_batch(requester, a, ap["payload"], ap["source_name"],
                                        False)
    except (runs.BrowserNodeDown, ValueError) as exc:
        msg = getattr(exc, "message", str(exc))
        return redirect(f"/approvals?requested=error:{msg}")

    db.x("UPDATE approvals SET status='approved', decided_by=?, decided_at=?, note=?,"
         " run_id=? WHERE id=?", (user["id"], db.now(), note, run_id, approval_id))
    db.audit(user["org_id"], user, "approval.granted", a["name"],
             f"requested_by={requester['email']} rows={ap['rows_count']}",
             auth.client_ip(request))
    return redirect(f"/runs/{run_id}")


@app.post("/runs/{run_id}/rows/{row_key}/resolve")
async def resolve_row(request: Request, run_id: str, row_key: str,
                      outcome: str = Form("")):
    """Close out a needs-review row. Someone checked the target system by hand.

    'landed' and 'retry' are recorded distinctly because they mean opposite things
    to the record count, and guessing between them is what causes duplicates.
    """
    user = auth.require_user(request)
    run = db.q1("SELECT * FROM runs WHERE id=? AND org_id=?", (run_id, user["org_id"]))
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    auth.require_permission(user, run["automation_id"], "approve")

    if outcome == "landed":
        db.x("UPDATE run_rows SET status='submitted', resolution='verified_landed',"
             " error='Checked by hand — the record was already in the target system.'"
             " WHERE run_id=? AND row_key=?", (run_id, row_key))
    elif outcome == "retry":
        db.x("UPDATE run_rows SET status='failed', resolution='verified_absent',"
             " error='Checked by hand — not present, safe to retry.'"
             " WHERE run_id=? AND row_key=?", (run_id, row_key))
    else:
        return redirect(f"/runs/{run_id}")

    counts = db.q1("SELECT SUM(status='submitted') AS s, SUM(status='failed') AS f,"
                   " SUM(status='needs_review') AS n FROM run_rows WHERE run_id=?",
                   (run_id,)) or {}
    db.x("UPDATE runs SET submitted=?, failed=?, needs_review=? WHERE id=?",
         (counts.get("s") or 0, counts.get("f") or 0, counts.get("n") or 0, run_id))
    db.audit(user["org_id"], user, "row.resolved", f"{run_id}/{row_key}", outcome,
             auth.client_ip(request))
    return redirect(f"/runs/{run_id}")


@app.post("/automations/{automation_id}/settings")
async def automation_settings(request: Request, automation_id: str,
                              requires_approval: str = Form("off")):
    user = auth.require_user(request)
    automation_or_404(user, automation_id)
    auth.require_permission(user, automation_id, "author")
    db.x("UPDATE automations SET requires_approval=? WHERE id=?",
         (1 if requires_approval == "on" else 0, automation_id))
    db.audit(user["org_id"], user, "automation.settings_changed", automation_id,
             f"requires_approval={requires_approval == 'on'}", auth.client_ip(request))
    return redirect(f"/automations/{automation_id}?tab=about")


# ═══════════════════════════ assistant / recorder ════════════════════════════
# The flywheel (REQ-20 §2): a person does the job once, and it becomes a permanent
# automation anyone with access can run forever, with no AI in the loop.

@app.get("/assistant", response_class=HTMLResponse)
async def assistant(request: Request, tab: str = "chat"):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/assistant")
    unbuilt = db.q("SELECT id, name, category, target_system FROM automations"
                   " WHERE org_id=? AND recipe_id IS NULL ORDER BY category, name",
                   (user["org_id"],))
    drafts = db.q("SELECT * FROM drafts WHERE org_id=? ORDER BY created_at DESC",
                  (user["org_id"],))
    # Ask browser-node whether a model is actually configured rather than
    # hard-coding "Not configured". The page was claiming the assistant was off
    # while a provider was configured and working — a UI that lies about its own
    # state is worse than one that omits the feature.
    node = await runs.node_status()
    assistant_ready = bool((node.get("assistant") or {}).get("available"))
    assistant_model = (node.get("assistant") or {}).get("model", "")
    if tab == "chat":
        return render(request, "chat.html", nav="assistant",
                      assistant_ready=assistant_ready,
                      assistant_model=assistant_model)
    return render(request, "assistant.html", nav="assistant",
                  node=node, unbuilt=unbuilt, drafts=drafts,
                  tab="record",
                  assistant_ready=assistant_ready, assistant_model=assistant_model,
                  error=request.query_params.get("error", ""))


@app.post("/assistant/record")
async def assistant_record(request: Request, url: str = Form(""),
                           automation_id: str = Form("")):
    user = auth.require_user(request)
    if not url.strip():
        return redirect("/assistant?error=Enter+the+web+address+to+start+from")
    try:
        body = await runs._post("/recorder/start", json={"url": url.strip()})
    except runs.BrowserNodeDown as exc:
        return redirect(f"/assistant?error={exc.message}")
    if not body.get("recorder_id"):
        return redirect(f"/assistant?error={body.get('message', 'Could not start')}")
    db.audit(user["org_id"], user, "recording.started", url, "", auth.client_ip(request))
    return redirect(f"/assistant/recording/{body['recorder_id']}?a={automation_id}")


@app.get("/assistant/recording/{rec_id}", response_class=HTMLResponse)
async def assistant_recording(request: Request, rec_id: str, a: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin")
    return render(request, "recording.html", nav="assistant", rec_id=rec_id,
                  automation_id=a)


@app.get("/api/recording/{rec_id}/status")
async def api_recording_status(request: Request, rec_id: str):
    auth.require_user(request)
    try:
        return JSONResponse(await runs._get(f"/recorder/{rec_id}/status"))
    except runs.BrowserNodeDown as exc:
        return JSONResponse({"message": exc.message}, status_code=503)


@app.post("/assistant/recording/{rec_id}/stop")
async def assistant_stop(request: Request, rec_id: str, automation_id: str = Form("")):
    user = auth.require_user(request)
    try:
        proposal = await runs._post(f"/recorder/{rec_id}/stop")
    except runs.BrowserNodeDown as exc:
        return redirect(f"/assistant?error={exc.message}")
    if not proposal.get("recipe", {}).get("steps"):
        return redirect("/assistant?error=Nothing+was+recorded.+Try+again+and+fill+"
                        "the+form+in+the+window+that+opens.")

    draft_id = db.uid("dft")
    proposal["automation_id"] = automation_id
    db.x("INSERT INTO drafts (id, org_id, user_id, payload, created_at)"
         " VALUES (?,?,?,?,?)",
         (draft_id, user["org_id"], user["id"], json.dumps(proposal), db.now()))
    return redirect(f"/assistant/review/{draft_id}")


@app.post("/assistant/recording/{rec_id}/cancel")
async def assistant_cancel(request: Request, rec_id: str):
    auth.require_user(request)
    try:
        await runs._post(f"/recorder/{rec_id}/cancel")
    except runs.BrowserNodeDown:
        pass
    return redirect("/assistant")


@app.get("/assistant/review/{draft_id}", response_class=HTMLResponse)
async def assistant_review(request: Request, draft_id: str, error: str = ""):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin")
    draft = db.q1("SELECT * FROM drafts WHERE id=? AND org_id=?",
                  (draft_id, user["org_id"]))
    if not draft:
        raise HTTPException(status_code=404, detail="That draft is no longer available.")
    payload = json.loads(draft["payload"])
    prefill = db.q1("SELECT * FROM automations WHERE id=?",
                    (payload.get("automation_id"),)) if payload.get("automation_id") else None
    return render(request, "review.html", nav="assistant", draft_id=draft_id,
                  p=payload, categories=db.CATEGORIES, prefill=prefill, error=error,
                  recipe_yaml=versions.to_yaml(payload.get("recipe", {})))


@app.get("/assistant/review/{draft_id}/recipe.yaml")
async def assistant_draft_yaml(request: Request, draft_id: str):
    """The recorder's output, before it is published.

    A recording is a first draft. Handing it over as YAML at this point is what
    turns "the recorder got it nearly right" from a dead end into a starting
    point — fix the file, upload it, publish that instead.
    """
    user = auth.require_user(request)
    draft = db.q1("SELECT * FROM drafts WHERE id=? AND org_id=?",
                  (draft_id, user["org_id"]))
    if not draft:
        raise HTTPException(status_code=404, detail="That draft is no longer available.")
    payload = json.loads(draft["payload"])
    return Response(
        content=versions.to_yaml(payload.get("recipe", {})),
        media_type="application/x-yaml",
        headers={"Content-Disposition": 'attachment; filename="recorded-draft.yaml"'})


@app.post("/assistant/review/{draft_id}/publish")
async def assistant_publish(request: Request, draft_id: str):
    user = auth.require_user(request)
    draft = db.q1("SELECT * FROM drafts WHERE id=? AND org_id=?",
                  (draft_id, user["org_id"]))
    if not draft:
        raise HTTPException(status_code=404, detail="That draft is no longer available.")
    payload = json.loads(draft["payload"])
    form = await request.form()

    name = (form.get("name") or "").strip()
    if not name:
        return redirect(f"/assistant/review/{draft_id}?error=Give+the+automation+a+name")

    recipe = payload["recipe"]
    # Inputs may have been renamed in review; rewrite the placeholders to match so a
    # rename can't silently produce a recipe referring to an input that no longer exists.
    rename: Dict[str, str] = {}
    for i, field in enumerate(recipe.get("inputs", [])):
        new_name = (form.get(f"input_name_{i}") or field["name"]).strip()
        new_name = re.sub(r"[^a-z0-9_]+", "_", new_name.lower()).strip("_") or field["name"]
        rename[field["name"]] = new_name
        field["name"] = new_name
        field["label"] = (form.get(f"input_label_{i}") or field.get("label") or
                          new_name.replace("_", " ").title()).strip()

    def rewrite(value: Any) -> Any:
        if isinstance(value, str):
            for old, new in rename.items():
                value = value.replace("{%s}" % old, "{%s}" % new)
        return value

    for step in recipe.get("steps", []):
        for verb, spec in list(step.items()):
            if isinstance(spec, dict):
                step[verb] = {k: rewrite(v) for k, v in spec.items()}
    if recipe.get("inputs"):
        recipe["key"] = recipe["inputs"][0]["name"]

    try:
        saved = await runs._post("/recipes", json={
            "recipe": recipe,
            "id": name,
            "description": (form.get("summary") or name).strip(),
            "submit_index": int(form.get("submit_index", recipe.get("_submit_index") or 0)),
            "overwrite": True,
        })
    except runs.BrowserNodeDown as exc:
        return redirect(f"/assistant/review/{draft_id}?error={exc.message}")
    if not saved.get("recipe_id"):
        return redirect(f"/assistant/review/{draft_id}?error="
                        f"{saved.get('message', 'Could not save')}")

    inputs_json = json.dumps(recipe.get("inputs", []))
    existing = db.q1("SELECT * FROM automations WHERE id=?",
                     (payload.get("automation_id"),)) if payload.get("automation_id") else None

    if existing:
        # Publishing over an unbuilt catalogue entry bumps the version rather than
        # mutating history (REQ-20 §5).
        db.x("UPDATE automations SET name=?, summary=?, category=?, target_system=?,"
             " recipe_id=?, inputs_json=?, minutes_saved=?, state='published',"
             " version=version+1 WHERE id=?",
             (name, (form.get("summary") or "").strip(),
              form.get("category") or existing["category"],
              (form.get("target_system") or existing["target_system"]).strip(),
              saved["recipe_id"], inputs_json,
              int(form.get("minutes_saved") or existing["minutes_saved"]),
              existing["id"]))
        automation_id = existing["id"]
    else:
        automation_id = db.uid("aut")
        db.x("INSERT INTO automations (id, org_id, name, summary, description, type,"
             " category, target_system, recipe_id, inputs_json, minutes_saved, version,"
             " state, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (automation_id, user["org_id"], name, (form.get("summary") or "").strip(),
              "", "deterministic", form.get("category") or "Finance",
              (form.get("target_system") or "").strip(), saved["recipe_id"], inputs_json,
              int(form.get("minutes_saved") or 3), 1, "published", user["id"], db.now()))

    # Capture what was published, before anything else can overwrite it. The
    # catalogue row only ever holds the current shape; this is the copy that makes
    # a run from six months ago explainable.
    upload = form.get("sample_file")
    if upload is not None and getattr(upload, "filename", ""):
        body = (await upload.read()).decode("utf-8", errors="replace").strip()
        if body:
            db.x("UPDATE automations SET sample_csv=? WHERE id=?", (body, automation_id))

    published = db.q1("SELECT * FROM automations WHERE id=?", (automation_id,))
    versions.record(published, recipe, source="recording",
                    note=(form.get("summary") or "").strip(), user=user)

    db.x("DELETE FROM drafts WHERE id=?", (draft_id,))
    db.audit(user["org_id"], user, "automation.published", name,
             f"recipe={saved['recipe_id']} v{published['version']} "
             f"steps={saved.get('steps')}",
             auth.client_ip(request))
    return redirect(f"/automations/{automation_id}")


@app.get("/automations/{aid}/versions/{version}/recipe.yaml")
async def automation_version_yaml(request: Request, aid: str, version: int):
    """Download the exact recipe a given version ran.

    Two jobs. For a reviewer it answers "what did this actually do?" without
    reading the database. For an author it is the starting point of the next
    version: download, improve, upload — which is the loop that lets a recorded
    automation be hand-tuned by someone who never used the recorder.
    """
    user = auth.require_user(request)
    row = versions.get(aid, version)
    if not row or row["org_id"] != user["org_id"]:
        raise HTTPException(status_code=404, detail="No such version.")
    automation = db.q1("SELECT name FROM automations WHERE id=?", (aid,))
    stem = re.sub(r"[^a-z0-9]+", "-",
                  (automation or {}).get("name", "automation").lower()).strip("-")
    return Response(
        content=row["recipe_yaml"],
        media_type="application/x-yaml",
        headers={"Content-Disposition":
                 f'attachment; filename="{stem}-v{version}.yaml"'})


@app.get("/automations/{aid}/sample.csv")
async def automation_sample_csv(request: Request, aid: str):
    """A ready-to-fill CSV with exactly the columns this automation needs.

    Generated from the automation's own declared inputs rather than kept as a
    file somebody has to remember to update — so it is correct for every
    automation in the catalogue, including ones published five minutes ago, and
    it cannot drift out of step with the recipe.

    Getting the columns wrong is the single most common reason a first batch run
    fails, and it is entirely avoidable.
    """
    user = auth.require_user(request)
    a = automation_or_404(user, aid)

    stored = (a.get("sample_csv") or "").strip()
    if stored:
        stem = re.sub(r"[^a-z0-9]+", "-", a["name"].lower()).strip("-")
        return Response(
            content=stored, media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{stem}-sample.csv"'})

    fields = json.loads(a["inputs_json"] or "[]")
    if not fields:
        raise HTTPException(status_code=400,
                            detail="This automation has no inputs yet — record or "
                                   "upload it first.")

    def vary(value: str, name: str, row: int) -> str:
        """Make row 2's identifier different from row 1's.

        The first column identifies the record, so two rows carrying the same
        value there is not a sample — it is a duplicate. Uploading it would trip
        the very guard the product is built around and teach the user exactly the
        wrong lesson on their first try. Trailing digits are incremented where
        there are any; otherwise the row number is appended.
        """
        if row == 0:
            return value
        match = re.search(r"(\d+)$", value)
        if match:
            width = len(match.group(1))
            return value[:match.start(1)] + str(int(match.group(1)) + row).zfill(width)
        return f"{value}-{row + 1}" if value else f"{name}-{row + 1}"

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([f["name"] for f in fields])
    key = fields[0]["name"]
    # Two example rows: one row alone reads as "this is the data", two read as
    # "this is the shape, add your own". Only the identifying column varies —
    # the same customer and currency across rows is perfectly realistic.
    for row in range(2):
        writer.writerow([
            vary(str(f.get("example", "")) or f["name"], f["name"], row)
            if f["name"] == key else (str(f.get("example", "")) or f["name"])
            for f in fields])

    stem = re.sub(r"[^a-z0-9]+", "-", a["name"].lower()).strip("-")
    return Response(
        content=out.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{stem}-sample.csv"'})


@app.get("/automations/{aid}/clone", response_class=HTMLResponse)
async def automation_clone(request: Request, aid: str, error: str = ""):
    """Edit a copy of this recipe in the browser and publish it as a new automation.

    The point is that a recipe can be shared and then adapted. One team's "create
    invoice" is another team's "create invoice, but the reference has a branch
    prefix" — and forcing that person to download a file, find a YAML editor and
    upload it again is how a shared library stops being used.

    It publishes a NEW automation rather than editing this one in place, so the
    original keeps working and nobody silently changes a process other people run.
    """
    user = signed_in_or_redirect(request)
    if not user:
        return redirect(f"/signin?next=/automations/{aid}/clone")
    a = automation_or_404(user, aid)
    auth.require_permission(user, aid, "author")
    if not a.get("recipe_id"):
        raise HTTPException(status_code=400, detail="Nothing to clone — this one has "
                                                    "no recipe yet.")
    try:
        body = await runs._get(f"/api/recipes/{a['recipe_id']}")
    except runs.BrowserNodeDown as exc:
        return redirect(f"/automations/{aid}?error={quote(exc.message)}")
    recipe = body.get("recipe") or {}
    recipe["id"] = f"{recipe.get('id', 'recipe')}_copy"
    recipe["name"] = f"{a['name']} (copy)"
    return render(request, "clone.html", nav="catalog", a=a,
                  recipe_yaml=versions.to_yaml(recipe), error=error)


@app.get("/automations/{aid}/versions", response_class=HTMLResponse)
async def automation_versions_page(request: Request, aid: str):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect(f"/signin?next=/automations/{aid}/versions")
    automation = db.q1("SELECT * FROM automations WHERE id=? AND org_id=?",
                       (aid, user["org_id"]))
    if not automation:
        raise HTTPException(status_code=404, detail="No such automation.")
    history = versions.history(aid)
    # A seeded automation arrives with a recipe but no version record — it was
    # never published through the flow that writes one. Left alone the history
    # page reads as "this has no recipe", which is worse than wrong: it is the
    # one screen whose entire job is to prove otherwise. Backfill it from the
    # recipe that is actually installed, marked `seed` so nobody mistakes it for
    # something a person published.
    if not history and automation.get("recipe_id"):
        try:
            body = await runs._get(f"/api/recipes/{automation['recipe_id']}")
            if body.get("ok") and body.get("recipe"):
                versions.record(automation, body["recipe"], source="seed",
                                note="Recorded from the installed recipe",
                                user=None)
                history = versions.history(aid)
        except Exception:                                      # noqa: BLE001
            pass                                               # node down — show what we have

    return render(request, "versions.html", nav="automations", a=automation,
                  history=history,
                  can_author=auth.permissions(user, aid).get("author", False))


@app.post("/automations/{aid}/retire")
async def automation_retire(request: Request, aid: str, reason: str = Form("")):
    user = auth.require_user(request)
    auth.require_permission(user, aid, "author")
    automation = db.q1("SELECT * FROM automations WHERE id=? AND org_id=?",
                       (aid, user["org_id"]))
    if not automation:
        raise HTTPException(status_code=404, detail="No such automation.")
    versions.retire(automation, user, reason)
    return redirect(f"/automations/{aid}")


@app.post("/automations/{aid}/restore")
async def automation_restore(request: Request, aid: str):
    user = auth.require_user(request)
    auth.require_permission(user, aid, "author")
    automation = db.q1("SELECT * FROM automations WHERE id=? AND org_id=?",
                       (aid, user["org_id"]))
    if not automation:
        raise HTTPException(status_code=404, detail="No such automation.")
    versions.unretire(automation, user)
    return redirect(f"/automations/{aid}")


@app.post("/assistant/chat")
async def assistant_chat(request: Request, goal: str = Form(""),
                         url: str = Form(""), practice: str = Form("off")):
    """Start a free-flow task and hand back its id so the page can watch it.

    Deliberately gated on `author`, not `run`. An open-ended agent pointed at a
    browser that is signed in to your finance system is a different thing from
    running a reviewed recipe, and it should not be handed to everyone who can
    press Start on a known automation.
    """
    user = auth.require_user(request)
    if not (auth.is_admin(user) or db.q1(
            "SELECT 1 FROM grants WHERE user_id=? AND can_author=1 LIMIT 1",
            (user["id"],))):
        raise HTTPException(
            status_code=403,
            detail="Free-flow tasks need the 'author' permission. Ask an admin.")

    goal, url = goal.strip(), url.strip()
    if not goal or not url:
        return redirect("/assistant?tab=chat&error=" + quote(
            "Say what you want done, and which page to start from."))

    try:
        body = await runs._post("/api/assist", json={"goal": goal, "url": url})
    except runs.BrowserNodeDown as exc:
        return redirect(f"/assistant?tab=chat&error={quote(exc.message)}")
    if not body.get("assist_id"):
        return redirect("/assistant?tab=chat&error=" + quote(
            body.get("message", "Could not start.")[:200]))

    db.audit(user["org_id"], user, "assistant.task", goal[:120], f"from {url}",
             auth.client_ip(request))
    return redirect(f"/assistant/task/{body['assist_id']}")


def _may_author(user: Dict[str, Any]) -> bool:
    """Free-flow needs `author` somewhere, not merely `run`.

    An open-ended agent pointed at a browser signed in to a finance system is a
    different thing from running a reviewed recipe.
    """
    return bool(auth.is_admin(user) or db.q1(
        "SELECT 1 FROM grants WHERE user_id=? AND can_author=1 LIMIT 1",
        (user["id"],)))


@app.post("/api/chat")
async def chat_open(request: Request):
    user = auth.require_user(request)
    if not _may_author(user):
        raise HTTPException(status_code=403,
                            detail="Free-flow chat needs the 'author' permission.")
    body = await request.json()
    # Hand over the systems this org actually works with, so "log into Acme" can
    # resolve from our own data instead of the model's recollection of what a
    # company's web address might be.
    known = [
        {"name": a["name"], "url": a.get("entry_url") or "",
         "site": (a.get("target_system") or "").lower()}
        for a in db.q("SELECT name, target_system FROM automations WHERE org_id=?"
                      " AND state != 'retired'", (user["org_id"],))
    ]
    try:
        out = await runs._post("/api/chat", json={
            "url": (body.get("url") or "").strip(), "known": known})
    except runs.BrowserNodeDown as exc:
        return JSONResponse({"ok": False, "message": exc.message}, status_code=503)
    # The instruction text itself is NEVER written here — see conversation.py.
    db.audit(user["org_id"], user, "assistant.chat.opened", body.get("url", "")[:120],
             "", auth.client_ip(request))
    return JSONResponse(out)


@app.post("/api/chat/{chat_id}/say")
async def chat_send(request: Request, chat_id: str):
    user = auth.require_user(request)
    if not _may_author(user):
        raise HTTPException(status_code=403, detail="Not permitted.")
    body = await request.json()
    try:
        # A turn is up to twelve steps, each one a model call plus a browser
        # action, so it can run for minutes. The default 60s proxy timeout gave
        # up on turns that were working perfectly: browser-node finished the job
        # and wrote the answer into the session, while the person watching got
        # "Can't reach your Data Entry Browser" and no reply. The evidence was a
        # run of 200s on the poll endpoint followed by a single 503 on /say.
        return JSONResponse(await runs._post(f"/api/chat/{chat_id}/say",
                                             json={"message": body.get("message", "")},
                                             timeout=300.0))
    except runs.BrowserNodeDown as exc:
        return JSONResponse({"ok": False, "message": exc.message}, status_code=503)


@app.get("/api/chat/{chat_id}")
async def chat_peek(request: Request, chat_id: str):
    """Where the conversation is right now, mid-turn.

    A message can take a minute. Without this the panel beside the conversation
    only refreshes when the whole turn finishes, so the person watches a still
    picture of a page that has already moved on.
    """
    auth.require_user(request)
    try:
        return JSONResponse(await runs._get(f"/api/chat/{chat_id}"))
    except runs.BrowserNodeDown as exc:
        return JSONResponse({"ok": False, "message": exc.message}, status_code=503)


@app.post("/api/chat/{chat_id}/close")
async def chat_shut(request: Request, chat_id: str):
    auth.require_user(request)
    try:
        return JSONResponse(await runs._post(f"/api/chat/{chat_id}/close", json={}))
    except runs.BrowserNodeDown as exc:
        return JSONResponse({"ok": False, "message": exc.message}, status_code=503)


@app.get("/assistant/task/{assist_id}", response_class=HTMLResponse)
async def assistant_task(request: Request, assist_id: str):
    user = signed_in_or_redirect(request)
    if not user:
        return redirect("/signin?next=/assistant")
    return render(request, "task.html", nav="assistant", assist_id=assist_id)


@app.get("/api/assist/{assist_id}")
async def assistant_task_status(request: Request, assist_id: str):
    """Proxy the transcript so the page never talks to browser-node directly."""
    auth.require_user(request)
    try:
        return JSONResponse(await runs._get(f"/api/assist/{assist_id}"))
    except runs.BrowserNodeDown as exc:
        return JSONResponse({"status": "error", "message": exc.message,
                             "steps": []}, status_code=503)


@app.post("/assistant/upload")
async def assistant_upload(request: Request, file: UploadFile = File(None),
                           pasted: str = Form(""), automation_id: str = Form(""),
                           sample_file: UploadFile = File(None)):
    """Publish a recipe written by hand, instead of recording one.

    Recording suits somebody who knows the target system but not YAML. This is the
    other half of the same door: a developer who already knows exactly what the
    steps are should not have to perform them by hand in a browser to get them
    into the catalogue.

    Both routes converge on the identical artefact and the identical validation —
    an uploaded recipe is checked by the SAME rules the runner enforces, so a
    missing submit step or a key that isn't in the data is rejected here, at the
    moment somebody can fix it, rather than half way through row 47.
    """
    user = auth.require_user(request)
    raw = (pasted or "").strip()
    if file is not None and getattr(file, "filename", ""):
        raw = (await file.read()).decode("utf-8", errors="replace").strip()
    if not raw:
        return redirect("/assistant?error=Choose+a+YAML+file+or+paste+one+in")

    try:
        recipe = versions.from_yaml(raw)
    except ValueError as exc:
        return redirect(f"/assistant?error={quote(str(exc)[:180])}")

    name = (recipe.get("name") or recipe.get("id") or "").replace("_", " ").strip()
    if not name:
        return redirect("/assistant?error=" + quote(
            "The recipe needs an 'id' so it can be named."))

    # The submit step must be DECLARED, never guessed. Defaulting to step 0 here
    # would quietly mark the opening `goto` as the moment of submission: a practice
    # run would stop before doing anything, and a real run would report a record as
    # entered the instant it navigated. If the author has not said which step
    # commits the record, that is a question for them, not something to assume.
    submit_index = next((i for i, st in enumerate(recipe.get("steps", []))
                         if isinstance(st, dict) and st.get("submit")), None)
    if submit_index is None:
        return redirect("/assistant?error=" + quote(
            "Mark the step that submits the record with 'submit: true'. Without it "
            "a practice run has nowhere to stop, and a real run would report success "
            "before anything was saved."))

    # browser-node owns the rest of recipe validation. Asking it, rather than
    # re-implementing the rules here, is what stops the two drifting apart.
    try:
        saved = await runs._post("/recipes", json={
            # Use the recipe's OWN id, not its display name. Sending the name made
            # browser-node slugify it into a second file — "Book a Delivery Pick-up"
            # became book_a_delivery_pick_up.yaml alongside the author's
            # book_delivery_pickup.yaml — so every upload silently duplicated the
            # recipe and the catalogue pointed at the copy, not the original.
            "recipe": recipe, "id": recipe.get("id") or name,
            "description": (recipe.get("description") or name),
            "submit_index": submit_index,
            "overwrite": True,
        })
    except runs.BrowserNodeDown as exc:
        return redirect(f"/assistant?error={quote(exc.message)}")
    if not saved.get("recipe_id"):
        return redirect("/assistant?error=" + quote(
            saved.get("message", "That recipe was rejected.")[:220]))

    # A catalogue card shows the summary; the About tab shows the whole thing.
    # Chopping the description at a fixed character count cut a word in half on
    # the card — "and that dialo" — which looks like a broken product on the one
    # screen a new user reads first.
    full = (recipe.get("description") or "").strip()
    summary = full.split(". ")[0].strip()
    if len(summary) > 150:
        summary = summary[:150].rsplit(" ", 1)[0]
    if summary and not summary.endswith((".", "!", "?")):
        summary += "."

    # A sample the author supplies beats one we invent — but only if its columns
    # actually match, otherwise we hand every new user a file guaranteed to fail.
    sample = ""
    if sample_file is not None and getattr(sample_file, "filename", ""):
        sample = (await sample_file.read()).decode("utf-8", errors="replace").strip()
    if sample:
        wanted = [f["name"] for f in recipe.get("inputs", [])]
        header = [h.strip() for h in sample.splitlines()[0].split(",")] if sample else []
        missing = [w for w in wanted if w not in header]
        if missing:
            return redirect("/assistant?error=" + quote(
                f"The sample file is missing these columns: {', '.join(missing)}. "
                f"It has to match the recipe or it will fail for everyone who "
                f"downloads it."))

    inputs_json = json.dumps(recipe.get("inputs", []))
    existing = db.q1("SELECT * FROM automations WHERE id=? AND org_id=?",
                     (automation_id, user["org_id"])) if automation_id else None
    if existing:
        db.x("UPDATE automations SET recipe_id=?, inputs_json=?, state='published',"
             " summary=?, description=?, sample_csv=?, version=version+1 WHERE id=?",
             (saved["recipe_id"], inputs_json, summary or existing["summary"],
              full, sample or existing.get("sample_csv", ""), existing["id"]))
        aid = existing["id"]
    else:
        aid = db.uid("aut")
        db.x("INSERT INTO automations (id, org_id, name, summary, description, type,"
             " category, target_system, recipe_id, inputs_json, minutes_saved, version,"
             " state, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (aid, user["org_id"], name, summary, full,
              "deterministic", recipe.get("category") or "Finance",
              recipe.get("target_system") or "", saved["recipe_id"], inputs_json,
              int(recipe.get("minutes_saved") or 3), 1, "published", user["id"], db.now()))
        if sample:
            db.x("UPDATE automations SET sample_csv=? WHERE id=?", (sample, aid))

    published = db.q1("SELECT * FROM automations WHERE id=?", (aid,))
    versions.record(published, recipe, source="yaml_upload",
                    note="Uploaded as YAML", user=user)
    db.audit(user["org_id"], user, "automation.published", name,
             f"source=yaml_upload recipe={saved['recipe_id']} "
             f"v{published['version']}", auth.client_ip(request))
    return redirect(f"/automations/{aid}")


@app.post("/assistant/drafts/{draft_id}/delete")
async def assistant_delete_draft(request: Request, draft_id: str):
    user = auth.require_user(request)
    db.x("DELETE FROM drafts WHERE id=? AND org_id=?", (draft_id, user["org_id"]))
    return redirect("/assistant")


@app.get("/health")
async def health():
    return {"status": "ok", "product": PRODUCT_NAME}


# ─────────────────────────────── error handling ───────────────────────────────

@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 401:
        return redirect(f"/signin?next={request.url.path}")
    return templates.TemplateResponse(
        request, "error.html",
        {"user": auth.user_for_request(request), "is_admin": False, "nav": "",
         "code": exc.status_code, "detail": exc.detail},
        status_code=exc.status_code)

"""
Acme Billing — a deliberately awkward fake SaaS app, for demoing REQ-19 Set A recipes.

Runs standalone:  ../.venv/bin/python -m uvicorn app:app --port 8900

Deliberate obstacles (each mirrors something real SaaS apps do):
  1. Cookie consent banner overlaying the page on first visit
  2. Session-cookie login  (demonstrates the Option B "user is already logged in" thesis)
  3. A customer lookup that only works through an in-page MODAL (search + click a row)
  4. A native confirm() dialog on Save — blocks the page until answered
  5. Small, low-contrast text and tightly packed fields
  6. Server-side validation: duplicate invoice_ref is rejected (drives idempotency testing)
  7. A ~400ms artificial delay on save, so waits/timeouts actually matter
"""
from __future__ import annotations

import asyncio
import secrets
from datetime import datetime
from typing import Dict, List, Optional

from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

app = FastAPI(title="Acme Billing (demo)")

DEMO_USER = "demo"
DEMO_PASS = "demo123"

# In-memory stores — this is a demo, not a database.
_sessions: Dict[str, str] = {}
_records: List[dict] = []

CUSTOMERS = [
    {"id": "CUS-1001", "name": "Northwind Trading Ltd",     "region": "EMEA"},
    {"id": "CUS-1002", "name": "Contoso Manufacturing Inc", "region": "AMER"},
    {"id": "CUS-1003", "name": "Fabrikam Logistics GmbH",   "region": "EMEA"},
    {"id": "CUS-1004", "name": "Tailspin Aerospace Co",     "region": "AMER"},
    {"id": "CUS-1005", "name": "Litware Financial KK",      "region": "APAC"},
]


def _authed(request: Request) -> bool:
    tok = request.cookies.get("acme_session")
    return bool(tok and tok in _sessions)


# ─────────────────────────────── shared chrome ────────────────────────────────

STYLE = """
<style>
  * { box-sizing: border-box; }
  body { font-family: -apple-system, "Segoe UI", Roboto, sans-serif; font-size: 12px;
         color: #3a3f47; background: #eef1f5; margin: 0; }
  .topbar { background: #1f2937; color: #d1d5db; padding: 9px 16px; font-size: 12px;
            display: flex; justify-content: space-between; align-items: center; }
  .topbar b { color: #fff; letter-spacing: .3px; }
  .wrap { max-width: 720px; margin: 22px auto; background: #fff; border: 1px solid #d6dbe1;
          border-radius: 4px; padding: 20px 24px 26px; }
  h1 { font-size: 15px; margin: 0 0 3px; color: #111827; }
  .sub { font-size: 10.5px; color: #8b929c; margin-bottom: 18px; }
  label { display: block; font-size: 10.5px; color: #6b7280; margin: 11px 0 3px;
          text-transform: uppercase; letter-spacing: .4px; }
  input, select { width: 100%; padding: 6px 8px; font-size: 12px; border: 1px solid #cbd2d9;
                  border-radius: 3px; background: #fff; color: #1f2937; }
  input:focus, select:focus { outline: 2px solid #93c5fd; outline-offset: -1px; }
  .row { display: flex; gap: 12px; }
  .row > div { flex: 1; }
  .btn { padding: 7px 15px; font-size: 12px; border-radius: 3px; border: 1px solid transparent;
         cursor: pointer; }
  .btn-primary { background: #2563eb; color: #fff; }
  .btn-ghost { background: #fff; border-color: #cbd2d9; color: #374151; }
  .actions { margin-top: 22px; display: flex; gap: 8px; }
  .hint { font-size: 10px; color: #9aa1ab; margin-top: 3px; }
  .err { background: #fef2f2; border: 1px solid #fecaca; color: #b91c1c; padding: 8px 10px;
         border-radius: 3px; font-size: 11px; margin-bottom: 14px; }
  table { width: 100%; border-collapse: collapse; font-size: 11px; }
  th { text-align: left; color: #6b7280; font-weight: 600; font-size: 10px;
       text-transform: uppercase; border-bottom: 1px solid #e5e7eb; padding: 6px 8px; }
  td { padding: 6px 8px; border-bottom: 1px solid #f1f3f5; }

  /* cookie banner — overlays and intercepts clicks until dismissed */
  #cookie-banner { position: fixed; bottom: 0; left: 0; right: 0; background: #111827;
                   color: #e5e7eb; padding: 13px 18px; font-size: 11px; display: none;
                   justify-content: space-between; align-items: center; z-index: 9000; }
  /* modal */
  #cust-modal { position: fixed; inset: 0; background: rgba(17,24,39,.45); display: none;
                align-items: center; justify-content: center; z-index: 9500; }
  #cust-modal .panel { background: #fff; width: 430px; border-radius: 4px; padding: 16px 18px; }
  #cust-modal h3 { font-size: 13px; margin: 0 0 10px; }
  #cust-results tr { cursor: pointer; }
  #cust-results tr:hover { background: #eff6ff; }
  .toast { position: fixed; top: 14px; right: 14px; background: #065f46; color: #fff;
           padding: 9px 14px; border-radius: 3px; font-size: 11.5px; display: none; z-index: 9800; }
</style>
"""

COOKIE_BANNER = """
<div id="cookie-banner">
  <span>We use cookies to make Acme Billing work. Manage preferences at any time.</span>
  <span>
    <button class="btn btn-ghost" id="cookie-reject">Reject non-essential</button>
    <button class="btn btn-primary" id="cookie-accept">Accept all cookies</button>
  </span>
</div>
<script>
  (function () {
    if (!localStorage.getItem('acme_cookie_choice')) {
      document.getElementById('cookie-banner').style.display = 'flex';
    }
    function choose(v) {
      localStorage.setItem('acme_cookie_choice', v);
      document.getElementById('cookie-banner').style.display = 'none';
    }
    document.getElementById('cookie-accept').onclick = () => choose('all');
    document.getElementById('cookie-reject').onclick = () => choose('essential');
  })();
</script>
"""


def _page(body: str, title: str = "Acme Billing") -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8">
<title>{title}</title>{STYLE}</head><body>
<div class="topbar"><b>ACME BILLING</b><span>demo@acme.example</span></div>
{body}
{COOKIE_BANNER}
</body></html>""")


# ──────────────────────────────────── auth ────────────────────────────────────

@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, error: str = ""):
    err = f'<div class="err">{error}</div>' if error else ""
    return _page(f"""
<div class="wrap" style="max-width:340px">
  <h1>Sign in</h1>
  <div class="sub">Acme Billing &middot; demo environment</div>
  {err}
  <form method="post" action="/login">
    <label for="username">Username</label>
    <input id="username" name="username" autocomplete="username">
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password">
    <div class="actions"><button class="btn btn-primary" type="submit">Sign in</button></div>
    <div class="hint">demo / demo123</div>
  </form>
</div>""", "Sign in — Acme Billing")


@app.post("/login")
async def login(username: str = Form(""), password: str = Form("")):
    if username == DEMO_USER and password == DEMO_PASS:
        tok = secrets.token_hex(16)
        _sessions[tok] = username
        resp = RedirectResponse("/invoices", status_code=303)
        # long-lived on purpose: mirrors "the user logged in this morning"
        resp.set_cookie("acme_session", tok, max_age=60 * 60 * 24 * 30, httponly=True)
        return resp
    return RedirectResponse("/login?error=Invalid+credentials", status_code=303)


@app.get("/logout")
async def logout(request: Request):
    tok = request.cookies.get("acme_session")
    _sessions.pop(tok or "", None)
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("acme_session")
    return resp


# ──────────────────────────────── invoice form ────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def root():
    return RedirectResponse("/invoices", status_code=303)


@app.get("/invoices", response_class=HTMLResponse)
async def invoice_list(request: Request):
    if not _authed(request):
        return RedirectResponse("/login", status_code=303)
    rows = "".join(
        f"<tr><td>{r['invoice_ref']}</td><td>{r['customer_id']}</td>"
        f"<td>{r['customer_name']}</td><td>{r['currency']} {r['amount']}</td>"
        f"<td>{r['due_date']}</td><td>{r['created_at']}</td></tr>"
        for r in reversed(_records)
    ) or '<tr><td colspan="6" style="color:#9aa1ab">No invoices yet.</td></tr>'
    return _page(f"""
<div class="wrap">
  <h1>Invoices</h1>
  <div class="sub">{len(_records)} record(s) &middot;
     <a href="/invoices/new">Create invoice</a></div>
  <table>
    <thead><tr><th>Ref</th><th>Customer</th><th>Name</th><th>Amount</th>
               <th>Due</th><th>Created</th></tr></thead>
    <tbody data-testid="records-body">{rows}</tbody>
  </table>
</div>""", "Invoices — Acme Billing")


@app.get("/invoices/new", response_class=HTMLResponse)
async def invoice_new(request: Request):
    if not _authed(request):
        return RedirectResponse("/login", status_code=303)
    return _page("""
<div class="wrap">
  <h1>Create invoice</h1>
  <div class="sub">All fields required. Customer must be chosen via lookup.</div>
  <div class="err" id="form-error" style="display:none"></div>

  <form id="invoice-form" data-testid="invoice-form" autocomplete="off">
    <label for="invoice_ref">Invoice reference</label>
    <input id="invoice_ref" name="invoice_ref" placeholder="INV-0000">
    <div class="hint">Must be unique. Rejected if it already exists.</div>

    <label>Customer</label>
    <div class="row">
      <div><input id="customer_id" name="customer_id" readonly placeholder="none selected"
                  data-testid="customer-id"></div>
      <div style="flex:0 0 110px">
        <button type="button" class="btn btn-ghost" id="find-customer"
                data-testid="find-customer" style="width:100%">Find&hellip;</button>
      </div>
    </div>
    <div class="hint" id="customer-name-hint">&nbsp;</div>

    <div class="row">
      <div>
        <label for="amount">Amount</label>
        <input id="amount" name="amount" inputmode="decimal" placeholder="0.00">
      </div>
      <div>
        <label for="currency">Currency</label>
        <select id="currency" name="currency">
          <option value="">Select&hellip;</option>
          <option value="USD">USD — US Dollar</option>
          <option value="EUR">EUR — Euro</option>
          <option value="GBP">GBP — Pound Sterling</option>
          <option value="JPY">JPY — Japanese Yen</option>
        </select>
      </div>
      <div>
        <label for="due_date">Due date</label>
        <input id="due_date" name="due_date" placeholder="YYYY-MM-DD">
      </div>
    </div>

    <div class="actions">
      <button class="btn btn-primary" id="save-invoice" data-testid="save-invoice"
              type="button">Save invoice</button>
      <a class="btn btn-ghost" href="/invoices" style="text-decoration:none">Cancel</a>
    </div>
  </form>
</div>

<div id="cust-modal" data-testid="customer-modal">
  <div class="panel">
    <h3>Customer lookup</h3>
    <input id="cust-search" data-testid="customer-search" placeholder="Search by name or id&hellip;">
    <table style="margin-top:10px">
      <thead><tr><th>ID</th><th>Name</th><th>Region</th></tr></thead>
      <tbody id="cust-results" data-testid="customer-results"></tbody>
    </table>
    <div class="actions"><button class="btn btn-ghost" id="cust-cancel" type="button">Cancel</button></div>
  </div>
</div>

<div class="toast" id="toast" data-testid="toast"></div>

<script>
const CUSTOMERS = __CUSTOMERS__;
let chosen = null;

const modal = document.getElementById('cust-modal');
document.getElementById('find-customer').onclick = () => {
  modal.style.display = 'flex';
  document.getElementById('cust-search').value = '';
  render('');
  document.getElementById('cust-search').focus();
};
document.getElementById('cust-cancel').onclick = () => modal.style.display = 'none';
document.getElementById('cust-search').oninput = (e) => render(e.target.value);

function render(q) {
  const ql = (q || '').toLowerCase();
  const hits = CUSTOMERS.filter(c =>
    !ql || c.name.toLowerCase().includes(ql) || c.id.toLowerCase().includes(ql));
  document.getElementById('cust-results').innerHTML = hits.map(c =>
    `<tr data-cust-id="${c.id}"><td>${c.id}</td><td>${c.name}</td><td>${c.region}</td></tr>`
  ).join('') || '<tr><td colspan="3" style="color:#9aa1ab">No matches</td></tr>';
  document.querySelectorAll('#cust-results tr[data-cust-id]').forEach(tr => {
    tr.onclick = () => {
      const c = CUSTOMERS.find(x => x.id === tr.dataset.custId);
      chosen = c;
      document.getElementById('customer_id').value = c.id;
      document.getElementById('customer-name-hint').textContent = c.name + ' · ' + c.region;
      modal.style.display = 'none';
    };
  });
}

document.getElementById('save-invoice').onclick = async () => {
  const err = document.getElementById('form-error');
  err.style.display = 'none';

  // native confirm() — blocks the page until answered
  if (!confirm('Save this invoice and post it to the ledger?')) return;

  const payload = {
    invoice_ref: document.getElementById('invoice_ref').value.trim(),
    customer_id: document.getElementById('customer_id').value.trim(),
    customer_name: chosen ? chosen.name : '',
    amount: document.getElementById('amount').value.trim(),
    currency: document.getElementById('currency').value,
    due_date: document.getElementById('due_date').value.trim(),
  };
  const res = await fetch('/api/invoices', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    err.textContent = data.detail || 'Save failed';
    err.style.display = 'block';
    return;
  }
  const t = document.getElementById('toast');
  t.textContent = 'Invoice created — ' + data.invoice_ref;
  t.style.display = 'block';
  document.getElementById('invoice-form').reset();
  document.getElementById('customer-name-hint').innerHTML = '&nbsp;';
  chosen = null;
};
</script>""".replace("__CUSTOMERS__", str(CUSTOMERS).replace("'", '"')), "Create invoice — Acme Billing")


# ──────────────────────────────────── api ─────────────────────────────────────

@app.post("/api/invoices")
async def create_invoice(request: Request):
    if not _authed(request):
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)

    body = await request.json()
    await asyncio.sleep(0.4)  # artificial latency — makes waits meaningful

    required = ["invoice_ref", "customer_id", "amount", "currency", "due_date"]
    missing = [f for f in required if not str(body.get(f, "")).strip()]
    if missing:
        return JSONResponse({"detail": f"Missing required field(s): {', '.join(missing)}"},
                            status_code=400)

    try:
        amount = float(str(body["amount"]).replace(",", ""))
    except ValueError:
        return JSONResponse({"detail": f"Amount is not a number: {body['amount']}"},
                            status_code=400)

    try:
        datetime.strptime(body["due_date"], "%Y-%m-%d")
    except ValueError:
        return JSONResponse({"detail": f"Due date must be YYYY-MM-DD, got: {body['due_date']}"},
                            status_code=400)

    ref = body["invoice_ref"]
    if any(r["invoice_ref"] == ref for r in _records):
        return JSONResponse({"detail": f"Invoice reference already exists: {ref}"},
                            status_code=409)

    rec = {
        "invoice_ref": ref,
        "customer_id": body["customer_id"],
        "customer_name": body.get("customer_name", ""),
        "amount": f"{amount:,.2f}",
        "currency": body["currency"],
        "due_date": body["due_date"],
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _records.append(rec)
    return JSONResponse(rec, status_code=201)


@app.get("/api/records")
async def list_records():
    """Ground truth for verifying a demo run — deliberately unauthenticated."""
    return {"count": len(_records), "records": _records}


@app.post("/api/reset")
async def reset():
    _records.clear()
    _payments.clear()
    return {"ok": True, "count": 0}


# ─────────────────────────── payments (second form) ───────────────────────────
# A deliberately DIFFERENT shape from the invoice form: no lookup modal, a radio
# group, a dropdown, and its own confirm(). Used to prove the recorder generalises
# rather than being tuned to one page.

_payments: List[dict] = []


@app.get("/payments/new", response_class=HTMLResponse)
async def payment_new(request: Request):
    if not _authed(request):
        return RedirectResponse("/login", status_code=303)
    return _page("""
<div class="wrap">
  <h1>Record supplier payment</h1>
  <div class="sub">Mark a supplier invoice as paid and attach the remittance reference.</div>
  <div class="err" id="form-error" style="display:none"></div>

  <form id="payment-form" data-testid="payment-form" autocomplete="off">
    <label for="supplier_ref">Supplier invoice reference</label>
    <input id="supplier_ref" name="supplier_ref" placeholder="SUP-0000">

    <label for="remittance">Remittance reference</label>
    <input id="remittance" name="remittance" placeholder="REM-0000">

    <div class="row">
      <div>
        <label for="paid_amount">Amount paid</label>
        <input id="paid_amount" name="paid_amount" inputmode="decimal" placeholder="0.00">
      </div>
      <div>
        <label for="method">Payment method</label>
        <select id="method" name="method">
          <option value="">Select&hellip;</option>
          <option value="BACS">BACS</option>
          <option value="SWIFT">SWIFT</option>
          <option value="CHEQUE">Cheque</option>
        </select>
      </div>
      <div>
        <label for="paid_date">Payment date</label>
        <input id="paid_date" name="paid_date" placeholder="YYYY-MM-DD">
      </div>
    </div>

    <div class="actions">
      <button class="btn btn-primary" id="save-payment" data-testid="save-payment"
              type="button">Record payment</button>
      <a class="btn btn-ghost" href="/payments" style="text-decoration:none">Cancel</a>
    </div>
  </form>
</div>

<div class="toast" id="toast" data-testid="toast"></div>

<script>
document.getElementById('save-payment').onclick = async () => {
  const err = document.getElementById('form-error');
  err.style.display = 'none';
  if (!confirm('Record this payment against the supplier ledger?')) return;

  const payload = {
    supplier_ref: document.getElementById('supplier_ref').value.trim(),
    remittance:   document.getElementById('remittance').value.trim(),
    paid_amount:  document.getElementById('paid_amount').value.trim(),
    method:       document.getElementById('method').value,
    paid_date:    document.getElementById('paid_date').value.trim(),
  };
  const res = await fetch('/api/payments', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) { err.textContent = data.detail || 'Save failed'; err.style.display = 'block'; return; }
  const t = document.getElementById('toast');
  t.textContent = 'Payment recorded — ' + data.remittance;
  t.style.display = 'block';
  document.getElementById('payment-form').reset();
};
</script>""", "Record payment — Acme Billing")


@app.get("/payments", response_class=HTMLResponse)
async def payment_list(request: Request):
    if not _authed(request):
        return RedirectResponse("/login", status_code=303)
    rows = "".join(
        f"<tr><td>{r['supplier_ref']}</td><td>{r['remittance']}</td>"
        f"<td>{r['method']} {r['paid_amount']}</td><td>{r['paid_date']}</td></tr>"
        for r in reversed(_payments)
    ) or '<tr><td colspan="4" style="color:#9aa1ab">No payments yet.</td></tr>'
    return _page(f"""
<div class="wrap">
  <h1>Supplier payments</h1>
  <div class="sub">{len(_payments)} record(s) &middot;
    <a href="/payments/new">Record payment</a></div>
  <table>
    <thead><tr><th>Supplier ref</th><th>Remittance</th><th>Amount</th><th>Date</th></tr></thead>
    <tbody data-testid="payments-body">{rows}</tbody>
  </table>
</div>""", "Payments — Acme Billing")


@app.post("/api/payments")
async def create_payment(request: Request):
    if not _authed(request):
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    body = await request.json()
    await asyncio.sleep(0.3)

    required = ["supplier_ref", "remittance", "paid_amount", "method", "paid_date"]
    missing = [f for f in required if not str(body.get(f, "")).strip()]
    if missing:
        return JSONResponse({"detail": f"Missing required field(s): {', '.join(missing)}"},
                            status_code=400)
    try:
        datetime.strptime(body["paid_date"], "%Y-%m-%d")
    except ValueError:
        return JSONResponse({"detail": f"Payment date must be YYYY-MM-DD, got: {body['paid_date']}"},
                            status_code=400)
    if any(p["remittance"] == body["remittance"] for p in _payments):
        return JSONResponse({"detail": f"Remittance reference already used: {body['remittance']}"},
                            status_code=409)

    rec = {k: body[k] for k in required}
    rec["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _payments.append(rec)
    return JSONResponse(rec, status_code=201)


@app.get("/api/payment-records")
async def list_payments():
    return {"count": len(_payments), "records": _payments}

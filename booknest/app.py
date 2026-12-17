"""
app.py - The web server for BookNest.

It's a thin layer: every route reads JSON from the browser, calls a method on
`Ledger`, and sends JSON back. All the accounting rules live in ledger.py.

Run it:
    pip install -r requirements.txt
    python app.py            # then open http://127.0.0.1:5000

Optional settings (environment variables):
    BOOKNEST_DB        path of the database file (default: booknest.db here)
    BOOKNEST_FILES     folder for receipt attachments (default: next to the database)
    BOOKNEST_PASSWORD  if set, a password is required to open the app
    BOOKNEST_SECRET    keeps you logged in across restarts (any long random text)
"""

import csv
import hmac
import io
import os
import secrets
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
import zipfile
from datetime import date

from flask import (Flask, Response, g, jsonify, redirect, render_template, request, send_file,
                   send_from_directory, session)

import ai
from ledger import Ledger, LedgerError, fmt, to_cents

HERE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=os.path.join(HERE, "static"),
            template_folder=os.path.join(HERE, "templates"))

# Your books are a single SQLite file you own. Back it up like any other file.
DB_PATH = os.environ.get("BOOKNEST_DB", os.path.join(HERE, "booknest.db"))
ledger = Ledger(DB_PATH)

# Receipts are stored as files in this folder, under random names.
FILES_DIR = os.environ.get("BOOKNEST_FILES",
                           os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "booknest-attachments"))
os.makedirs(FILES_DIR, exist_ok=True)
# Only these file types can be uploaded. Allowing e.g. .html would let someone
# upload a page that runs scripts inside BookNest.
ALLOWED_FILES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
                 ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".heic": "image/heic"}
MAX_FILE_BYTES = 10 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_BYTES + 64 * 1024   # Flask rejects bigger requests


# ------------------------------------------------------- one request at a time
# Flask answers each browser request on its own thread, but all of them share
# ONE SQLite connection. Two threads using it at the same moment corrupt each
# other's queries ("bad parameter or other API misuse"). So every request takes
# this lock first: requests take turns on the database. For a single-user app
# that costs nothing you'd notice.
_db_lock = threading.Lock()


@app.before_request
def lock_database():
    _db_lock.acquire()
    g.db_locked = True


@app.teardown_request
def unlock_database(exc=None):
    # Runs after every request, even one that crashed, so the lock is never stuck
    if g.pop("db_locked", False):
        _db_lock.release()


@contextmanager
def database_unlocked():
    """For slow work that doesn't touch the database (waiting for Claude):
    let other requests run meanwhile, then take the lock back."""
    _db_lock.release()
    g.db_locked = False
    try:
        yield
    finally:
        _db_lock.acquire()
        g.db_locked = True


# ---------------------------------------------------------- optional password
PASSWORD = os.environ.get("BOOKNEST_PASSWORD")
app.secret_key = os.environ.get("BOOKNEST_SECRET") or secrets.token_hex(32)
# SameSite=Strict: the login cookie is never sent with requests that start on
# another website, which blocks cross-site request forgery.
app.config.update(SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_HTTPONLY=True)


@app.before_request
def require_login():
    """When BOOKNEST_PASSWORD is set, every page except /login needs a login."""
    # The login page and customers' shared-invoice links are open to everyone
    if not PASSWORD or session.get("logged_in") or request.endpoint in ("login", "public_invoice"):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Please log in"}), 401
    return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        # compare_digest takes the same time whether the first letter or the
        # last one is wrong, so the password can't be guessed by timing.
        if PASSWORD and hmac.compare_digest(request.form.get("password", "").encode(), PASSWORD.encode()):
            session["logged_in"] = True
            return redirect("/")
        with database_unlocked():   # wait without blocking everyone else
            time.sleep(1)           # slows down anyone guessing passwords
        error = "Wrong password"
    return render_template("login.html", error=error)


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login" if PASSWORD else "/")


# ---------------------------------------------------------------- error handling
@app.errorhandler(LedgerError)
@app.errorhandler(ValueError)
@app.errorhandler(KeyError)
def bad_request(err):
    """Turn bookkeeping mistakes into a friendly 400 message for the UI."""
    msg = f"Missing field: {err}" if isinstance(err, KeyError) else str(err)
    return jsonify({"error": msg}), 400


def body():
    return request.get_json(force=True) or {}


def csv_safe(text):
    """Spreadsheets run cells starting with = + - @ as formulas. A bank memo
    like '=HYPERLINK(...)' could then do harm when your accountant opens the
    file, so such text gets a leading apostrophe, which makes it plain text."""
    text = str(text or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def optional_cents(value):
    """'' or None -> None (meaning "the full amount"), otherwise cents."""
    return None if value in (None, "") else to_cents(value)


# ------------------------------------------------------------------------ pages
@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


# -------------------------------------------------------------------- companies
@app.get("/api/companies")
def companies():
    return jsonify({"companies": ledger.list_companies(), "ai": ai.available(), "auth": bool(PASSWORD)})


@app.post("/api/companies")
def create_company():
    return jsonify({"id": ledger.create_company(body()["name"])})


@app.get("/api/<int:cid>/dashboard")
def dashboard(cid):
    return jsonify(ledger.dashboard(cid))


# --------------------------------------------------------------------- accounts
@app.get("/api/<int:cid>/accounts")
def accounts(cid):
    return jsonify(ledger.list_accounts(cid))


@app.post("/api/<int:cid>/accounts")
def create_account(cid):
    b = body()
    return jsonify({"id": ledger.create_account(cid, b["code"], b["name"], b["type"])})


# ----------------------------------------------------------------- transactions
@app.get("/api/<int:cid>/transactions")
def transactions(cid):
    a = request.args
    return jsonify(ledger.list_transactions(
        cid, unreviewed_only=a.get("unreviewed") == "1", q=a.get("q") or None,
        start=a.get("start") or None, end=a.get("end") or None,
        account_id=int(a["account_id"]) if a.get("account_id") else None))


@app.post("/api/<int:cid>/transactions")
def create_transaction(cid):
    """Two shapes are accepted:
       simple  -> {date, description, amount, bank_account_id, category_account_id}
                  (amount negative = money out)
       journal -> {date, description, lines: [{account_id, debit, credit}, ...]}
    """
    b = body()
    if "lines" in b:
        tid = ledger.post(cid, b["date"], b["description"], journal_lines(b["lines"]))
    else:
        tid = ledger.simple_entry(cid, b["date"], b["description"], to_cents(b["amount"]),
                                  int(b["bank_account_id"]), int(b["category_account_id"]))
    return jsonify({"id": tid})


def journal_lines(raw):
    """[{account_id, debit, credit}, ...] from the browser -> [(account_id, cents)]"""
    return [(int(l["account_id"]), to_cents(l.get("debit") or 0) - to_cents(l.get("credit") or 0))
            for l in raw if l.get("debit") or l.get("credit")]


@app.put("/api/<int:cid>/transactions/<int:tid>")
def update_transaction(cid, tid):
    b = body()
    ledger.update_transaction(cid, tid, b["date"], b["description"], journal_lines(b["lines"]))
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/transactions/<int:tid>/categorize")
def categorize(cid, tid):
    b = body()
    ledger.recategorize(cid, tid, int(b["account_id"]))
    # Optional: "remember this" creates a rule so next time it's automatic.
    if b.get("keyword"):
        ledger.add_rule(cid, b["keyword"], int(b["account_id"]))
    return jsonify({"ok": True})


@app.delete("/api/<int:cid>/transactions/<int:tid>")
def delete_transaction(cid, tid):
    for stored in ledger.delete_transaction(cid, tid):
        _remove_file(stored)
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/import")
def import_csv(cid):
    b = body()
    use_ai = b.get("use_ai") and ai.available()
    result = ledger.import_bank_csv(cid, b["csv"], int(b["bank_account_id"]),
                                    categorizer=ai.categorize if use_ai else None)
    return jsonify(result)


# ------------------------------------------------------------------------ rules
@app.get("/api/<int:cid>/rules")
def rules(cid):
    return jsonify(ledger.list_rules(cid))


@app.post("/api/<int:cid>/rules")
def create_rule(cid):
    b = body()
    return jsonify({"id": ledger.add_rule(cid, b["keyword"], int(b["account_id"]))})


# ------------------------------------------------------- customers and invoices
@app.get("/api/<int:cid>/customers")
def customers(cid):
    return jsonify(ledger.list_customers(cid))


@app.post("/api/<int:cid>/customers")
def create_customer(cid):
    b = body()
    return jsonify({"id": ledger.create_customer(cid, b["name"], b.get("email", ""))})


@app.get("/api/<int:cid>/invoices")
def invoices(cid):
    return jsonify(ledger.list_invoices(cid))


@app.post("/api/<int:cid>/invoices")
def create_invoice(cid):
    b = body()
    inv = ledger.create_invoice(cid, int(b["customer_id"]), b["issue_date"], b["due_date"],
                                b["items"], tax_rate=b.get("tax_rate") or "0")
    return jsonify({"id": inv})


@app.post("/api/<int:cid>/invoices/<int:iid>/pay")
def pay_invoice(cid, iid):
    b = body()
    ledger.pay_invoice(cid, iid, b.get("date") or date.today().isoformat(), int(b["account_id"]),
                       amount=optional_cents(b.get("amount")))
    return jsonify({"ok": True})


# ------------------------------------------------------------ vendors and bills
@app.get("/api/<int:cid>/vendors")
def vendors(cid):
    return jsonify(ledger.list_vendors(cid))


@app.post("/api/<int:cid>/vendors")
def create_vendor(cid):
    b = body()
    return jsonify({"id": ledger.create_vendor(cid, b["name"], b.get("email", ""), bool(b.get("is_1099")))})


@app.post("/api/<int:cid>/vendors/<int:vid>/1099")
def vendor_1099(cid, vid):
    ledger.set_vendor_1099(cid, vid, bool(body().get("is_1099")))
    return jsonify({"ok": True})


@app.get("/api/<int:cid>/bills")
def bills(cid):
    return jsonify(ledger.list_bills(cid))


@app.post("/api/<int:cid>/bills")
def create_bill(cid):
    b = body()
    bid = ledger.create_bill(cid, int(b["vendor_id"]), b.get("reference", ""), b["bill_date"],
                             b["due_date"], to_cents(b["amount"]), int(b["account_id"]))
    return jsonify({"id": bid})


@app.post("/api/<int:cid>/bills/<int:bid>/pay")
def pay_bill(cid, bid):
    b = body()
    ledger.pay_bill(cid, bid, b.get("date") or date.today().isoformat(), int(b["account_id"]),
                    amount=optional_cents(b.get("amount")))
    return jsonify({"ok": True})


# ---------------------------------------------------------- products & services
@app.get("/api/<int:cid>/items")
def items(cid):
    return jsonify(ledger.list_items(cid))


@app.post("/api/<int:cid>/items")
def create_item(cid):
    b = body()
    return jsonify({"id": ledger.create_item(cid, b["name"], to_cents(b["price"]),
                                             int(b["income_account_id"]), b.get("description", ""),
                                             bool(b.get("track_inventory")), int(b.get("reorder_point") or 0))})


# -------------------------------------------------------------------- inventory
@app.get("/api/<int:cid>/inventory")
def inventory(cid):
    return jsonify(ledger.inventory_report(cid))


@app.post("/api/<int:cid>/items/<int:item_id>/receive")
def receive_inventory(cid, item_id):
    """Add stock: {quantity, unit_cost, date, account_id (how you paid), note}"""
    b = body()
    ledger.receive_inventory(cid, item_id, b.get("date") or date.today().isoformat(), int(b["quantity"]),
                             to_cents(b["unit_cost"]), int(b["account_id"]), b.get("note", ""))
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/items/<int:item_id>/adjust")
def adjust_inventory(cid, item_id):
    """Set stock to a physical count: {counted, date, note}"""
    b = body()
    ledger.adjust_inventory(cid, item_id, b.get("date") or date.today().isoformat(), int(b["counted"]), b.get("note", ""))
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/items/<int:item_id>/reorder")
def set_reorder(cid, item_id):
    ledger.set_reorder_point(cid, item_id, int(body().get("reorder_point") or 0))
    return jsonify({"ok": True})


@app.get("/api/<int:cid>/items/<int:item_id>/history")
def item_history(cid, item_id):
    return jsonify(ledger.item_history(cid, item_id))


# ---------------------------------------------------------------------- mileage
@app.get("/api/<int:cid>/mileage")
def mileage(cid):
    return jsonify(ledger.mileage_summary(cid, int(request.args.get("year") or date.today().year)))


@app.post("/api/<int:cid>/mileage")
def add_trip(cid):
    b = body()
    return jsonify({"id": ledger.add_trip(cid, b.get("date") or date.today().isoformat(), b["miles"],
                                          b.get("purpose", ""), b.get("start_place", ""), b.get("end_place", ""),
                                          bool(b.get("round_trip")))})


@app.delete("/api/<int:cid>/mileage/<int:trip_id>")
def delete_trip(cid, trip_id):
    ledger.delete_trip(cid, trip_id)
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/mileage/rate")
def mileage_rate(cid):
    ledger.set_mileage_rate(cid, to_cents(body()["rate"]))
    return jsonify({"ok": True})


@app.get("/api/<int:cid>/mileage.csv")
def mileage_csv(cid):
    """The mileage log as a spreadsheet, for your accountant."""
    s = ledger.mileage_summary(cid, int(request.args.get("year") or date.today().year))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Date", "Purpose", "From", "To", "Miles"])
    for t in reversed(s["trips"]):
        w.writerow([t["date"], csv_safe(t["purpose"]), csv_safe(t["start_place"]), csv_safe(t["end_place"]), t["miles"]])
    w.writerow([])
    w.writerow(["Total miles", s["total_miles"]])
    w.writerow(["Rate per mile", fmt(s["rate"])])
    w.writerow(["Deduction", fmt(s["deduction"])])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=mileage-{s['year']}.csv"})


# ----------------------------------------------------------------------- search
@app.get("/api/<int:cid>/search")
def search(cid):
    return jsonify(ledger.search(cid, request.args.get("q", "")))


# ------------------------------------------------------------------ attachments
def _remove_file(stored_name):
    # basename() guarantees we only ever touch files inside FILES_DIR
    path = os.path.join(FILES_DIR, os.path.basename(stored_name))
    if os.path.exists(path):
        os.remove(path)


@app.get("/api/<int:cid>/transactions/<int:tid>/attachments")
def attachments(cid, tid):
    return jsonify(ledger.list_attachments(cid, tid))


@app.post("/api/<int:cid>/transactions/<int:tid>/attachments")
def upload_attachment(cid, tid):
    f = request.files.get("file")
    if not f or not f.filename:
        raise LedgerError("Choose a file to upload")
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED_FILES:
        raise LedgerError("Only PDF and image files (png, jpg, gif, webp, heic) can be attached")
    data = f.read()
    if len(data) > MAX_FILE_BYTES:
        raise LedgerError("Files can be at most 10 MB")
    # Never use the uploaded name on disk: a name like "../../app.py" could
    # overwrite other files. A random name is always safe.
    stored = secrets.token_hex(16) + ext
    with open(os.path.join(FILES_DIR, stored), "wb") as out:
        out.write(data)
    display_name = os.path.basename(f.filename.replace("\\", "/"))[:200]
    try:
        aid = ledger.add_attachment(cid, tid, display_name, stored, ALLOWED_FILES[ext], len(data))
    except Exception:
        _remove_file(stored)        # don't leave an orphan file behind
        raise
    return jsonify({"id": aid})


@app.get("/api/<int:cid>/attachments/<int:aid>")
def download_attachment(cid, aid):
    a = ledger.get_attachment(cid, aid)
    resp = send_file(os.path.join(FILES_DIR, os.path.basename(a["stored_name"])),
                     mimetype=a["content_type"], download_name=a["filename"],
                     as_attachment=request.args.get("download") == "1")
    resp.headers["X-Content-Type-Options"] = "nosniff"   # browser must trust our content type
    return resp


@app.delete("/api/<int:cid>/attachments/<int:aid>")
def delete_attachment(cid, aid):
    _remove_file(ledger.delete_attachment(cid, aid))
    return jsonify({"ok": True})


# ----------------------------------------------------- credit notes & sales tax
@app.post("/api/<int:cid>/invoices/<int:iid>/credit")
def credit_invoice(cid, iid):
    b = body()
    number = ledger.create_credit_note(cid, iid, b.get("date") or date.today().isoformat(),
                                       to_cents(b["amount"]), b.get("reason", ""))
    return jsonify({"number": number})


@app.post("/api/<int:cid>/invoices/<int:iid>/void")
def void_invoice(cid, iid):
    ledger.void_invoice(cid, iid, body().get("date") or None)
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/invoices/<int:iid>/share")
def share_invoice(cid, iid):
    token = ledger.share_invoice(cid, iid)
    return jsonify({"url": request.host_url.rstrip("/") + f"/i/{token}"})


@app.delete("/api/<int:cid>/invoices/<int:iid>/share")
def unshare_invoice(cid, iid):
    ledger.unshare_invoice(cid, iid)
    return jsonify({"ok": True})


@app.get("/i/<token>")
def public_invoice(token):
    """What the customer sees: the invoice only, no menus, no login."""
    inv = ledger.invoice_by_token(token)
    if not inv:
        return "This invoice link is not valid (it may have been turned off).", 404
    resp = Response(render_template("invoice.html", inv=inv, fmt=fmt, public=True))
    # Keep the secret link out of other sites' logs, and out of search engines
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex"
    return resp


# ------------------------------------------------------- forecast & insights
@app.get("/api/<int:cid>/forecast")
def forecast(cid):
    return jsonify(ledger.cash_forecast(cid, min(max(int(request.args.get("days") or 90), 7), 365)))


@app.get("/api/<int:cid>/insights")
def insights(cid):
    return jsonify(ledger.insights(cid))


@app.get("/api/<int:cid>/customers/habits")
def habits(cid):
    return jsonify(ledger.payment_habits(cid))


# ------------------------------------------------------------- receipt scanner
@app.post("/api/<int:cid>/receipts/scan")
def scan_receipt(cid):
    """Let Claude read a receipt. Returns a suggestion; nothing is saved."""
    if not ai.available():
        raise LedgerError("AI is off, so receipts can't be read automatically. Fill in the form by hand.")
    f = request.files.get("file")
    if not f or not f.filename:
        raise LedgerError("Choose a receipt photo or PDF")
    data = f.read()
    if len(data) > 5 * 1024 * 1024:
        raise LedgerError("Receipts can be at most 5 MB for scanning")
    ext = os.path.splitext(f.filename)[1].lower()
    expenses = [a for a in ledger.list_accounts(cid) if a["type"] == "expense"]
    try:
        with database_unlocked():          # Claude can take a few seconds
            result = ai.scan_receipt(data, ALLOWED_FILES.get(ext, ""), expenses)
        return jsonify(result)
    except ValueError as e:
        raise LedgerError(str(e))
    except RuntimeError as e:
        raise LedgerError(f"Couldn't read the receipt: {e}")


@app.get("/api/<int:cid>/credit-notes")
def credit_notes(cid):
    return jsonify(ledger.list_credit_notes(cid))


@app.post("/api/<int:cid>/salestax/pay")
def pay_sales_tax(cid):
    b = body()
    ledger.pay_sales_tax(cid, b.get("date") or date.today().isoformat(), to_cents(b["amount"]),
                         int(b["account_id"]))
    return jsonify({"ok": True})


# -------------------------------------------------------------------- estimates
@app.get("/api/<int:cid>/estimates")
def estimates(cid):
    return jsonify(ledger.list_estimates(cid))


@app.post("/api/<int:cid>/estimates")
def create_estimate(cid):
    b = body()
    return jsonify({"id": ledger.create_estimate(cid, int(b["customer_id"]), b["issue_date"], b["expiry_date"],
                                                 b["items"], tax_rate=b.get("tax_rate") or "0")})


@app.post("/api/<int:cid>/estimates/<int:eid>/status")
def estimate_status(cid, eid):
    ledger.set_estimate_status(cid, eid, body()["status"])
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/estimates/<int:eid>/invoice")
def convert_estimate(cid, eid):
    b = body()
    today = date.today()
    inv = ledger.convert_estimate(cid, eid, b.get("issue_date") or today.isoformat(),
                                  b.get("due_date") or date.fromordinal(today.toordinal() + 30).isoformat())
    return jsonify({"id": inv})


# -------------------------------------------------------------------- recurring
@app.get("/api/<int:cid>/recurring")
def recurring(cid):
    return jsonify(ledger.list_recurring(cid))


@app.post("/api/<int:cid>/recurring")
def create_recurring(cid):
    b = body()
    template = dict(b["template"])
    if b["kind"] == "transaction":
        template["amount"] = to_cents(template["amount"])   # store cents, like everything else
    rid = ledger.create_recurring(cid, b["kind"], b["name"], b["frequency"], b["start_date"],
                                  template, end_date=b.get("end_date") or None)
    return jsonify({"id": rid, "created": ledger.run_recurring(cid)})


@app.post("/api/<int:cid>/recurring/run")
def run_recurring(cid):
    """The browser calls this when the app opens, so due items appear automatically."""
    return jsonify({"created": ledger.run_recurring(cid)})


@app.post("/api/<int:cid>/recurring/<int:rid>/active")
def recurring_active(cid, rid):
    ledger.set_recurring_active(cid, rid, body()["active"])
    return jsonify({"created": ledger.run_recurring(cid)})


@app.delete("/api/<int:cid>/recurring/<int:rid>")
def delete_recurring(cid, rid):
    ledger.delete_recurring(cid, rid)
    return jsonify({"ok": True})


# ---------------------------------------------------------------------- budgets
@app.post("/api/<int:cid>/budgets")
def set_budget(cid):
    b = body()
    ledger.set_budget(cid, int(b["account_id"]), to_cents(b.get("monthly") or 0))
    return jsonify({"ok": True})


# --------------------------------------------------------- settings & audit log
@app.get("/api/<int:cid>/settings")
def settings(cid):
    return jsonify({"lock_date": ledger.get_lock_date(cid), "audit_log": ledger.audit_log(cid)})


@app.post("/api/<int:cid>/settings/lock")
def set_lock(cid):
    ledger.set_lock_date(cid, body().get("lock_date") or None)
    return jsonify({"ok": True})


# -------------------------------------------------------------- reconciliation
@app.get("/api/<int:cid>/reconcile")
def reconcile_start(cid):
    a = request.args
    return jsonify(ledger.reconcile_start(cid, int(a["account_id"]), a.get("date") or date.today().isoformat()))


@app.post("/api/<int:cid>/reconcile")
def reconcile_finish(cid):
    b = body()
    rid = ledger.reconcile_finish(cid, int(b["account_id"]), b["date"],
                                  to_cents(b["statement_balance"]), b.get("line_ids", []))
    return jsonify({"id": rid})


@app.get("/api/<int:cid>/reconciliations")
def reconciliations(cid):
    return jsonify(ledger.list_reconciliations(cid))


# ---------------------------------------------------------------------- reports
def _range():
    today = date.today()
    return (request.args.get("start") or date(today.year, 1, 1).isoformat(),
            request.args.get("end") or today.isoformat())


@app.get("/api/<int:cid>/reports/<name>")
def report(cid, name):
    start, end = _range()
    if name == "pnl":
        return jsonify(ledger.profit_and_loss(cid, start, end))
    if name == "balance":
        return jsonify(ledger.balance_sheet(cid, end))
    if name == "trial":
        return jsonify(ledger.trial_balance(cid, end))
    if name in ("receivable", "payable"):
        return jsonify(ledger.aging(cid, name, end))
    if name == "salestax":
        return jsonify(ledger.sales_tax_summary(cid, start, end))
    if name == "1099":
        return jsonify(ledger.contractor_1099_report(cid, int(end[:4])))
    if name == "cashflow":
        return jsonify(ledger.cash_flow(cid, start, end))
    if name == "budget":
        return jsonify(ledger.budget_vs_actual(cid, start, end))
    return jsonify({"error": "Unknown report"}), 404


@app.get("/api/<int:cid>/accounts/<int:aid>/register")
def register(cid, aid):
    a = request.args
    return jsonify(ledger.account_register(cid, aid, a.get("start") or None, a.get("end") or None))


@app.get("/invoice/<int:cid>/<int:iid>")
def print_invoice(cid, iid):
    """A clean, printable invoice page (open it and use the browser's Print / Save as PDF).
    Jinja auto-escapes everything in .html templates, so customer text can't inject HTML."""
    return render_template("invoice.html", inv=ledger.get_invoice(cid, iid), fmt=fmt)


@app.get("/statement/<int:cid>/<int:cust_id>")
def print_statement(cid, cust_id):
    """Printable customer statement: what they were billed, paid and still owe."""
    start, end = _range()
    return render_template("statement.html", st=ledger.customer_statement(cid, cust_id, start, end), fmt=fmt)


@app.get("/api/backup")
def backup():
    """Download a .zip with the whole database AND every attached receipt.
    sqlite's backup() copies the database safely even while the app is running."""
    fd, db_copy = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    dest = sqlite3.connect(db_copy)
    ledger.db.backup(dest)
    dest.close()
    fd, zip_path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(db_copy, "booknest.db")
        for name in os.listdir(FILES_DIR):
            z.write(os.path.join(FILES_DIR, name), f"booknest-attachments/{name}")
    os.remove(db_copy)
    return send_file(zip_path, as_attachment=True,
                     download_name=f"booknest-backup-{date.today().isoformat()}.zip")


@app.get("/api/<int:cid>/export/transactions.csv")
def export_csv(cid):
    """A plain CSV your accountant can open in Excel - one row per line."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Date", "Transaction", "Description", "Account Code", "Account", "Debit", "Credit"])
    for t in reversed(ledger.list_transactions(cid, limit=1_000_000)):
        for l in t["lines"]:
            amt = l["amount"]
            w.writerow([t["date"], t["id"], csv_safe(t["description"]), l["code"], csv_safe(l["name"]),
                        fmt(amt) if amt > 0 else "", fmt(-amt) if amt < 0 else ""])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=transactions.csv"})


# --------------------------------------------------------------------------- AI
@app.post("/api/<int:cid>/ask")
def ask(cid):
    """Compute the numbers in code, then let Claude explain them."""
    start, end = _range()
    context = {
        "today": date.today().isoformat(),
        "profit_and_loss": ledger.profit_and_loss(cid, start, end),
        "balance_sheet": ledger.balance_sheet(cid, end),
        "dashboard": ledger.dashboard(cid),
        "unpaid_invoices": [i for i in ledger.list_invoices(cid) if i["balance_due"] > 0],
        "unpaid_bills": [b for b in ledger.list_bills(cid) if b["balance_due"] > 0],
        "receivables_aging": ledger.aging(cid, "receivable"),
        "cash_flow": ledger.cash_flow(cid, start, end),
        "budget_vs_actual": ledger.budget_vs_actual(cid, start, end),
    }
    try:
        with database_unlocked():
            answer = ai.ask(body()["question"], context)
    except Exception as exc:
        return jsonify({"error": f"AI request failed: {exc}"}), 502
    return jsonify({"answer": answer})


if __name__ == "__main__":
    # debug=False by default; set FLASK_DEBUG=1 while developing.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1")

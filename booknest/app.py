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
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
import zipfile
from datetime import date, datetime

from flask import (Flask, Response, g, jsonify, redirect, render_template, request, send_file,
                   send_from_directory, session)

import ai
from ledger import Ledger, LedgerError, fmt, to_cents
from werkzeug.utils import secure_filename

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


PUBLIC_ENDPOINTS = ("login", "public_invoice", "portal_page", "portal_invoice",
                    "static", "service_worker", "manifest")


@app.before_request
def require_login():
    """When BOOKNEST_PASSWORD is set, every page except /login needs a login."""
    # Open to everyone: the login page, customers' invoice and portal links,
    # and the app's own code/icons (static files hold no business data, and
    # the browser fetches the app manifest without the login cookie)
    if not PASSWORD or session.get("logged_in") or request.endpoint in PUBLIC_ENDPOINTS:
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
       split   -> simple, but with splits: [{account_id, amount}, ...] instead of a category
       journal -> {date, description, lines: [{account_id, debit, credit}, ...]}
    """
    b = body()
    if "lines" in b:
        tid = ledger.post(cid, b["date"], b["description"], journal_lines(b["lines"]))
    elif b.get("splits"):
        # split -> same as simple, plus splits: [{account_id, amount}, ...] (positive parts)
        tid = ledger.split_entry(cid, b["date"], b["description"], to_cents(b["amount"]),
                                 int(b["bank_account_id"]),
                                 [(int(sp["account_id"]), to_cents(sp["amount"])) for sp in b["splits"]])
    else:
        tid = ledger.simple_entry(cid, b["date"], b["description"], to_cents(b["amount"]),
                                  int(b["bank_account_id"]), int(b["category_account_id"]))
    _tag(cid, "transaction", tid, b)
    return jsonify({"id": tid})


def _tag(cid, kind, obj_id, b):
    """Every create form can carry an optional project_id."""
    if b.get("project_id"):
        ledger.tag_project(cid, kind, obj_id, int(b["project_id"]))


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
    # "csv" holds the file's text; CSV and OFX/QFX are told apart by content
    result = ledger.import_bank_file(cid, b["csv"], int(b["bank_account_id"]),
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
    _tag(cid, "invoice", inv, b)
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
    _tag(cid, "bill", bid, b)
    return jsonify({"id": bid})


# ------------------------------------------------------------- bill-pay planner
@app.get("/api/<int:cid>/bill-plan")
def bill_plan(cid):
    return jsonify(ledger.bill_plan(cid))


@app.post("/api/<int:cid>/bill-plan/cushion")
def bill_cushion(cid):
    ledger.set_cash_cushion(cid, to_cents(body().get("cushion") or "0"))
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/bills/pay-many")
def pay_many(cid):
    b = body()
    n = ledger.pay_bills(cid, [int(x) for x in b.get("bill_ids") or []],
                         b.get("date") or date.today().isoformat(), int(b["account_id"]))
    return jsonify({"paid": n})


# ------------------------------------------------------------ transfer matching
@app.get("/api/<int:cid>/transfers")
def transfers(cid):
    return jsonify(ledger.find_transfers(cid))


@app.post("/api/<int:cid>/transfers/match")
def match_transfer(cid):
    b = body()
    return jsonify({"id": ledger.match_transfer(cid, int(b["out_id"]), int(b["in_id"]))})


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
    return _private(Response(render_template("invoice.html", inv=inv, fmt=fmt, public=True)))


def _private(resp):
    """Headers for pages opened from secret links."""
    resp.headers["Referrer-Policy"] = "no-referrer"     # keep the link out of other sites' logs
    resp.headers["X-Robots-Tag"] = "noindex"            # ...and out of search engines
    resp.headers["Cache-Control"] = "no-store"          # don't keep copies on shared computers
    return resp


# ---------------------------------------------------------- customer portal
@app.post("/api/<int:cid>/customers/<int:cust_id>/portal")
def share_portal(cid, cust_id):
    token = ledger.share_customer(cid, cust_id)
    return jsonify({"url": request.host_url.rstrip("/") + f"/c/{token}"})


@app.delete("/api/<int:cid>/customers/<int:cust_id>/portal")
def unshare_portal(cid, cust_id):
    ledger.unshare_customer(cid, cust_id)
    return jsonify({"ok": True})


@app.get("/c/<token>")
def portal_page(token):
    """A customer's own page: all their invoices and what they owe."""
    p = ledger.portal(token)
    if not p:
        return "This link is not valid (it may have been turned off).", 404
    return _private(Response(render_template("portal.html", p=p, fmt=fmt)))


@app.get("/c/<token>/invoice/<int:iid>")
def portal_invoice(token, iid):
    inv = ledger.portal_invoice(token, iid)
    if not inv:
        return "This link is not valid (it may have been turned off).", 404
    return _private(Response(render_template("invoice.html", inv=inv, fmt=fmt, public=True, back_url=f"/c/{token}")))


# -------------------------------------------------------------- late fees
@app.get("/api/<int:cid>/late-fees")
def late_fees(cid):
    return jsonify(ledger.late_fee_preview(cid))


@app.post("/api/<int:cid>/late-fees/settings")
def late_fee_settings(cid):
    b = body()
    ledger.set_late_fee_settings(cid, b.get("percent") or "0", to_cents(b.get("flat") or 0),
                                 int(b.get("grace_days") or 0))
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/late-fees/apply")
def apply_late_fees(cid):
    return jsonify({"created": ledger.apply_late_fees(cid, body().get("invoice_ids") or [])})


# ----------------------------------------------------------- estimated tax
@app.get("/api/<int:cid>/taxes")
def taxes(cid):
    return jsonify(ledger.estimated_tax(cid, int(request.args.get("year") or date.today().year)))


@app.post("/api/<int:cid>/taxes/percent")
def tax_percent(cid):
    ledger.set_tax_set_aside(cid, body().get("percent"))
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/taxes/pay")
def pay_tax(cid):
    b = body()
    tid = ledger.pay_estimated_tax(cid, b["date"], to_cents(b["amount"]), int(b["account_id"]), b.get("label", ""))
    return jsonify({"id": tid})


# ------------------------------------------------------- installable app
@app.get("/manifest.webmanifest")
def manifest():
    """Tells the browser BookNest can be installed like an app."""
    return send_file(os.path.join(HERE, "static", "manifest.webmanifest"), mimetype="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    """The service worker must be served from the site root so it can look
    after every page (a worker only controls URLs at or below its own)."""
    resp = send_file(os.path.join(HERE, "static", "sw.js"), mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"   # always check for a newer version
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


@app.post("/api/<int:cid>/estimates/<int:eid>/invoice-part")
def invoice_estimate_part(cid, eid):
    """Progress billing. {"percent": "50"} bills half; no percent bills the rest."""
    b = body()
    today = date.today()
    pct = b.get("percent")
    inv = ledger.invoice_estimate_part(cid, eid, b.get("issue_date") or today.isoformat(),
                                       b.get("due_date") or date.fromordinal(today.toordinal() + 30).isoformat(),
                                       percent=None if pct in (None, "") else pct)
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


@app.get("/po/<int:cid>/<int:po_id>")
def print_po(cid, po_id):
    """Printable purchase order to send to the vendor."""
    return render_template("po.html", po=ledger.get_purchase_order(cid, po_id), fmt=fmt)


# --------------------------------------------------------------------- projects
@app.get("/api/<int:cid>/projects")
def projects(cid):
    return jsonify(ledger.list_projects(cid))


@app.post("/api/<int:cid>/projects")
def create_project(cid):
    b = body()
    pid = ledger.create_project(cid, b.get("name"), int(b["customer_id"]) if b.get("customer_id") else None,
                                optional_cents(b.get("budget")) or 0)
    return jsonify({"id": pid})


@app.get("/api/<int:cid>/projects/<int:pid>")
def project(cid, pid):
    return jsonify(ledger.project_report(cid, pid))


@app.post("/api/<int:cid>/projects/<int:pid>")
def update_project(cid, pid):
    b = body()
    ledger.update_project(cid, pid, status=b.get("status"),
                          budget_cents=optional_cents(b["budget"]) if "budget" in b else None)
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/tag-project")
def tag_project(cid):
    """{kind: invoice|bill|transaction|time, id, project_id (null to remove)}"""
    b = body()
    ledger.tag_project(cid, b["kind"], int(b["id"]), int(b["project_id"]) if b.get("project_id") else None)
    return jsonify({"ok": True})


# -------------------------------------------------------------- purchase orders
@app.get("/api/<int:cid>/purchase-orders")
def purchase_orders(cid):
    return jsonify(ledger.list_purchase_orders(cid))


@app.post("/api/<int:cid>/purchase-orders")
def create_purchase_order(cid):
    b = body()
    po = ledger.create_purchase_order(cid, int(b["vendor_id"]), b["order_date"], b["expected_date"], b.get("items"),
                                      int(b["account_id"]), b.get("note", ""),
                                      int(b["project_id"]) if b.get("project_id") else None)
    return jsonify({"id": po})


@app.post("/api/<int:cid>/purchase-orders/<int:po_id>/bill")
def bill_purchase_order(cid, po_id):
    b = body()
    today = date.today()
    bill = ledger.bill_purchase_order(cid, po_id, b.get("bill_date") or today.isoformat(),
                                      b.get("due_date") or date.fromordinal(today.toordinal() + 30).isoformat(),
                                      optional_cents(b.get("amount")))
    return jsonify({"id": bill})


@app.post("/api/<int:cid>/purchase-orders/<int:po_id>/cancel")
def cancel_purchase_order(cid, po_id):
    ledger.cancel_purchase_order(cid, po_id)
    return jsonify({"ok": True})


# --------------------------------------------------------------- sales receipts
@app.post("/api/<int:cid>/sales-receipts")
def sales_receipt(cid):
    b = body()
    inv = ledger.create_sales_receipt(cid, b.get("date") or date.today().isoformat(), b.get("items"),
                                      int(b["deposit_account_id"]),
                                      int(b["customer_id"]) if b.get("customer_id") else None,
                                      b.get("tax_rate") or "0",
                                      int(b["project_id"]) if b.get("project_id") else None)
    return jsonify({"id": inv})


# ------------------------------------------------------- health check, calendar
@app.get("/api/<int:cid>/health")
def health(cid):
    return jsonify(ledger.health_check(cid))


@app.get("/api/<int:cid>/calendar")
def money_calendar(cid):
    month = request.args.get("month")
    if month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        return jsonify({"error": "Month must look like 2026-05"}), 400
    return jsonify(ledger.money_calendar(cid, month))


@app.get("/statement/<int:cid>/<int:cust_id>")
def print_statement(cid, cust_id):
    """Printable customer statement: what they were billed, paid and still owe."""
    start, end = _range()
    return render_template("statement.html", st=ledger.customer_statement(cid, cust_id, start, end), fmt=fmt)


def write_backup_zip(zip_path):
    """Write a .zip with the whole database AND every attached receipt.
    sqlite's backup() copies the database safely even while the app is running.
    The caller must hold _db_lock (requests do automatically)."""
    fd, db_copy = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        dest = sqlite3.connect(db_copy)
        ledger.db.backup(dest)
        dest.close()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(db_copy, "booknest.db")
            for name in os.listdir(FILES_DIR):
                z.write(os.path.join(FILES_DIR, name), f"booknest-attachments/{name}")
    finally:
        os.remove(db_copy)


@app.get("/api/backup")
def backup():
    """Download a backup right now."""
    fd, zip_path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    write_backup_zip(zip_path)
    return send_file(zip_path, as_attachment=True,
                     download_name=f"booknest-backup-{date.today().isoformat()}.zip")


# ------------------------------------------------------------ automatic backups
# A backup you have to remember to make is a backup you won't have. So BookNest
# also saves one by itself: when it starts and then once a day, into a folder
# next to the database (or BOOKNEST_BACKUPS). Only the newest KEEP_BACKUPS stay.
# Tip: point BOOKNEST_BACKUPS at a synced folder (Dropbox, iCloud, OneDrive)
# and your books are off this computer too.
BACKUP_DIR = os.environ.get("BOOKNEST_BACKUPS",
                            os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "booknest-backups"))
KEEP_BACKUPS = 30
BACKUP_NAME = re.compile(r"^booknest-\d{4}-\d{2}-\d{2}-\d{6}\.zip$")   # only files WE wrote


def list_backups():
    if not os.path.isdir(BACKUP_DIR):
        return []
    names = sorted((n for n in os.listdir(BACKUP_DIR) if BACKUP_NAME.match(n)), reverse=True)
    return [{"name": n, "bytes": os.path.getsize(os.path.join(BACKUP_DIR, n)),
             "made": datetime.fromtimestamp(os.path.getmtime(os.path.join(BACKUP_DIR, n))).isoformat(timespec="minutes")}
            for n in names]


def make_backup():
    """Save one backup into BACKUP_DIR and delete the oldest beyond KEEP_BACKUPS.
    Written to a temp name first and renamed, so a crash never leaves half a zip
    that looks like a real backup."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    name = f"booknest-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}.zip"
    tmp = os.path.join(BACKUP_DIR, name + ".part")
    write_backup_zip(tmp)
    os.replace(tmp, os.path.join(BACKUP_DIR, name))
    for old in list_backups()[KEEP_BACKUPS:]:
        os.remove(os.path.join(BACKUP_DIR, old["name"]))
    return name


def auto_backup_loop(every_hours=24):
    """Runs on a background thread for as long as the app runs."""
    while True:
        try:
            with _db_lock:            # take our turn on the database like a request would
                make_backup()
        except Exception as exc:      # never let a full disk etc. kill the thread
            app.logger.warning("Automatic backup failed: %s", exc)
        time.sleep(every_hours * 3600)


@app.get("/api/backups")
def backups():
    return jsonify({"folder": BACKUP_DIR, "keep": KEEP_BACKUPS, "backups": list_backups()})


@app.post("/api/backups")
def backup_now():
    return jsonify({"name": make_backup()})


@app.get("/api/backups/<name>")
def backup_download(name):
    # The name must look exactly like one of ours: no "../" tricks possible
    if not BACKUP_NAME.match(name) or not os.path.isfile(os.path.join(BACKUP_DIR, name)):
        return jsonify({"error": "Backup not found"}), 404
    return send_file(os.path.join(BACKUP_DIR, name), as_attachment=True, download_name=name)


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


# ------------------------------------------------------------------ time
@app.get("/api/<int:cid>/time")
def time_entries(cid):
    return jsonify(ledger.list_time(cid))


@app.post("/api/<int:cid>/time")
def add_time(cid):
    b = body()
    eid = ledger.add_time(cid, int(b["customer_id"]), b["date"], b["hours"],
                          b.get("description", ""), to_cents(b.get("rate") or 0))
    _tag(cid, "time", eid, b)
    return jsonify({"id": eid})


@app.post("/api/<int:cid>/time/start")
def start_timer(cid):
    b = body()
    eid = ledger.start_timer(cid, int(b["customer_id"]), b.get("description", ""), to_cents(b.get("rate") or 0))
    return jsonify({"id": eid})


@app.post("/api/<int:cid>/time/stop")
def stop_timer(cid):
    return jsonify({"id": ledger.stop_timer(cid)})


@app.delete("/api/<int:cid>/time/<int:eid>")
def delete_time(cid, eid):
    ledger.delete_time(cid, eid)
    return jsonify({"ok": True})


@app.post("/api/<int:cid>/time/bill")
def bill_time(cid):
    b = body()
    inv = ledger.bill_time(cid, int(b["customer_id"]), b["issue_date"], b["due_date"],
                           b.get("tax_rate") or "0", b.get("entry_ids"))
    return jsonify({"id": inv})


# ------------------------------------------------------ why did profit change?
@app.get("/api/<int:cid>/profit-change")
def profit_change(cid):
    month = request.args.get("month") or None
    if month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise LedgerError("month must look like 2026-11")
    return jsonify(ledger.profit_change(cid, month))


# ----------------------------------------------------------- accountant packet
def _csv(rows):
    """List of rows -> CSV text, with every cell made spreadsheet-safe.
    A plain number like -1234.50 is left alone (it can't be a formula);
    any other text gets csv_safe()."""
    number = re.compile(r"-?\d+(\.\d+)?")
    out = io.StringIO()
    w = csv.writer(out)
    for r in rows:
        w.writerow([csv_safe(c) if isinstance(c, str) and not number.fullmatch(c) else c for c in r])
    return out.getvalue()


@app.get("/api/<int:cid>/export/accountant-<int:year>.zip")
def accountant_packet(cid, year):
    """Everything an accountant asks for at year end, in one zip:
    reports as CSV files (they open in Excel) plus every receipt from the year."""
    if not 1900 < year < 3000:
        raise LedgerError("Pick a sensible year")
    start, end = f"{year}-01-01", f"{year}-12-31"
    as_of = min(end, date.today().isoformat())   # this year: balances as of today
    company = next((c["name"] for c in ledger.list_companies() if c["id"] == cid), None)
    if company is None:
        raise LedgerError("Company not found")
    money = lambda c: fmt(c).replace(",", "")   # plain 1234.56: Excel sorts and sums it

    files = {}
    pnl = ledger.profit_and_loss(cid, start, end)
    files["01-profit-and-loss.csv"] = _csv(
        [["Profit & Loss", f"{start} to {end}"], [], ["Code", "Account", "Amount"], ["", "INCOME", ""]]
        + [[r["code"], r["name"], money(r["balance"])] for r in pnl["income"]]
        + [["", "Total income", money(pnl["total_income"])], ["", "EXPENSES", ""]]
        + [[r["code"], r["name"], money(r["balance"])] for r in pnl["expenses"]]
        + [["", "Total expenses", money(pnl["total_expenses"])], ["", "NET INCOME", money(pnl["net_income"])]])
    bs = ledger.balance_sheet(cid, as_of)
    rows = [["Balance Sheet", f"as of {as_of}"], [], ["Code", "Account", "Amount"]]
    for title, key in (("ASSETS", "assets"), ("LIABILITIES", "liabilities"), ("EQUITY", "equity")):
        rows += [["", title, ""]] + [[r["code"], r["name"], money(r["balance"])] for r in bs[key]]
        rows += [["", f"Total {title.lower()}", money(bs["total_" + key])]]
    files["02-balance-sheet.csv"] = _csv(rows)
    tb = ledger.trial_balance(cid, as_of)
    files["03-trial-balance.csv"] = _csv(
        [["Trial Balance", f"as of {as_of}"], [], ["Code", "Account", "Debit", "Credit"]]
        + [[r["code"], r["name"], money(r["raw"]) if r["raw"] > 0 else "", money(-r["raw"]) if r["raw"] < 0 else ""]
           for r in tb["rows"]]
        + [["", "Totals", money(tb["total_debits"]), money(tb["total_credits"])]])
    gl = [["Date", "Transaction", "Description", "Account Code", "Account", "Debit", "Credit"]]
    for t in reversed(ledger.list_transactions(cid, start=start, end=end, limit=1_000_000)):
        for l in t["lines"]:
            gl.append([t["date"], t["id"], t["description"], l["code"], l["name"],
                       money(l["amount"]) if l["amount"] > 0 else "", money(-l["amount"]) if l["amount"] < 0 else ""])
    files["04-general-ledger.csv"] = _csv(gl)
    for name, kind in (("05-unpaid-invoices.csv", "receivable"), ("06-unpaid-bills.csv", "payable")):
        a = ledger.aging(cid, kind, as_of)
        files[name] = _csv([["Name"] + a["buckets"] + ["Total"]]
                           + [[r["name"]] + [money(r[k]) for k in a["buckets"]] + [money(r["total"])] for r in a["rows"]]
                           + [["TOTAL"] + [money(a["totals"][k]) for k in a["buckets"]] + [money(a["totals"]["total"])]])
    tax = ledger.sales_tax_summary(cid, start, end)
    files["07-sales-tax.csv"] = _csv([["Sales tax", f"{start} to {end}"], ["Collected", money(tax["collected"])],
                                      ["Paid to the government", money(tax["paid"])],
                                      ["Still owed (today)", money(tax["balance_owed"])]])
    c1099 = ledger.contractor_1099_report(cid, year)
    files["08-1099-contractors.csv"] = _csv([["Vendor", "Email", "Paid", "Needs 1099-NEC?"]]
                                            + [[r["name"], r["email"] or "", money(r["paid"]), "yes" if r["needs_1099"] else "no"]
                                               for r in c1099["rows"]])
    m = ledger.mileage_summary(cid, year)
    files["09-mileage.csv"] = _csv([["Date", "Purpose", "From", "To", "Miles"]]
                                   + [[t["date"], t["purpose"], t["start_place"], t["end_place"], t["miles"]]
                                      for t in reversed(m["trips"])]
                                   + [[], ["Total miles", m["total_miles"]], ["Rate per mile", money(m["rate"])],
                                      ["Deduction", money(m["deduction"])]])
    inv = ledger.inventory_report(cid)
    files["10-inventory-today.csv"] = _csv([["Product", "On hand", "Average cost", "Value"]]
                                           + [[r["name"], r["qty_on_hand"], money(r["avg_cost"]), money(r["value"])]
                                              for r in inv["rows"]]
                                           + [["TOTAL", "", "", money(inv["total_value"])]])

    receipts = ledger.attachments_between(cid, start, end)
    readme = f"""BookNest accountant packet
Company: {company}
Year: {year} ({start} to {end}); balances as of {as_of}
Created: {date.today().isoformat()}

What's inside
  01-profit-and-loss.csv   Income and expenses for the year
  02-balance-sheet.csv     What the business owns and owes
  03-trial-balance.csv     Every account's debit/credit balance (they should match)
  04-general-ledger.csv    Every transaction line for the year
  05-unpaid-invoices.csv   Who owes the business money, by how late
  06-unpaid-bills.csv      Who the business owes, by how late
  07-sales-tax.csv         Sales tax collected and paid
  08-1099-contractors.csv  Payments to vendors marked as 1099 contractors
  09-mileage.csv           Business trips and the standard-mileage deduction
  10-inventory-today.csv   Stock on hand today (not at year end)
  receipts/                {len(receipts)} receipt file(s), named date_transaction-number_original-name

Amounts are in dollars. Books are kept on the accrual basis.
This packet is a summary for your accountant, not tax advice.
"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", readme)
        for name, text in files.items():
            z.writestr(name, "\ufeff" + text)   # the BOM makes Excel read accents correctly
        for r in receipts:
            path = os.path.join(FILES_DIR, r["stored_name"])
            if os.path.exists(path):
                # secure_filename strips slashes and "..", so a file named
                # "../../evil" can't escape the receipts/ folder when unzipped
                safe = secure_filename(r["filename"]) or "receipt"
                z.write(path, f"receipts/{r['date']}_txn{r['transaction_id']}_{r['id']}_{safe}")
    buf.seek(0)
    slug = secure_filename(company) or "company"
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{slug}-accountant-packet-{year}.zip")


# --------------------------------------------------------------------------- AI
@app.post("/api/<int:cid>/ask")
def ask(cid):
    """Compute the numbers in code, then let Claude explain them."""
    start, end = _range()
    accounts = ledger.list_accounts(cid)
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
        "insights": ledger.insights(cid),
        "last_month_vs_month_before": ledger.profit_change(cid),
        "this_month_so_far_vs_last_month": ledger.profit_change(cid, date.today().strftime("%Y-%m")),
        "cash_forecast_90_days": {k: v for k, v in ledger.cash_forecast(cid, 90).items() if k != "series"},
        "unbilled_time": ledger.list_time(cid)["unbilled"],
        "estimated_tax_this_year": ledger.estimated_tax(cid, date.today().year),
        "late_fees_waiting": ledger.late_fee_preview(cid),
        "books_health": ledger.health_check(cid),
        "projects": ledger.list_projects(cid),
        "open_purchase_orders": [p for p in ledger.list_purchase_orders(cid) if p["status"] == "open"],
        # Ids the chat may use when it proposes an action (see ai.check_action)
        "choices": {
            "customers": [{"id": c["id"], "name": c["name"]} for c in ledger.list_customers(cid)],
            "expense_accounts": [{"id": a["id"], "name": a["name"]} for a in accounts if a["type"] == "expense"],
            # money accounts: cash/bank (assets under 1200) and cards (liabilities under 2100)
            "bank_accounts": [{"id": a["id"], "name": a["name"]} for a in accounts
                              if (a["type"] == "asset" and a["code"] < "1200")
                              or (a["type"] == "liability" and a["code"] < "2100")],
        },
    }
    b = body()
    try:
        with database_unlocked():
            answer = ai.ask(b.get("question"), context, b.get("history"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"AI request failed: {exc}"}), 502
    return jsonify(answer)    # {"answer": markdown, "action": {...} or None}


if __name__ == "__main__":
    # Automatic daily backups (set BOOKNEST_AUTO_BACKUP=0 to turn them off).
    # daemon=True: the thread quietly stops when the app stops.
    if os.environ.get("BOOKNEST_AUTO_BACKUP", "1") != "0":
        threading.Thread(target=auto_backup_loop, daemon=True).start()
    # debug=False by default; set FLASK_DEBUG=1 while developing.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1")

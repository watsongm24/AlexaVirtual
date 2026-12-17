"""
app.py - The web server for BookNest.

It's a thin layer: every route reads JSON from the browser, calls a method on
`Ledger`, and sends JSON back. All the accounting rules live in ledger.py.

Run it:
    pip install -r requirements.txt
    python app.py            # then open http://127.0.0.1:5000
"""

import csv
import io
import os
import sqlite3
import tempfile
from datetime import date

from flask import Flask, Response, jsonify, render_template, request, send_file, send_from_directory

import ai
from ledger import Ledger, LedgerError, fmt, to_cents

HERE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=os.path.join(HERE, "static"),
            template_folder=os.path.join(HERE, "templates"))

# Your books are a single SQLite file you own. Back it up like any other file.
ledger = Ledger(os.environ.get("BOOKNEST_DB", os.path.join(HERE, "booknest.db")))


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
    return jsonify({"companies": ledger.list_companies(), "ai": ai.available()})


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
    ledger.delete_transaction(cid, tid)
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
    return jsonify({"id": ledger.create_vendor(cid, b["name"], b.get("email", ""))})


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
                                             int(b["income_account_id"]), b.get("description", ""))})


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


@app.get("/api/backup")
def backup():
    """Download a consistent copy of the whole database.
    sqlite's backup() copies safely even while the app is running."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    dest = sqlite3.connect(path)
    ledger.db.backup(dest)
    dest.close()
    name = f"booknest-backup-{date.today().isoformat()}.db"
    return send_file(path, as_attachment=True, download_name=name)


@app.get("/api/<int:cid>/export/transactions.csv")
def export_csv(cid):
    """A plain CSV your accountant can open in Excel - one row per line."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Date", "Transaction", "Description", "Account Code", "Account", "Debit", "Credit"])
    for t in reversed(ledger.list_transactions(cid, limit=1_000_000)):
        for l in t["lines"]:
            amt = l["amount"]
            w.writerow([t["date"], t["id"], t["description"], l["code"], l["name"],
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
        answer = ai.ask(body()["question"], context)
    except Exception as exc:
        return jsonify({"error": f"AI request failed: {exc}"}), 502
    return jsonify({"answer": answer})


if __name__ == "__main__":
    # debug=False by default; set FLASK_DEBUG=1 while developing.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1")

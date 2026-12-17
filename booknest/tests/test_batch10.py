"""Tests for batch 10: projects (job costing), purchase orders, sales
receipts, the books health check and the money calendar.

Run with:  python -m pytest tests
"""
import importlib
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ledger import Ledger, LedgerError  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Studio")
    acct = lambda code: lg.account_by_code(cid, code)["id"]   # noqa: E731
    return lg, cid, acct


def balance(lg, cid, code):
    return next(a["balance"] for a in lg.list_accounts(cid) if a["code"] == code)


# ------------------------------------------------------------------ projects
def test_project_profit_comes_from_the_ledger(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    v = lg.create_vendor(cid, "Lumber Yard")
    job = lg.create_project(cid, "Deck build", acme, 100000)
    inv = lg.create_invoice(cid, acme, "2026-05-01", "2026-05-31", [{"description": "Deck", "unit_price": "3000"}], tax_rate="10")
    lg.tag_project(cid, "invoice", inv, job)
    lg.pay_invoice(cid, inv, "2026-05-10", acct("1000"), 100000)       # partly paid
    bill = lg.create_bill(cid, v, "L-1", "2026-05-02", "2026-06-01", 120000, acct("5000"))
    lg.tag_project(cid, "bill", bill, job)
    lg.pay_bill(cid, bill, "2026-05-05", acct("1000"))
    tid = lg.simple_entry(cid, "2026-05-03", "Screws", -4500, acct("2000"), acct("6300"))
    lg.tag_project(cid, "transaction", tid, job)
    lg.simple_entry(cid, "2026-05-03", "Unrelated rent", -90000, acct("1000"), acct("6400"))
    lg.add_time(cid, acme, "2026-05-04", "2", "Site visit", 5000)
    t = lg.list_time(cid)["entries"][0]
    lg.tag_project(cid, "time", t["id"], job)

    r = lg.project_report(cid, job)
    assert r["total_income"] == 300000 and r["total_costs"] == 124500 and r["profit"] == 175500
    assert r["margin"] == 58.5 and r["budget_used"] == 124.5           # over budget
    assert r["unbilled_amount"] == 10000 and r["hours"] == 2.0
    assert r["still_owed"] == 230000                                    # 3300 total - 1000 paid
    assert [x["description"] for x in r["transactions"]] == ["Screws", "Bill L-1", "Invoice INV-1001"]
    # Payments only move money: they're tagged but have no effect on profit
    assert all(x["effect"] for x in r["transactions"])
    # Untag
    lg.tag_project(cid, "transaction", tid, None)
    assert lg.project_report(cid, job)["total_costs"] == 120000


def test_project_rules(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    with pytest.raises(LedgerError):
        lg.create_project(cid, "  ")
    job = lg.create_project(cid, "Job")
    inv = lg.create_invoice(cid, acme, "2026-05-01", "2026-05-31", [{"description": "x", "unit_price": "10"}])
    posting = lg._one("SELECT id FROM transactions WHERE invoice_id=?", (inv,))["id"]
    with pytest.raises(LedgerError):        # tag the invoice, not its entry
        lg.tag_project(cid, "transaction", posting, job)
    with pytest.raises(LedgerError):
        lg.tag_project(cid, "invoice", inv, 999)
    with pytest.raises(LedgerError):
        lg.tag_project(cid, "customer", acme, job)
    lg.update_project(cid, job, status="done", budget_cents=5000)
    p = lg.list_projects(cid)[0]
    assert p["status"] == "done" and p["budget"] == 5000
    with pytest.raises(LedgerError):
        lg.update_project(cid, job, status="archived")
    # Another company can't see or tag this project
    other = lg.create_company("Other")
    with pytest.raises(LedgerError):
        lg.project_report(other, job)


def test_billing_project_hours_tags_the_invoice(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    job = lg.create_project(cid, "Job", acme)
    lg.add_time(cid, acme, "2026-05-04", "1.5", "Work", 8000)
    lg.tag_project(cid, "time", lg.list_time(cid)["entries"][0]["id"], job)
    inv = lg.bill_time(cid, acme, "2026-05-05", "2026-06-05")
    assert lg._one("SELECT project_id FROM invoices WHERE id=?", (inv,))["project_id"] == job
    r = lg.project_report(cid, job)
    assert r["total_income"] == 12000 and r["unbilled_amount"] == 0


# ------------------------------------------------------------ purchase orders
def test_purchase_order_to_bill(books):
    lg, cid, acct = books
    v = lg.create_vendor(cid, "Paper Co")
    job = lg.create_project(cid, "Job")
    po = lg.create_purchase_order(cid, v, "2026-05-01", "2026-05-10",
                                  [{"description": "Card stock", "quantity": "4", "unit_cost": "38.50"},
                                   {"description": "", "quantity": "1", "unit_cost": ""}],   # blank row skipped
                                  acct("5000"), "Matte", job)
    p = lg.list_purchase_orders(cid)[0]
    assert p["number"] == "PO-1001" and p["total"] == 15400 and len(p["items"]) == 1 and p["status"] == "open"
    assert balance(lg, cid, "2100") == 0                 # nothing in the books yet
    bill = lg.bill_purchase_order(cid, po, "2026-05-09", "2026-06-08", 16200)   # shipping added
    p = lg.list_purchase_orders(cid)[0]
    assert p["status"] == "billed" and p["bill_id"] == bill and p["bill_reference"] == "PO-1001"
    assert balance(lg, cid, "2100") == 16200
    assert lg.project_report(cid, job)["total_costs"] == 16200
    with pytest.raises(LedgerError):
        lg.bill_purchase_order(cid, po, "2026-05-09", "2026-06-08")
    with pytest.raises(LedgerError):
        lg.cancel_purchase_order(cid, po)
    with pytest.raises(LedgerError):
        lg.create_purchase_order(cid, v, "2026-05-01", "2026-05-10", [], acct("5000"))
    with pytest.raises(LedgerError):
        lg.create_purchase_order(cid, v, "2026-05-01", "2026-05-10", [{"description": "x", "unit_cost": "-1"}], acct("5000"))
    po2 = lg.create_purchase_order(cid, v, "2026-05-01", "2026-05-02", [{"description": "x", "unit_cost": "1"}], acct("5000"))
    lg.cancel_purchase_order(cid, po2)
    assert lg.get_purchase_order(cid, po2)["status"] == "cancelled"


# ------------------------------------------------------------- sales receipts
def test_sales_receipt_is_paid_on_the_spot(books):
    lg, cid, acct = books
    inv = lg.create_sales_receipt(cid, "2026-05-01", [{"description": "Mug", "quantity": 2, "unit_price": "12"}],
                                  acct("1000"), tax_rate="8")
    r = lg.get_invoice(cid, inv)
    assert r["kind"] == "receipt" and r["status"] == "paid" and r["balance_due"] == 0
    assert r["customer"]["name"] == "Walk-in customer"
    assert balance(lg, cid, "1000") == 2592 and balance(lg, cid, "4000") == 2400 and balance(lg, cid, "2200") == 192
    assert balance(lg, cid, "1200") == 0
    # The walk-in customer is reused, not duplicated
    lg.create_sales_receipt(cid, "2026-05-02", [{"description": "Mug", "unit_price": "12"}], acct("1000"))
    assert [c["name"] for c in lg.list_customers(cid)].count("Walk-in customer") == 1


# --------------------------------------------------------------- health check
def test_health_check_scores_and_fixes(books):
    lg, cid, acct = books
    today = date(2026, 6, 30)
    h = lg.health_check(cid, today)
    assert h["score"] == 100 and h["to_fix"] == 0 and h["grade"] == "Excellent"

    lg.import_bank_csv(cid, "Date,Description,Amount\n2026-06-20,MYSTERY,-20.00\n", acct("1000"))   # review + negative
    lg.simple_entry(cid, "2026-06-21", "Laptop", -120000, acct("2000"), acct("6300"))              # no receipt
    acme = lg.create_customer(cid, "Acme")
    lg.create_invoice(cid, acme, "2026-05-01", "2026-05-31", [{"description": "x", "unit_price": "10"}])
    h = lg.health_check(cid, today)
    bad = {c["key"]: c["penalty"] for c in h["checks"] if not c["ok"]}
    assert bad == {"review": 3, "reconcile": 15, "receipts": 2, "overdue_invoices": 5, "negative_cash": 10}
    assert h["score"] == 100 - 35 and h["checks"][0]["key"] == "reconcile"     # worst first
    assert h["checks"][-1]["ok"]

    # Fixing things raises the score
    tid = lg.list_transactions(cid, unreviewed_only=True)[0]["id"]
    lg.recategorize(cid, tid, acct("6100"))
    assert "review" not in {c["key"] for c in lg.health_check(cid, today)["checks"] if not c["ok"]}


def test_health_old_year_not_closed(books):
    lg, cid, acct = books
    lg.simple_entry(cid, "2025-03-01", "Investment", 500000, acct("1010"), acct("3000"))
    keys = lambda d: {c["key"] for c in lg.health_check(cid, d)["checks"] if not c["ok"]}   # noqa: E731
    assert "closed" not in keys(date(2026, 3, 1))       # still tax season
    assert "closed" in keys(date(2026, 5, 1))
    lg.set_lock_date(cid, "2025-12-31")
    assert "closed" not in keys(date(2026, 5, 1))


# ------------------------------------------------------------ money calendar
def test_money_calendar_actual_and_expected(books):
    lg, cid, acct = books
    today = date.today()
    acme = lg.create_customer(cid, "Acme")
    first = today.replace(day=1)
    if today.day > 1:
        lg.simple_entry(cid, first.isoformat(), "Coffee", -450, acct("1000"), acct("6200"))
    lg.create_invoice(cid, acme, today.isoformat(), today.isoformat(), [{"description": "x", "unit_price": "100"}])
    c = lg.money_calendar(cid)
    assert c["month"] == today.strftime("%Y-%m") and c["first_weekday"] == first.weekday()
    kinds = {i["kind"] for d in c["days"] for i in d["items"]}
    if today.day > 1:
        assert "actual" in kinds and c["total_out"] >= 450
    # A future month far ahead is refused, and tax due dates show up
    with pytest.raises(LedgerError):
        lg.money_calendar(cid, f"{today.year + 3}-01")
    past_june = lg.money_calendar(cid, "2025-06", today=date(2026, 1, 1))
    assert any(i["kind"] == "tax" for d in past_june["days"] for i in d["items"])


# ---------------------------------------------------------------- web routes
@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKNEST_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("BOOKNEST_FILES", str(tmp_path / "files"))
    monkeypatch.setenv("BOOKNEST_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.delenv("BOOKNEST_PASSWORD", raising=False)
    sys.modules.pop("app", None)
    app_module = importlib.import_module("app")
    client = app_module.app.test_client()
    cid = client.post("/api/companies", json={"name": "Web Co"}).get_json()["id"]
    accounts = {a["code"]: a["id"] for a in client.get(f"/api/{cid}/accounts").get_json()}
    return client, cid, accounts


def test_batch10_routes(web):
    client, cid, acc = web
    cust = client.post(f"/api/{cid}/customers", json={"name": "Acme"}).get_json()["id"]
    pid = client.post(f"/api/{cid}/projects", json={"name": "Job", "customer_id": cust, "budget": "500"}).get_json()["id"]
    client.post(f"/api/{cid}/invoices", json={"customer_id": cust, "issue_date": "2026-05-01", "due_date": "2026-05-31",
                                              "items": [{"description": "x", "unit_price": "800"}], "project_id": pid})
    client.post(f"/api/{cid}/transactions", json={"date": "2026-05-02", "description": "Tiles", "amount": "-300",
                                                  "bank_account_id": acc["1000"], "category_account_id": acc["6300"],
                                                  "project_id": pid})
    p = client.get(f"/api/{cid}/projects/{pid}").get_json()
    assert p["total_income"] == 80000 and p["total_costs"] == 30000 and p["budget_used"] == 60.0
    assert client.post(f"/api/{cid}/projects/{pid}", json={"status": "done"}).status_code == 200
    assert client.get(f"/api/{cid}/projects").get_json()[0]["status"] == "done"

    v = client.post(f"/api/{cid}/vendors", json={"name": "Paper"}).get_json()["id"]
    po = client.post(f"/api/{cid}/purchase-orders", json={"vendor_id": v, "order_date": "2026-05-01", "expected_date": "2026-05-09",
                                                          "account_id": acc["6300"], "note": "<b>hi</b>",
                                                          "items": [{"description": "Paper", "quantity": "2", "unit_cost": "5"}]}).get_json()["id"]
    page = client.get(f"/po/{cid}/{po}").get_data(as_text=True)
    assert "PO-1001" in page and "&lt;b&gt;hi&lt;/b&gt;" in page          # escaped
    assert client.post(f"/api/{cid}/purchase-orders/{po}/bill", json={"amount": ""}).status_code == 200
    assert client.get(f"/api/{cid}/purchase-orders").get_json()[0]["status"] == "billed"

    r = client.post(f"/api/{cid}/sales-receipts", json={"date": "2026-05-03", "deposit_account_id": acc["1000"],
                                                         "items": [{"description": "Mug", "unit_price": "9"}]})
    rid = r.get_json()["id"]
    assert "SALES RECEIPT" in client.get(f"/invoice/{cid}/{rid}").get_data(as_text=True)

    h = client.get(f"/api/{cid}/health").get_json()
    assert 0 <= h["score"] <= 100 and len(h["checks"]) == 10
    assert client.get(f"/api/{cid}/calendar?month=2026-13").status_code == 400
    assert client.get(f"/api/{cid}/calendar").status_code == 200

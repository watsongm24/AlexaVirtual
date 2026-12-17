"""Tests for batch 9: progress billing, transfer matching, the bill-pay
planner, automatic backups, and chat actions.

Run with:  python -m pytest tests
"""
import importlib
import json
import os
import sys
import zipfile
from datetime import date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ledger import Ledger, LedgerError  # noqa: E402
import ai  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Studio")
    acct = lambda code: lg.account_by_code(cid, code)["id"]   # noqa: E731
    return lg, cid, acct


def balance(lg, cid, code):
    return next(a["balance"] for a in lg.list_accounts(cid) if a["code"] == code)


# --------------------------------------------------------- progress billing
def test_progress_billing_adds_up_to_the_estimate(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    est = lg.create_estimate(cid, acme, "2026-03-01", "2026-04-01",
                             [{"description": "Design", "unit_price": "1000.01"},
                              {"description": "Build", "quantity": 3, "unit_price": "333.33"}], tax_rate="10")
    # $2,000.00 before tax. 30% now:
    first = lg.invoice_estimate_part(cid, est, "2026-03-05", "2026-04-05", percent="30")
    e = lg.list_estimates(cid)[0]
    assert e["status"] == "partial" and e["billed"] == 30000 + 30000   # 30% of each line, rounded to the cent and e["invoices"] == ["INV-1001"]
    inv = next(i for i in lg.list_invoices(cid) if i["id"] == first)
    assert inv["tax"] == 6000     # tax charged on the part billed
    # Full conversion is blocked once part is billed; status can't be flipped
    with pytest.raises(LedgerError):
        lg.convert_estimate(cid, est, "2026-03-06", "2026-04-06")
    with pytest.raises(LedgerError):
        lg.invoice_estimate_part(cid, est, "2026-03-06", "2026-04-06", percent="100")
    # The rest, to the cent
    lg.invoice_estimate_part(cid, est, "2026-04-01", "2026-05-01")
    e = lg.list_estimates(cid)[0]
    assert e["status"] == "invoiced" and e["billed"] == e["subtotal"] == 200000
    with pytest.raises(LedgerError):
        lg.invoice_estimate_part(cid, est, "2026-04-02", "2026-05-02")
    assert balance(lg, cid, "4100") == 200000     # income recognized across both invoices


def test_voiding_a_progress_invoice_reopens_that_part(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    est = lg.create_estimate(cid, acme, "2026-03-01", "2026-04-01", [{"description": "Job", "unit_price": "1000"}])
    a = lg.invoice_estimate_part(cid, est, "2026-03-05", "2026-04-05", percent="50")
    b = lg.invoice_estimate_part(cid, est, "2026-03-20", "2026-04-20", percent="25")
    lg.void_invoice(cid, b, "2026-03-21")
    e = lg.list_estimates(cid)[0]
    assert e["status"] == "partial" and e["billed"] == 50000
    lg.void_invoice(cid, a, "2026-03-21")
    assert lg.list_estimates(cid)[0]["status"] == "open"
    # And the full conversion links its invoice too
    inv = lg.convert_estimate(cid, est, "2026-03-22", "2026-04-22")
    e = lg.list_estimates(cid)[0]
    assert e["status"] == "invoiced" and e["billed"] == 100000 and e["invoice_id"] == inv


def test_custom_line_income_account_is_checked(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    with pytest.raises(LedgerError):     # an expense account is not income
        lg.create_invoice(cid, acme, "2026-01-01", "2026-02-01",
                          [{"description": "x", "unit_price": "5", "income_account_id": acct("6300")}])
    lg.create_invoice(cid, acme, "2026-01-01", "2026-02-01",
                      [{"description": "x", "unit_price": "5", "income_account_id": acct("4900")}])
    assert balance(lg, cid, "4900") == 500


# -------------------------------------------------------- transfer matching
CHECKING = """Date,Description,Amount
2026-05-03,ONLINE TRANSFER TO SAV 4411,-500.00
2026-05-04,COFFEE,-4.50
2026-05-09,TRANSFER TO SAV,-80.00
"""
SAVINGS = """Date,Description,Amount
2026-05-04,TRANSFER FROM CHK 0021,500.00
2026-05-20,TRANSFER FROM CHK,80.00
"""


def test_transfers_are_found_and_merged(books):
    lg, cid, acct = books
    lg.import_bank_csv(cid, CHECKING, acct("1000"))
    lg.import_bank_csv(cid, SAVINGS, acct("1010"))
    pairs = lg.find_transfers(cid)
    # 80.00 arrived 11 days later: too far apart to be sure
    assert [(p["amount"], p["from"], p["to"]) for p in pairs] == [(50000, "Checking", "Savings")]
    before = len(lg.list_transactions(cid))
    lg.match_transfer(cid, pairs[0]["out_id"], pairs[0]["in_id"])
    assert len(lg.list_transactions(cid)) == before - 1
    assert balance(lg, cid, "1000") == -58450 and balance(lg, cid, "1010") == 58000
    assert balance(lg, cid, "6900") == 8450 and balance(lg, cid, "4999") == 8000   # only the unmatched ones left
    assert lg.find_transfers(cid) == []
    with pytest.raises(LedgerError):
        lg.match_transfer(cid, pairs[0]["out_id"], pairs[0]["in_id"])


def test_same_account_and_reviewed_are_not_transfers(books):
    lg, cid, acct = books
    lg.import_bank_csv(cid, "Date,Description,Amount\n2026-05-03,REFUND,25.00\n2026-05-03,BUY,-25.00\n", acct("1000"))
    assert lg.find_transfers(cid) == []      # both in checking: a purchase and a refund
    lg.import_bank_csv(cid, "Date,Description,Amount\n2026-05-04,PAYMENT THANK YOU,25.00\n", acct("2000"))
    pairs = lg.find_transfers(cid)
    assert len(pairs) == 1 and pairs[0]["to"] == "Credit Card"   # paying the card from checking


# ---------------------------------------------------------- bill-pay planner
def test_bill_plan_keeps_the_cushion(books):
    lg, cid, acct = books
    lg.simple_entry(cid, "2026-06-01", "Owner investment", 300000, acct("1000"), acct("3000"))
    v = lg.create_vendor(cid, "Paper Co")
    b1 = lg.create_bill(cid, v, "A", "2026-05-01", "2026-06-01", 120000, acct("6300"))   # overdue
    b2 = lg.create_bill(cid, v, "B", "2026-06-01", "2026-06-12", 90000, acct("6300"))
    b3 = lg.create_bill(cid, v, "C", "2026-06-01", "2026-06-13", 30000, acct("6300"))
    b4 = lg.create_bill(cid, v, "D", "2026-06-01", "2026-08-01", 10000, acct("6300"))     # far away
    plan = lg.bill_plan(cid, today=date(2026, 6, 10))
    assert plan["cash"] == 300000 and plan["cushion"] == 100000
    assert [(r["bill_id"], r["advice"]) for r in plan["rows"]] == [(b1, "pay"), (b2, "wait"), (b3, "pay"), (b4, "later")]
    assert plan["to_pay"] == 150000 and plan["after_paying"] == 150000 and plan["rows"][0]["overdue"]
    lg.set_cash_cushion(cid, 0)
    assert [r["advice"] for r in lg.bill_plan(cid, today=date(2026, 6, 10))["rows"]][:3] == ["pay", "pay", "pay"]
    with pytest.raises(LedgerError):
        lg.set_cash_cushion(cid, -1)
    assert lg.pay_bills(cid, [b1, b3], "2026-06-10", acct("1000")) == 2
    assert balance(lg, cid, "1000") == 150000
    assert [r["bill_id"] for r in lg.bill_plan(cid, today=date(2026, 6, 10))["rows"]] == [b2, b4]


# ---------------------------------------------------------------- chat actions
CHOICES = {"customers": [{"id": 7, "name": "Acme"}], "expense_accounts": [{"id": 20, "name": "Office Supplies"}],
           "bank_accounts": [{"id": 1, "name": "Checking"}]}
NONE = {"type": "none", "customer_id": 0, "account_id": 0, "bank_account_id": 0,
        "amount": "", "hours": "", "date": "", "description": ""}


def test_check_action_only_keeps_offered_ids():
    good = dict(NONE, type="record_expense", account_id=20, bank_account_id=1, amount="42.50",
                date="2026-06-01", description="Ink")
    assert ai.check_action(good, CHOICES) == {"type": "record_expense", "date": "2026-06-01", "description": "Ink",
                                              "amount": "42.50", "account_id": 20, "account": "Office Supplies",
                                              "bank_account_id": 1, "bank": "Checking"}
    assert ai.check_action(dict(good, account_id=99), CHOICES) is None        # invented id
    assert ai.check_action(dict(good, amount="-5"), CHOICES) is None
    assert ai.check_action(dict(good, date="tomorrow"), CHOICES) is None
    assert ai.check_action(NONE, CHOICES) is None
    t = ai.check_action(dict(NONE, type="add_time", customer_id=7, hours="1:30", date="2026-06-01"), CHOICES)
    assert t["customer"] == "Acme" and t["hours"] == "1:30"
    assert ai.check_action(dict(NONE, type="add_time", customer_id=7, date="2026-06-01"), CHOICES) is None
    assert ai.check_action(dict(NONE, type="delete_everything", date="2026-06-01"), CHOICES) is None


# ------------------------------------------------------------- web routes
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
    return app_module, client, cid, accounts, tmp_path


def test_backups_are_made_listed_pruned_and_safe(web, monkeypatch):
    app_module, client, cid, acc, tmp = web
    assert client.get("/api/backups").get_json()["backups"] == []
    name = client.post("/api/backups").get_json()["name"]
    with zipfile.ZipFile(tmp / "backups" / name) as z:
        assert "booknest.db" in z.namelist()
    listed = client.get("/api/backups").get_json()["backups"]
    assert [b["name"] for b in listed] == [name] and listed[0]["bytes"] > 0
    assert client.get(f"/api/backups/{name}").status_code == 200
    # Only our own file names can be downloaded
    (tmp / "backups" / "secret.txt").write_text("x")
    assert client.get("/api/backups/secret.txt").status_code == 404
    assert client.get("/api/backups/..%2Ftest.db").status_code == 404
    # Old ones are pruned
    monkeypatch.setattr(app_module, "KEEP_BACKUPS", 2)
    for n in ("2020-01-01-000000", "2020-01-02-000000"):
        (tmp / "backups" / f"booknest-{n}.zip").write_bytes(b"old")
    app_module.make_backup()
    names = [b["name"] for b in client.get("/api/backups").get_json()["backups"]]
    assert len(names) == 2 and "booknest-2020-01-01-000000.zip" not in names
    assert (tmp / "backups" / "secret.txt").exists()     # never touches files that aren't ours


def test_planner_transfer_and_progress_routes(web):
    _, client, cid, acc, _ = web
    client.post(f"/api/{cid}/transactions", json={"date": "2026-06-01", "description": "Investment", "amount": "3000",
                                                  "bank_account_id": acc["1000"], "category_account_id": acc["3000"]})
    v = client.post(f"/api/{cid}/vendors", json={"name": "Paper"}).get_json()["id"]
    bid = client.post(f"/api/{cid}/bills", json={"vendor_id": v, "reference": "1", "bill_date": "2026-06-01",
                                                 "due_date": "2026-06-02", "amount": "100", "account_id": acc["6300"]}).get_json()["id"]
    plan = client.get(f"/api/{cid}/bill-plan").get_json()
    assert plan["rows"][0]["advice"] == "pay"
    assert client.post(f"/api/{cid}/bill-plan/cushion", json={"cushion": "2950"}).status_code == 200
    assert client.get(f"/api/{cid}/bill-plan").get_json()["rows"][0]["advice"] == "wait"
    assert client.post(f"/api/{cid}/bills/pay-many", json={"bill_ids": [], "account_id": acc["1000"]}).status_code == 400
    assert client.post(f"/api/{cid}/bills/pay-many", json={"bill_ids": [bid], "account_id": acc["1000"]}).get_json() == {"paid": 1}

    assert client.get(f"/api/{cid}/transfers").get_json() == []
    cust = client.post(f"/api/{cid}/customers", json={"name": "Acme"}).get_json()["id"]
    est = client.post(f"/api/{cid}/estimates", json={"customer_id": cust, "issue_date": "2026-06-01", "expiry_date": "2026-07-01",
                                                     "items": [{"description": "Job", "unit_price": "800"}]}).get_json()["id"]
    assert client.post(f"/api/{cid}/estimates/{est}/invoice-part", json={"percent": "0"}).status_code == 400
    assert client.post(f"/api/{cid}/estimates/{est}/invoice-part", json={"percent": "25"}).status_code == 200
    assert client.post(f"/api/{cid}/estimates/{est}/invoice-part", json={}).status_code == 200
    assert client.get(f"/api/{cid}/estimates").get_json()[0]["status"] == "invoiced"


def test_chat_returns_checked_action(web, monkeypatch):
    app_module, client, cid, acc, _ = web
    cust = client.post(f"/api/{cid}/customers", json={"name": "Acme"}).get_json()["id"]
    sent = {}

    def fake(**k):
        sent.update(k)
        return json.dumps({"answer": "Ready.", "action": dict(NONE, type="create_invoice", customer_id=cust,
                                                               amount="300", date="2026-06-01", description="Site")})
    monkeypatch.setattr(app_module.ai, "available", lambda: True)
    monkeypatch.setattr(app_module.ai, "_create", fake)
    r = client.post(f"/api/{cid}/ask", json={"question": "Invoice Acme $300 for the site"}).get_json()
    assert r["answer"] == "Ready." and r["action"]["customer"] == "Acme" and r["action"]["amount"] == "300"
    books = json.loads(sent["system"][1]["text"].split("<books>\n")[1].split("\n</books>")[0])
    assert [c["name"] for c in books["choices"]["customers"]] == ["Acme"]
    assert {b["name"] for b in books["choices"]["bank_accounts"]} == {"Checking", "Savings", "Credit Card"}
    assert sent["output_config"]["format"]["type"] == "json_schema"

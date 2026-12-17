"""
Tests for: products & services, sales tax, partial payments, aging,
reconciliation, the account register, transaction search, and upgrading an
old database. Run with:  python -m pytest tests
"""

import os
import sqlite3
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger import Ledger, LedgerError  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Test Co")
    acct = lambda code: lg.account_by_code(cid, code)["id"]
    return lg, cid, acct


def days_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


def test_items_and_sales_tax(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    widget = lg.create_item(cid, "Widget", 2_500, acct("4000"), "Blue widget")
    inv = lg.create_invoice(cid, cust, "2026-01-01", "2026-01-31", [
        {"item_id": widget, "quantity": 4},                               # 4 x $25 -> Sales
        {"description": "Setup", "quantity": 1, "unit_price": "50"},     # -> Service Income
    ], tax_rate="8.25")
    i = lg.get_invoice(cid, inv)
    assert i["subtotal"] == 15_000
    assert i["tax"] == 1_238              # 8.25% of $150 = $12.375 -> $12.38
    assert i["total"] == 16_238
    assert i["items"][0]["description"] == "Blue widget"   # filled from the item
    bal = {a["code"]: a["balance"] for a in lg.list_accounts(cid)}
    assert bal["4000"] == 10_000 and bal["4100"] == 5_000
    assert bal["2200"] == 1_238 and bal["1200"] == 16_238
    assert lg.trial_balance(cid, "2026-12-31")["balanced"]


def test_partial_invoice_payments(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    inv = lg.create_invoice(cid, cust, "2026-01-01", "2026-01-31",
                            [{"description": "Work", "unit_price": "1000"}])
    lg.pay_invoice(cid, inv, "2026-01-10", acct("1000"), amount=40_000)
    i = lg.get_invoice(cid, inv)
    assert i["status"] == "partial" and i["balance_due"] == 60_000
    assert lg.list_customers(cid)[0]["balance"] == 60_000
    with pytest.raises(LedgerError):            # can't overpay
        lg.pay_invoice(cid, inv, "2026-01-11", acct("1000"), amount=60_001)
    lg.pay_invoice(cid, inv, "2026-01-12", acct("1000"))   # rest of it
    assert lg.get_invoice(cid, inv)["status"] == "paid"


def test_partial_bill_payments(books):
    lg, cid, acct = books
    v = lg.create_vendor(cid, "Supplier")
    b = lg.create_bill(cid, v, "S-1", "2026-01-01", "2026-01-31", 30_000, acct("5000"))
    lg.pay_bill(cid, b, "2026-01-05", acct("1000"), amount=10_000)
    assert lg.list_vendors(cid)[0]["balance"] == 20_000
    assert lg.list_bills(cid)[0]["status"] == "partial"


def test_aging_buckets(books):
    lg, cid, acct = books
    a = lg.create_customer(cid, "Alpha")
    z = lg.create_customer(cid, "Zulu")
    item = [{"description": "x", "unit_price": "100"}]
    lg.create_invoice(cid, a, days_ago(40), days_ago(10), item)     # 10 days late
    lg.create_invoice(cid, a, days_ago(100), days_ago(70), item)    # 70 days late
    lg.create_invoice(cid, z, days_ago(1), days_ago(-29), item)     # not due yet
    r = lg.aging(cid, "receivable")
    alpha = next(row for row in r["rows"] if row["name"] == "Alpha")
    assert alpha["1-30"] == 10_000 and alpha["61-90"] == 10_000 and alpha["total"] == 20_000
    assert r["totals"]["current"] == 10_000 and r["totals"]["total"] == 30_000


def test_reconciliation(books):
    lg, cid, acct = books
    bank = acct("1000")
    t1 = lg.simple_entry(cid, "2026-01-02", "Deposit", 100_000, bank, acct("4000"))
    lg.simple_entry(cid, "2026-01-05", "Rent", -40_000, bank, acct("6400"))
    lg.simple_entry(cid, "2026-01-30", "Late check (not on statement)", -5_000, bank, acct("6300"))

    info = lg.reconcile_start(cid, bank, "2026-01-31")
    assert info["beginning_balance"] == 0 and len(info["lines"]) == 3
    ids = [l["id"] for l in info["lines"] if l["amount"] != -5_000]
    with pytest.raises(LedgerError):     # wrong statement balance is refused
        lg.reconcile_finish(cid, bank, "2026-01-31", 61_000, ids)
    lg.reconcile_finish(cid, bank, "2026-01-31", 60_000, ids)

    # Next month starts from the reconciled balance, with only the uncleared check left
    nxt = lg.reconcile_start(cid, bank, "2026-02-28")
    assert nxt["beginning_balance"] == 60_000 and len(nxt["lines"]) == 1
    # Reconciled transactions are protected from deletion
    with pytest.raises(LedgerError):
        lg.delete_transaction(cid, t1)
    assert lg.list_reconciliations(cid)[0]["items"] == 2


def test_credit_card_reconciliation_uses_natural_sign(books):
    lg, cid, acct = books
    card = acct("2000")
    lg.simple_entry(cid, "2026-01-03", "Software", -3_000, card, acct("6500"))  # card balance owed: 30
    info = lg.reconcile_start(cid, card, "2026-01-31")
    assert info["lines"][0]["amount"] == 3_000
    lg.reconcile_finish(cid, card, "2026-01-31", 3_000, [info["lines"][0]["id"]])


def test_account_register_running_balance(books):
    lg, cid, acct = books
    bank = acct("1000")
    lg.simple_entry(cid, "2026-01-01", "Opening", 50_000, bank, acct("3000"))
    lg.simple_entry(cid, "2026-02-01", "Sale", 20_000, bank, acct("4000"))
    lg.simple_entry(cid, "2026-02-03", "Rent", -30_000, bank, acct("6400"))
    reg = lg.account_register(cid, bank, start="2026-02-01")
    assert reg["opening_balance"] == 50_000
    assert [r["balance"] for r in reg["rows"]] == [70_000, 40_000]
    assert reg["closing_balance"] == 40_000


def test_transaction_search(books):
    lg, cid, acct = books
    bank = acct("1000")
    lg.simple_entry(cid, "2026-01-01", "Coffee beans", -1_000, bank, acct("5000"))
    lg.simple_entry(cid, "2026-02-01", "Coffee machine", -90_000, bank, acct("1500"))
    lg.simple_entry(cid, "2026-02-02", "Rent", -40_000, bank, acct("6400"))
    assert len(lg.list_transactions(cid, q="coffee")) == 2
    assert len(lg.list_transactions(cid, q="coffee", start="2026-02-01")) == 1
    assert len(lg.list_transactions(cid, account_id=acct("6400"))) == 1
    # Search text is a parameter, not SQL: this just finds nothing
    assert lg.list_transactions(cid, q="' OR 1=1 --") == []


def test_old_database_is_upgraded(tmp_path):
    """A database from version 1 (no tax/paid columns) still opens and works."""
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT NOT NULL, created_at TEXT);
      CREATE TABLE customers (id INTEGER PRIMARY KEY, company_id INTEGER, name TEXT NOT NULL, email TEXT);
      CREATE TABLE invoices (id INTEGER PRIMARY KEY, company_id INTEGER, customer_id INTEGER,
        number TEXT, issue_date TEXT, due_date TEXT, status TEXT DEFAULT 'open', total INTEGER);
      INSERT INTO companies VALUES (1, 'Old Co', '2025-01-01');
      INSERT INTO customers VALUES (1, 1, 'Cust', '');
      INSERT INTO invoices VALUES (1, 1, 1, 'INV-1001', '2025-01-01', '2025-02-01', 'paid', 5000);
      INSERT INTO invoices VALUES (2, 1, 1, 'INV-1002', '2025-01-01', '2025-02-01', 'open', 7000);
    """)
    con.commit()
    con.close()
    lg = Ledger(path)
    invs = {i["number"]: i for i in lg.list_invoices(1)}
    assert invs["INV-1001"]["balance_due"] == 0 and invs["INV-1001"]["subtotal"] == 5000
    assert invs["INV-1002"]["balance_due"] == 7000

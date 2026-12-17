"""
Tests for the accounting engine. Run with:   python -m pytest booknest/tests
Each test uses a fresh in-memory database (":memory:"), so nothing touches disk.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger import Ledger, LedgerError, fmt, to_cents  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Test Co")
    acct = lambda code: lg.account_by_code(cid, code)["id"]
    return lg, cid, acct


def test_money_parsing():
    assert to_cents("12.34") == 1234
    assert to_cents("$1,200") == 120000
    assert to_cents("(45.00)") == -4500
    assert to_cents("2.345") == 235          # half-up rounding
    assert fmt(-123456) == "-1,234.56"
    with pytest.raises(ValueError):
        to_cents("abc")


def test_unbalanced_entry_is_rejected(books):
    lg, cid, acct = books
    with pytest.raises(LedgerError):
        lg.post(cid, "2026-01-05", "bad", [(acct("1000"), 100), (acct("6400"), -99)])


def test_cannot_use_another_companys_account(books):
    lg, cid, acct = books
    other = lg.create_company("Other Co")
    other_cash = lg.account_by_code(other, "1000")["id"]
    with pytest.raises(LedgerError):
        lg.simple_entry(cid, "2026-01-05", "x", -100, other_cash, acct("6400"))


def test_pnl_and_balance_sheet_balance(books):
    lg, cid, acct = books
    # Owner puts in $10,000, earns $3,000, pays $1,200 rent
    lg.simple_entry(cid, "2026-01-01", "Owner investment", 1_000_000, acct("1000"), acct("3000"))
    lg.simple_entry(cid, "2026-01-10", "Client payment", 300_000, acct("1000"), acct("4100"))
    lg.simple_entry(cid, "2026-01-15", "Rent", -120_000, acct("1000"), acct("6400"))

    pnl = lg.profit_and_loss(cid, "2026-01-01", "2026-01-31")
    assert pnl["total_income"] == 300_000
    assert pnl["total_expenses"] == 120_000
    assert pnl["net_income"] == 180_000

    bs = lg.balance_sheet(cid, "2026-01-31")
    assert bs["total_assets"] == 1_180_000
    assert bs["balanced"]
    assert lg.trial_balance(cid, "2026-01-31")["balanced"]

    # Date range filtering: nothing in February
    assert lg.profit_and_loss(cid, "2026-02-01", "2026-02-28")["net_income"] == 0


def test_invoice_lifecycle(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    inv = lg.create_invoice(cid, cust, "2026-02-01", "2026-03-01",
                            [{"description": "Consulting", "quantity": "1.5", "unit_price": "100"}])
    assert lg.list_invoices(cid)[0]["total"] == 15_000
    assert lg.list_customers(cid)[0]["balance"] == 15_000
    assert lg.account_by_code(cid, "1200")  # A/R exists
    lg.pay_invoice(cid, inv, "2026-02-10", acct("1000"))
    accounts = {a["code"]: a["balance"] for a in lg.list_accounts(cid)}
    assert accounts["1000"] == 15_000 and accounts["1200"] == 0
    with pytest.raises(LedgerError):
        lg.pay_invoice(cid, inv, "2026-02-11", acct("1000"))


def test_bill_lifecycle(books):
    lg, cid, acct = books
    v = lg.create_vendor(cid, "Landlord LLC")
    bill = lg.create_bill(cid, v, "R-1", "2026-03-01", "2026-03-15", 200_000, acct("6400"))
    assert lg.list_vendors(cid)[0]["balance"] == 200_000
    lg.pay_bill(cid, bill, "2026-03-10", acct("1000"))
    accounts = {a["code"]: a["balance"] for a in lg.list_accounts(cid)}
    assert accounts["2100"] == 0 and accounts["1000"] == -200_000 and accounts["6400"] == 200_000
    assert lg.balance_sheet(cid, "2026-12-31")["balanced"]


def test_csv_import_rules_review_and_duplicates(books):
    lg, cid, acct = books
    lg.add_rule(cid, "github", acct("6500"))
    csv_text = """Date,Description,Amount
01/03/2026,GITHUB INC,-21.00
01/04/2026,Mystery Shop,-9.99
2026-01-05,Stripe payout,500.00
"""
    r = lg.import_bank_csv(cid, csv_text, acct("1000"))
    assert r == {"imported": 3, "skipped_duplicates": 0, "ai_suggested": 0}
    # Rule-matched row is reviewed; the other two wait in the queue
    queue = lg.list_transactions(cid, unreviewed_only=True)
    assert len(queue) == 2
    # Importing the same file again creates nothing new
    assert lg.import_bank_csv(cid, csv_text, acct("1000"))["skipped_duplicates"] == 3
    # Reviewing moves the category and clears the queue item
    mystery = next(t for t in queue if t["description"] == "Mystery Shop")
    lg.recategorize(cid, mystery["id"], acct("6300"))
    assert len(lg.list_transactions(cid, unreviewed_only=True)) == 1


def test_ai_suggestions_stay_unreviewed(books):
    lg, cid, acct = books
    fake_ai = lambda txns, accounts: {t["id"]: acct("6500") for t in txns}
    lg.import_bank_csv(cid, "Date,Description,Amount\n2026-01-03,Some SaaS,-10\n",
                       acct("1000"), categorizer=fake_ai)
    t = lg.list_transactions(cid, unreviewed_only=True)[0]
    assert any(l["code"] == "6500" for l in t["lines"])   # suggestion applied
    assert t["reviewed"] == 0                              # but a human still confirms


def test_debit_credit_columns(books):
    lg, cid, acct = books
    csv_text = "Date,Memo,Debit,Credit\n2026-01-03,Coffee,4.50,\n2026-01-04,Refund,,10.00\n"
    lg.import_bank_csv(cid, csv_text, acct("1000"))
    cash = next(a for a in lg.list_accounts(cid) if a["code"] == "1000")
    assert cash["balance"] == 550

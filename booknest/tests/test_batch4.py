"""
Tests for: credit notes, customer statements, sales tax, the 1099
contractor report, and attachment records.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger import Ledger, LedgerError  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Test Co")
    acct = lambda code: lg.account_by_code(cid, code)["id"]
    return lg, cid, acct


def make_invoice(lg, cid, cust, amount="1000", d="2026-01-01", tax="0"):
    return lg.create_invoice(cid, cust, d, "2026-01-31", [{"description": "Work", "unit_price": amount}], tax_rate=tax)


def test_credit_note_reduces_balance(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    inv = make_invoice(lg, cid, cust)
    lg.pay_invoice(cid, inv, "2026-01-10", acct("1000"), amount=60_000)
    assert lg.create_credit_note(cid, inv, "2026-01-12", 10_000, "Late delivery") == "CN-1001"
    i = lg.get_invoice(cid, inv)
    assert i["balance_due"] == 30_000 and i["credited"] == 10_000 and i["status"] == "partial"
    assert lg.list_customers(cid)[0]["balance"] == 30_000
    with pytest.raises(LedgerError):                       # can't credit more than is owed
        lg.create_credit_note(cid, inv, "2026-01-13", 30_001)
    lg.pay_invoice(cid, inv, "2026-01-15", acct("1000"))    # pays the remaining 300
    assert lg.get_invoice(cid, inv)["status"] == "paid"
    # Discounts & Returns account was created and shows as negative income
    pnl = lg.profit_and_loss(cid, "2026-01-01", "2026-01-31")
    returns = next(r for r in pnl["income"] if r["code"] == "4950")
    assert returns["balance"] == -10_000 and pnl["total_income"] == 90_000
    assert lg.trial_balance(cid, "2026-12-31")["balanced"]


def test_credit_note_can_settle_invoice(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    inv = make_invoice(lg, cid, cust, "50")
    lg.create_credit_note(cid, inv, "2026-01-05", 5_000, "Write-off")
    assert lg.get_invoice(cid, inv)["status"] == "paid"
    with pytest.raises(LedgerError):
        lg.pay_invoice(cid, inv, "2026-01-06", acct("1000"))


def test_customer_statement(books):
    lg, cid, acct = books
    a = lg.create_customer(cid, "Acme")
    b = lg.create_customer(cid, "Other")
    old = make_invoice(lg, cid, a, "200", "2025-12-01")
    make_invoice(lg, cid, b, "999", "2026-01-02")           # another customer: excluded
    inv = make_invoice(lg, cid, a, "500", "2026-01-05")
    lg.pay_invoice(cid, old, "2026-01-08", acct("1000"))
    lg.create_credit_note(cid, inv, "2026-01-09", 5_000)
    st = lg.customer_statement(cid, a, "2026-01-01", "2026-01-31")
    assert st["opening_balance"] == 20_000
    assert [(r["charge"], r["payment"]) for r in st["rows"]] == [(50_000, 0), (0, 20_000), (0, 5_000)]
    assert st["closing_balance"] == 45_000
    assert [i["id"] for i in st["open_invoices"]] == [inv]


def test_sales_tax_summary_and_payment(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    make_invoice(lg, cid, cust, "1000", "2026-01-05", tax="8")     # $80 tax
    make_invoice(lg, cid, cust, "500", "2026-02-05", tax="8")      # $40 tax
    q1 = lg.sales_tax_summary(cid, "2026-01-01", "2026-01-31")
    assert q1["collected"] == 8_000 and q1["balance_owed"] == 12_000
    lg.pay_sales_tax(cid, "2026-02-20", 8_000, acct("1000"))
    s = lg.sales_tax_summary(cid, "2026-02-01", "2026-02-28")
    assert s["collected"] == 4_000 and s["paid"] == 8_000 and s["balance_owed"] == 4_000
    with pytest.raises(LedgerError):                    # can't pay more than you owe
        lg.pay_sales_tax(cid, "2026-02-21", 4_001, acct("1000"))


def test_1099_report(books):
    lg, cid, acct = books
    dev = lg.create_vendor(cid, "Freelance Dev", is_1099=True)
    small = lg.create_vendor(cid, "Small Gig", is_1099=True)
    shop = lg.create_vendor(cid, "Office Store")              # not a contractor
    b1 = lg.create_bill(cid, dev, "D1", "2025-12-20", "2026-01-20", 100_000, acct("6800"))
    lg.pay_bill(cid, b1, "2026-01-05", acct("1000"), amount=40_000)
    lg.pay_bill(cid, b1, "2026-02-05", acct("1000"))
    b2 = lg.create_bill(cid, small, "S1", "2026-03-01", "2026-03-31", 50_000, acct("6800"))
    lg.pay_bill(cid, b2, "2026-03-10", acct("1000"))
    b3 = lg.create_bill(cid, shop, "O1", "2026-03-01", "2026-03-31", 90_000, acct("6300"))
    lg.pay_bill(cid, b3, "2026-03-10", acct("1000"))
    b4 = lg.create_bill(cid, dev, "D2", "2026-12-01", "2026-12-31", 7_000, acct("6800"))
    lg.pay_bill(cid, b4, "2027-01-02", acct("1000"))          # paid next year: not counted
    r = lg.contractor_1099_report(cid, 2026)
    rows = {x["name"]: x for x in r["rows"]}
    assert set(rows) == {"Freelance Dev", "Small Gig"}
    assert rows["Freelance Dev"]["paid"] == 100_000 and rows["Freelance Dev"]["needs_1099"]
    assert rows["Small Gig"]["paid"] == 50_000 and not rows["Small Gig"]["needs_1099"]
    lg.set_vendor_1099(cid, shop, True)
    assert len(lg.contractor_1099_report(cid, 2026)["rows"]) == 3


def test_attachment_records(books):
    lg, cid, acct = books
    t = lg.simple_entry(cid, "2026-01-05", "Printer", -20_000, acct("1000"), acct("6300"))
    aid = lg.add_attachment(cid, t, "receipt.pdf", "abc123.pdf", "application/pdf", 1234)
    assert lg.list_transactions(cid)[0]["attachments"] == 1
    other = lg.create_company("Other")
    with pytest.raises(LedgerError):                     # another company can't read it
        lg.get_attachment(other, aid)
    assert lg.delete_transaction(cid, t) == ["abc123.pdf"]   # caller deletes the file
    assert lg.list_attachments(cid, t) == []

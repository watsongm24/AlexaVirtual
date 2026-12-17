"""
Tests for: estimates, recurring schedules, budgets, cash flow, editing
transactions, closing the books (lock date) and the audit log.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger import Ledger, LedgerError, nth_occurrence  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Test Co")
    acct = lambda code: lg.account_by_code(cid, code)["id"]
    return lg, cid, acct


def test_estimate_to_invoice(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Acme")
    est = lg.create_estimate(cid, cust, "2026-01-01", "2026-01-31",
                             [{"description": "Kitchen remodel", "unit_price": "5000"}], tax_rate="5")
    e = lg.list_estimates(cid)[0]
    assert e["number"] == "EST-1001" and e["total"] == 525_000
    # Estimates are not accounting entries: nothing posted yet
    assert lg.list_transactions(cid) == []
    inv = lg.convert_estimate(cid, est, "2026-02-01", "2026-03-01")
    assert lg.get_invoice(cid, inv)["total"] == 525_000
    e = lg.list_estimates(cid)[0]
    assert e["status"] == "invoiced" and e["invoice_number"] == "INV-1001"
    with pytest.raises(LedgerError):
        lg.convert_estimate(cid, est, "2026-02-01", "2026-03-01")


def test_schedule_dates_do_not_drift():
    assert [nth_occurrence("2026-01-31", "monthly", n) for n in range(4)] == \
        ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"]
    assert nth_occurrence("2026-01-01", "weekly", 2) == "2026-01-15"
    assert nth_occurrence("2026-01-15", "quarterly", 1) == "2026-04-15"
    assert nth_occurrence("2024-02-29", "yearly", 1) == "2025-02-28"


def test_recurring_transaction_catches_up_and_ends(books):
    lg, cid, acct = books
    lg.create_recurring(cid, "transaction", "Rent", "monthly", "2026-01-01",
                        {"description": "Rent", "amount": -150_000,
                         "bank_account_id": acct("1000"), "category_account_id": acct("6400")},
                        end_date="2026-03-15")
    assert lg.run_recurring(cid, up_to="2026-02-10") == 2        # Jan + Feb
    assert lg.run_recurring(cid, up_to="2026-02-10") == 0        # running again adds nothing
    assert lg.run_recurring(cid, up_to="2026-12-31") == 1        # Mar, then it ends
    r = lg.list_recurring(cid)[0]
    assert r["active"] == 0 and r["runs_done"] == 3
    assert lg.profit_and_loss(cid, "2026-01-01", "2026-12-31")["total_expenses"] == 450_000


def test_recurring_invoice(books):
    lg, cid, acct = books
    cust = lg.create_customer(cid, "Retainer client")
    lg.create_recurring(cid, "invoice", "Monthly retainer", "monthly", "2026-01-05",
                        {"customer_id": cust, "items": [{"description": "Retainer", "unit_price": "2000"}],
                         "tax_rate": "0", "due_days": 15})
    assert lg.run_recurring(cid, up_to="2026-03-31") == 3
    invs = lg.list_invoices(cid)
    assert len(invs) == 3 and invs[0]["due_date"] == "2026-03-20"


def test_recurring_pauses_on_error(books):
    lg, cid, acct = books
    lg.create_recurring(cid, "transaction", "Fee", "monthly", "2026-01-01",
                        {"description": "Fee", "amount": -1_000,
                         "bank_account_id": acct("1000"), "category_account_id": acct("6100")})
    lg.set_lock_date(cid, "2026-01-31")          # January is closed
    assert lg.run_recurring(cid, up_to="2026-03-01") == 0
    r = lg.list_recurring(cid)[0]
    assert r["active"] == 0 and "closed" in r["last_error"]


def test_budget_vs_actual(books):
    lg, cid, acct = books
    lg.set_budget(cid, acct("6000"), 50_000)                  # $500/month on ads
    lg.set_budget(cid, acct("4000"), 300_000)                 # $3,000/month in sales
    lg.simple_entry(cid, "2026-01-10", "Ads", -60_000, acct("1000"), acct("6000"))
    lg.simple_entry(cid, "2026-02-10", "Ads", -30_000, acct("1000"), acct("6000"))
    lg.simple_entry(cid, "2026-01-15", "Sales", 700_000, acct("1000"), acct("4000"))
    r = lg.budget_vs_actual(cid, "2026-01-01", "2026-02-28")
    assert r["months"] == 2
    ads = next(x for x in r["rows"] if x["code"] == "6000")
    assert ads["budget"] == 100_000 and ads["actual"] == 90_000 and ads["on_track"]
    sales = next(x for x in r["rows"] if x["code"] == "4000")
    assert sales["difference"] == 100_000 and sales["on_track"] and sales["percent"] == 117
    with pytest.raises(LedgerError):
        lg.set_budget(cid, acct("1000"), 100)                 # not for bank accounts


def test_cash_flow_statement(books):
    lg, cid, acct = books
    lg.simple_entry(cid, "2025-12-31", "Opening cash", 100_000, acct("1000"), acct("3000"))
    lg.simple_entry(cid, "2026-01-05", "Sales", 50_000, acct("1000"), acct("4000"))
    lg.simple_entry(cid, "2026-01-06", "Laptop", -120_000, acct("1000"), acct("1500"))
    lg.simple_entry(cid, "2026-01-07", "Owner draw", -10_000, acct("1000"), acct("3100"))
    lg.simple_entry(cid, "2026-01-08", "To savings", -20_000, acct("1000"), acct("1010"))  # cash to cash
    cust = lg.create_customer(cid, "C")
    inv = lg.create_invoice(cid, cust, "2026-01-09", "2026-02-09", [{"description": "x", "unit_price": "300"}])
    lg.pay_invoice(cid, inv, "2026-01-20", acct("1000"))
    cf = lg.cash_flow(cid, "2026-01-01", "2026-01-31")
    assert cf["totals"] == {"operating": 80_000, "investing": -120_000, "financing": -10_000}
    assert cf["opening_cash"] == 100_000 and cf["closing_cash"] == 50_000
    assert cf["balanced"]


def test_edit_transaction(books):
    lg, cid, acct = books
    t = lg.simple_entry(cid, "2026-01-05", "Lunch", -2_000, acct("1000"), acct("6200"))
    lg.update_transaction(cid, t, "2026-01-06", "Client lunch",
                          [(acct("1000"), -2_500), (acct("6200"), 2_500)])
    txn = lg.list_transactions(cid)[0]
    assert txn["date"] == "2026-01-06" and txn["description"] == "Client lunch"
    assert sorted(l["amount"] for l in txn["lines"]) == [-2_500, 2_500]
    with pytest.raises(LedgerError):     # must still balance
        lg.update_transaction(cid, t, "2026-01-06", "x", [(acct("1000"), -1), (acct("6200"), 2)])
    cust = lg.create_customer(cid, "C")
    lg.create_invoice(cid, cust, "2026-01-09", "2026-02-09", [{"description": "x", "unit_price": "1"}])
    inv_txn = lg.list_transactions(cid, q="Invoice")[0]["id"]
    with pytest.raises(LedgerError):     # invoice entries are edited via the invoice
        lg.update_transaction(cid, inv_txn, "2026-01-09", "x", [(acct("1000"), 1), (acct("6200"), -1)])


def test_closed_books_block_changes(books):
    lg, cid, acct = books
    old = lg.simple_entry(cid, "2025-12-15", "Old", -1_000, acct("1000"), acct("6300"))
    lg.set_lock_date(cid, "2025-12-31")
    for action in (
        lambda: lg.simple_entry(cid, "2025-12-20", "Late", -500, acct("1000"), acct("6300")),
        lambda: lg.delete_transaction(cid, old),
        lambda: lg.update_transaction(cid, old, "2026-01-02", "Moved", [(acct("1000"), -1_000), (acct("6300"), 1_000)]),
        lambda: lg.recategorize(cid, old, acct("6400")),
        lambda: lg.create_bill(cid, lg.create_vendor(cid, "V"), "B", "2025-12-01", "2026-01-01", 100, acct("6300")),
    ):
        with pytest.raises(LedgerError):
            action()
    assert lg.list_bills(cid) == []      # the blocked bill left nothing half-saved
    lg.simple_entry(cid, "2026-01-02", "New year", -500, acct("1000"), acct("6300"))   # open period is fine
    lg.set_lock_date(cid, None)
    lg.delete_transaction(cid, old)      # reopened


def test_audit_log(books):
    lg, cid, acct = books
    t = lg.simple_entry(cid, "2026-01-05", "Coffee", -500, acct("1000"), acct("6200"))
    lg.delete_transaction(cid, t)
    actions = [r["action"] for r in lg.audit_log(cid)]
    assert actions[:2] == ["delete", "add"]
    assert "Coffee" in lg.audit_log(cid)[0]["detail"]

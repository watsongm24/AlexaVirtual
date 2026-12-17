"""Tests for inventory, voiding invoices, the mileage log and search."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ledger import Ledger, LedgerError  # noqa: E402


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Mug Shop")
    acct = lambda code: lg.account_by_code(cid, code)["id"]   # noqa: E731
    cust = lg.create_customer(cid, "Cafe One", "cafe@example.com")
    return lg, cid, acct, cust


def balance(lg, cid, code):
    return next(a["balance"] for a in lg.list_accounts(cid) if a["code"] == code)


def test_moving_average_cost_and_cogs_on_sale(books):
    lg, cid, acct, cust = books
    mug = lg.create_item(cid, "Mug", 1_500, acct("4000"), track_inventory=True, reorder_point=5)
    # 10 mugs at $4, then 10 more at $6 -> average $5
    lg.receive_inventory(cid, mug, "2026-01-02", 10, 400, acct("1000"))
    lg.receive_inventory(cid, mug, "2026-01-05", 10, 600, acct("1000"))
    item = next(i for i in lg.list_items(cid) if i["id"] == mug)
    assert item["qty_on_hand"] == 20 and item["avg_cost"] == 500
    assert balance(lg, cid, "1300") == 10_000

    # Sell 4 mugs at $15: income $60, and $20 of cost moves to COGS
    lg.create_invoice(cid, cust, "2026-01-10", "2026-02-10", [{"item_id": mug, "quantity": 4}])
    assert balance(lg, cid, "4000") == 6_000
    assert balance(lg, cid, "5000") == 2_000
    assert balance(lg, cid, "1300") == 8_000
    rep = lg.inventory_report(cid)
    assert rep["rows"][0]["qty_on_hand"] == 16 and rep["total_value"] == 8_000 and rep["ties"]
    assert lg.trial_balance(cid, "2026-12-31")["balanced"]


def test_cannot_oversell_or_sell_fractions(books):
    lg, cid, acct, cust = books
    mug = lg.create_item(cid, "Mug", 1_500, acct("4000"), track_inventory=True)
    lg.receive_inventory(cid, mug, "2026-01-02", 3, 400, acct("1000"))
    with pytest.raises(LedgerError, match="Only 3"):
        lg.create_invoice(cid, cust, "2026-01-10", "2026-02-10",
                          [{"item_id": mug, "quantity": 2}, {"item_id": mug, "quantity": 2}])
    with pytest.raises(LedgerError, match="whole units"):
        lg.create_invoice(cid, cust, "2026-01-10", "2026-02-10", [{"item_id": mug, "quantity": "1.5"}])
    assert lg.list_invoices(cid) == []      # nothing half-saved


def test_stock_count_writes_off_shrinkage(books):
    lg, cid, acct, _ = books
    mug = lg.create_item(cid, "Mug", 1_500, acct("4000"), track_inventory=True, reorder_point=8)
    lg.receive_inventory(cid, mug, "2026-01-02", 10, 400, acct("1000"))
    lg.adjust_inventory(cid, mug, "2026-01-31", 7, "2 broken, 1 missing")
    assert balance(lg, cid, "5010") == 1_200          # 3 mugs x $4 written off
    assert balance(lg, cid, "1300") == 2_800
    assert lg.dashboard(cid)["low_stock"][0]["name"] == "Mug"   # 7 <= reorder point 8
    assert [m["kind"] for m in lg.item_history(cid, mug)] == ["adjust", "purchase"]


def test_void_invoice_reverses_everything(books):
    lg, cid, acct, cust = books
    mug = lg.create_item(cid, "Mug", 1_000, acct("4000"), track_inventory=True)
    lg.receive_inventory(cid, mug, "2026-01-02", 5, 400, acct("1000"))
    inv = lg.create_invoice(cid, cust, "2026-01-10", "2026-02-10",
                            [{"item_id": mug, "quantity": 2}], tax_rate="10")
    lg.void_invoice(cid, inv, "2026-01-11")

    i = lg.list_invoices(cid)[0]
    assert i["status"] == "void" and i["balance_due"] == 0 and not i["overdue"]
    for code in ("1200", "4000", "2200", "5000"):
        assert balance(lg, cid, code) == 0, code
    assert lg.list_items(cid)[0]["qty_on_hand"] == 5             # mugs back on the shelf
    assert lg.list_customers(cid)[0]["balance"] == 0
    tax = lg.sales_tax_summary(cid, "2026-01-01", "2026-12-31")
    assert tax["collected"] == 0 and tax["paid"] == 0            # a void isn't a tax payment
    with pytest.raises(LedgerError, match="already void"):
        lg.void_invoice(cid, inv)
    with pytest.raises(LedgerError, match="voided"):
        lg.pay_invoice(cid, inv, "2026-01-12", acct("1000"))


def test_cannot_void_paid_invoice(books):
    lg, cid, acct, cust = books
    inv = lg.create_invoice(cid, cust, "2026-01-10", "2026-02-10", [{"description": "Work", "unit_price": "100"}])
    lg.pay_invoice(cid, inv, "2026-01-12", acct("1000"), amount=1_000)
    with pytest.raises(LedgerError, match="credit note"):
        lg.void_invoice(cid, inv)


def test_mileage_log(books):
    lg, cid, _, _ = books
    lg.add_trip(cid, "2026-03-04", "12.5", "Client meeting", "Office", "Cafe One", round_trip=True)
    lg.add_trip(cid, "2026-05-01", 30, "Supplies run")
    lg.add_trip(cid, "2025-12-30", 99, "Last year")
    s = lg.mileage_summary(cid, 2026)
    assert s["total_miles"] == "55.0" and len(s["trips"]) == 2
    assert s["deduction"] == 3_850                     # 55 miles x 70 cents
    lg.set_mileage_rate(cid, 72)
    assert lg.mileage_summary(cid, 2026)["deduction"] == 3_960
    with pytest.raises(LedgerError, match="purpose"):
        lg.add_trip(cid, "2026-03-04", 5, "  ")


def test_search_finds_things_and_treats_wildcards_literally(books):
    lg, cid, acct, cust = books
    lg.create_invoice(cid, cust, "2026-01-10", "2026-02-10", [{"description": "Work", "unit_price": "100"}])
    lg.simple_entry(cid, "2026-01-03", "Paid 100% of rent", -50_000, acct("1000"), acct("6400"))
    kinds = {r["kind"] for r in lg.search(cid, "cafe")}
    assert {"customer", "invoice"} <= kinds
    assert [r["label"] for r in lg.search(cid, "100%")] == ["Paid 100% of rent"]
    assert lg.search(cid, "%") == []                    # too short
    assert lg.search(cid, "zz_") == []                  # _ is not a wildcard
    other = lg.create_company("Other")
    assert lg.search(other, "cafe") == []               # other companies' data stays hidden


def test_buying_stock_is_operating_cash_flow(books):
    lg, cid, acct, _ = books
    mug = lg.create_item(cid, "Mug", 1_500, acct("4000"), track_inventory=True)
    lg.simple_entry(cid, "2026-01-01", "Owner investment", 100_000, acct("1000"), acct("3000"))
    lg.receive_inventory(cid, mug, "2026-01-02", 10, 400, acct("1000"))
    cf = lg.cash_flow(cid, "2026-01-01", "2026-12-31")
    assert [r["code"] for r in cf["operating"]] == ["1300"] and cf["investing"] == []
    assert cf["balanced"]

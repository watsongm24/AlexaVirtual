"""Tests for the cash forecast, insights, payment habits and share links."""
import os
import sys
from datetime import date, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ledger import Ledger  # noqa: E402

TODAY = "2026-06-01"
day = lambda n: (date.fromisoformat(TODAY) + timedelta(days=n)).isoformat()   # noqa: E731


@pytest.fixture
def books():
    lg = Ledger(":memory:")
    cid = lg.create_company("Forecast Co")
    acct = lambda code: lg.account_by_code(cid, code)["id"]   # noqa: E731
    lg.simple_entry(cid, day(-200), "Owner investment", 100_000, acct("1000"), acct("3000"))
    return lg, cid, acct


def test_forecast_uses_invoices_bills_and_customer_lateness(books):
    lg, cid, acct = books
    slow = lg.create_customer(cid, "Slow Payer")
    # History: Slow Payer paid two invoices 10 days late
    for issued in (-120, -80):
        inv = lg.create_invoice(cid, slow, day(issued), day(issued + 30), [{"description": "Work", "unit_price": "100"}])
        lg.pay_invoice(cid, inv, day(issued + 40), acct("1000"))
    # Open invoice due in 20 days -> expected in 30 days
    lg.create_invoice(cid, slow, day(-10), day(20), [{"description": "Work", "unit_price": "500"}])
    v = lg.create_vendor(cid, "Landlord")
    lg.create_bill(cid, v, "R-6", day(-5), day(5), 120_000, acct("6400"))

    fc = lg.cash_forecast(cid, 90, TODAY)
    assert fc["starting_cash"] == 120_000
    events = {e["kind"]: e for e in fc["events"]}
    assert events["invoice"]["date"] == day(30) and "10 days late" in events["invoice"]["label"]
    assert events["bill"]["date"] == day(5) and events["bill"]["amount"] == -120_000
    assert fc["low"]["balance"] == 0 and fc["low"]["date"] == day(5)
    assert fc["ending_cash"] == 50_000
    assert len(fc["series"]) == 91 and fc["first_negative"] is None


def test_forecast_projects_recurring_and_flags_running_out(books):
    lg, cid, acct = books
    lg.create_recurring(cid, "transaction", "Rent", "monthly", day(10),
                        {"description": "Rent", "amount": -60_000,
                         "bank_account_id": acct("1000"), "category_account_id": acct("6400")})
    # Card-paid subscriptions don't touch the bank until the card is paid
    lg.create_recurring(cid, "transaction", "Software", "monthly", day(3),
                        {"description": "SaaS", "amount": -5_000,
                         "bank_account_id": acct("2000"), "category_account_id": acct("6500")})
    fc = lg.cash_forecast(cid, 90, TODAY)
    rent = [e for e in fc["events"] if e["label"].startswith("Rent")]
    assert [e["date"] for e in rent] == [day(10), "2026-07-11", "2026-08-11"]
    assert not [e for e in fc["events"] if e["label"].startswith("Software")]
    assert fc["first_negative"] == "2026-07-11"
    assert any("run out" in i["title"] for i in lg.insights(cid, TODAY))


def test_insights_spot_spikes_duplicates_and_concentration(books):
    lg, cid, acct = books
    sw = acct("6500")
    for m in (100, 70, 40):                      # usually $100/month on software
        lg.simple_entry(cid, day(-m), "SaaS tools", -10_000, acct("1000"), sw)
    lg.simple_entry(cid, day(-5), "SaaS tools", -25_000, acct("1000"), sw)   # 150% more
    lg.simple_entry(cid, day(-3), "ACME PRINTING #123", -4_200, acct("1000"), acct("6300"))
    lg.simple_entry(cid, day(-2), "Acme Printing 124", -4_200, acct("1000"), acct("6300"))
    big, small = lg.create_customer(cid, "Big Co"), lg.create_customer(cid, "Small Co")
    lg.create_invoice(cid, big, day(-20), day(10), [{"description": "x", "unit_price": "900"}])
    lg.create_invoice(cid, small, day(-20), day(10), [{"description": "x", "unit_price": "100"}])

    titles = [i["title"] for i in lg.insights(cid, TODAY)]
    assert any("Software & Subscriptions is up 150%" in t for t in titles)
    assert any("double payment" in t and "ACME" in t for t in titles)
    assert any("90% of your invoiced sales come from Big Co" in t for t in titles)
    assert any(t.startswith("Profit margin") for t in titles)
    # warnings sort first
    levels = [i["level"] for i in lg.insights(cid, TODAY)]
    assert levels == sorted(levels, key=["warn", "info", "good"].index)


def test_share_links(books):
    lg, cid, acct = books
    c = lg.create_customer(cid, "Client")
    inv = lg.create_invoice(cid, c, day(-1), day(30), [{"description": "Work", "unit_price": "100"}])
    token = lg.share_invoice(cid, inv)
    assert len(token) >= 30 and lg.share_invoice(cid, inv) == token          # stable
    assert lg.invoice_by_token(token)["number"] == "INV-1001"
    assert lg.invoice_by_token("") is None and lg.invoice_by_token("x" * 32) is None
    other = lg.create_company("Other")
    with pytest.raises(Exception):
        lg.share_invoice(other, inv)                                         # other company can't
    lg.unshare_invoice(cid, inv)
    assert lg.invoice_by_token(token) is None
    assert lg.share_invoice(cid, inv) != token                              # a fresh link

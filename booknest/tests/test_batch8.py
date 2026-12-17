"""Tests for batch 8: customer portal, late fees, OFX/QFX import, estimated
taxes, and the installable-app files.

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


# ---------------------------------------------------------------- late fees
def test_late_fees_once_per_invoice_and_never_on_fees(books):
    lg, cid, acct = books
    acme = lg.create_customer(cid, "Acme")
    late = lg.create_invoice(cid, acme, "2026-04-01", "2026-05-01", [{"description": "Work", "unit_price": "1000"}])
    lg.pay_invoice(cid, late, "2026-05-10", acct("1000"), 20000)      # $800 still owed
    lg.create_invoice(cid, acme, "2026-05-20", "2026-06-05", [{"description": "Work", "unit_price": "50"}])  # 2 days late only
    today = date(2026, 6, 7)

    # Off by default
    assert lg.late_fee_preview(cid, today)["rows"] == []
    with pytest.raises(LedgerError):
        lg.set_late_fee_settings(cid, "30", 0, 5)
    lg.set_late_fee_settings(cid, "1.5", 500, 5)     # 1.5% + $5 after 5 days
    pv = lg.late_fee_preview(cid, today)
    assert [(r["number"], r["days_late"], r["fee"]) for r in pv["rows"]] == [("INV-1001", 37, 500 + 1200)]

    [fee_id] = lg.apply_late_fees(cid, [late], today)
    fee = lg.get_invoice(cid, fee_id)
    assert fee["total"] == 1700 and fee["late_fee_for"] == late and fee["due_date"] == "2026-06-21"
    assert "Late fee on INV-1001 (37 days overdue)" in fee["items"][0]["description"]
    assert lg.profit_and_loss(cid, "2026-06-01", "2026-06-30")["income"][0]["name"] == "Late Fee Income"
    # Charged once; and the fee invoice itself never gets a fee, even when late
    assert lg.late_fee_preview(cid, date(2026, 8, 1))["rows"][0]["number"] == "INV-1002"
    with pytest.raises(LedgerError, match="don't qualify"):
        lg.apply_late_fees(cid, [late], today)
    # Voiding the fee invoice makes the original chargeable again
    lg.void_invoice(cid, fee_id, "2026-06-08")
    assert any(r["invoice_id"] == late for r in lg.late_fee_preview(cid, today)["rows"])


# ------------------------------------------------------------------- portal
def test_portal_shows_only_that_customers_invoices(books):
    lg, cid, acct = books
    acme, other = lg.create_customer(cid, "Acme"), lg.create_customer(cid, "Other")
    a1 = lg.create_invoice(cid, acme, "2026-05-01", "2026-05-31", [{"description": "A", "unit_price": "100"}])
    a2 = lg.create_invoice(cid, acme, "2026-05-02", "2099-05-31", [{"description": "B", "unit_price": "40"}])
    voided = lg.create_invoice(cid, acme, "2026-05-03", "2099-05-31", [{"description": "C", "unit_price": "1"}])
    lg.void_invoice(cid, voided, "2026-05-03")
    o1 = lg.create_invoice(cid, other, "2026-05-01", "2026-05-31", [{"description": "X", "unit_price": "999"}])
    lg.create_credit_note(cid, a1, "2026-05-05", 1000, "Discount")

    token = lg.share_customer(cid, acme)
    assert lg.share_customer(cid, acme) == token and len(token) >= 30
    p = lg.portal(token)
    assert {i["id"] for i in p["invoices"]} == {a1, a2}           # no void, no other customer
    assert p["balance_due"] == 9000 + 4000 and p["overdue"] == 9000
    assert p["credit_notes"][0]["reason"] == "Discount"
    assert lg.portal_invoice(token, a1)["number"] == "INV-1001"
    assert lg.portal_invoice(token, o1) is None                     # someone else's invoice
    assert lg.portal("short") is None and lg.portal("") is None
    lg.unshare_customer(cid, acme)
    assert lg.portal(token) is None
    with pytest.raises(LedgerError):
        lg.share_customer(cid + 99, acme)


# ---------------------------------------------------------------------- OFX
OFX_SGML = """OFXHEADER:100
DATA:OFXSGML
VERSION:102

<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260105120000[-5:EST]<TRNAMT>-42.10<FITID>1<NAME>STAPLES 0042<MEMO>Store purchase</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20260106<TRNAMT>1,250.00<FITID>2<NAME>ACME BAKERY &amp; CAFE<MEMO>ACME BAKERY</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260107<TRNAMT>-9.99<FITID>3<MEMO>Monthly fee</STMTTRN>
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""
OFX_XML = """<?xml version="1.0"?><?OFX OFXHEADER="200" VERSION="220"?>
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20260108</DTPOSTED><TRNAMT>-15.00</TRNAMT><NAME>Parking</NAME></STMTTRN>
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""


def test_ofx_import_both_styles_and_duplicates(books):
    lg, cid, acct = books
    lg.add_rule(cid, "staples", acct("6300"))
    r = lg.import_bank_file(cid, OFX_SGML, acct("1000"))
    assert r == {"imported": 3, "skipped_duplicates": 0, "ai_suggested": 0}
    txns = {t["description"]: t for t in lg.list_transactions(cid)}
    assert set(txns) == {"STAPLES 0042 - Store purchase", "ACME BAKERY & CAFE", "Monthly fee"}
    assert txns["STAPLES 0042 - Store purchase"]["reviewed"] == 1         # matched a rule
    assert txns["ACME BAKERY & CAFE"]["date"] == "2026-01-06"
    assert {l["amount"] for l in txns["ACME BAKERY & CAFE"]["lines"]} == {125000, -125000}
    assert lg.import_bank_file(cid, OFX_SGML, acct("1000"))["skipped_duplicates"] == 3
    assert lg.import_bank_file(cid, OFX_XML, acct("1000"))["imported"] == 1
    # CSV still goes through the CSV reader
    assert lg.import_bank_file(cid, "Date,Description,Amount\n2026-01-09,Coffee,-3.50\n", acct("1000"))["imported"] == 1
    with pytest.raises(LedgerError, match="No transactions"):
        lg.import_bank_file(cid, "<OFX></OFX>", acct("1000"))
    with pytest.raises(LedgerError, match="Bad date"):
        lg.import_bank_file(cid, "<OFX><STMTTRN><DTPOSTED>oops<TRNAMT>1</STMTTRN></OFX>", acct("1000"))


# ------------------------------------------------------------ estimated tax
def test_estimated_tax_quarters_and_payments(books):
    lg, cid, acct = books
    lg.simple_entry(cid, "2026-02-10", "Client", 400000, acct("1000"), acct("4100"))    # Q1 +$4,000
    lg.simple_entry(cid, "2026-04-10", "Client", 100000, acct("1000"), acct("4100"))    # Q2 +$1,000
    lg.simple_entry(cid, "2026-05-10", "Rent", -300000, acct("1000"), acct("6400"))     # Q2 -$3,000 -> loss
    lg.simple_entry(cid, "2026-06-10", "Client", 200000, acct("1000"), acct("4100"))    # Q3 so far

    tx = lg.estimated_tax(cid, 2026, today=date(2026, 6, 20))
    q = {x["quarter"]: x for x in tx["quarters"]}
    assert q["Q1"]["set_aside"] == 100000 and q["Q1"]["status"] == "past" and q["Q1"]["due"] == "2026-04-15"
    assert q["Q2"]["profit"] == -200000 and q["Q2"]["set_aside"] == 0 and q["Q2"]["status"] == "past"
    assert q["Q3"]["set_aside"] == 50000 and q["Q3"]["status"] == "in progress"
    assert q["Q4"]["status"] == "future" and q["Q4"]["due"] == "2027-01-15"
    assert tx["next"]["quarter"] == "Q3" and tx["total_set_aside"] == 150000

    lg.pay_estimated_tax(cid, "2026-04-14", 100000, acct("1000"), "Q1 2026")
    lg.pay_estimated_tax(cid, "2026-01-10", 7000, acct("1000"), "Q4 2025")          # last year's, not counted
    tx = lg.estimated_tax(cid, 2026, today=date(2026, 6, 20))
    assert tx["paid"] == 100000 and tx["remaining"] == 50000
    # A tax payment isn't a business expense: profit is unchanged
    assert lg.profit_and_loss(cid, "2026-01-01", "2026-12-31")["net_income"] == 400000
    lg.set_tax_set_aside(cid, "30")
    assert lg.estimated_tax(cid, 2026, today=date(2026, 6, 20))["total_set_aside"] == 180000
    with pytest.raises(LedgerError):
        lg.set_tax_set_aside(cid, "80")
    with pytest.raises(LedgerError):
        lg.pay_estimated_tax(cid, "2026-04-14", 0, acct("1000"))
    # Reminder insight 30 days before the due date
    assert any("Q3 estimated tax is due 2026-09-15" in i["title"] for i in lg.insights(cid, "2026-08-20"))


# ------------------------------------------------------------- web routes
@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKNEST_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("BOOKNEST_FILES", str(tmp_path / "files"))
    monkeypatch.setenv("BOOKNEST_PASSWORD", "secret")         # check what's public with a password on
    sys.modules.pop("app", None)
    app_module = importlib.import_module("app")
    client = app_module.app.test_client()
    client.post("/login", data={"password": "secret"})
    cid = client.post("/api/companies", json={"name": "Web Co"}).get_json()["id"]
    accounts = {a["code"]: a["id"] for a in client.get(f"/api/{cid}/accounts").get_json()}
    return app_module, client, cid, accounts


def test_portal_and_app_files_are_public_but_books_are_not(web):
    app_module, client, cid, acc = web
    cust = client.post(f"/api/{cid}/customers", json={"name": "Acme <b>"}).get_json()["id"]
    inv = client.post(f"/api/{cid}/invoices", json={"customer_id": cust, "issue_date": "2026-05-01", "due_date": "2026-05-31",
                                                     "items": [{"description": "Work", "unit_price": "100"}]}).get_json()["id"]
    url = client.post(f"/api/{cid}/customers/{cust}/portal").get_json()["url"]
    path = url.split("://", 1)[1].split("/", 1)[1]
    anon = app_module.app.test_client()                    # a customer: not logged in
    r = anon.get("/" + path)
    assert r.status_code == 200 and b"INV-1001" in r.data and b"Acme &lt;b&gt;" in r.data
    assert r.headers["Referrer-Policy"] == "no-referrer" and r.headers["Cache-Control"] == "no-store"
    r = anon.get(f"/{path}/invoice/{inv}")
    assert r.status_code == 200 and b"All invoices" in r.data
    assert anon.get(f"/{path}/invoice/{inv + 1}").status_code == 404
    # App files are public; the books still need a login
    assert anon.get("/manifest.webmanifest").status_code == 200
    sw = anon.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.mimetype and sw.headers["Cache-Control"] == "no-cache"
    assert anon.get("/static/icon-192.png").status_code == 200
    assert anon.get(f"/api/{cid}/invoices").status_code == 401
    assert anon.get("/").status_code == 302
    client.delete(f"/api/{cid}/customers/{cust}/portal")
    assert anon.get("/" + path).status_code == 404


def test_late_fee_and_tax_routes(web):
    _, client, cid, acc = web
    cust = client.post(f"/api/{cid}/customers", json={"name": "Acme"}).get_json()["id"]
    client.post(f"/api/{cid}/invoices", json={"customer_id": cust, "issue_date": "2020-01-01", "due_date": "2020-01-31",
                                               "items": [{"description": "Work", "unit_price": "200"}]})
    assert client.post(f"/api/{cid}/late-fees/settings", json={"percent": "2", "flat": "", "grace_days": "10"}).status_code == 200
    pv = client.get(f"/api/{cid}/late-fees").get_json()
    assert pv["rows"][0]["fee"] == 400
    created = client.post(f"/api/{cid}/late-fees/apply", json={"invoice_ids": [pv["rows"][0]["invoice_id"]]}).get_json()["created"]
    assert len(created) == 1
    assert client.post(f"/api/{cid}/late-fees/settings", json={"percent": "99"}).status_code == 400
    assert client.get(f"/api/{cid}/taxes?year=2026").get_json()["percent"] == "25"
    assert client.post(f"/api/{cid}/taxes/pay", json={"date": "2026-04-10", "amount": "500", "account_id": acc["1000"],
                                                     "label": "Q1"}).status_code == 200
    assert client.get(f"/api/{cid}/taxes?year=2026").get_json()["paid"] == 50000
    r = client.post(f"/api/{cid}/import", json={"csv": OFX_SGML, "bank_account_id": acc["1000"]})
    assert r.get_json()["imported"] == 3

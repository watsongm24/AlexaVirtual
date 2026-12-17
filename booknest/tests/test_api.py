"""Tests for the web API: attachments, credit notes, sales tax, 1099s,
statements, backups and the optional password. They use Flask's test client,
so no real server or browser is needed.

Run with:  python -m pytest tests
"""
import importlib
import io
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def web(tmp_path, monkeypatch):
    # app.py reads these when it is imported, so set them first and then
    # (re)import it, giving every test its own empty database and files folder.
    monkeypatch.setenv("BOOKNEST_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("BOOKNEST_FILES", str(tmp_path / "files"))
    monkeypatch.delenv("BOOKNEST_PASSWORD", raising=False)
    sys.modules.pop("app", None)
    app_module = importlib.import_module("app")
    client = app_module.app.test_client()
    cid = client.post("/api/companies", json={"name": "Test Co"}).get_json()["id"]
    accounts = {a["code"]: a["id"] for a in client.get(f"/api/{cid}/accounts").get_json()}
    return app_module, client, cid, accounts


def test_attachment_upload_view_and_delete(web):
    app_module, client, cid, acc = web
    tid = client.post(f"/api/{cid}/transactions", json={
        "date": "2026-03-01", "description": "Staples", "amount": "-20",
        "bank_account_id": acc["1000"], "category_account_id": acc["6300"]}).get_json()["id"]

    png = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    r = client.post(f"/api/{cid}/transactions/{tid}/attachments",
                    data={"file": (io.BytesIO(png), "../../receipt.png")},
                    content_type="multipart/form-data")
    assert r.status_code == 200
    aid = r.get_json()["id"]

    files = client.get(f"/api/{cid}/transactions/{tid}/attachments").get_json()
    assert files[0]["filename"] == "receipt.png"          # path parts stripped
    stored = files[0]["stored_name"]
    assert os.path.exists(os.path.join(app_module.FILES_DIR, stored))

    r = client.get(f"/api/{cid}/attachments/{aid}")
    assert r.data == png and r.mimetype == "image/png"
    assert r.headers["X-Content-Type-Options"] == "nosniff"

    # The transactions list reports how many files each one has
    txn = client.get(f"/api/{cid}/transactions").get_json()[0]
    assert txn["attachments"] == 1

    assert client.delete(f"/api/{cid}/attachments/{aid}").status_code == 200
    assert not os.path.exists(os.path.join(app_module.FILES_DIR, stored))


def test_attachment_rejects_unsafe_types_and_other_companies(web):
    _, client, cid, acc = web
    tid = client.post(f"/api/{cid}/transactions", json={
        "date": "2026-03-01", "description": "x", "amount": "-5",
        "bank_account_id": acc["1000"], "category_account_id": acc["6300"]}).get_json()["id"]
    r = client.post(f"/api/{cid}/transactions/{tid}/attachments",
                    data={"file": (io.BytesIO(b"<script>"), "evil.html")}, content_type="multipart/form-data")
    assert r.status_code == 400
    # Another company can't attach to (or see) this transaction
    other = client.post("/api/companies", json={"name": "Other"}).get_json()["id"]
    r = client.post(f"/api/{other}/transactions/{tid}/attachments",
                    data={"file": (io.BytesIO(b"%PDF"), "a.pdf")}, content_type="multipart/form-data")
    assert r.status_code == 400


def test_deleting_transaction_removes_its_files(web):
    app_module, client, cid, acc = web
    tid = client.post(f"/api/{cid}/transactions", json={
        "date": "2026-03-01", "description": "x", "amount": "-5",
        "bank_account_id": acc["1000"], "category_account_id": acc["6300"]}).get_json()["id"]
    client.post(f"/api/{cid}/transactions/{tid}/attachments",
                data={"file": (io.BytesIO(b"%PDF-1.4"), "r.pdf")}, content_type="multipart/form-data")
    assert len(os.listdir(app_module.FILES_DIR)) == 1
    client.delete(f"/api/{cid}/transactions/{tid}")
    assert os.listdir(app_module.FILES_DIR) == []


def test_credit_note_sales_tax_statement_and_1099(web):
    _, client, cid, acc = web
    cust = client.post(f"/api/{cid}/customers", json={"name": "Ann's Bakery"}).get_json()["id"]
    inv = client.post(f"/api/{cid}/invoices", json={
        "customer_id": cust, "issue_date": "2026-02-01", "due_date": "2026-03-01", "tax_rate": "10",
        "items": [{"description": "Logo", "quantity": 1, "unit_price": "1000"}]}).get_json()["id"]

    # Credit $100 off the $1,100 invoice
    r = client.post(f"/api/{cid}/invoices/{inv}/credit", json={"amount": "100", "date": "2026-02-10", "reason": "discount"})
    assert r.get_json()["number"] == "CN-1001"
    assert client.get(f"/api/{cid}/credit-notes").get_json()[0]["amount"] == 10_000
    assert client.get(f"/api/{cid}/invoices").get_json()[0]["balance_due"] == 100_000

    # $100 of sales tax was collected; pay $60 of it
    tax = client.get(f"/api/{cid}/reports/salestax?start=2026-01-01&end=2026-12-31").get_json()
    assert tax["collected"] == 10_000 and tax["balance_owed"] == 10_000
    assert client.post(f"/api/{cid}/salestax/pay", json={"amount": "60", "date": "2026-03-01",
                                                        "account_id": acc["1000"]}).status_code == 200
    assert client.get(f"/api/{cid}/reports/salestax?start=2026-01-01&end=2026-12-31").get_json()["balance_owed"] == 4_000
    # Paying more than is owed is refused
    assert client.post(f"/api/{cid}/salestax/pay", json={"amount": "500", "account_id": acc["1000"]}).status_code == 400

    # The printable statement shows the balance and the customer's name, escaped
    page = client.get(f"/statement/{cid}/{cust}?start=2026-01-01&end=2026-12-31").get_data(as_text=True)
    assert "STATEMENT" in page and "1,000.00" in page and "Ann&#39;s Bakery" in page

    # 1099: a contractor paid $700 in 2026 is over the $600 line
    v = client.post(f"/api/{cid}/vendors", json={"name": "Freelancer", "is_1099": True}).get_json()["id"]
    bill = client.post(f"/api/{cid}/bills", json={"vendor_id": v, "bill_date": "2026-04-01", "due_date": "2026-05-01",
                                                 "amount": "700", "account_id": acc["6800"]}).get_json()["id"]
    client.post(f"/api/{cid}/bills/{bill}/pay", json={"date": "2026-04-15", "account_id": acc["1000"]})
    rep = client.get(f"/api/{cid}/reports/1099?start=2026-01-01&end=2026-12-31").get_json()
    assert rep["rows"][0]["paid"] == 70_000 and rep["rows"][0]["needs_1099"]
    client.post(f"/api/{cid}/vendors/{v}/1099", json={"is_1099": False})
    assert client.get(f"/api/{cid}/reports/1099?start=2026-01-01&end=2026-12-31").get_json()["rows"] == []


def test_backup_is_zip_with_database_and_files(web):
    _, client, cid, acc = web
    tid = client.post(f"/api/{cid}/transactions", json={
        "date": "2026-03-01", "description": "x", "amount": "-5",
        "bank_account_id": acc["1000"], "category_account_id": acc["6300"]}).get_json()["id"]
    client.post(f"/api/{cid}/transactions/{tid}/attachments",
                data={"file": (io.BytesIO(b"%PDF-1.4"), "r.pdf")}, content_type="multipart/form-data")
    r = client.get("/api/backup")
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert "booknest.db" in names
    assert any(n.startswith("booknest-attachments/") for n in names)


def test_password_protects_everything(web, monkeypatch):
    app_module, client, cid, _ = web
    monkeypatch.setattr(app_module, "PASSWORD", "open sesame")
    monkeypatch.setattr(app_module.time, "sleep", lambda s: None)   # skip the 1s delay in tests
    client = app_module.app.test_client()                          # fresh client, no session

    assert client.get("/api/companies").status_code == 401
    assert client.get("/").headers["Location"].endswith("/login")
    r = client.post("/login", data={"password": "wrong"})
    assert "Wrong password" in r.get_data(as_text=True)
    assert client.get("/api/companies").status_code == 401

    r = client.post("/login", data={"password": "open sesame"})
    assert r.status_code == 302
    data = client.get("/api/companies").get_json()
    assert data["auth"] is True and data["companies"]

    client.get("/logout")
    assert client.get("/api/companies").status_code == 401


def test_share_link_works_without_login_and_can_be_revoked(web, monkeypatch):
    app_module, client, cid, acc = web
    cust = client.post(f"/api/{cid}/customers", json={"name": "Client <b>"}).get_json()["id"]
    inv = client.post(f"/api/{cid}/invoices", json={
        "customer_id": cust, "issue_date": "2026-02-01", "due_date": "2026-03-01",
        "items": [{"description": "Logo", "unit_price": "250"}]}).get_json()["id"]
    url = client.post(f"/api/{cid}/invoices/{inv}/share").get_json()["url"]
    path = url[url.index("/i/"):]

    # Turn the password on: the app is locked, but the shared link still opens
    monkeypatch.setattr(app_module, "PASSWORD", "secret")
    stranger = app_module.app.test_client()
    assert stranger.get(f"/api/{cid}/invoices").status_code == 401
    r = stranger.get(path)
    assert r.status_code == 200 and "INV-1001" in r.get_data(as_text=True)
    assert "Client &lt;b&gt;" in r.get_data(as_text=True)                # escaped
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert stranger.get("/i/not-a-real-token-at-all-123456").status_code == 404

    monkeypatch.setattr(app_module, "PASSWORD", None)
    client.delete(f"/api/{cid}/invoices/{inv}/share")
    assert stranger.get(path).status_code == 404


def test_receipt_scan_with_fake_claude(web, monkeypatch):
    app_module, client, cid, acc = web
    # AI off -> a clear message, not a crash
    monkeypatch.setattr(app_module.ai, "available", lambda: False)
    r = client.post(f"/api/{cid}/receipts/scan", data={"file": (io.BytesIO(b"x"), "r.png")},
                    content_type="multipart/form-data")
    assert r.status_code == 400 and "AI is off" in r.get_json()["error"]

    # AI on: stand in for Claude and check what we send and how we read the answer
    sent = {}
    def fake_create(**kwargs):
        sent.update(kwargs)
        return ('{"vendor": "Staples", "date": "2026-03-02", "total": "23.45", "tax": "1.45", '
                f'"description": "Printer paper", "account_id": {acc["6300"]}}}')
    monkeypatch.setattr(app_module.ai, "available", lambda: True)
    monkeypatch.setattr(app_module.ai, "_create", fake_create)
    r = client.post(f"/api/{cid}/receipts/scan", data={"file": (io.BytesIO(b"\x89PNG..."), "r.png")},
                    content_type="multipart/form-data")
    data = r.get_json()
    assert data["vendor"] == "Staples" and data["account_id"] == acc["6300"]
    block = sent["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/png"

    # PDFs go as a document block; an account id we didn't offer is dropped
    monkeypatch.setattr(app_module.ai, "_create", lambda **k: (sent.update(k), '{"vendor": "A", "date": "", '
                        '"total": "1", "tax": "0", "description": "x", "account_id": 99999}')[1])
    r = client.post(f"/api/{cid}/receipts/scan", data={"file": (io.BytesIO(b"%PDF"), "r.pdf")},
                    content_type="multipart/form-data")
    assert r.get_json()["account_id"] is None
    assert sent["messages"][0]["content"][0]["type"] == "document"

    # HEIC can be attached but not scanned
    r = client.post(f"/api/{cid}/receipts/scan", data={"file": (io.BytesIO(b"x"), "r.heic")},
                    content_type="multipart/form-data")
    assert r.status_code == 400 and "JPEG" in r.get_json()["error"]


def test_forecast_and_insights_endpoints(web):
    _, client, cid, _ = web
    fc = client.get(f"/api/{cid}/forecast?days=30").get_json()
    assert len(fc["series"]) == 31
    assert len(client.get(f"/api/{cid}/forecast?days=99999").get_json()["series"]) == 366   # capped
    assert isinstance(client.get(f"/api/{cid}/insights").get_json(), list)


def test_parallel_requests_dont_collide(web):
    """The browser loads several things at once. Before requests took turns
    on the shared SQLite connection, this failed with 'bad parameter or
    other API misuse'."""
    import threading
    app_module, _, cid, acc = web
    for n in range(30):
        app_module.ledger.simple_entry(cid, "2026-03-01", f"Coffee {n}", -500, acc["1000"], acc["6200"])
    failures = []

    def worker():
        client = app_module.app.test_client()       # one client per thread, like browser tabs
        for path in ("/dashboard", "/insights", "/forecast", "/transactions", "/reports/pnl") * 4:
            r = client.get(f"/api/{cid}{path}")
            if r.status_code != 200:
                failures.append((path, r.status_code))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failures == []

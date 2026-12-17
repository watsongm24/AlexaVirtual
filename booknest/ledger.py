"""
ledger.py - The accounting engine for BookNest.

This file has NO web code in it. It only knows how to:
  1. Store companies, accounts, transactions, customers and invoices in SQLite.
  2. Enforce DOUBLE-ENTRY bookkeeping (every transaction's debits == credits).
  3. Build reports (Profit & Loss, Balance Sheet, Trial Balance).

Keeping the "math" separate from the "website" is a good habit: the same input
always gives the same numbers, and we can test it without starting a server.

KEY IDEA - money is stored as INTEGER CENTS, never floats.
    0.1 + 0.2 == 0.30000000000000004 in floating point, which is unacceptable
    for accounting. $12.34 is stored as the integer 1234.
"""

import csv
import io
import re
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

# ---------------------------------------------------------------------------
# Money helpers
# ---------------------------------------------------------------------------


def to_cents(value) -> int:
    """Turn '12.34', '$1,200', 12.5 or '(45.00)' into integer cents.

    Parentheses mean negative (a common bank-statement convention).
    Raises ValueError for anything that is not a number.
    """
    if isinstance(value, int):
        return value * 100
    text = str(value).strip().replace("$", "").replace(",", "")
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"Not a valid amount: {value!r}")
    # ROUND_HALF_UP is the rounding most people expect for money (2.345 -> 2.35)
    cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return -cents if negative else cents


def fmt(cents: int) -> str:
    """Integer cents -> '1,234.56' (for printing / CSV export)."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100:,}.{cents % 100:02d}"


# ---------------------------------------------------------------------------
# Account types and their "normal balance"
# ---------------------------------------------------------------------------
# In double-entry bookkeeping each account type grows on one side:
#   Assets & Expenses grow with DEBITS.
#   Liabilities, Equity & Income grow with CREDITS.
# We store every line as a signed amount: debit = positive, credit = negative.
# To show a "natural" balance (e.g. Income as a positive number) we flip the
# sign for credit-normal accounts.
ACCOUNT_TYPES = ("asset", "liability", "equity", "income", "expense")
CREDIT_NORMAL = {"liability", "equity", "income"}

# A starter chart of accounts every new company gets.
# (code, name, type) - codes follow the common 1xxx..5xxx numbering convention.
DEFAULT_ACCOUNTS = [
    ("1000", "Checking", "asset"),
    ("1010", "Savings", "asset"),
    ("1200", "Accounts Receivable", "asset"),
    ("1500", "Equipment", "asset"),
    ("2000", "Credit Card", "liability"),
    ("2100", "Accounts Payable", "liability"),
    ("2200", "Sales Tax Payable", "liability"),
    ("3000", "Owner's Equity", "equity"),
    ("3100", "Owner Draws", "equity"),
    ("3900", "Retained Earnings", "equity"),
    ("4000", "Sales", "income"),
    ("4100", "Service Income", "income"),
    ("4900", "Other Income", "income"),
    ("5000", "Cost of Goods Sold", "expense"),
    ("6000", "Advertising", "expense"),
    ("6100", "Bank Fees", "expense"),
    ("6200", "Meals", "expense"),
    ("6300", "Office Supplies", "expense"),
    ("6400", "Rent", "expense"),
    ("6500", "Software & Subscriptions", "expense"),
    ("6600", "Travel", "expense"),
    ("6700", "Utilities", "expense"),
    ("6800", "Contractors", "expense"),
    ("6900", "Uncategorized Expense", "expense"),
    ("4999", "Uncategorized Income", "income"),
]

# ---------------------------------------------------------------------------
# Database schema
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (date('now'))
);

CREATE TABLE IF NOT EXISTS accounts (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    code        TEXT NOT NULL,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL CHECK (type IN ('asset','liability','equity','income','expense')),
    UNIQUE (company_id, code)
);

-- A transaction (journal entry) is the header: date + description.
CREATE TABLE IF NOT EXISTS transactions (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    date        TEXT NOT NULL,              -- ISO 'YYYY-MM-DD' sorts correctly as text
    description TEXT NOT NULL,
    reviewed    INTEGER NOT NULL DEFAULT 1, -- 0 = imported, waiting for a human to check
    source      TEXT NOT NULL DEFAULT 'manual',  -- manual | import | invoice | payment
    invoice_id  INTEGER REFERENCES invoices(id)
);

-- Each transaction has 2+ lines. Debit = positive cents, credit = negative cents.
-- The lines of one transaction must always sum to exactly 0.
CREATE TABLE IF NOT EXISTS lines (
    id             INTEGER PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    account_id     INTEGER NOT NULL REFERENCES accounts(id),
    amount         INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    name        TEXT NOT NULL,
    email       TEXT
);

CREATE TABLE IF NOT EXISTS invoices (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    number      TEXT NOT NULL,
    issue_date  TEXT NOT NULL,
    due_date    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',   -- open | paid
    total       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS invoice_items (
    id          INTEGER PRIMARY KEY,
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    quantity    TEXT NOT NULL,      -- stored as text Decimal so 1.5 hours stays exact
    unit_price  INTEGER NOT NULL,   -- cents
    amount      INTEGER NOT NULL    -- cents (quantity * unit_price, rounded)
);

-- Vendors are who you BUY from; bills are what you owe them (Accounts Payable).
CREATE TABLE IF NOT EXISTS vendors (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    name        TEXT NOT NULL,
    email       TEXT
);

CREATE TABLE IF NOT EXISTS bills (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    vendor_id   INTEGER NOT NULL REFERENCES vendors(id),
    reference   TEXT NOT NULL,      -- the vendor's own bill/invoice number
    bill_date   TEXT NOT NULL,
    due_date    TEXT NOT NULL,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),  -- expense category
    status      TEXT NOT NULL DEFAULT 'open',   -- open | paid
    total       INTEGER NOT NULL
);

-- "If a bank description contains X, file it under account Y."
CREATE TABLE IF NOT EXISTS rules (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    keyword     TEXT NOT NULL,
    account_id  INTEGER NOT NULL REFERENCES accounts(id)
);
"""


class LedgerError(ValueError):
    """Raised for anything the user did wrong (unbalanced entry, bad account...)."""


class Ledger:
    """All bookkeeping operations for one SQLite database file.

    One database can hold several companies (the ad promised 3 businesses -
    we allow as many as you like).
    """

    def __init__(self, path: str = "booknest.db"):
        # check_same_thread=False lets Flask's threads share this connection;
        # a simple lock-free approach that is fine for a single-user desktop app.
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row      # rows behave like dicts
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    # ------------------------------------------------------------------ helpers
    def _rows(self, sql, params=()):
        return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def _one(self, sql, params=()):
        row = self.db.execute(sql, params).fetchone()
        return dict(row) if row else None

    # ---------------------------------------------------------------- companies
    def create_company(self, name: str) -> int:
        """Create a company and give it the default chart of accounts."""
        if not name.strip():
            raise LedgerError("Company name is required")
        with self.db:  # 'with' = one atomic database transaction
            cur = self.db.execute("INSERT INTO companies (name) VALUES (?)", (name.strip(),))
            cid = cur.lastrowid
            self.db.executemany(
                "INSERT INTO accounts (company_id, code, name, type) VALUES (?,?,?,?)",
                [(cid, c, n, t) for c, n, t in DEFAULT_ACCOUNTS],
            )
        return cid

    def list_companies(self):
        return self._rows("SELECT * FROM companies ORDER BY id")

    # ----------------------------------------------------------------- accounts
    def list_accounts(self, company_id: int):
        """All accounts with their current balance (natural sign)."""
        rows = self._rows(
            """SELECT a.*, COALESCE(SUM(l.amount), 0) AS raw
                 FROM accounts a
                 LEFT JOIN lines l ON l.account_id = a.id
                WHERE a.company_id = ?
                GROUP BY a.id ORDER BY a.code""",
            (company_id,),
        )
        for r in rows:
            r["balance"] = -r["raw"] if r["type"] in CREDIT_NORMAL else r["raw"]
            del r["raw"]
        return rows

    def create_account(self, company_id, code, name, type_):
        if type_ not in ACCOUNT_TYPES:
            raise LedgerError(f"Account type must be one of {ACCOUNT_TYPES}")
        if not code or not name:
            raise LedgerError("Account code and name are required")
        try:
            with self.db:
                return self.db.execute(
                    "INSERT INTO accounts (company_id, code, name, type) VALUES (?,?,?,?)",
                    (company_id, code.strip(), name.strip(), type_),
                ).lastrowid
        except sqlite3.IntegrityError:
            raise LedgerError(f"Account code {code} already exists")

    def account_by_code(self, company_id, code):
        acct = self._one("SELECT * FROM accounts WHERE company_id=? AND code=?", (company_id, code))
        if not acct:
            raise LedgerError(f"No account with code {code}")
        return acct

    def _check_account(self, company_id, account_id):
        """Make sure the account exists AND belongs to this company."""
        if not self._one("SELECT id FROM accounts WHERE id=? AND company_id=?", (account_id, company_id)):
            raise LedgerError(f"Account {account_id} does not belong to this company")

    # ------------------------------------------------------------- transactions
    def post(self, company_id, txn_date, description, lines, *, reviewed=True,
             source="manual", invoice_id=None) -> int:
        """Record a journal entry.

        lines: list of (account_id, amount_cents) with debit positive,
               credit negative. They MUST sum to zero - that's the golden rule
               of double-entry bookkeeping.
        """
        date.fromisoformat(txn_date)  # raises ValueError on a bad date
        if len(lines) < 2:
            raise LedgerError("A transaction needs at least two lines")
        if any(amt == 0 for _, amt in lines):
            raise LedgerError("Lines cannot be zero")
        total = sum(amt for _, amt in lines)
        if total != 0:
            raise LedgerError(f"Debits and credits differ by {fmt(total)}")
        for account_id, _ in lines:
            self._check_account(company_id, account_id)

        with self.db:
            tid = self.db.execute(
                """INSERT INTO transactions (company_id, date, description, reviewed, source, invoice_id)
                   VALUES (?,?,?,?,?,?)""",
                (company_id, txn_date, description.strip() or "(no description)",
                 int(reviewed), source, invoice_id),
            ).lastrowid
            self.db.executemany(
                "INSERT INTO lines (transaction_id, account_id, amount) VALUES (?,?,?)",
                [(tid, a, amt) for a, amt in lines],
            )
        return tid

    def simple_entry(self, company_id, txn_date, description, amount_cents,
                     bank_account_id, category_account_id, **kw):
        """The everyday case: money moved in or out of a bank/card account.

        amount_cents > 0  -> money came IN  (debit bank, credit category)
        amount_cents < 0  -> money went OUT (credit bank, debit category)
        """
        return self.post(
            company_id, txn_date, description,
            [(bank_account_id, amount_cents), (category_account_id, -amount_cents)],
            **kw,
        )

    def list_transactions(self, company_id, *, unreviewed_only=False, limit=500):
        sql = "SELECT * FROM transactions WHERE company_id=?"
        if unreviewed_only:
            sql += " AND reviewed=0"
        sql += " ORDER BY date DESC, id DESC LIMIT ?"
        txns = self._rows(sql, (company_id, limit))
        # Attach the lines to each transaction (with account names for display)
        for t in txns:
            t["lines"] = self._rows(
                """SELECT l.id, l.account_id, l.amount, a.code, a.name, a.type
                     FROM lines l JOIN accounts a ON a.id = l.account_id
                    WHERE l.transaction_id = ? ORDER BY l.amount DESC""",
                (t["id"],),
            )
        return txns

    def recategorize(self, company_id, txn_id, new_account_id):
        """Move the non-bank side of a 2-line transaction to another account
        and mark it reviewed. Used by the review queue."""
        self._check_account(company_id, new_account_id)
        txn = self._one("SELECT * FROM transactions WHERE id=? AND company_id=?", (txn_id, company_id))
        if not txn:
            raise LedgerError("Transaction not found")
        lines = self._rows(
            """SELECT l.id, a.type FROM lines l JOIN accounts a ON a.id=l.account_id
                WHERE l.transaction_id=?""", (txn_id,))
        # The "category" line is the income/expense one (or the 2nd line as fallback)
        target = next((l for l in lines if l["type"] in ("income", "expense")), lines[-1])
        with self.db:
            self.db.execute("UPDATE lines SET account_id=? WHERE id=?", (new_account_id, target["id"]))
            self.db.execute("UPDATE transactions SET reviewed=1 WHERE id=?", (txn_id,))

    def delete_transaction(self, company_id, txn_id):
        with self.db:
            cur = self.db.execute(
                """DELETE FROM transactions WHERE id=? AND company_id=? AND invoice_id IS NULL
                   AND source NOT IN ('bill', 'bill-payment')""",
                (txn_id, company_id))
        if cur.rowcount == 0:
            raise LedgerError("Transaction not found (invoice/bill entries can't be deleted directly)")

    # -------------------------------------------------------------------- rules
    def add_rule(self, company_id, keyword, account_id):
        self._check_account(company_id, account_id)
        if not keyword.strip():
            raise LedgerError("Keyword is required")
        with self.db:
            return self.db.execute(
                "INSERT INTO rules (company_id, keyword, account_id) VALUES (?,?,?)",
                (company_id, keyword.strip().lower(), account_id)).lastrowid

    def list_rules(self, company_id):
        return self._rows(
            """SELECT r.*, a.name AS account_name FROM rules r
                 JOIN accounts a ON a.id=r.account_id WHERE r.company_id=? ORDER BY r.keyword""",
            (company_id,))

    def match_rule(self, company_id, description):
        """Return the account_id of the first rule whose keyword is in the
        description (case-insensitive), or None. Longest keyword wins so that
        'amazon web services' beats 'amazon'."""
        desc = description.lower()
        for rule in sorted(self.list_rules(company_id), key=lambda r: -len(r["keyword"])):
            if rule["keyword"] in desc:
                return rule["account_id"]
        return None

    # --------------------------------------------------------------- CSV import
    def import_bank_csv(self, company_id, csv_text, bank_account_id, categorizer=None):
        """Import a bank/card CSV export.

        We look for columns named like Date / Description / Amount (or separate
        Debit / Credit columns), because every bank names them a bit differently.

        Each row is categorized by, in order:
          1. your keyword rules (deterministic, free),
          2. the optional AI `categorizer` function (a suggestion only),
          3. 'Uncategorized'.
        Everything not matched by a rule lands in the review queue (reviewed=0).
        Duplicate rows (same date, description and amount) are skipped so
        importing the same file twice is safe.
        """
        self._check_account(company_id, bank_account_id)
        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        if not reader.fieldnames:
            raise LedgerError("CSV has no header row")
        cols = {name.strip().lower(): name for name in reader.fieldnames}

        def find(*options):
            for opt in options:
                for key, original in cols.items():
                    if opt in key:
                        return original
            return None

        c_date = find("date")
        c_desc = find("description", "memo", "payee", "name", "details")
        c_amt = find("amount")
        c_debit, c_credit = find("debit", "withdrawal"), find("credit", "deposit")
        if not c_date or not c_desc or not (c_amt or (c_debit and c_credit)):
            raise LedgerError("CSV needs Date, Description and Amount (or Debit/Credit) columns")

        uncategorized_exp = self.account_by_code(company_id, "6900")["id"]
        uncategorized_inc = self.account_by_code(company_id, "4999")["id"]
        accounts = self.list_accounts(company_id)
        imported, skipped, to_ai = 0, 0, []

        for row in reader:
            txn_date = _parse_date(row[c_date])
            desc = (row[c_desc] or "").strip()
            if c_amt and (row.get(c_amt) or "").strip():
                amount = to_cents(row[c_amt])
            else:  # separate debit/credit columns: debit = money out
                out = to_cents(row[c_debit]) if (row.get(c_debit) or "").strip() else 0
                inn = to_cents(row[c_credit]) if (row.get(c_credit) or "").strip() else 0
                amount = inn - abs(out)
            if amount == 0:
                continue
            if self._is_duplicate(company_id, bank_account_id, txn_date, desc, amount):
                skipped += 1
                continue

            account_id = self.match_rule(company_id, desc)
            reviewed = account_id is not None
            if account_id is None:
                account_id = uncategorized_inc if amount > 0 else uncategorized_exp
            tid = self.simple_entry(company_id, txn_date, desc, amount, bank_account_id,
                                    account_id, reviewed=reviewed, source="import")
            if not reviewed:
                to_ai.append((tid, desc, amount))  # remember it for the AI pass
            imported += 1

        # Optional AI pass: suggest categories, but keep them UNREVIEWED so a
        # human always confirms. AI never gets the final say on your books.
        ai_suggested = 0
        if categorizer and to_ai:
            try:
                suggestions = categorizer(
                    [{"id": tid, "description": d, "amount": fmt(a)} for tid, d, a in to_ai],
                    [a for a in accounts if a["type"] in ("income", "expense")],
                )
            except Exception as exc:  # the AI is optional; never break an import
                suggestions = {}
                print(f"[booknest] AI categorizer failed: {exc}")
            valid_ids = {a["id"] for a in accounts}
            for tid, acct_id in suggestions.items():
                if acct_id in valid_ids:
                    line = self._one(
                        """SELECT l.id FROM lines l JOIN accounts a ON a.id=l.account_id
                            WHERE l.transaction_id=? AND a.type IN ('income','expense')""", (tid,))
                    if line:
                        with self.db:
                            self.db.execute("UPDATE lines SET account_id=? WHERE id=?", (acct_id, line["id"]))
                        ai_suggested += 1

        return {"imported": imported, "skipped_duplicates": skipped, "ai_suggested": ai_suggested}

    def _is_duplicate(self, company_id, bank_account_id, txn_date, desc, amount):
        return self._one(
            """SELECT t.id FROM transactions t JOIN lines l ON l.transaction_id=t.id
                WHERE t.company_id=? AND t.date=? AND t.description=?
                  AND l.account_id=? AND l.amount=?""",
            (company_id, txn_date, desc, bank_account_id, amount)) is not None

    # ---------------------------------------------------------------- customers
    def create_customer(self, company_id, name, email=""):
        if not name.strip():
            raise LedgerError("Customer name is required")
        with self.db:
            return self.db.execute(
                "INSERT INTO customers (company_id, name, email) VALUES (?,?,?)",
                (company_id, name.strip(), email.strip())).lastrowid

    def list_customers(self, company_id):
        """Customers with how much they currently owe you."""
        return self._rows(
            """SELECT c.*, COALESCE(SUM(CASE WHEN i.status='open' THEN i.total END), 0) AS balance
                 FROM customers c LEFT JOIN invoices i ON i.customer_id=c.id
                WHERE c.company_id=? GROUP BY c.id ORDER BY c.name""", (company_id,))

    # ----------------------------------------------------------------- invoices
    def create_invoice(self, company_id, customer_id, issue_date, due_date, items,
                       income_account_code="4100"):
        """Create an invoice and post it to the books.

        Accrual entry when you SEND an invoice:
            Debit  Accounts Receivable   (customer owes you)
            Credit Service Income        (you earned it)
        items: list of dicts {description, quantity, unit_price}
        """
        if not self._one("SELECT id FROM customers WHERE id=? AND company_id=?", (customer_id, company_id)):
            raise LedgerError("Customer not found")
        if not items:
            raise LedgerError("An invoice needs at least one line item")
        clean = []
        for it in items:
            qty = Decimal(str(it.get("quantity") or 1))
            price = to_cents(it["unit_price"])
            amount = int((qty * price).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            clean.append((it["description"].strip() or "Item", str(qty), price, amount))
        total = sum(c[3] for c in clean)
        if total <= 0:
            raise LedgerError("Invoice total must be positive")

        count = self._one("SELECT COUNT(*) AS n FROM invoices WHERE company_id=?", (company_id,))["n"]
        number = f"INV-{1001 + count}"
        ar = self.account_by_code(company_id, "1200")["id"]
        income = self.account_by_code(company_id, income_account_code)["id"]

        with self.db:
            inv_id = self.db.execute(
                """INSERT INTO invoices (company_id, customer_id, number, issue_date, due_date, total)
                   VALUES (?,?,?,?,?,?)""",
                (company_id, customer_id, number, issue_date, due_date, total)).lastrowid
            self.db.executemany(
                """INSERT INTO invoice_items (invoice_id, description, quantity, unit_price, amount)
                   VALUES (?,?,?,?,?)""", [(inv_id, *c) for c in clean])
        self.post(company_id, issue_date, f"Invoice {number}", [(ar, total), (income, -total)],
                  source="invoice", invoice_id=inv_id)
        return inv_id

    def pay_invoice(self, company_id, invoice_id, pay_date, deposit_account_id):
        """Record payment: Debit Checking, Credit Accounts Receivable."""
        inv = self._one("SELECT * FROM invoices WHERE id=? AND company_id=?", (invoice_id, company_id))
        if not inv:
            raise LedgerError("Invoice not found")
        if inv["status"] == "paid":
            raise LedgerError("Invoice is already paid")
        ar = self.account_by_code(company_id, "1200")["id"]
        self.post(company_id, pay_date, f"Payment for {inv['number']}",
                  [(deposit_account_id, inv["total"]), (ar, -inv["total"])],
                  source="payment", invoice_id=invoice_id)
        with self.db:
            self.db.execute("UPDATE invoices SET status='paid' WHERE id=?", (invoice_id,))

    def list_invoices(self, company_id):
        invs = self._rows(
            """SELECT i.*, c.name AS customer_name FROM invoices i
                 JOIN customers c ON c.id=i.customer_id
                WHERE i.company_id=? ORDER BY i.issue_date DESC, i.id DESC""", (company_id,))
        today = date.today().isoformat()
        for inv in invs:
            inv["overdue"] = inv["status"] == "open" and inv["due_date"] < today
            inv["items"] = self._rows("SELECT * FROM invoice_items WHERE invoice_id=?", (inv["id"],))
        return invs

    # ----------------------------------------------------------- vendors & bills
    def create_vendor(self, company_id, name, email=""):
        if not name.strip():
            raise LedgerError("Vendor name is required")
        with self.db:
            return self.db.execute(
                "INSERT INTO vendors (company_id, name, email) VALUES (?,?,?)",
                (company_id, name.strip(), email.strip())).lastrowid

    def list_vendors(self, company_id):
        """Vendors with how much you currently owe them."""
        return self._rows(
            """SELECT v.*, COALESCE(SUM(CASE WHEN b.status='open' THEN b.total END), 0) AS balance
                 FROM vendors v LEFT JOIN bills b ON b.vendor_id=v.id
                WHERE v.company_id=? GROUP BY v.id ORDER BY v.name""", (company_id,))

    def create_bill(self, company_id, vendor_id, reference, bill_date, due_date,
                    amount_cents, expense_account_id):
        """Record a bill you received (mirror image of an invoice).

            Debit  Expense account     (you used the service / goods)
            Credit Accounts Payable    (you owe the vendor)
        """
        if not self._one("SELECT id FROM vendors WHERE id=? AND company_id=?", (vendor_id, company_id)):
            raise LedgerError("Vendor not found")
        if amount_cents <= 0:
            raise LedgerError("Bill amount must be positive")
        self._check_account(company_id, expense_account_id)
        ap = self.account_by_code(company_id, "2100")["id"]
        with self.db:
            bill_id = self.db.execute(
                """INSERT INTO bills (company_id, vendor_id, reference, bill_date, due_date, account_id, total)
                   VALUES (?,?,?,?,?,?,?)""",
                (company_id, vendor_id, reference.strip() or "-", bill_date, due_date,
                 expense_account_id, amount_cents)).lastrowid
        self.post(company_id, bill_date, f"Bill {reference}",
                  [(expense_account_id, amount_cents), (ap, -amount_cents)], source="bill")
        return bill_id

    def pay_bill(self, company_id, bill_id, pay_date, from_account_id):
        """Pay a bill: Debit Accounts Payable, Credit Checking (or card)."""
        bill = self._one("SELECT * FROM bills WHERE id=? AND company_id=?", (bill_id, company_id))
        if not bill:
            raise LedgerError("Bill not found")
        if bill["status"] == "paid":
            raise LedgerError("Bill is already paid")
        ap = self.account_by_code(company_id, "2100")["id"]
        self.post(company_id, pay_date, f"Payment for bill {bill['reference']}",
                  [(ap, bill["total"]), (from_account_id, -bill["total"])], source="bill-payment")
        with self.db:
            self.db.execute("UPDATE bills SET status='paid' WHERE id=?", (bill_id,))

    def list_bills(self, company_id):
        bills = self._rows(
            """SELECT b.*, v.name AS vendor_name, a.name AS account_name FROM bills b
                 JOIN vendors v ON v.id=b.vendor_id JOIN accounts a ON a.id=b.account_id
                WHERE b.company_id=? ORDER BY b.bill_date DESC, b.id DESC""", (company_id,))
        today = date.today().isoformat()
        for b in bills:
            b["overdue"] = b["status"] == "open" and b["due_date"] < today
        return bills

    # ------------------------------------------------------------------ reports
    def _balances(self, company_id, start=None, end=None):
        """Sum of lines per account within an optional date range."""
        sql = """SELECT a.id, a.code, a.name, a.type, COALESCE(SUM(l.amount),0) AS raw
                   FROM accounts a
                   LEFT JOIN lines l ON l.account_id=a.id
                   LEFT JOIN transactions t ON t.id=l.transaction_id
                  WHERE a.company_id=? """
        params = [company_id]
        # Date filters go in the JOIN condition via a CASE so accounts with no
        # activity still appear with 0.
        if start or end:
            sql = sql.replace("COALESCE(SUM(l.amount),0)",
                              "COALESCE(SUM(CASE WHEN t.date >= ? AND t.date <= ? THEN l.amount END),0)")
            params = [start or "0000-01-01", end or "9999-12-31", company_id]
        sql += " GROUP BY a.id ORDER BY a.code"
        rows = self._rows(sql, params)
        for r in rows:
            r["balance"] = -r["raw"] if r["type"] in CREDIT_NORMAL else r["raw"]
        return rows

    def profit_and_loss(self, company_id, start, end):
        rows = [r for r in self._balances(company_id, start, end) if r["balance"] != 0]
        income = [r for r in rows if r["type"] == "income"]
        expenses = [r for r in rows if r["type"] == "expense"]
        ti = sum(r["balance"] for r in income)
        te = sum(r["balance"] for r in expenses)
        return {"start": start, "end": end, "income": income, "expenses": expenses,
                "total_income": ti, "total_expenses": te, "net_income": ti - te}

    def balance_sheet(self, company_id, as_of):
        rows = self._balances(company_id, None, as_of)
        pick = lambda t: [r for r in rows if r["type"] == t and r["balance"] != 0]
        # Profit that hasn't been "closed" into equity yet still belongs to the
        # owners, so we show it as a line in equity. This makes A = L + E balance.
        earnings = sum(r["balance"] for r in rows if r["type"] == "income") - \
            sum(r["balance"] for r in rows if r["type"] == "expense")
        assets, liabilities, equity = pick("asset"), pick("liability"), pick("equity")
        if earnings:
            equity.append({"code": "", "name": "Net Income (to date)", "balance": earnings})
        ta = sum(r["balance"] for r in assets)
        tl = sum(r["balance"] for r in liabilities)
        te = sum(r["balance"] for r in equity)
        return {"as_of": as_of, "assets": assets, "liabilities": liabilities, "equity": equity,
                "total_assets": ta, "total_liabilities": tl, "total_equity": te,
                "balanced": ta == tl + te}

    def trial_balance(self, company_id, as_of):
        rows = [r for r in self._balances(company_id, None, as_of) if r["raw"] != 0]
        debits = sum(r["raw"] for r in rows if r["raw"] > 0)
        credits = -sum(r["raw"] for r in rows if r["raw"] < 0)
        return {"as_of": as_of, "rows": rows, "total_debits": debits,
                "total_credits": credits, "balanced": debits == credits}

    def dashboard(self, company_id):
        """Numbers for the home screen."""
        today = date.today()
        year_start = date(today.year, 1, 1).isoformat()
        accts = self.list_accounts(company_id)
        cash = sum(a["balance"] for a in accts if a["code"] in ("1000", "1010"))
        pnl = self.profit_and_loss(company_id, year_start, today.isoformat())
        invoices = self.list_invoices(company_id)
        # Monthly income vs expense for the last 6 months (for the chart)
        months = []
        for i in range(5, -1, -1):
            y, m = today.year, today.month - i
            while m <= 0:
                m += 12
                y -= 1
            start = date(y, m, 1)
            end = date(y + (m == 12), m % 12 + 1, 1)
            p = self.profit_and_loss(company_id, start.isoformat(),
                                     date.fromordinal(end.toordinal() - 1).isoformat())
            months.append({"month": start.strftime("%b %Y"), "income": p["total_income"],
                           "expenses": p["total_expenses"]})
        return {
            "cash": cash,
            "receivable": sum(i["total"] for i in invoices if i["status"] == "open"),
            "overdue": sum(i["total"] for i in invoices if i["overdue"]),
            "payable": sum(b["total"] for b in self.list_bills(company_id) if b["status"] == "open"),
            "ytd_income": pnl["total_income"],
            "ytd_expenses": pnl["total_expenses"],
            "ytd_net": pnl["net_income"],
            "to_review": len(self.list_transactions(company_id, unreviewed_only=True)),
            "months": months,
        }


def _parse_date(text: str) -> str:
    """Accept 2025-01-31, 01/31/2025 or 1/31/25 and return ISO format."""
    text = (text or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", text)
    if m:
        mo, d, y = (int(x) for x in m.groups())
        if y < 100:
            y += 2000
        return date(y, mo, d).isoformat()
    raise LedgerError(f"Unrecognized date: {text!r} (use YYYY-MM-DD or MM/DD/YYYY)")

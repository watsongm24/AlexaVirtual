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

import calendar
import csv
import io
import json
import re
import secrets
from html import unescape as html_unescape
import sqlite3
from datetime import date, datetime, timedelta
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


def usd(cents: int) -> str:
    """Integer cents -> '$1,234.56' or '-$5.00' (for sentences)."""
    return ("-$" if cents < 0 else "$") + fmt(abs(cents))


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

-- Products & services you sell. Picking one on an invoice fills in the
-- description and price, and decides which income account gets credited.
CREATE TABLE IF NOT EXISTS items (
    id                INTEGER PRIMARY KEY,
    company_id        INTEGER NOT NULL REFERENCES companies(id),
    name              TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    price             INTEGER NOT NULL,          -- cents
    income_account_id INTEGER NOT NULL REFERENCES accounts(id)
);

-- One row per finished bank reconciliation. Lines that were "cleared" in it
-- point back here through lines.reconciliation_id.
CREATE TABLE IF NOT EXISTS reconciliations (
    id                INTEGER PRIMARY KEY,
    company_id        INTEGER NOT NULL REFERENCES companies(id),
    account_id        INTEGER NOT NULL REFERENCES accounts(id),
    statement_date    TEXT NOT NULL,
    statement_balance INTEGER NOT NULL,           -- cents, natural sign
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Estimates (quotes). They are NOT accounting entries: nothing is owed until
-- the customer accepts and you turn the estimate into an invoice.
CREATE TABLE IF NOT EXISTS estimates (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    number      TEXT NOT NULL,
    issue_date  TEXT NOT NULL,
    expiry_date TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',   -- open | declined | invoiced
    tax_rate    TEXT NOT NULL DEFAULT '0',
    subtotal    INTEGER NOT NULL,
    tax         INTEGER NOT NULL,
    total       INTEGER NOT NULL,
    items_json  TEXT NOT NULL,                  -- the line items, re-used when invoicing
    invoice_id  INTEGER REFERENCES invoices(id)
);

-- Things that repeat: rent every month, a retainer invoice every quarter...
-- `template` is JSON describing what to create each time.
CREATE TABLE IF NOT EXISTS recurring (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    kind        TEXT NOT NULL CHECK (kind IN ('transaction', 'invoice')),
    name        TEXT NOT NULL,
    frequency   TEXT NOT NULL CHECK (frequency IN ('weekly','monthly','quarterly','yearly')),
    start_date  TEXT NOT NULL,
    end_date    TEXT,                 -- NULL = forever
    runs_done   INTEGER NOT NULL DEFAULT 0,
    next_date   TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1,
    last_error  TEXT,
    template    TEXT NOT NULL
);

-- A monthly budget per income or expense account.
CREATE TABLE IF NOT EXISTS budgets (
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    monthly     INTEGER NOT NULL,     -- cents per month
    PRIMARY KEY (company_id, account_id)
);

-- Who changed what, and when. Rows are only ever added, never edited.
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    at          TEXT NOT NULL DEFAULT (datetime('now')),
    action      TEXT NOT NULL,
    detail      TEXT NOT NULL
);

-- Receipts and other files attached to a transaction. The file itself lives
-- on disk (see app.py); this table only remembers what and where.
CREATE TABLE IF NOT EXISTS attachments (
    id             INTEGER PRIMARY KEY,
    company_id     INTEGER NOT NULL REFERENCES companies(id),
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    filename       TEXT NOT NULL,      -- the name the user uploaded
    stored_name    TEXT NOT NULL,      -- random name on disk (never user-controlled)
    content_type   TEXT NOT NULL,
    size           INTEGER NOT NULL,
    uploaded_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Credit notes reduce what a customer owes on an invoice (a discount, a
-- return, a goodwill credit).
CREATE TABLE IF NOT EXISTS credit_notes (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id),
    number      TEXT NOT NULL,
    date        TEXT NOT NULL,
    amount      INTEGER NOT NULL,
    reason      TEXT NOT NULL DEFAULT ''
);

-- Every change to a tracked product's stock, newest last. quantity is signed:
-- + for purchases and returns, - for sales and shrinkage.
CREATE TABLE IF NOT EXISTS inventory_moves (
    id             INTEGER PRIMARY KEY,
    company_id     INTEGER NOT NULL REFERENCES companies(id),
    item_id        INTEGER NOT NULL REFERENCES items(id),
    date           TEXT NOT NULL,
    kind           TEXT NOT NULL,          -- purchase | sale | adjust | void
    quantity       INTEGER NOT NULL,
    unit_cost      INTEGER NOT NULL,       -- cents per unit
    transaction_id INTEGER REFERENCES transactions(id),
    note           TEXT NOT NULL DEFAULT ''
);

-- Business driving, for the mileage tax deduction.
CREATE TABLE IF NOT EXISTS trips (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    date        TEXT NOT NULL,
    purpose     TEXT NOT NULL,
    start_place TEXT NOT NULL DEFAULT '',
    end_place   TEXT NOT NULL DEFAULT '',
    miles       TEXT NOT NULL              -- text Decimal, so 12.4 miles stays exact
);

-- Hours worked for a customer. A running timer has started_at set and
-- minutes = 0; stopping it fills in minutes. invoice_id is set once billed.
CREATE TABLE IF NOT EXISTS time_entries (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    date        TEXT NOT NULL,
    description TEXT NOT NULL,
    minutes     INTEGER NOT NULL DEFAULT 0,
    rate        INTEGER NOT NULL,          -- cents per hour
    started_at  TEXT,                      -- ISO datetime while the timer runs
    invoice_id  INTEGER REFERENCES invoices(id)
);

-- "If a bank description contains X, file it under account Y."
CREATE TABLE IF NOT EXISTS rules (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    keyword     TEXT NOT NULL,
    account_id  INTEGER NOT NULL REFERENCES accounts(id)
);

-- Projects (jobs): tag invoices, bills, expenses and hours to one, and see
-- whether that job actually made money ("job costing").
CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    customer_id INTEGER REFERENCES customers(id),
    name        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active',  -- active | done
    budget      INTEGER NOT NULL DEFAULT 0,      -- expected COSTS, cents (0 = no budget)
    created_at  TEXT NOT NULL DEFAULT (date('now'))
);

-- Purchase orders: what you asked a vendor for. Like estimates, they are NOT
-- in the books; the bill is, when the goods or work arrive.
CREATE TABLE IF NOT EXISTS purchase_orders (
    id            INTEGER PRIMARY KEY,
    company_id    INTEGER NOT NULL REFERENCES companies(id),
    vendor_id     INTEGER NOT NULL REFERENCES vendors(id),
    number        TEXT NOT NULL,
    order_date    TEXT NOT NULL,
    expected_date TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open',   -- open | billed | cancelled
    account_id    INTEGER NOT NULL REFERENCES accounts(id),  -- where the bill will go
    items_json    TEXT NOT NULL,
    total         INTEGER NOT NULL,
    note          TEXT NOT NULL DEFAULT '',
    project_id    INTEGER REFERENCES projects(id),
    bill_id       INTEGER REFERENCES bills(id)
);
"""


# (table, column, SQL type/default, SQL to back-fill existing rows or None)
MIGRATIONS = [
    ("invoices", "subtotal", "INTEGER NOT NULL DEFAULT 0", "UPDATE invoices SET subtotal = total"),
    ("invoices", "tax_rate", "TEXT NOT NULL DEFAULT '0'", None),
    ("invoices", "tax", "INTEGER NOT NULL DEFAULT 0", None),
    ("invoices", "paid", "INTEGER NOT NULL DEFAULT 0",
     "UPDATE invoices SET paid = total WHERE status = 'paid'"),
    ("invoice_items", "item_id", "INTEGER REFERENCES items(id)", None),
    ("bills", "paid", "INTEGER NOT NULL DEFAULT 0",
     "UPDATE bills SET paid = total WHERE status = 'paid'"),
    ("lines", "reconciliation_id", "INTEGER REFERENCES reconciliations(id)", None),
    # Books are "closed" through this date: nothing on or before it can change.
    ("companies", "lock_date", "TEXT", None),
    ("invoices", "credited", "INTEGER NOT NULL DEFAULT 0", None),
    ("transactions", "bill_id", "INTEGER REFERENCES bills(id)", None),
    ("vendors", "is_1099", "INTEGER NOT NULL DEFAULT 0", None),
    # Inventory: products can track how many you have and what they cost you.
    ("items", "track_inventory", "INTEGER NOT NULL DEFAULT 0", None),
    ("items", "qty_on_hand", "INTEGER NOT NULL DEFAULT 0", None),
    ("items", "avg_cost", "INTEGER NOT NULL DEFAULT 0", None),        # cents per unit
    ("items", "reorder_point", "INTEGER NOT NULL DEFAULT 0", None),
    # What one unit cost us when it was sold (so a void can put it back exactly)
    ("invoice_items", "unit_cost", "INTEGER NOT NULL DEFAULT 0", None),
    # Cents per business mile for the mileage deduction
    ("companies", "mileage_rate", "INTEGER NOT NULL DEFAULT 70", None),
    # Secret token for the customer's view-only invoice link (NULL = not shared)
    ("invoices", "share_token", "TEXT", None),
    # Customer portal: one secret link showing all of a customer's invoices
    ("customers", "portal_token", "TEXT", None),
    # Late fees: settings per company, and which invoice a fee invoice is for
    ("companies", "late_fee_percent", "TEXT NOT NULL DEFAULT '0'", None),
    ("companies", "late_fee_flat", "INTEGER NOT NULL DEFAULT 0", None),       # cents
    ("companies", "late_fee_grace_days", "INTEGER NOT NULL DEFAULT 0", None),
    ("invoices", "late_fee_for", "INTEGER REFERENCES invoices(id)", None),
    # Share of profit to put aside for income tax (a percent, as text)
    ("companies", "tax_set_aside_percent", "TEXT NOT NULL DEFAULT '25'", None),
    # Progress billing: which estimate (and which of its lines) an invoice bills
    ("invoices", "estimate_id", "INTEGER REFERENCES estimates(id)", None),
    ("invoice_items", "estimate_line", "INTEGER", None),
    # Bill-pay planner: cash to always keep in the bank (cents)
    ("companies", "cash_cushion", "INTEGER NOT NULL DEFAULT 100000", None),
    # Projects: anything can be tagged to one
    ("transactions", "project_id", "INTEGER REFERENCES projects(id)", None),
    ("invoices", "project_id", "INTEGER REFERENCES projects(id)", None),
    ("bills", "project_id", "INTEGER REFERENCES projects(id)", None),
    ("time_entries", "project_id", "INTEGER REFERENCES projects(id)", None),
    # Sales receipts are invoices paid on the spot: kind tells them apart
    ("invoices", "kind", "TEXT NOT NULL DEFAULT 'invoice'", None),
]

FREQUENCY_MONTHS = {"monthly": 1, "quarterly": 3, "yearly": 12}


def add_months(d: date, months: int) -> date:
    """Same day N months later, clamped to the month's last day (Jan 31 -> Feb 28)."""
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def nth_occurrence(start: str, frequency: str, n: int) -> str:
    """The n-th date (0 = start) of a schedule. Always counted from the start
    date, so Jan 31 monthly gives Feb 28, Mar 31, Apr 30... with no drift."""
    d = date.fromisoformat(start)
    if frequency == "weekly":
        return (d + timedelta(weeks=n)).isoformat()
    return add_months(d, FREQUENCY_MONTHS[frequency] * n).isoformat()


class LedgerError(ValueError):
    """Raised for anything the user did wrong (unbalanced entry, bad account...)."""


class Ledger:
    """All bookkeeping operations for one SQLite database file.

    One database can hold several companies (the ad promised 3 businesses -
    we allow as many as you like).
    """

    def __init__(self, path: str = "booknest.db"):
        # check_same_thread=False lets Flask's threads share this connection.
        # A connection can't be used by two threads AT ONCE, so app.py makes
        # requests take turns (see lock_database there).
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row      # rows behave like dicts
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self):
        """Add any missing columns so databases made by older versions keep working."""
        with self.db:
            for table, column, decl, backfill in MIGRATIONS:
                existing = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
                if column not in existing:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
                    if backfill:
                        self.db.execute(backfill)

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

    # ----------------------------------------------------- closing date + audit
    def _log(self, company_id, action, detail):
        """Append to the audit log (call inside an open `with self.db:` or alone)."""
        self.db.execute("INSERT INTO audit_log (company_id, action, detail) VALUES (?,?,?)",
                        (company_id, action, detail))

    def audit_log(self, company_id, limit=300):
        return self._rows("SELECT * FROM audit_log WHERE company_id=? ORDER BY id DESC LIMIT ?",
                          (company_id, limit))

    def get_lock_date(self, company_id):
        row = self._one("SELECT lock_date FROM companies WHERE id=?", (company_id,))
        return row["lock_date"] if row else None

    def set_lock_date(self, company_id, lock_date):
        """Close the books through `lock_date` (or reopen them with None).
        Accountants do this after filing taxes so last year can't change by accident."""
        if lock_date:
            date.fromisoformat(lock_date)
        with self.db:
            self.db.execute("UPDATE companies SET lock_date=? WHERE id=?", (lock_date or None, company_id))
            self._log(company_id, "close books", f"Books closed through {lock_date}" if lock_date else "Books reopened")

    def _check_open(self, company_id, txn_date):
        lock = self.get_lock_date(company_id)
        if lock and txn_date <= lock:
            raise LedgerError(f"The books are closed through {lock}. Change the closing date in Settings to edit this period.")

    def _validate_lines(self, company_id, lines):
        """The rules every journal entry must follow."""
        if len(lines) < 2:
            raise LedgerError("A transaction needs at least two lines")
        if any(amt == 0 for _, amt in lines):
            raise LedgerError("Lines cannot be zero")
        total = sum(amt for _, amt in lines)
        if total != 0:
            raise LedgerError(f"Debits and credits differ by {fmt(total)}")
        for account_id, _ in lines:
            self._check_account(company_id, account_id)

    # ------------------------------------------------------------- transactions
    def post(self, company_id, txn_date, description, lines, *, reviewed=True,
             source="manual", invoice_id=None, bill_id=None) -> int:
        """Record a journal entry.

        lines: list of (account_id, amount_cents) with debit positive,
               credit negative. They MUST sum to zero - that's the golden rule
               of double-entry bookkeeping.
        """
        date.fromisoformat(txn_date)  # raises ValueError on a bad date
        self._check_open(company_id, txn_date)
        self._validate_lines(company_id, lines)

        with self.db:
            tid = self.db.execute(
                """INSERT INTO transactions (company_id, date, description, reviewed, source, invoice_id, bill_id)
                   VALUES (?,?,?,?,?,?,?)""",
                (company_id, txn_date, description.strip() or "(no description)",
                 int(reviewed), source, invoice_id, bill_id),
            ).lastrowid
            self.db.executemany(
                "INSERT INTO lines (transaction_id, account_id, amount) VALUES (?,?,?)",
                [(tid, a, amt) for a, amt in lines],
            )
            self._log(company_id, "add", f"{txn_date} {description.strip()} "
                      f"({fmt(sum(a for _, a in lines if a > 0))}, {source})")
        return tid

    def update_transaction(self, company_id, txn_id, txn_date, description, lines):
        """Edit a manual or imported transaction: new date, description and lines.
        Invoice/bill entries are changed through their invoice or bill instead."""
        txn = self._one("SELECT * FROM transactions WHERE id=? AND company_id=?", (txn_id, company_id))
        if not txn:
            raise LedgerError("Transaction not found")
        if txn["source"] not in ("manual", "import"):
            raise LedgerError("Invoice and bill entries can't be edited here")
        if self._one("SELECT id FROM lines WHERE transaction_id=? AND reconciliation_id IS NOT NULL", (txn_id,)):
            raise LedgerError("This transaction was reconciled and can't be edited")
        date.fromisoformat(txn_date)
        self._check_open(company_id, txn["date"])   # can't move it OUT of a closed period
        self._check_open(company_id, txn_date)      # ...or INTO one
        self._validate_lines(company_id, lines)
        with self.db:
            self.db.execute("UPDATE transactions SET date=?, description=?, reviewed=1 WHERE id=?",
                            (txn_date, description.strip() or "(no description)", txn_id))
            self.db.execute("DELETE FROM lines WHERE transaction_id=?", (txn_id,))
            self.db.executemany("INSERT INTO lines (transaction_id, account_id, amount) VALUES (?,?,?)",
                                [(txn_id, a, amt) for a, amt in lines])
            self._log(company_id, "edit", f"#{txn_id} was '{txn['date']} {txn['description']}', "
                      f"now '{txn_date} {description.strip()}'")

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

    def split_entry(self, company_id, txn_date, description, amount_cents, bank_account_id, splits):
        """One bank movement shared between several categories.

        Example: a $120 Costco run = $80 Office Supplies + $40 Meals.
          amount_cents = -12000 (money out)
          splits       = [(office_id, 8000), (meals_id, 4000)]  (positive parts)
        The parts must add up to the full amount, to the cent.
        """
        if amount_cents == 0:
            raise LedgerError("Amount can't be zero")
        if len(splits) < 2:
            raise LedgerError("A split needs at least two categories")
        if any(part <= 0 for _, part in splits):
            raise LedgerError("Each split amount must be more than zero")
        total = sum(part for _, part in splits)
        if total != abs(amount_cents):
            raise LedgerError(f"Splits add up to {fmt(total)} but the amount is {fmt(abs(amount_cents))}")
        sign = -1 if amount_cents > 0 else 1     # money in -> credit categories; out -> debit
        lines = [(bank_account_id, amount_cents)] + [(acct, sign * part) for acct, part in splits]
        return self.post(company_id, txn_date, description, lines)

    def list_transactions(self, company_id, *, unreviewed_only=False, limit=500,
                          q=None, start=None, end=None, account_id=None):
        """Newest first. Optional filters:
           q          - text that must appear in the description (case-insensitive)
           start/end  - date range (inclusive)
           account_id - only transactions that touch this account
        Filters are added as SQL parameters (the ?s), never pasted into the SQL
        string, which is what keeps this safe from SQL injection."""
        sql = "SELECT * FROM transactions WHERE company_id=?"
        params = [company_id]
        if unreviewed_only:
            sql += " AND reviewed=0"
        if q:
            sql += " AND description LIKE ?"
            params.append(f"%{q}%")
        if start:
            sql += " AND date >= ?"
            params.append(start)
        if end:
            sql += " AND date <= ?"
            params.append(end)
        if account_id:
            sql += " AND id IN (SELECT transaction_id FROM lines WHERE account_id=?)"
            params.append(account_id)
        sql += " ORDER BY date DESC, id DESC LIMIT ?"
        params.append(limit)
        txns = self._rows(sql, params)
        # Attach the lines to each transaction (with account names for display)
        for t in txns:
            t["lines"] = self._rows(
                """SELECT l.id, l.account_id, l.amount, l.reconciliation_id, a.code, a.name, a.type
                     FROM lines l JOIN accounts a ON a.id = l.account_id
                    WHERE l.transaction_id = ? ORDER BY l.amount DESC""",
                (t["id"],),
            )
            t["attachments"] = self._one("SELECT COUNT(*) AS n FROM attachments WHERE transaction_id=?",
                                         (t["id"],))["n"]
        return txns

    # -------------------------------------------------------------- attachments
    def add_attachment(self, company_id, txn_id, filename, stored_name, content_type, size):
        if not self._one("SELECT id FROM transactions WHERE id=? AND company_id=?", (txn_id, company_id)):
            raise LedgerError("Transaction not found")
        with self.db:
            aid = self.db.execute(
                """INSERT INTO attachments (company_id, transaction_id, filename, stored_name, content_type, size)
                   VALUES (?,?,?,?,?,?)""",
                (company_id, txn_id, filename, stored_name, content_type, size)).lastrowid
            self._log(company_id, "attach", f"{filename} to transaction #{txn_id}")
        return aid

    def list_attachments(self, company_id, txn_id):
        return self._rows("SELECT * FROM attachments WHERE company_id=? AND transaction_id=? ORDER BY id",
                          (company_id, txn_id))

    def get_attachment(self, company_id, attachment_id):
        a = self._one("SELECT * FROM attachments WHERE id=? AND company_id=?", (attachment_id, company_id))
        if not a:
            raise LedgerError("Attachment not found")
        return a

    def attachments_between(self, company_id, start, end):
        """Every attached file on transactions dated start..end (for the accountant packet)."""
        return self._rows("""SELECT a.*, t.date, t.description FROM attachments a
                               JOIN transactions t ON t.id = a.transaction_id
                              WHERE a.company_id=? AND t.date BETWEEN ? AND ?
                              ORDER BY t.date, a.id""", (company_id, start, end))

    def delete_attachment(self, company_id, attachment_id):
        a = self.get_attachment(company_id, attachment_id)
        with self.db:
            self.db.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
            self._log(company_id, "detach", f"{a['filename']} from transaction #{a['transaction_id']}")
        return a["stored_name"]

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
        self._check_open(company_id, txn["date"])
        with self.db:
            self.db.execute("UPDATE lines SET account_id=? WHERE id=?", (new_account_id, target["id"]))
            self.db.execute("UPDATE transactions SET reviewed=1 WHERE id=?", (txn_id,))

    def delete_transaction(self, company_id, txn_id):
        if self._one("SELECT id FROM lines WHERE transaction_id=? AND reconciliation_id IS NOT NULL", (txn_id,)):
            raise LedgerError("This transaction was reconciled and can't be deleted")
        txn = self._one("SELECT * FROM transactions WHERE id=? AND company_id=?", (txn_id, company_id))
        if txn:
            self._check_open(company_id, txn["date"])
        files = [a["stored_name"] for a in self.list_attachments(company_id, txn_id)]
        with self.db:
            cur = self.db.execute(
                """DELETE FROM transactions WHERE id=? AND company_id=? AND invoice_id IS NULL
                   AND source NOT IN ('bill', 'bill-payment', 'inventory')""",
                (txn_id, company_id))
        if cur.rowcount == 0:
            raise LedgerError("Transaction not found (invoice, bill and inventory entries can't be deleted directly)")
        with self.db:
            self._log(company_id, "delete", f"#{txn_id} {txn['date']} {txn['description']}")
        return files   # the caller removes these files from disk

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

        rows = []
        for row in reader:
            txn_date = _parse_date(row[c_date])
            desc = (row[c_desc] or "").strip()
            if c_amt and (row.get(c_amt) or "").strip():
                amount = to_cents(row[c_amt])
            else:  # separate debit/credit columns: debit = money out
                out = to_cents(row[c_debit]) if (row.get(c_debit) or "").strip() else 0
                inn = to_cents(row[c_credit]) if (row.get(c_credit) or "").strip() else 0
                amount = inn - abs(out)
            rows.append((txn_date, desc, amount))
        return self._import_rows(company_id, rows, bank_account_id, categorizer)

    def import_bank_ofx(self, company_id, text, bank_account_id, categorizer=None):
        """Import an OFX or QFX file (Quicken / Money format that most banks offer).

        Both the old SGML style (tags without closing tags) and the newer XML
        style look like this inside, so one simple reader handles both:
            <STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260105120000<TRNAMT>-42.10
            <FITID>9981<NAME>STAPLES 0042<MEMO>Store purchase</STMTTRN>
        """
        self._check_account(company_id, bank_account_id)
        blocks = re.findall(r"<STMTTRN>(.*?)</STMTTRN>", text, re.S | re.I)
        if not blocks:
            raise LedgerError("No transactions found in this OFX/QFX file")
        rows = []
        for blk in blocks:
            def tag(name):
                m = re.search(rf"<{name}>([^<\r\n]*)", blk, re.I)
                return html_unescape(m.group(1).strip()) if m else ""
            posted = tag("DTPOSTED")[:8]                      # YYYYMMDD, then time we ignore
            if not re.fullmatch(r"\d{8}", posted):
                raise LedgerError(f"Bad date in OFX file: {tag('DTPOSTED')!r}")
            name, memo = tag("NAME"), tag("MEMO")
            # Use the payee name; add the memo when it says something extra
            desc = name or memo
            if name and memo and memo.lower() not in name.lower():
                desc = f"{name} - {memo}"
            rows.append((f"{posted[:4]}-{posted[4:6]}-{posted[6:]}", desc or "(no description)",
                         to_cents(tag("TRNAMT") or "0")))
        return self._import_rows(company_id, rows, bank_account_id, categorizer)

    def import_bank_file(self, company_id, text, bank_account_id, categorizer=None):
        """CSV or OFX/QFX: look at the content, not the file name."""
        if re.search(r"<OFX>|OFXHEADER", text[:4000], re.I):
            return self.import_bank_ofx(company_id, text, bank_account_id, categorizer)
        return self.import_bank_csv(company_id, text, bank_account_id, categorizer)

    def _import_rows(self, company_id, rows, bank_account_id, categorizer=None):
        """Shared by CSV and OFX import. rows = [(iso_date, description, cents)]."""
        uncategorized_exp = self.account_by_code(company_id, "6900")["id"]
        uncategorized_inc = self.account_by_code(company_id, "4999")["id"]
        accounts = self.list_accounts(company_id)
        imported, skipped, to_ai = 0, 0, []

        for txn_date, desc, amount in rows:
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
            """SELECT c.*, COALESCE(SUM(i.total - i.paid - i.credited), 0) AS balance
                 FROM customers c LEFT JOIN invoices i ON i.customer_id=c.id AND i.status != 'void'
                WHERE c.company_id=? GROUP BY c.id ORDER BY c.name""", (company_id,))

    # ----------------------------------------------------------------- invoices
    # -------------------------------------------------------- products & services
    def create_item(self, company_id, name, price_cents, income_account_id, description="",
                    track_inventory=False, reorder_point=0):
        """track_inventory=True for physical products you keep in stock.
        Stock starts at 0: add it with receive_inventory()."""
        if not name.strip():
            raise LedgerError("Item name is required")
        if price_cents < 0:
            raise LedgerError("Price can't be negative")
        if int(reorder_point) < 0:
            raise LedgerError("Reorder point can't be negative")
        self._check_account(company_id, income_account_id)
        with self.db:
            return self.db.execute(
                """INSERT INTO items (company_id, name, description, price, income_account_id,
                                      track_inventory, reorder_point)
                   VALUES (?,?,?,?,?,?,?)""",
                (company_id, name.strip(), description.strip(), price_cents, income_account_id,
                 int(bool(track_inventory)), int(reorder_point))).lastrowid

    def list_items(self, company_id):
        return self._rows(
            """SELECT i.*, a.name AS account_name FROM items i
                 JOIN accounts a ON a.id=i.income_account_id
                WHERE i.company_id=? ORDER BY i.name""", (company_id,))

    # ----------------------------------------------------------------- invoices
    def create_invoice(self, company_id, customer_id, issue_date, due_date, items,
                       tax_rate="0", income_account_code="4100"):
        """Create an invoice and post it to the books.

        items: list of dicts {item_id?, description?, quantity, unit_price?}
               If item_id is given, missing description/price come from the item.
        tax_rate: sales tax percent, e.g. "8.25"

        Accrual entry when you SEND an invoice (example: $100 + $8 tax):
            Debit  Accounts Receivable   108   (customer owes you everything)
            Credit Service Income        100   (what you earned)
            Credit Sales Tax Payable       8   (you collect this for the government)
        """
        if not self._one("SELECT id FROM customers WHERE id=? AND company_id=?", (customer_id, company_id)):
            raise LedgerError("Customer not found")
        date.fromisoformat(issue_date)
        self._check_open(company_id, issue_date)   # check BEFORE saving anything
        clean, credits, rate, subtotal, tax, total = self._price_items(
            company_id, items, tax_rate, income_account_code)
        # For products we keep in stock: check there's enough, and work out
        # what the goods cost us (cost of goods sold, "COGS").
        unit_costs, stock_out = self._stock_for_sale(company_id, clean)
        cogs = sum(qty * unit_costs[i] for i, (item_id, qty) in stock_out.items())

        count = self._one("SELECT COUNT(*) AS n FROM invoices WHERE company_id=?", (company_id,))["n"]
        number = f"INV-{1001 + count}"
        ar = self.account_by_code(company_id, "1200")["id"]

        with self.db:
            inv_id = self.db.execute(
                """INSERT INTO invoices (company_id, customer_id, number, issue_date, due_date,
                                         subtotal, tax_rate, tax, total)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (company_id, customer_id, number, issue_date, due_date,
                 subtotal, str(rate), tax, total)).lastrowid
            self.db.executemany(
                """INSERT INTO invoice_items (invoice_id, description, quantity, unit_price, amount, item_id, unit_cost)
                   VALUES (?,?,?,?,?,?,?)""", [(inv_id, *c, unit_costs[n]) for n, c in enumerate(clean)])

        lines = [(ar, total)] + [(acct, -amt) for acct, amt in credits.items() if amt]
        if tax:
            lines.append((self.account_by_code(company_id, "2200")["id"], -tax))
        if cogs:
            # Second half of a product sale: the goods leave your shelf.
            #   Debit  Cost of Goods Sold  (an expense: what the goods cost you)
            #   Credit Inventory           (an asset: you have fewer of them)
            lines += [(self.account_by_code(company_id, "5000")["id"], cogs),
                      (self._inventory_account(company_id), -cogs)]
        tid = self.post(company_id, issue_date, f"Invoice {number}", lines,
                        source="invoice", invoice_id=inv_id)
        with self.db:
            for n, (item_id, qty) in stock_out.items():
                self.db.execute("UPDATE items SET qty_on_hand = qty_on_hand - ? WHERE id=?", (qty, item_id))
                self.db.execute(
                    """INSERT INTO inventory_moves (company_id, item_id, date, kind, quantity, unit_cost, transaction_id, note)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (company_id, item_id, issue_date, "sale", -qty, unit_costs[n], tid, number))
        return inv_id

    def _stock_for_sale(self, company_id, clean):
        """For priced invoice rows, return (unit_costs, stock_out):
          unit_costs = [cost per unit for each row] (0 for services)
          stock_out  = {row index: (item_id, whole quantity)} for tracked products
        Raises if a product doesn't have enough in stock."""
        unit_costs, stock_out, needed = [], {}, {}
        for n, (desc, qty, price, amount, item_id) in enumerate(clean):
            item = item_id and self._one("SELECT * FROM items WHERE id=?", (item_id,))
            if not item or not item["track_inventory"]:
                unit_costs.append(0)
                continue
            q = Decimal(qty)
            if q != q.to_integral_value():
                raise LedgerError(f"{item['name']} is counted in whole units")
            stock_out[n] = (item_id, int(q))
            needed[item_id] = needed.get(item_id, 0) + int(q)
            unit_costs.append(item["avg_cost"])
            if needed[item_id] > item["qty_on_hand"]:
                raise LedgerError(f"Only {item['qty_on_hand']} of {item['name']} in stock")
        return unit_costs, stock_out

    # ----------------------------------------------------------------- void
    def void_invoice(self, company_id, invoice_id, void_date=None):
        """Cancel an invoice that was sent by mistake.

        Nothing is deleted (accountants want the history). Instead we post the
        exact opposite of the original entry, so the two cancel out, mark the
        invoice 'void', and put any products back on the shelf.
        Invoices with payments or credit notes must be sorted out first.
        """
        inv = self._one("SELECT * FROM invoices WHERE id=? AND company_id=?", (invoice_id, company_id))
        if not inv:
            raise LedgerError("Invoice not found")
        if inv["status"] == "void":
            raise LedgerError("Invoice is already void")
        if inv["paid"] or inv["credited"]:
            raise LedgerError("This invoice has payments or credits. Issue a credit note instead.")
        void_date = void_date or date.today().isoformat()
        if void_date < inv["issue_date"]:
            raise LedgerError("Void date can't be before the invoice date")
        original = self._one("SELECT id FROM transactions WHERE invoice_id=? AND source='invoice'", (invoice_id,))
        lines = [(l["account_id"], -l["amount"]) for l in
                 self._rows("SELECT account_id, amount FROM lines WHERE transaction_id=?", (original["id"],))]
        tid = self.post(company_id, void_date, f"Void {inv['number']}", lines, source="void", invoice_id=invoice_id)
        with self.db:
            self.db.execute("UPDATE invoices SET status='void' WHERE id=?", (invoice_id,))
            # Hours that were billed on this invoice become unbilled again
            self.db.execute("UPDATE time_entries SET invoice_id=NULL WHERE invoice_id=?", (invoice_id,))
        if inv["estimate_id"]:
            self._refresh_estimate(inv["estimate_id"])   # that part of the estimate can be billed again
        with self.db:
            for it in self._rows("""SELECT ii.* FROM invoice_items ii JOIN items i ON i.id=ii.item_id
                                     WHERE ii.invoice_id=? AND i.track_inventory=1""", (invoice_id,)):
                self._add_stock(company_id, it["item_id"], int(Decimal(it["quantity"])), it["unit_cost"],
                                void_date, "void", tid, inv["number"])
            self._log(company_id, "void", f"{inv['number']} voided on {void_date}")

    def _price_items(self, company_id, items, tax_rate="0", income_account_code="4100"):
        """Turn raw line items into priced rows. Shared by invoices and estimates.

        Returns (rows, credits, rate, subtotal, tax, total) where
          rows    = [(description, quantity, unit_price, amount, item_id), ...]
          credits = {income_account_id: cents}
        """
        if not items:
            raise LedgerError("Add at least one line item")
        rate = Decimal(str(tax_rate or "0"))
        if rate < 0 or rate > 100:
            raise LedgerError("Tax rate must be between 0 and 100")
        default_income = self.account_by_code(company_id, income_account_code)["id"]

        clean = []      # rows for invoice_items
        credits = {}    # income account id -> cents (one credit line per account)
        for it in items:
            item = None
            if it.get("item_id"):
                item = self._one("SELECT * FROM items WHERE id=? AND company_id=?",
                                 (int(it["item_id"]), company_id))
                if not item:
                    raise LedgerError("Product/service not found")
            qty = Decimal(str(it.get("quantity") or 1))
            if qty <= 0:
                raise LedgerError("Quantity must be positive")
            if it.get("unit_price") not in (None, ""):
                price = to_cents(it["unit_price"])
            elif item:
                price = item["price"]
            else:
                raise LedgerError("Each line needs a price")
            amount = int((qty * price).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            desc = (it.get("description") or "").strip() or (item and (item["description"] or item["name"])) or "Item"
            clean.append((desc, str(qty), price, amount, item and item["id"]))
            if item:
                account = item["income_account_id"]
            elif it.get("income_account_id"):        # a custom line can name its income account
                account = int(it["income_account_id"])
                if not self._one("SELECT id FROM accounts WHERE id=? AND company_id=? AND type='income'",
                                 (account, company_id)):
                    raise LedgerError("Income account not found")
            else:
                account = default_income
            credits[account] = credits.get(account, 0) + amount

        subtotal = sum(c[3] for c in clean)
        if subtotal <= 0:
            raise LedgerError("Total must be positive")
        tax = int((subtotal * rate / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return clean, credits, rate, subtotal, tax, subtotal + tax

    # ---------------------------------------------------------------- estimates
    def create_estimate(self, company_id, customer_id, issue_date, expiry_date, items, tax_rate="0"):
        if not self._one("SELECT id FROM customers WHERE id=? AND company_id=?", (customer_id, company_id)):
            raise LedgerError("Customer not found")
        date.fromisoformat(issue_date)
        _, _, rate, subtotal, tax, total = self._price_items(company_id, items, tax_rate)
        count = self._one("SELECT COUNT(*) AS n FROM estimates WHERE company_id=?", (company_id,))["n"]
        with self.db:
            eid = self.db.execute(
                """INSERT INTO estimates (company_id, customer_id, number, issue_date, expiry_date,
                                          tax_rate, subtotal, tax, total, items_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (company_id, customer_id, f"EST-{1001 + count}", issue_date, expiry_date,
                 str(rate), subtotal, tax, total, json.dumps(items))).lastrowid
            self._log(company_id, "estimate", f"EST-{1001 + count} for {fmt(total)}")
        return eid

    def list_estimates(self, company_id):
        rows = self._rows(
            """SELECT e.*, c.name AS customer_name, i.number AS invoice_number FROM estimates e
                 JOIN customers c ON c.id=e.customer_id
                 LEFT JOIN invoices i ON i.id=e.invoice_id
                WHERE e.company_id=? ORDER BY e.issue_date DESC, e.id DESC""", (company_id,))
        today = date.today().isoformat()
        for r in rows:
            r["items"] = json.loads(r.pop("items_json"))
            r["expired"] = r["status"] == "open" and r["expiry_date"] < today
            # Progress billing: how much of the estimate (before tax) is invoiced
            r["billed"] = self._one(
                """SELECT COALESCE(SUM(subtotal),0) AS s FROM invoices WHERE estimate_id=? AND status!='void'""",
                (r["id"],))["s"]
            r["invoices"] = [x["number"] for x in self._rows(
                "SELECT number FROM invoices WHERE estimate_id=? AND status!='void' ORDER BY id", (r["id"],))]
        return rows

    def set_estimate_status(self, company_id, estimate_id, status):
        if status not in ("open", "declined"):
            raise LedgerError("Status must be open or declined")
        with self.db:
            cur = self.db.execute(
                "UPDATE estimates SET status=? WHERE id=? AND company_id=? AND status NOT IN ('invoiced','partial')",
                (status, estimate_id, company_id))
        if cur.rowcount == 0:
            raise LedgerError("Estimate not found or already invoiced")

    def convert_estimate(self, company_id, estimate_id, issue_date, due_date):
        """Customer said yes: create a real invoice from the estimate's lines."""
        est = self._one("SELECT * FROM estimates WHERE id=? AND company_id=?", (estimate_id, company_id))
        if not est:
            raise LedgerError("Estimate not found")
        if est["status"] == "invoiced":
            raise LedgerError("This estimate was already turned into an invoice")
        if est["status"] == "partial":
            raise LedgerError("Part of this estimate is already invoiced. Use \"Invoice the rest\" instead.")
        items = json.loads(est["items_json"])
        inv = self.create_invoice(company_id, est["customer_id"], issue_date, due_date, items, tax_rate=est["tax_rate"])
        self._link_estimate(estimate_id, inv, list(range(len(items))))
        return inv

    # ---------------------------------------------------------- progress billing
    def _estimate_lines(self, company_id, estimate_id):
        """Each estimate line priced, with how much of it is billed so far.
        Returns (estimate_row, [{description, amount, billed, item_id, income_account_id}])."""
        est = self._one("SELECT * FROM estimates WHERE id=? AND company_id=?", (estimate_id, company_id))
        if not est:
            raise LedgerError("Estimate not found")
        items = json.loads(est["items_json"])
        priced, credits, *_ = self._price_items(company_id, items, est["tax_rate"])
        billed = {r["estimate_line"]: r["s"] for r in self._rows(
            """SELECT ii.estimate_line, SUM(ii.amount) AS s FROM invoice_items ii JOIN invoices i ON i.id=ii.invoice_id
                WHERE i.estimate_id=? AND i.status != 'void' GROUP BY ii.estimate_line""", (estimate_id,))}
        lines = []
        for n, (desc, qty, price, amount, item_id) in enumerate(priced):
            item = self._one("SELECT income_account_id, track_inventory FROM items WHERE id=?", (item_id,)) if item_id else None
            lines.append({"description": desc, "amount": amount, "billed": billed.get(n, 0), "item_id": item_id,
                          "stocked": bool(item and item["track_inventory"]),
                          "income_account_id": item["income_account_id"] if item else None})
        return est, lines

    def _link_estimate(self, estimate_id, invoice_id, line_numbers):
        """Remember which estimate line each new invoice line bills, then
        recompute the estimate's status from what's billed."""
        ids = [r["id"] for r in self._rows("SELECT id FROM invoice_items WHERE invoice_id=? ORDER BY id", (invoice_id,))]
        with self.db:
            self.db.execute("UPDATE invoices SET estimate_id=? WHERE id=?", (estimate_id, invoice_id))
            self.db.executemany("UPDATE invoice_items SET estimate_line=? WHERE id=?", list(zip(line_numbers, ids)))
        self._refresh_estimate(estimate_id)

    def _refresh_estimate(self, estimate_id):
        est = self._one("SELECT * FROM estimates WHERE id=?", (estimate_id,))
        _, lines = self._estimate_lines(est["company_id"], estimate_id)
        billed, total = sum(l["billed"] for l in lines), sum(l["amount"] for l in lines)
        last = self._one("SELECT id FROM invoices WHERE estimate_id=? AND status!='void' ORDER BY id DESC LIMIT 1",
                         (estimate_id,))
        status = "invoiced" if billed >= total else "partial" if billed else (
            "open" if est["status"] in ("invoiced", "partial") else est["status"])
        with self.db:
            self.db.execute("UPDATE estimates SET status=?, invoice_id=? WHERE id=?",
                            (status, last["id"] if last else None, estimate_id))

    def invoice_estimate_part(self, company_id, estimate_id, issue_date, due_date, percent=None):
        """Progress billing: invoice PART of an estimate now (a deposit, or a
        milestone), the rest later.

        percent=50  -> bill 50% of every line (of the full estimate amount)
        percent=None -> bill whatever is left, to the cent, so the invoices
                        always add up to exactly the estimate.
        Each invoice is normal income when it's sent (the work for that stage
        is done), so nothing special happens in the books.
        """
        est, lines = self._estimate_lines(company_id, estimate_id)
        if est["status"] in ("invoiced", "declined"):
            raise LedgerError(f"This estimate is {est['status']}")
        if any(l["stocked"] for l in lines):
            raise LedgerError("Estimates with stocked products can only be invoiced in full")
        if percent is not None:
            pct = Decimal(str(percent))
            if not 0 < pct < 100:
                raise LedgerError("Percent must be between 0 and 100 (use \"Invoice the rest\" for the remainder)")
        items, numbers = [], []
        for n, l in enumerate(lines):
            left = l["amount"] - l["billed"]
            part = left if percent is None else min(left, int((l["amount"] * pct / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
            if part <= 0:
                continue
            label = "remaining balance" if percent is None else f"{pct.normalize()}%"
            items.append({"description": f"{l['description']} ({label} of {est['number']})", "quantity": "1",
                          "unit_price": str(Decimal(part) / 100), "income_account_id": l["income_account_id"]})
            numbers.append(n)
        if not items:
            raise LedgerError("Nothing left to invoice on this estimate")
        inv = self.create_invoice(company_id, est["customer_id"], issue_date, due_date, items, tax_rate=est["tax_rate"])
        self._link_estimate(estimate_id, inv, numbers)
        return inv

    def pay_invoice(self, company_id, invoice_id, pay_date, deposit_account_id, amount=None):
        """Record a full or PARTIAL payment: Debit Checking, Credit Accounts Receivable.

        amount: cents; defaults to the whole remaining balance.
        """
        inv = self._one("SELECT * FROM invoices WHERE id=? AND company_id=?", (invoice_id, company_id))
        if not inv:
            raise LedgerError("Invoice not found")
        if inv["status"] == "void":
            raise LedgerError("This invoice was voided")
        due = inv["total"] - inv["paid"] - inv["credited"]
        if due <= 0:
            raise LedgerError("Invoice is already paid")
        amount = due if amount is None else amount
        if amount <= 0 or amount > due:
            raise LedgerError(f"Payment must be between 0.01 and {fmt(due)}")
        ar = self.account_by_code(company_id, "1200")["id"]
        self.post(company_id, pay_date, f"Payment for {inv['number']}",
                  [(deposit_account_id, amount), (ar, -amount)],
                  source="payment", invoice_id=invoice_id)
        paid = inv["paid"] + amount
        with self.db:
            self.db.execute("UPDATE invoices SET paid=?, status=? WHERE id=?",
                            (paid, "paid" if amount == due else "partial", invoice_id))

    # ------------------------------------------------------------- credit notes
    def _ensure_account(self, company_id, code, name, type_):
        """Get an account by code, creating it if this company doesn't have it yet
        (companies made by older versions won't)."""
        acct = self._one("SELECT * FROM accounts WHERE company_id=? AND code=?", (company_id, code))
        if acct:
            return acct["id"]
        return self.create_account(company_id, code, name, type_)

    def create_credit_note(self, company_id, invoice_id, credit_date, amount, reason=""):
        """Reduce what a customer owes on an invoice.

            Debit  Discounts & Returns   (an income account that holds NEGATIVE income)
            Credit Accounts Receivable   (the customer owes less)

        Using a separate "Discounts & Returns" account, instead of shrinking
        Sales directly, keeps your reports honest: you can see both what you
        billed and what you gave back.
        """
        inv = self._one("SELECT * FROM invoices WHERE id=? AND company_id=?", (invoice_id, company_id))
        if not inv:
            raise LedgerError("Invoice not found")
        if inv["status"] == "void":
            raise LedgerError("This invoice was voided")
        due = inv["total"] - inv["paid"] - inv["credited"]
        if amount <= 0 or amount > due:
            raise LedgerError(f"Credit must be between 0.01 and {fmt(due)} (the balance due)")
        date.fromisoformat(credit_date)
        returns = self._ensure_account(company_id, "4950", "Discounts & Returns", "income")
        ar = self.account_by_code(company_id, "1200")["id"]
        count = self._one("SELECT COUNT(*) AS n FROM credit_notes WHERE company_id=?", (company_id,))["n"]
        number = f"CN-{1001 + count}"
        self.post(company_id, credit_date, f"Credit note {number} on {inv['number']}",
                  [(returns, amount), (ar, -amount)], source="credit", invoice_id=invoice_id)
        with self.db:
            self.db.execute(
                "INSERT INTO credit_notes (company_id, invoice_id, number, date, amount, reason) VALUES (?,?,?,?,?,?)",
                (company_id, invoice_id, number, credit_date, amount, reason.strip()))
            self.db.execute("UPDATE invoices SET credited=credited+?, status=? WHERE id=?",
                            (amount, "paid" if amount == due else ("partial" if inv["paid"] else inv["status"]),
                             invoice_id))
        return number

    def list_credit_notes(self, company_id):
        return self._rows(
            """SELECT cn.*, i.number AS invoice_number, c.name AS customer_name FROM credit_notes cn
                 JOIN invoices i ON i.id=cn.invoice_id JOIN customers c ON c.id=i.customer_id
                WHERE cn.company_id=? ORDER BY cn.date DESC, cn.id DESC""", (company_id,))

    # ------------------------------------------------------- customer statement
    def customer_statement(self, company_id, customer_id, start, end):
        """Everything billed to, paid by, and credited to one customer, with a
        running balance - the page you send to remind someone what they owe."""
        cust = self._one("SELECT * FROM customers WHERE id=? AND company_id=?", (customer_id, company_id))
        if not cust:
            raise LedgerError("Customer not found")
        ar = self.account_by_code(company_id, "1200")["id"]
        # Every A/R movement for this customer's invoices (invoice, payment, credit)
        sql = """SELECT t.date, t.description, t.source, l.amount
                   FROM transactions t JOIN lines l ON l.transaction_id=t.id AND l.account_id=?
                   JOIN invoices i ON i.id=t.invoice_id
                  WHERE i.customer_id=? AND t.company_id=?"""
        opening = sum(r["amount"] for r in self._rows(sql + " AND t.date < ?", (ar, customer_id, company_id, start)))
        rows = self._rows(sql + " AND t.date BETWEEN ? AND ? ORDER BY t.date, t.id",
                          (ar, customer_id, company_id, start, end))
        running = opening
        for r in rows:
            running += r["amount"]
            r["charge"] = r["amount"] if r["amount"] > 0 else 0
            r["payment"] = -r["amount"] if r["amount"] < 0 else 0
            r["balance"] = running
        open_invoices = [i for i in self.list_invoices(company_id)
                         if i["customer_id"] == customer_id and i["balance_due"] > 0]
        return {"customer": cust, "company": self._one("SELECT * FROM companies WHERE id=?", (company_id,)),
                "start": start, "end": end, "opening_balance": opening, "rows": rows,
                "closing_balance": running, "open_invoices": open_invoices}

    def list_invoices(self, company_id):
        invs = self._rows(
            """SELECT i.*, c.name AS customer_name, c.email AS customer_email FROM invoices i
                 JOIN customers c ON c.id=i.customer_id
                WHERE i.company_id=? ORDER BY i.issue_date DESC, i.id DESC""", (company_id,))
        today = date.today().isoformat()
        for inv in invs:
            # A voided invoice is owed by nobody
            inv["balance_due"] = 0 if inv["status"] == "void" else inv["total"] - inv["paid"] - inv["credited"]
            inv["overdue"] = inv["balance_due"] > 0 and inv["due_date"] < today
            inv["items"] = self._rows("SELECT * FROM invoice_items WHERE invoice_id=?", (inv["id"],))
        return invs

    def get_invoice(self, company_id, invoice_id):
        """One invoice with its customer and company details (for printing)."""
        inv = next((i for i in self.list_invoices(company_id) if i["id"] == invoice_id), None)
        if not inv:
            raise LedgerError("Invoice not found")
        inv["customer"] = self._one("SELECT * FROM customers WHERE id=?", (inv["customer_id"],))
        inv["company"] = self._one("SELECT * FROM companies WHERE id=?", (company_id,))
        return inv

    # ----------------------------------------------------------- vendors & bills
    def create_vendor(self, company_id, name, email="", is_1099=False):
        """is_1099: a US independent contractor you may need to file a 1099-NEC for."""
        if not name.strip():
            raise LedgerError("Vendor name is required")
        with self.db:
            return self.db.execute(
                "INSERT INTO vendors (company_id, name, email, is_1099) VALUES (?,?,?,?)",
                (company_id, name.strip(), email.strip(), int(bool(is_1099)))).lastrowid

    def set_vendor_1099(self, company_id, vendor_id, is_1099):
        with self.db:
            self.db.execute("UPDATE vendors SET is_1099=? WHERE id=? AND company_id=?",
                            (int(bool(is_1099)), vendor_id, company_id))

    def contractor_1099_report(self, company_id, year, threshold=60_000):
        """Payments to 1099 vendors in a calendar year (cash basis, from bill
        payments). Vendors paid at least the threshold ($600 by default) are
        flagged. This is a helper for your accountant, not tax advice: rules
        such as card payments being excluded are noted in the UI."""
        rows = self._rows(
            """SELECT v.id, v.name, v.email, COALESCE(SUM(l.amount), 0) AS paid
                 FROM vendors v
                 LEFT JOIN bills b ON b.vendor_id = v.id
                 LEFT JOIN transactions t ON t.bill_id = b.id AND t.source = 'bill-payment'
                                         AND t.date BETWEEN ? AND ?
                 LEFT JOIN lines l ON l.transaction_id = t.id AND l.amount > 0
                WHERE v.company_id=? AND v.is_1099=1
                GROUP BY v.id ORDER BY paid DESC""",
            (f"{year}-01-01", f"{year}-12-31", company_id))
        for r in rows:
            r["needs_1099"] = r["paid"] >= threshold
        return {"year": year, "threshold": threshold, "rows": rows,
                "total": sum(r["paid"] for r in rows)}

    def list_vendors(self, company_id):
        """Vendors with how much you currently owe them."""
        return self._rows(
            """SELECT v.*, COALESCE(SUM(CASE WHEN b.status!='paid' THEN b.total - b.paid END), 0) AS balance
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
        date.fromisoformat(bill_date)
        self._check_open(company_id, bill_date)    # check BEFORE saving anything
        ap = self.account_by_code(company_id, "2100")["id"]
        with self.db:
            bill_id = self.db.execute(
                """INSERT INTO bills (company_id, vendor_id, reference, bill_date, due_date, account_id, total)
                   VALUES (?,?,?,?,?,?,?)""",
                (company_id, vendor_id, reference.strip() or "-", bill_date, due_date,
                 expense_account_id, amount_cents)).lastrowid
        self.post(company_id, bill_date, f"Bill {reference}",
                  [(expense_account_id, amount_cents), (ap, -amount_cents)], source="bill", bill_id=bill_id)
        return bill_id

    def pay_bill(self, company_id, bill_id, pay_date, from_account_id, amount=None):
        """Pay all or PART of a bill: Debit Accounts Payable, Credit Checking (or card)."""
        bill = self._one("SELECT * FROM bills WHERE id=? AND company_id=?", (bill_id, company_id))
        if not bill:
            raise LedgerError("Bill not found")
        due = bill["total"] - bill["paid"]
        if due <= 0:
            raise LedgerError("Bill is already paid")
        amount = due if amount is None else amount
        if amount <= 0 or amount > due:
            raise LedgerError(f"Payment must be between 0.01 and {fmt(due)}")
        ap = self.account_by_code(company_id, "2100")["id"]
        self.post(company_id, pay_date, f"Payment for bill {bill['reference']}",
                  [(ap, amount), (from_account_id, -amount)], source="bill-payment", bill_id=bill_id)
        paid = bill["paid"] + amount
        with self.db:
            self.db.execute("UPDATE bills SET paid=?, status=? WHERE id=?",
                            (paid, "paid" if paid == bill["total"] else "partial", bill_id))

    def list_bills(self, company_id):
        bills = self._rows(
            """SELECT b.*, v.name AS vendor_name, a.name AS account_name FROM bills b
                 JOIN vendors v ON v.id=b.vendor_id JOIN accounts a ON a.id=b.account_id
                WHERE b.company_id=? ORDER BY b.bill_date DESC, b.id DESC""", (company_id,))
        today = date.today().isoformat()
        for b in bills:
            b["balance_due"] = b["total"] - b["paid"]
            b["overdue"] = b["balance_due"] > 0 and b["due_date"] < today
        return bills

    # ----------------------------------------------------------- reconciliation
    def _natural(self, account_type, raw):
        return -raw if account_type in CREDIT_NORMAL else raw

    def reconcile_start(self, company_id, account_id, statement_date):
        """Everything needed to reconcile one bank/card account.

        Reconciling = proving your books match the bank statement. You tick the
        transactions that appear on the statement; when
            (balance at last reconciliation) + (ticked items) == statement balance
        the books and the bank agree.
        """
        acct = self._one("SELECT * FROM accounts WHERE id=? AND company_id=?", (account_id, company_id))
        if not acct or acct["type"] not in ("asset", "liability"):
            raise LedgerError("Pick a bank or credit card account")
        begin = self._one(
            "SELECT COALESCE(SUM(amount),0) AS s FROM lines WHERE account_id=? AND reconciliation_id IS NOT NULL",
            (account_id,))["s"]
        lines = self._rows(
            """SELECT l.id, l.amount, t.date, t.description FROM lines l
                 JOIN transactions t ON t.id=l.transaction_id
                WHERE l.account_id=? AND l.reconciliation_id IS NULL AND t.date <= ?
                ORDER BY t.date, l.id""", (account_id, statement_date))
        for l in lines:
            l["amount"] = self._natural(acct["type"], l["amount"])
        return {"account": acct, "beginning_balance": self._natural(acct["type"], begin), "lines": lines}

    def reconcile_finish(self, company_id, account_id, statement_date, statement_balance, line_ids):
        """Mark the ticked lines as cleared, but only if everything adds up exactly."""
        info = self.reconcile_start(company_id, account_id, statement_date)
        available = {l["id"]: l["amount"] for l in info["lines"]}
        line_ids = [int(i) for i in line_ids]
        if any(i not in available for i in line_ids):
            raise LedgerError("Some selected lines aren't available to reconcile")
        cleared = info["beginning_balance"] + sum(available[i] for i in line_ids)
        if cleared != statement_balance:
            raise LedgerError(f"Off by {fmt(statement_balance - cleared)}: keep checking items")
        with self.db:
            rid = self.db.execute(
                """INSERT INTO reconciliations (company_id, account_id, statement_date, statement_balance)
                   VALUES (?,?,?,?)""", (company_id, account_id, statement_date, statement_balance)).lastrowid
            self.db.executemany("UPDATE lines SET reconciliation_id=? WHERE id=?",
                                [(rid, i) for i in line_ids])
            self._log(company_id, "reconcile", f"{info['account']['name']} through {statement_date}: "
                      f"{len(line_ids)} items, balance {fmt(statement_balance)}")
        return rid

    def list_reconciliations(self, company_id):
        return self._rows(
            """SELECT r.*, a.name AS account_name,
                      (SELECT COUNT(*) FROM lines l WHERE l.reconciliation_id=r.id) AS items
                 FROM reconciliations r JOIN accounts a ON a.id=r.account_id
                WHERE r.company_id=? ORDER BY r.statement_date DESC, r.id DESC""", (company_id,))

    # ---------------------------------------------------------------- recurring
    def create_recurring(self, company_id, kind, name, frequency, start_date, template, end_date=None):
        """Schedule something to repeat.

        kind='transaction' template: {description, amount (cents), bank_account_id, category_account_id}
        kind='invoice'     template: {customer_id, items, tax_rate, due_days}
        """
        if kind not in ("transaction", "invoice"):
            raise LedgerError("kind must be transaction or invoice")
        if frequency not in ("weekly", "monthly", "quarterly", "yearly"):
            raise LedgerError("Unknown frequency")
        if not name.strip():
            raise LedgerError("Name is required")
        date.fromisoformat(start_date)
        if end_date:
            date.fromisoformat(end_date)
        # Validate now, so mistakes show up immediately rather than on the next run
        if kind == "transaction":
            if not template.get("amount"):
                raise LedgerError("Amount is required")
            self._check_account(company_id, int(template["bank_account_id"]))
            self._check_account(company_id, int(template["category_account_id"]))
        else:
            if not self._one("SELECT id FROM customers WHERE id=? AND company_id=?",
                             (int(template["customer_id"]), company_id)):
                raise LedgerError("Customer not found")
            self._price_items(company_id, template.get("items"), template.get("tax_rate", "0"))
        with self.db:
            return self.db.execute(
                """INSERT INTO recurring (company_id, kind, name, frequency, start_date, end_date, next_date, template)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (company_id, kind, name.strip(), frequency, start_date, end_date or None,
                 start_date, json.dumps(template))).lastrowid

    def list_recurring(self, company_id):
        rows = self._rows("SELECT * FROM recurring WHERE company_id=? ORDER BY active DESC, next_date",
                          (company_id,))
        for r in rows:
            r["template"] = json.loads(r["template"])
        return rows

    def set_recurring_active(self, company_id, rec_id, active):
        with self.db:
            self.db.execute("UPDATE recurring SET active=?, last_error=NULL WHERE id=? AND company_id=?",
                            (int(bool(active)), rec_id, company_id))

    def delete_recurring(self, company_id, rec_id):
        with self.db:
            self.db.execute("DELETE FROM recurring WHERE id=? AND company_id=?", (rec_id, company_id))

    def run_recurring(self, company_id, up_to=None, max_per_schedule=120):
        """Create everything that has come due (including missed ones if the
        app wasn't opened for a while). Safe to call as often as you like."""
        up_to = up_to or date.today().isoformat()
        created = 0
        for r in self.list_recurring(company_id):
            if not r["active"]:
                continue
            t, runs, nxt = r["template"], r["runs_done"], r["next_date"]
            error = None
            for _ in range(max_per_schedule):
                if nxt > up_to or (r["end_date"] and nxt > r["end_date"]):
                    break
                try:
                    if r["kind"] == "transaction":
                        self.simple_entry(company_id, nxt, t["description"], int(t["amount"]),
                                          int(t["bank_account_id"]), int(t["category_account_id"]),
                                          source="manual")
                    else:
                        due = (date.fromisoformat(nxt) + timedelta(days=int(t.get("due_days", 30)))).isoformat()
                        self.create_invoice(company_id, int(t["customer_id"]), nxt, due,
                                            t["items"], tax_rate=t.get("tax_rate", "0"))
                except (LedgerError, ValueError) as exc:
                    error = str(exc)    # pause the schedule and show why
                    break
                runs += 1
                created += 1
                nxt = nth_occurrence(r["start_date"], r["frequency"], runs)
            finished = bool(r["end_date"] and nxt > r["end_date"])
            with self.db:
                self.db.execute(
                    "UPDATE recurring SET runs_done=?, next_date=?, active=?, last_error=? WHERE id=?",
                    (runs, nxt, int(not (error or finished)), error, r["id"]))
        return created

    # ------------------------------------------------------------------ budgets
    def set_budget(self, company_id, account_id, monthly_cents):
        """Set (or clear, with 0) the monthly budget for an income/expense account."""
        acct = self._one("SELECT * FROM accounts WHERE id=? AND company_id=?", (account_id, company_id))
        if not acct or acct["type"] not in ("income", "expense"):
            raise LedgerError("Budgets are for income and expense accounts")
        if monthly_cents < 0:
            raise LedgerError("Budget can't be negative")
        with self.db:
            if monthly_cents == 0:
                self.db.execute("DELETE FROM budgets WHERE company_id=? AND account_id=?", (company_id, account_id))
            else:
                self.db.execute(
                    """INSERT INTO budgets (company_id, account_id, monthly) VALUES (?,?,?)
                       ON CONFLICT (company_id, account_id) DO UPDATE SET monthly=excluded.monthly""",
                    (company_id, account_id, monthly_cents))

    def budget_vs_actual(self, company_id, start, end):
        """Budget for the period = monthly budget x number of months touched."""
        s, e = date.fromisoformat(start), date.fromisoformat(end)
        months = (e.year - s.year) * 12 + e.month - s.month + 1
        budgets = {b["account_id"]: b["monthly"] for b in
                   self._rows("SELECT * FROM budgets WHERE company_id=?", (company_id,))}
        rows = []
        for r in self._balances(company_id, start, end):
            if r["type"] not in ("income", "expense") or (r["id"] not in budgets and not r["balance"]):
                continue
            budget = budgets.get(r["id"], 0) * months
            diff = r["balance"] - budget
            # "Good" means earning MORE than planned, or spending LESS
            good = diff >= 0 if r["type"] == "income" else diff <= 0
            rows.append({"account_id": r["id"], "code": r["code"], "name": r["name"], "type": r["type"],
                         "monthly": budgets.get(r["id"], 0), "budget": budget, "actual": r["balance"],
                         "difference": diff, "on_track": good,
                         "percent": round(r["balance"] * 100 / budget) if budget else None})
        return {"start": start, "end": end, "months": months, "rows": rows}

    # ---------------------------------------------------------------- sales tax
    def sales_tax_summary(self, company_id, start, end):
        """Tax you collected on invoices vs. tax you paid to the government."""
        tax_acct = self.account_by_code(company_id, "2200")["id"]
        def total(where):
            return self._one(
                f"""SELECT COALESCE(SUM(l.amount),0) AS s FROM lines l JOIN transactions t ON t.id=l.transaction_id
                     WHERE l.account_id=? AND {where}""", (tax_acct, start, end))["s"]
        # Invoices add tax and voids take it back: both count as "collected".
        # Anything else that touches the account is a payment to the government.
        collected = -total("t.source IN ('invoice','void') AND t.date BETWEEN ? AND ?")
        paid = total("t.source NOT IN ('invoice','void') AND t.date BETWEEN ? AND ?")
        owed_now = -self._one("SELECT COALESCE(SUM(amount),0) AS s FROM lines WHERE account_id=?", (tax_acct,))["s"]
        return {"start": start, "end": end, "collected": collected, "paid": paid,
                "net_for_period": collected - paid, "balance_owed": owed_now}

    def pay_sales_tax(self, company_id, pay_date, amount, from_account_id):
        """Send collected tax to the government: Debit Sales Tax Payable, Credit bank."""
        if amount <= 0:
            raise LedgerError("Amount must be positive")
        owed = self.sales_tax_summary(company_id, pay_date, pay_date)["balance_owed"]
        if amount > owed:
            raise LedgerError(f"You only owe {fmt(owed)} in sales tax")
        tax_acct = self.account_by_code(company_id, "2200")["id"]
        return self.post(company_id, pay_date, "Sales tax payment",
                         [(tax_acct, amount), (from_account_id, -amount)], source="manual")

    # ---------------------------------------------------------------- cash flow
    def cash_flow(self, company_id, start, end):
        """Where cash came from and went to (direct method).

        Cash accounts = asset accounts numbered below 1200 (Checking, Savings...).
        For every transaction that touches cash, each NON-cash line shows what
        the cash was for: since entries balance, cash moved = -(that line).
        Moving money between two cash accounts nets to zero and isn't shown.
        """
        cash_ids = {a["id"] for a in self.list_accounts(company_id) if a["type"] == "asset" and a["code"] < "1200"}
        if not cash_ids:
            raise LedgerError("No cash accounts found")
        marks = ",".join("?" * len(cash_ids))
        rows = self._rows(
            f"""SELECT a.id, a.code, a.name, a.type, -SUM(l.amount) AS cash
                  FROM lines l
                  JOIN transactions t ON t.id = l.transaction_id
                  JOIN accounts a ON a.id = l.account_id
                 WHERE t.company_id=? AND t.date BETWEEN ? AND ?
                   AND l.account_id NOT IN ({marks})
                   AND l.transaction_id IN (SELECT transaction_id FROM lines WHERE account_id IN ({marks}))
                 GROUP BY a.id HAVING cash != 0 ORDER BY a.code""",
            [company_id, start, end, *cash_ids, *cash_ids])

        def section(r):
            # Receivables, inventory, card, payables and sales tax are part of
            # running the business day to day, so they count as operating too.
            if r["type"] in ("income", "expense") or r["code"] in ("1200", "1300", "2000", "2100", "2200"):
                return "operating"      # day-to-day business
            if r["type"] == "asset":
                return "investing"      # equipment and other long-term things
            return "financing"          # owner money, loans

        out = {k: [] for k in ("operating", "investing", "financing")}
        for r in rows:
            out[section(r)].append(r)

        def cash_on(day):
            return self._one(
                f"""SELECT COALESCE(SUM(l.amount),0) AS s FROM lines l JOIN transactions t ON t.id=l.transaction_id
                     WHERE l.account_id IN ({marks}) AND t.date <= ?""", [*cash_ids, day])["s"]

        opening = cash_on((date.fromisoformat(start) - timedelta(days=1)).isoformat())
        closing = cash_on(end)
        totals = {k: sum(r["cash"] for r in v) for k, v in out.items()}
        net = sum(totals.values())
        return {"start": start, "end": end, **out, "totals": totals, "net_change": net,
                "opening_cash": opening, "closing_cash": closing, "balanced": opening + net == closing}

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

    def aging(self, company_id, kind, as_of=None):
        """How long unpaid invoices (kind='receivable') or bills (kind='payable')
        have been overdue, grouped per customer/vendor into the usual buckets."""
        as_of = date.fromisoformat(as_of or date.today().isoformat())
        if kind == "receivable":
            docs, who = self.list_invoices(company_id), "customer_name"
        elif kind == "payable":
            docs, who = self.list_bills(company_id), "vendor_name"
        else:
            raise LedgerError("kind must be 'receivable' or 'payable'")
        buckets = ["current", "1-30", "31-60", "61-90", "90+"]
        people = {}
        for d in docs:
            if d["balance_due"] <= 0:
                continue
            late = (as_of - date.fromisoformat(d["due_date"])).days
            b = ("current" if late <= 0 else "1-30" if late <= 30 else
                 "31-60" if late <= 60 else "61-90" if late <= 90 else "90+")
            row = people.setdefault(d[who], {"name": d[who], **{k: 0 for k in buckets}, "total": 0})
            row[b] += d["balance_due"]
            row["total"] += d["balance_due"]
        rows = sorted(people.values(), key=lambda r: -r["total"])
        totals = {k: sum(r[k] for r in rows) for k in buckets + ["total"]}
        return {"kind": kind, "as_of": as_of.isoformat(), "buckets": buckets, "rows": rows, "totals": totals}

    def account_register(self, company_id, account_id, start=None, end=None):
        """Every line in one account, oldest first, with a running balance
        (like the register in a checkbook)."""
        acct = self._one("SELECT * FROM accounts WHERE id=? AND company_id=?", (account_id, company_id))
        if not acct:
            raise LedgerError("Account not found")
        start, end = start or "0000-01-01", end or "9999-12-31"
        opening = self._one(
            """SELECT COALESCE(SUM(l.amount),0) AS s FROM lines l JOIN transactions t ON t.id=l.transaction_id
                WHERE l.account_id=? AND t.date < ?""", (account_id, start))["s"]
        rows = self._rows(
            """SELECT t.id AS transaction_id, t.date, t.description, l.amount, l.reconciliation_id
                 FROM lines l JOIN transactions t ON t.id=l.transaction_id
                WHERE l.account_id=? AND t.date BETWEEN ? AND ?
                ORDER BY t.date, t.id""", (account_id, start, end))
        running = self._natural(acct["type"], opening)
        for r in rows:
            r["amount"] = self._natural(acct["type"], r["amount"])
            running += r["amount"]
            r["balance"] = running
        return {"account": acct, "opening_balance": self._natural(acct["type"], opening),
                "rows": rows, "closing_balance": running}

    # ---------------------------------------------------------------- inventory
    def _inventory_account(self, company_id):
        return self._ensure_account(company_id, "1300", "Inventory", "asset")

    def _tracked_item(self, company_id, item_id):
        item = self._one("SELECT * FROM items WHERE id=? AND company_id=?", (item_id, company_id))
        if not item:
            raise LedgerError("Product not found")
        if not item["track_inventory"]:
            raise LedgerError(f"{item['name']} doesn't track inventory")
        return item

    def _add_stock(self, company_id, item_id, qty, unit_cost, when, kind, tid, note):
        """Put units on the shelf and update the average cost.
        Call inside `with self.db:`.

        Moving average: if you have 10 mugs at $4 and buy 10 more at $6, each
        mug now costs (10*4 + 10*6) / 20 = $5. Sales then use $5 per mug."""
        item = self._one("SELECT qty_on_hand, avg_cost FROM items WHERE id=?", (item_id,))
        old_qty = max(item["qty_on_hand"], 0)
        new_qty = old_qty + qty
        avg = round((old_qty * item["avg_cost"] + qty * unit_cost) / new_qty) if new_qty else unit_cost
        self.db.execute("UPDATE items SET qty_on_hand = qty_on_hand + ?, avg_cost=? WHERE id=?", (qty, avg, item_id))
        self.db.execute(
            """INSERT INTO inventory_moves (company_id, item_id, date, kind, quantity, unit_cost, transaction_id, note)
               VALUES (?,?,?,?,?,?,?,?)""", (company_id, item_id, when, kind, qty, unit_cost, tid, note))

    def receive_inventory(self, company_id, item_id, recv_date, quantity, unit_cost, pay_account_id, note=""):
        """Buy stock (or record what you already have when you start).

            Debit  Inventory                 (an asset: goods on your shelf)
            Credit Checking / Credit Card /  (how you paid; use Owner's Equity
                   Accounts Payable           for stock you already owned)
        The goods only become an expense (COGS) when you sell them.
        """
        item = self._tracked_item(company_id, item_id)
        quantity = int(quantity)
        if quantity <= 0:
            raise LedgerError("Quantity must be a positive whole number")
        if unit_cost <= 0:
            raise LedgerError("Cost per unit must be positive")
        tid = self.post(company_id, recv_date, f"Stock received: {quantity} x {item['name']}",
                        [(self._inventory_account(company_id), quantity * unit_cost),
                         (pay_account_id, -quantity * unit_cost)], source="inventory")
        with self.db:
            self._add_stock(company_id, item_id, quantity, unit_cost, recv_date, "purchase", tid, note.strip())
        return tid

    def adjust_inventory(self, company_id, item_id, adj_date, counted, note=""):
        """After counting the shelf: set stock to what's really there.
        Missing units (breakage, theft) are written off at average cost:
            Debit Inventory Shrinkage (expense), Credit Inventory."""
        item = self._tracked_item(company_id, item_id)
        counted = int(counted)
        if counted < 0:
            raise LedgerError("Count can't be negative")
        diff = counted - item["qty_on_hand"]
        if diff == 0:
            raise LedgerError(f"Stock is already {counted}")
        value = diff * item["avg_cost"]
        tid = None
        if value:
            shrink = self._ensure_account(company_id, "5010", "Inventory Shrinkage", "expense")
            tid = self.post(company_id, adj_date, f"Stock count: {item['name']} {diff:+d}",
                            [(self._inventory_account(company_id), value), (shrink, -value)], source="inventory")
        else:
            date.fromisoformat(adj_date)
            self._check_open(company_id, adj_date)
        with self.db:
            self.db.execute("UPDATE items SET qty_on_hand=? WHERE id=?", (counted, item_id))
            self.db.execute(
                """INSERT INTO inventory_moves (company_id, item_id, date, kind, quantity, unit_cost, transaction_id, note)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (company_id, item_id, adj_date, "adjust", diff, item["avg_cost"], tid, note.strip()))
        return tid

    def set_reorder_point(self, company_id, item_id, reorder_point):
        self._tracked_item(company_id, item_id)
        if int(reorder_point) < 0:
            raise LedgerError("Reorder point can't be negative")
        with self.db:
            self.db.execute("UPDATE items SET reorder_point=? WHERE id=?", (int(reorder_point), item_id))

    def inventory_report(self, company_id):
        """Stock on hand and what it's worth. The total should equal the
        Inventory account on the balance sheet (`ties` checks that)."""
        rows = self._rows("SELECT * FROM items WHERE company_id=? AND track_inventory=1 ORDER BY name", (company_id,))
        for r in rows:
            r["value"] = r["qty_on_hand"] * r["avg_cost"]
            r["low"] = r["qty_on_hand"] <= r["reorder_point"]
        acct = self._one("SELECT id FROM accounts WHERE company_id=? AND code='1300'", (company_id,))
        book = self._one("SELECT COALESCE(SUM(amount),0) AS s FROM lines WHERE account_id=?",
                         (acct["id"],))["s"] if acct else 0
        total = sum(r["value"] for r in rows)
        # Average costs are rounded to the cent, so allow a few cents of drift
        return {"rows": rows, "total_value": total, "book_value": book, "ties": abs(total - book) <= len(rows) * 50}

    def item_history(self, company_id, item_id):
        self._tracked_item(company_id, item_id)
        return self._rows("SELECT * FROM inventory_moves WHERE company_id=? AND item_id=? ORDER BY date DESC, id DESC",
                          (company_id, item_id))

    # ------------------------------------------------------------------ mileage
    def add_trip(self, company_id, trip_date, miles, purpose, start_place="", end_place="", round_trip=False):
        date.fromisoformat(trip_date)
        try:
            m = Decimal(str(miles))
        except InvalidOperation:
            raise LedgerError("Miles must be a number")
        if m <= 0 or m > 5000:
            raise LedgerError("Miles must be between 0 and 5,000")
        if round_trip:
            m *= 2
        if not purpose.strip():
            raise LedgerError("Write the business purpose (the IRS asks for it)")
        with self.db:
            return self.db.execute(
                "INSERT INTO trips (company_id, date, purpose, start_place, end_place, miles) VALUES (?,?,?,?,?,?)",
                (company_id, trip_date, purpose.strip(), start_place.strip(), end_place.strip(), str(m))).lastrowid

    def delete_trip(self, company_id, trip_id):
        with self.db:
            if not self.db.execute("DELETE FROM trips WHERE id=? AND company_id=?", (trip_id, company_id)).rowcount:
                raise LedgerError("Trip not found")

    def set_mileage_rate(self, company_id, cents):
        if not 0 < cents <= 500:
            raise LedgerError("Rate must be between $0.01 and $5.00 a mile")
        with self.db:
            self.db.execute("UPDATE companies SET mileage_rate=? WHERE id=?", (cents, company_id))

    def mileage_summary(self, company_id, year):
        """Trips for one year, miles per month, and the standard-mileage deduction."""
        rate = self._one("SELECT mileage_rate FROM companies WHERE id=?", (company_id,))["mileage_rate"]
        trips = self._rows("SELECT * FROM trips WHERE company_id=? AND date BETWEEN ? AND ? ORDER BY date DESC, id DESC",
                           (company_id, f"{year}-01-01", f"{year}-12-31"))
        months = [Decimal(0)] * 12
        for t in trips:
            months[int(t["date"][5:7]) - 1] += Decimal(t["miles"])
        total = sum(months)
        deduction = int((total * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return {"year": year, "rate": rate, "trips": trips, "months": [str(m) for m in months],
                "total_miles": str(total), "deduction": deduction}

    # ------------------------------------------------------------------- search
    def search(self, company_id, q, limit=8):
        """Find customers, vendors, invoices, bills, products, accounts and
        transactions whose text contains q (for the Ctrl+K search box)."""
        q = (q or "").strip()
        if len(q) < 2:
            return []
        # % and _ are wildcards in LIKE; escape them so they match literally
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        esc = "ESCAPE '\\'"
        out = []
        def add(kind, sql, label, sub):
            for r in self._rows(sql + f" LIMIT {limit}", (company_id, like, like)):
                out.append({"kind": kind, "id": r["id"], "label": label(r), "sub": sub(r)})
        add("customer", f"SELECT * FROM customers WHERE company_id=? AND (name LIKE ? {esc} OR email LIKE ? {esc})",
            lambda r: r["name"], lambda r: r["email"] or "Customer")
        add("vendor", f"SELECT * FROM vendors WHERE company_id=? AND (name LIKE ? {esc} OR email LIKE ? {esc})",
            lambda r: r["name"], lambda r: r["email"] or "Vendor")
        add("invoice", f"""SELECT i.*, c.name AS cname FROM invoices i JOIN customers c ON c.id=i.customer_id
                           WHERE i.company_id=? AND (i.number LIKE ? {esc} OR c.name LIKE ? {esc})
                           ORDER BY i.issue_date DESC""",
            lambda r: f"{r['number']} · {r['cname']}", lambda r: f"${fmt(r['total'])} · {r['status']}")
        add("bill", f"""SELECT b.*, v.name AS vname FROM bills b JOIN vendors v ON v.id=b.vendor_id
                        WHERE b.company_id=? AND (b.reference LIKE ? {esc} OR v.name LIKE ? {esc})
                        ORDER BY b.bill_date DESC""",
            lambda r: f"Bill {r['reference'] or ''} · {r['vname']}", lambda r: f"${fmt(r['total'])} · {r['status']}")
        add("item", f"SELECT * FROM items WHERE company_id=? AND (name LIKE ? {esc} OR description LIKE ? {esc})",
            lambda r: r["name"], lambda r: f"${fmt(r['price'])}" + (f" · {r['qty_on_hand']} in stock" if r["track_inventory"] else ""))
        add("account", f"SELECT * FROM accounts WHERE company_id=? AND (name LIKE ? {esc} OR code LIKE ? {esc}) ORDER BY code",
            lambda r: f"{r['code']} · {r['name']}", lambda r: r["type"].title() + " account")
        add("transaction", f"""SELECT * FROM transactions WHERE company_id=? AND (description LIKE ? {esc} OR date LIKE ? {esc})
                               ORDER BY date DESC, id DESC""",
            lambda r: r["description"], lambda r: r["date"])
        return out

    # ------------------------------------------------------- invoice share links
    def share_invoice(self, company_id, invoice_id):
        """Give an invoice a secret link the customer can open without logging
        in. The token is 32 random characters (about 192 bits), so it can't be
        guessed; sharing again returns the same link."""
        inv = self._one("SELECT * FROM invoices WHERE id=? AND company_id=?", (invoice_id, company_id))
        if not inv:
            raise LedgerError("Invoice not found")
        if inv["share_token"]:
            return inv["share_token"]
        token = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("UPDATE invoices SET share_token=? WHERE id=?", (token, invoice_id))
            self._log(company_id, "share", f"{inv['number']} link created")
        return token

    def unshare_invoice(self, company_id, invoice_id):
        """Turn the link off: the old URL stops working immediately."""
        with self.db:
            if not self.db.execute("UPDATE invoices SET share_token=NULL WHERE id=? AND company_id=?",
                                   (invoice_id, company_id)).rowcount:
                raise LedgerError("Invoice not found")

    def invoice_by_token(self, token):
        """The invoice for a share link, or None. Short or empty tokens never match."""
        if not token or len(token) < 20:
            return None
        row = self._one("SELECT id, company_id FROM invoices WHERE share_token=?", (token,))
        return self.get_invoice(row["company_id"], row["id"]) if row else None

    # ----------------------------------------------------------- payment habits
    def payment_habits(self, company_id):
        """How quickly each customer really pays: {customer_id: {...}}.
        Uses invoices that are fully paid; 'late' = days after the due date."""
        rows = self._rows(
            """SELECT i.customer_id, c.name, i.issue_date, i.due_date,
                      (SELECT MAX(t.date) FROM transactions t
                        WHERE t.invoice_id=i.id AND t.source='payment') AS paid_on
                 FROM invoices i JOIN customers c ON c.id=i.customer_id
                WHERE i.company_id=? AND i.status='paid' AND i.paid > 0""", (company_id,))
        habits = {}
        for r in rows:
            if not r["paid_on"]:
                continue
            h = habits.setdefault(r["customer_id"], {"name": r["name"], "invoices": 0, "days_to_pay": 0, "days_late": 0})
            h["invoices"] += 1
            h["days_to_pay"] += (date.fromisoformat(r["paid_on"]) - date.fromisoformat(r["issue_date"])).days
            h["days_late"] += (date.fromisoformat(r["paid_on"]) - date.fromisoformat(r["due_date"])).days
        for h in habits.values():
            h["days_to_pay"] = round(h["days_to_pay"] / h["invoices"])
            h["days_late"] = round(h["days_late"] / h["invoices"])
        return habits

    # ------------------------------------------------------------ cash forecast
    def _cash_ids(self, company_id):
        return {a["id"] for a in self.list_accounts(company_id) if a["type"] == "asset" and a["code"] < "1200"}

    def cash_forecast(self, company_id, days=90, today=None):
        """Project the bank balance day by day for the next `days` days.

        Starts from today's cash, then adds what we already KNOW is coming:
          + open invoices, on the day each customer usually pays (their due date
            plus how late they normally are; overdue ones within a week)
          - unpaid bills, on their due dates
          +/- recurring transactions and invoices that will be created
        It can't know about sales you haven't made yet, so treat it as the
        "if nothing new happens" line.
        """
        today = date.fromisoformat(today) if today else date.today()
        end = today + timedelta(days=days)
        cash_ids = self._cash_ids(company_id)
        marks = ",".join("?" * len(cash_ids)) or "NULL"
        start_cash = self._one(f"SELECT COALESCE(SUM(amount),0) AS s FROM lines WHERE account_id IN ({marks})",
                               list(cash_ids))["s"]
        habits = self.payment_habits(company_id)
        events = []

        def add(when, amount, label, kind):
            when = max(when, today + timedelta(days=1)) if when <= today else when
            if when <= end and amount:
                events.append({"date": when.isoformat(), "amount": amount, "label": label, "kind": kind})

        for inv in self.list_invoices(company_id):
            if inv["balance_due"] <= 0:
                continue
            late = max(habits.get(inv["customer_id"], {}).get("days_late", 0), 0)
            expected = date.fromisoformat(inv["due_date"]) + timedelta(days=late)
            if expected <= today:                       # already overdue: assume within a week
                expected = today + timedelta(days=7)
            note = f" (usually {late} days late)" if late else ""
            add(expected, inv["balance_due"], f"{inv['number']} from {inv['customer_name']}{note}", "invoice")
        for bill in self.list_bills(company_id):
            if bill["balance_due"] > 0:
                add(date.fromisoformat(bill["due_date"]), -bill["balance_due"],
                    f"Bill {bill['reference'] or ''} to {bill['vendor_name']}".replace("  ", " "), "bill")
        for r in self.list_recurring(company_id):
            if not r["active"]:
                continue
            t = r["template"] if isinstance(r["template"], dict) else json.loads(r["template"])
            if r["kind"] == "transaction":
                if int(t["bank_account_id"]) not in cash_ids:
                    continue                            # e.g. charged to a credit card
                amount, lag = int(t["amount"]), 0
            else:
                try:
                    amount = self._price_items(company_id, t["items"], t.get("tax_rate", "0"))[5]
                except (LedgerError, KeyError, InvalidOperation):
                    continue
                lag = int(t.get("due_days", 30))        # paid around its due date
            n = r["runs_done"]
            while True:
                when = date.fromisoformat(nth_occurrence(r["start_date"], r["frequency"], n))
                n += 1
                if (r["end_date"] and when.isoformat() > r["end_date"]) or when + timedelta(days=lag) > end:
                    break
                if when + timedelta(days=lag) > today:
                    add(when + timedelta(days=lag), amount, f"{r['name']} (recurring)", "recurring")
                if n - r["runs_done"] > 400:            # safety stop for weekly schedules
                    break

        events.sort(key=lambda e: (e["date"], e["amount"]))
        by_day = {}
        for e in events:
            by_day[e["date"]] = by_day.get(e["date"], 0) + e["amount"]
        series, bal = [], start_cash
        for i in range(days + 1):
            d = (today + timedelta(days=i)).isoformat()
            bal += by_day.get(d, 0)
            series.append({"date": d, "balance": bal})
        low = min(series, key=lambda p: p["balance"])
        below = next((p["date"] for p in series if p["balance"] < 0), None)
        return {"start": today.isoformat(), "days": days, "starting_cash": start_cash, "series": series,
                "events": events, "low": low, "ending_cash": series[-1]["balance"], "first_negative": below,
                "money_in": sum(e["amount"] for e in events if e["amount"] > 0),
                "money_out": -sum(e["amount"] for e in events if e["amount"] < 0)}

    # ----------------------------------------------------------------- insights
    def insights(self, company_id, today=None):
        """Things worth knowing, found by plain arithmetic (no AI needed).
        Each insight: {level: good|info|warn, title, detail}."""
        today = date.fromisoformat(today) if today else date.today()
        out = []
        iso = lambda d: d.isoformat()                                  # noqa: E731

        # 1. Spending spikes: last 30 days vs. the average 30 days before that
        recent = {r["id"]: r for r in self.profit_and_loss(company_id, iso(today - timedelta(days=29)), iso(today))["expenses"]}
        before = {r["id"]: r["balance"] for r in self.profit_and_loss(
            company_id, iso(today - timedelta(days=119)), iso(today - timedelta(days=30)))["expenses"]}
        for acct_id, r in recent.items():
            usual = before.get(acct_id, 0) / 3
            if usual >= 5_000 and r["balance"] >= usual * 1.4 and r["balance"] - usual >= 5_000:
                out.append({"level": "warn", "title": f"{r['name']} is up {round((r['balance'] / usual - 1) * 100)}%",
                            "detail": f"${fmt(r['balance'])} in the last 30 days vs. about ${fmt(round(usual))} usually."})

        # 2. Possible duplicate payments: same amount, similar text, within 3 days
        spent = self._rows(
            """SELECT t.id, t.date, t.description, l.amount FROM transactions t
                 JOIN lines l ON l.transaction_id=t.id JOIN accounts a ON a.id=l.account_id
                WHERE t.company_id=? AND a.type='expense' AND l.amount > 0 AND t.date >= ?
                ORDER BY l.amount, t.date""", (company_id, iso(today - timedelta(days=90))))
        word = lambda t: re.sub(r"[^a-z]", "", t.lower())[:6]          # noqa: E731
        seen = set()
        for a, b in zip(spent, spent[1:]):
            if (a["amount"] == b["amount"] and a["id"] != b["id"] and word(a["description"]) == word(b["description"])
                    and abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days) <= 3
                    and (a["id"], b["id"]) not in seen):
                seen.add((a["id"], b["id"]))
                out.append({"level": "warn", "title": f"Possible double payment: {a['description']}",
                            "detail": f"${fmt(a['amount'])} on {a['date']} and again on {b['date']}. Check your bank statement."})

        # 3. Customers who pay late
        for h in self.payment_habits(company_id).values():
            if h["days_late"] >= 7:
                out.append({"level": "info", "title": f"{h['name']} pays about {h['days_late']} days late",
                            "detail": f"Average over {h['invoices']} paid invoice(s). Consider shorter terms or a reminder before the due date."})

        # 4. Customer concentration over the last 12 months
        sales = self._rows(
            """SELECT c.name, SUM(i.subtotal) AS s FROM invoices i JOIN customers c ON c.id=i.customer_id
                WHERE i.company_id=? AND i.status!='void' AND i.issue_date >= ? GROUP BY c.id ORDER BY s DESC""",
            (company_id, iso(today - timedelta(days=365))))
        total_sales = sum(r["s"] for r in sales)
        if len(sales) >= 2 and total_sales and sales[0]["s"] / total_sales >= 0.5:
            out.append({"level": "info", "title": f"{round(sales[0]['s'] * 100 / total_sales)}% of your invoiced sales come from {sales[0]['name']}",
                        "detail": "Relying on one customer is risky. Losing them would hit hard."})

        # 5. Profit margin this year
        pnl = self.profit_and_loss(company_id, iso(date(today.year, 1, 1)), iso(today))
        if pnl["total_income"] > 0:
            margin = round(pnl["net_income"] * 100 / pnl["total_income"])
            out.append({"level": "good" if margin >= 15 else "warn" if margin < 0 else "info",
                        "title": f"Profit margin this year: {margin}%",
                        "detail": f"You keep {margin} cents of every dollar of income after expenses."})

        # 6. Runway: if you're losing money, how long the cash lasts
        three = self.profit_and_loss(company_id, iso(today - timedelta(days=89)), iso(today))
        monthly_net = three["net_income"] / 3
        cash = sum(a["balance"] for a in self.list_accounts(company_id) if a["type"] == "asset" and a["code"] < "1200")
        if monthly_net < 0 and cash > 0:
            months = cash / -monthly_net
            out.append({"level": "warn" if months < 6 else "info", "title": f"About {months:.1f} months of cash runway",
                        "detail": f"You've lost about ${fmt(round(-monthly_net))} a month over the last 3 months."})

        # 7. The forecast's low point
        fc = self.cash_forecast(company_id, 90, iso(today))
        # Estimated tax: remind 30 days before a due date, if there is something to put aside
        tax = self.estimated_tax(company_id, today.year if today.month > 1 or today.day > 15 else today.year - 1, today)
        nxt = tax["next"]
        if nxt and nxt["set_aside"] > 0 and (date.fromisoformat(nxt["due"]) - today).days <= 30:
            out.append({"level": "info", "title": f"{nxt['quarter']} estimated tax is due {nxt['due']}",
                        "detail": f"Setting aside {tax['percent']}% of that quarter's profit would be "
                                  f"${fmt(nxt['set_aside'])}. See Quarterly taxes."})

        if fc["first_negative"]:
            out.append({"level": "warn", "title": f"Cash could run out around {fc['first_negative']}",
                        "detail": "Based on unpaid bills and expected payments. See the cash forecast."})
        order = {"warn": 0, "info": 1, "good": 2}
        return sorted(out, key=lambda i: order[i["level"]])

    # ---------------------------------------------------------- transfer matching
    def _bank_side(self, txn_id):
        """For a 2-line imported transaction: (bank line, other line), else None."""
        lines = self._rows("""SELECT l.*, a.type, a.name FROM lines l JOIN accounts a ON a.id=l.account_id
                               WHERE l.transaction_id=?""", (txn_id,))
        if len(lines) != 2 or any(l["reconciliation_id"] for l in lines):
            return None
        banks = [l for l in lines if l["type"] in ("asset", "liability")]
        others = [l for l in lines if l["type"] not in ("asset", "liability")]
        return (banks[0], others[0]) if len(banks) == 1 and len(others) == 1 else None

    def find_transfers(self, company_id, max_days=4):
        """Money moving between your OWN accounts often arrives twice: once in
        checking's file (money out) and once in savings' or the card's file
        (money in). Both land in the review queue as income/expense, which is
        wrong: a transfer is neither. This finds such pairs:
        same amount, opposite directions, different accounts, within max_days."""
        txns = self._rows("""SELECT * FROM transactions WHERE company_id=? AND reviewed=0 AND source='import'
                              ORDER BY date, id""", (company_id,))
        sides = {}
        for t in txns:
            side = self._bank_side(t["id"])
            if side:
                sides[t["id"]] = (t, side[0])
        pairs, used = [], set()
        for a_id, (a, abank) in sides.items():
            if a_id in used or abank["amount"] >= 0:          # start from the money-OUT side
                continue
            for b_id, (b, bbank) in sides.items():
                if (b_id in used or b_id == a_id or bbank["amount"] != -abank["amount"]
                        or bbank["account_id"] == abank["account_id"]
                        or abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days) > max_days):
                    continue
                pairs.append({"out_id": a_id, "in_id": b_id, "amount": -abank["amount"],
                              "from": abank["name"], "to": bbank["name"], "out_date": a["date"], "in_date": b["date"],
                              "out_desc": a["description"], "in_desc": b["description"]})
                used.update((a_id, b_id))
                break
        return pairs

    def match_transfer(self, company_id, out_id, in_id):
        """Replace the two half-entries with ONE transfer between the accounts:
            Debit  the account the money went INTO
            Credit the account the money came OUT of
        Receipts attached to either are moved onto the new entry."""
        pair = next((p for p in self.find_transfers(company_id) if p["out_id"] == out_id and p["in_id"] == in_id), None)
        if not pair:
            raise LedgerError("Those two transactions don't look like a transfer any more")
        a, b = self._bank_side(out_id)[0], self._bank_side(in_id)[0]
        t_out = self._one("SELECT * FROM transactions WHERE id=?", (out_id,))
        self._check_open(company_id, t_out["date"])
        self._check_open(company_id, self._one("SELECT date FROM transactions WHERE id=?", (in_id,))["date"])
        new_id = self.post(company_id, t_out["date"], f"Transfer: {pair['from']} → {pair['to']}",
                           [(b["account_id"], pair["amount"]), (a["account_id"], -pair["amount"])], source="transfer")
        with self.db:
            self.db.execute("UPDATE attachments SET transaction_id=? WHERE transaction_id IN (?,?)", (new_id, out_id, in_id))
            self.db.execute("DELETE FROM transactions WHERE id IN (?,?)", (out_id, in_id))
            self._log(company_id, "transfer", f"Matched #{out_id} and #{in_id} as one transfer of {fmt(pair['amount'])}")
        return new_id

    # --------------------------------------------------------- bill-pay planner
    def set_cash_cushion(self, company_id, cents):
        if cents < 0:
            raise LedgerError("The cushion can't be negative")
        with self.db:
            self.db.execute("UPDATE companies SET cash_cushion=? WHERE id=?", (cents, company_id))

    def bill_plan(self, company_id, today=None, horizon_days=14):
        """Which open bills to pay now, keeping a cash cushion in the bank.

        Bills are taken in due-date order (overdue first). Each one that's due
        within the horizon is marked "pay" if paying it still leaves at least
        the cushion; otherwise "wait". Bills due later are "later".
        Money you expect to come in isn't counted: the plan only spends cash
        you actually have."""
        today = today or date.today()
        cushion = self._one("SELECT cash_cushion FROM companies WHERE id=?", (company_id,))["cash_cushion"]
        ids = self._cash_ids(company_id)
        cash = sum(a["balance"] for a in self.list_accounts(company_id) if a["id"] in ids)
        horizon = (today + timedelta(days=horizon_days)).isoformat()
        left, rows = cash, []
        for b in sorted((b for b in self.list_bills(company_id) if b["balance_due"] > 0), key=lambda b: (b["due_date"], b["id"])):
            due = b["balance_due"]
            row = {"bill_id": b["id"], "vendor": b["vendor_name"], "reference": b["reference"],
                   "due_date": b["due_date"], "amount": due, "overdue": b["due_date"] < today.isoformat()}
            if b["due_date"] > horizon:
                row.update(advice="later", reason=f"Due after {horizon}")
            elif left - due >= cushion:
                left -= due
                row.update(advice="pay", reason="Leaves your cushion untouched")
            else:
                row.update(advice="wait", reason=f"Would take cash below your {usd(cushion)} cushion")
            rows.append(row)
        return {"cash": cash, "cushion": cushion, "after_paying": left, "horizon": horizon, "rows": rows,
                "to_pay": sum(r["amount"] for r in rows if r["advice"] == "pay")}

    def pay_bills(self, company_id, bill_ids, pay_date, from_account_id):
        """Pay several bills in full at once (the planner's "Pay these")."""
        if not bill_ids:
            raise LedgerError("Pick at least one bill")
        for bid in bill_ids:
            self.pay_bill(company_id, int(bid), pay_date, from_account_id)
        return len(bill_ids)

    # ================================================================ projects
    def _project(self, company_id, project_id):
        p = self._one("SELECT * FROM projects WHERE id=? AND company_id=?", (project_id, company_id))
        if not p:
            raise LedgerError("Project not found")
        return p

    def create_project(self, company_id, name, customer_id=None, budget_cents=0):
        name = (name or "").strip()
        if not name:
            raise LedgerError("Give the project a name")
        if customer_id and not self._one("SELECT id FROM customers WHERE id=? AND company_id=?", (customer_id, company_id)):
            raise LedgerError("Customer not found")
        if budget_cents < 0:
            raise LedgerError("Budget can't be negative")
        with self.db:
            pid = self.db.execute("INSERT INTO projects (company_id, customer_id, name, budget) VALUES (?,?,?,?)",
                                  (company_id, customer_id or None, name, budget_cents)).lastrowid
            self._log(company_id, "project", f"Created project {name}")
        return pid

    def update_project(self, company_id, project_id, status=None, budget_cents=None):
        self._project(company_id, project_id)
        if status is not None and status not in ("active", "done"):
            raise LedgerError("Status must be active or done")
        if budget_cents is not None and budget_cents < 0:
            raise LedgerError("Budget can't be negative")
        with self.db:
            if status is not None:
                self.db.execute("UPDATE projects SET status=? WHERE id=?", (status, project_id))
            if budget_cents is not None:
                self.db.execute("UPDATE projects SET budget=? WHERE id=?", (budget_cents, project_id))

    def tag_project(self, company_id, kind, obj_id, project_id):
        """Put an invoice, bill, transaction or time entry on a project
        (project_id=None takes it off).

        For invoices and bills, every transaction they created (the posting,
        payments, a void) is tagged too, so the project's numbers come
        straight from the ledger lines and can never disagree with the books."""
        if project_id is not None:
            self._project(company_id, project_id)
        table = {"invoice": "invoices", "bill": "bills", "transaction": "transactions", "time": "time_entries"}.get(kind)
        if not table:
            raise LedgerError("Unknown kind")
        row = self._one(f"SELECT * FROM {table} WHERE id=? AND company_id=?", (obj_id, company_id))
        if not row:
            raise LedgerError(f"{kind.capitalize()} not found")
        if kind == "transaction" and (row["invoice_id"] or row["bill_id"]):
            raise LedgerError("This entry belongs to an invoice or bill. Put that on the project instead.")
        with self.db:
            self.db.execute(f"UPDATE {table} SET project_id=? WHERE id=?", (project_id, obj_id))
            if kind == "invoice":
                self.db.execute("UPDATE transactions SET project_id=? WHERE invoice_id=?", (project_id, obj_id))
            if kind == "bill":
                self.db.execute("UPDATE transactions SET project_id=? WHERE bill_id=?", (project_id, obj_id))

    def project_report(self, company_id, project_id):
        """Job costing: did this project make money?

        income = credits to income accounts on the project's entries
        costs  = debits to expense accounts (bills, expenses, cost of goods)
        Unbilled hours are shown separately: money you've earned but not yet
        invoiced, so they're not in income yet."""
        p = self._project(company_id, project_id)
        accounts = self._rows(
            """SELECT a.id, a.code, a.name, a.type, SUM(l.amount) AS raw
                 FROM lines l JOIN transactions t ON t.id=l.transaction_id JOIN accounts a ON a.id=l.account_id
                WHERE t.project_id=? AND t.company_id=? AND a.type IN ('income','expense')
                GROUP BY a.id ORDER BY a.code""", (project_id, company_id))
        income = [{"name": a["name"], "amount": -a["raw"]} for a in accounts if a["type"] == "income" and a["raw"]]
        costs = [{"name": a["name"], "amount": a["raw"]} for a in accounts if a["type"] == "expense" and a["raw"]]
        total_income, total_costs = sum(a["amount"] for a in income), sum(a["amount"] for a in costs)
        time = self._rows("SELECT * FROM time_entries WHERE project_id=? AND company_id=? AND started_at IS NULL",
                          (project_id, company_id))
        unbilled = [t for t in time if not t["invoice_id"]]
        invoiced = self._one("""SELECT COALESCE(SUM(total - paid - credited),0) AS due FROM invoices
                                 WHERE project_id=? AND status!='void'""", (project_id,))["due"]
        txns = self._rows("""SELECT t.id, t.date, t.description, t.source,
                                    (SELECT -SUM(l.amount)   -- credits to income (+), debits to expenses (-)
                                       FROM lines l JOIN accounts a ON a.id=l.account_id
                                      WHERE l.transaction_id=t.id AND a.type IN ('income','expense')) AS effect
                               FROM transactions t WHERE t.project_id=? AND t.company_id=?
                              ORDER BY t.date DESC, t.id DESC""", (project_id, company_id))
        profit = total_income - total_costs
        cust = self._one("SELECT name FROM customers WHERE id=?", (p["customer_id"],)) if p["customer_id"] else None
        return {**p, "customer": cust["name"] if cust else None,
                "income": income, "costs": costs, "total_income": total_income, "total_costs": total_costs,
                "profit": profit,
                "margin": round(profit * 100 / total_income, 1) if total_income else None,
                "budget_used": round(total_costs * 100 / p["budget"], 1) if p["budget"] else None,
                "hours": round(sum(t["minutes"] for t in time) / 60, 2),
                "unbilled_hours": round(sum(t["minutes"] for t in unbilled) / 60, 2),
                "unbilled_amount": sum(_time_amount(t["minutes"], t["rate"]) for t in unbilled),
                "still_owed": invoiced,
                # Only entries that changed profit (payments just move money around)
                "transactions": [t for t in txns if t["effect"]]}

    def list_projects(self, company_id):
        """Every project with its headline numbers, active ones first."""
        out = []
        for p in self._rows("SELECT id FROM projects WHERE company_id=? ORDER BY status='done', name", (company_id,)):
            r = self.project_report(company_id, p["id"])
            r.pop("transactions")
            out.append(r)
        return out

    # ========================================================= purchase orders
    def create_purchase_order(self, company_id, vendor_id, order_date, expected_date, items, account_id,
                              note="", project_id=None):
        """items: [{description, quantity, unit_cost}] (unit_cost in dollars text)."""
        if not self._one("SELECT id FROM vendors WHERE id=? AND company_id=?", (vendor_id, company_id)):
            raise LedgerError("Vendor not found")
        self._check_account(company_id, account_id)
        if project_id:
            self._project(company_id, project_id)
        date.fromisoformat(order_date)
        date.fromisoformat(expected_date)
        clean = []
        for it in items or []:
            desc = (it.get("description") or "").strip()
            if not desc and not it.get("unit_cost"):
                continue                              # an empty row in the form
            qty = Decimal(str(it.get("quantity") or 1))
            if qty <= 0:
                raise LedgerError("Quantity must be positive")
            cost = to_cents(it.get("unit_cost") or "0")
            if cost <= 0:
                raise LedgerError("Each line needs a cost")
            amount = int((qty * cost).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            clean.append({"description": desc or "Item", "quantity": str(qty), "unit_cost": cost, "amount": amount})
        if not clean:
            raise LedgerError("Add at least one line")
        count = self._one("SELECT COUNT(*) AS n FROM purchase_orders WHERE company_id=?", (company_id,))["n"]
        number = f"PO-{1001 + count}"
        with self.db:
            po = self.db.execute(
                """INSERT INTO purchase_orders (company_id, vendor_id, number, order_date, expected_date, account_id,
                                                items_json, total, note, project_id) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (company_id, vendor_id, number, order_date, expected_date, account_id, json.dumps(clean),
                 sum(c["amount"] for c in clean), (note or "").strip(), project_id or None)).lastrowid
            self._log(company_id, "po", f"{number} created")
        return po

    def list_purchase_orders(self, company_id):
        rows = self._rows("""SELECT p.*, v.name AS vendor_name, a.name AS account_name, b.reference AS bill_reference
                               FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id
                               JOIN accounts a ON a.id=p.account_id LEFT JOIN bills b ON b.id=p.bill_id
                              WHERE p.company_id=? ORDER BY p.order_date DESC, p.id DESC""", (company_id,))
        today = date.today().isoformat()
        for r in rows:
            r["items"] = json.loads(r.pop("items_json"))
            r["late"] = r["status"] == "open" and r["expected_date"] < today
        return rows

    def get_purchase_order(self, company_id, po_id):
        po = next((p for p in self.list_purchase_orders(company_id) if p["id"] == po_id), None)
        if not po:
            raise LedgerError("Purchase order not found")
        po["vendor"] = self._one("SELECT * FROM vendors WHERE id=?", (po["vendor_id"],))
        po["company"] = self._one("SELECT * FROM companies WHERE id=?", (company_id,))
        return po

    def cancel_purchase_order(self, company_id, po_id):
        po = self.get_purchase_order(company_id, po_id)
        if po["status"] != "open":
            raise LedgerError(f"This purchase order is already {po['status']}")
        with self.db:
            self.db.execute("UPDATE purchase_orders SET status='cancelled' WHERE id=?", (po_id,))
            self._log(company_id, "po", f"{po['number']} cancelled")

    def bill_purchase_order(self, company_id, po_id, bill_date, due_date, amount_cents=None):
        """The goods arrived with the vendor's bill: turn the PO into a bill.
        amount_cents lets you enter the bill's real total if it differs
        (shipping, a price change); default is the PO total."""
        po = self.get_purchase_order(company_id, po_id)
        if po["status"] != "open":
            raise LedgerError(f"This purchase order is already {po['status']}")
        bill = self.create_bill(company_id, po["vendor_id"], po["number"], bill_date, due_date,
                                amount_cents or po["total"], po["account_id"])
        if po["project_id"]:
            self.tag_project(company_id, "bill", bill, po["project_id"])
        with self.db:
            self.db.execute("UPDATE purchase_orders SET status='billed', bill_id=? WHERE id=?", (bill, po_id))
            self._log(company_id, "po", f"{po['number']} billed")
        return bill

    # =========================================================== sales receipts
    def create_sales_receipt(self, company_id, sale_date, items, deposit_account_id, customer_id=None,
                             tax_rate="0", project_id=None):
        """A sale paid on the spot (market stall, counter, card reader).

        It's an invoice and its payment in one go, so stock, sales tax and
        reports all work exactly like invoices:
            Debit  Checking         (the money is already in)
            Credit Sales / Income   (+ Sales Tax Payable)
        No customer? It goes to a "Walk-in customer"."""
        if not customer_id:
            walk_in = self._one("SELECT id FROM customers WHERE company_id=? AND name='Walk-in customer'", (company_id,))
            customer_id = walk_in["id"] if walk_in else self.create_customer(company_id, "Walk-in customer")
        self._check_account(company_id, deposit_account_id)
        inv = self.create_invoice(company_id, customer_id, sale_date, sale_date, items, tax_rate, income_account_code="4000")
        with self.db:
            self.db.execute("UPDATE invoices SET kind='receipt' WHERE id=?", (inv,))
        self.pay_invoice(company_id, inv, sale_date, deposit_account_id)
        if project_id:
            self.tag_project(company_id, "invoice", inv, project_id)
        return inv

    # ============================================================ books health
    def health_check(self, company_id, today=None):
        """A 0-100 score for how tidy the books are, with a to-do list.

        Each check costs points when it fails (up to its weight), so fixing
        the biggest problems first moves the score most. It's plain
        arithmetic, no AI: the same books always get the same score."""
        today = today or date.today()
        iso = today.isoformat()
        checks = []

        def check(key, weight, bad, title, detail, view, per=None):
            count = bad if isinstance(bad, int) else int(bool(bad))
            penalty = min(weight, count * per) if per else (weight if count else 0)
            checks.append({"key": key, "ok": count == 0, "weight": weight, "penalty": penalty,
                           "title": title, "detail": detail, "view": view, "count": count})

        n = self._one("SELECT COUNT(*) AS n FROM transactions WHERE company_id=? AND reviewed=0", (company_id,))["n"]
        check("review", 15, n, "Review queue is empty" if not n else f"{n} imported transaction(s) to review",
              "Unchecked entries may be in the wrong category, so reports can be off.", "review", per=3)

        unc = self._one("""SELECT COUNT(DISTINCT t.id) AS n FROM transactions t JOIN lines l ON l.transaction_id=t.id
                             JOIN accounts a ON a.id=l.account_id
                            WHERE t.company_id=? AND t.reviewed=1 AND a.code IN ('6900','4999')""", (company_id,))["n"]
        check("uncategorized", 10, unc, "Nothing filed as Uncategorized" if not unc else f"{unc} entr(ies) filed as Uncategorized",
              "Your accountant will ask what these were. Give each a real category.", "transactions", per=2)

        stale = []
        for a in self.list_accounts(company_id):
            if not ((a["type"] == "asset" and a["code"] < "1200") or (a["type"] == "liability" and a["code"] < "2100")):
                continue
            used = self._one("""SELECT COUNT(*) AS n FROM lines l JOIN transactions t ON t.id=l.transaction_id
                                 WHERE l.account_id=? AND t.date >= ?""",
                             (a["id"], (today - timedelta(days=90)).isoformat()))["n"]
            last = self._one("SELECT MAX(statement_date) AS d FROM reconciliations WHERE account_id=?", (a["id"],))["d"]
            if used and (not last or last < (today - timedelta(days=45)).isoformat()):
                stale.append(f"{a['name']} ({'never' if not last else 'last ' + last})")
        check("reconcile", 15, len(stale), "Bank and card accounts are reconciled" if not stale
              else "Reconcile " + ", ".join(stale),
              "Reconciling monthly proves your books match the bank and catches missing or doubled entries.",
              "reconcile", per=8)

        missing = self._one("""SELECT COUNT(DISTINCT t.id) AS n FROM transactions t JOIN lines l ON l.transaction_id=t.id
                                 JOIN accounts a ON a.id=l.account_id
                                WHERE t.company_id=? AND a.type='expense' AND l.amount >= 7500 AND t.date >= ?
                                  AND t.source NOT IN ('void','invoice','inventory')
                                  AND NOT EXISTS (SELECT 1 FROM attachments x WHERE x.transaction_id=t.id)""",
                            (company_id, (today - timedelta(days=90)).isoformat()))["n"]
        check("receipts", 10, missing, "Receipts attached for expenses of $75+" if not missing
              else f"{missing} expense(s) of $75 or more without a receipt (last 90 days)",
              "The IRS expects receipts for business expenses of $75 or more. Snap a photo and attach it.",
              "transactions", per=2)

        invs = [i for i in self.list_invoices(company_id) if i["overdue"]]
        check("overdue_invoices", 15, len(invs), "No overdue invoices" if not invs else
              f"{len(invs)} overdue invoice(s), {usd(sum(i['balance_due'] for i in invs))} owed to you",
              "Send a reminder, or add a late fee. Money owed to you isn't money in the bank.", "invoices", per=5)

        bills = [b for b in self.list_bills(company_id) if b["overdue"]]
        check("overdue_bills", 10, len(bills), "No overdue bills" if not bills else
              f"{len(bills)} overdue bill(s), {usd(sum(b['balance_due'] for b in bills))}",
              "Paying late can cost fees and goodwill. The bill planner shows what's safe to pay.", "bills", per=5)

        neg = [a["name"] for a in self.list_accounts(company_id)
               if a["type"] == "asset" and a["code"] < "1200" and a["balance"] < 0]
        check("negative_cash", 10, len(neg), "No bank account below zero" if not neg
              else "Below zero: " + ", ".join(neg),
              "A bank account can't really be negative: usually a deposit is missing or something was entered twice.",
              "accounts", per=10)

        dups = [i for i in self.insights(company_id, iso) if i["title"].startswith("Possible double payment")]
        check("duplicates", 5, len(dups), "No possible double payments" if not dups
              else f"{len(dups)} possible double payment(s)",
              "Same amount, similar description, a few days apart. Check one isn't a mistake.", "dashboard", per=5)

        lock = self.get_lock_date(company_id)
        last_year_end = date(today.year - 1, 12, 31).isoformat()
        need_close = today >= date(today.year, 4, 15) and (not lock or lock < last_year_end) and self._one(
            "SELECT id FROM transactions WHERE company_id=? AND date <= ? LIMIT 1", (company_id, last_year_end))
        closed_title = (f"Close the books for {today.year - 1}" if need_close
                        else f"{today.year - 1} is closed" if lock and lock >= last_year_end
                        else f"Nothing to close for {today.year - 1} yet")
        check("closed", 5, need_close, closed_title,
              "After filing taxes, close the year so nobody changes it by accident.", "settings")

        old_time = self._one("""SELECT COUNT(*) AS n FROM time_entries WHERE company_id=? AND invoice_id IS NULL
                                 AND started_at IS NULL AND date < ?""",
                             (company_id, (today - timedelta(days=30)).isoformat()))["n"]
        check("unbilled_time", 5, old_time, "No old unbilled hours" if not old_time
              else f"{old_time} time entr(ies) older than 30 days not billed yet",
              "Hours you haven't invoiced are money you'll never get.", "time", per=1)

        score = max(0, 100 - sum(c["penalty"] for c in checks))
        grade = ("Excellent" if score >= 90 else "Good" if score >= 75 else "Needs attention" if score >= 50
                 else "Needs work")
        # Worst problems first, then the things that are fine
        checks.sort(key=lambda c: (c["ok"], -c["penalty"]))
        return {"score": score, "grade": grade, "checks": checks,
                "to_fix": sum(1 for c in checks if not c["ok"])}

    # ========================================================== money calendar
    def money_calendar(self, company_id, month=None, today=None):
        """One month as a calendar of money in and out.

        Past days show what actually moved through your bank and card
        accounts; today and later show what the cash forecast expects
        (invoices on the day each customer usually pays, bills on their due
        dates, recurring items), plus estimated-tax due dates."""
        today = today or date.today()
        y, m = (int(x) for x in month.split("-")) if month else (today.year, today.month)
        first = date(y, m, 1)
        last = date(y, m, calendar.monthrange(y, m)[1])
        if last > today + timedelta(days=366):
            raise LedgerError("The calendar looks at most a year ahead")
        days = {}

        def day(d):
            return days.setdefault(d, {"date": d, "in": 0, "out": 0, "items": []})

        # Actual movements (before today)
        cash = {a["id"] for a in self.list_accounts(company_id)
                if (a["type"] == "asset" and a["code"] < "1200") or (a["type"] == "liability" and a["code"] < "2100")}
        if cash and first < today:
            marks = ",".join("?" * len(cash))
            for r in self._rows(f"""SELECT t.date, t.description, SUM(l.amount) AS amt FROM lines l
                                      JOIN transactions t ON t.id=l.transaction_id
                                     WHERE t.company_id=? AND l.account_id IN ({marks}) AND t.date BETWEEN ? AND ?
                                     GROUP BY t.id HAVING amt != 0 ORDER BY t.date, t.id""",
                                (company_id, *cash, first.isoformat(), min(last, today - timedelta(days=1)).isoformat())):
                d = day(r["date"])
                d["in" if r["amt"] > 0 else "out"] += abs(r["amt"])
                d["items"].append({"label": r["description"], "amount": r["amt"], "kind": "actual"})
        # Expected (today and later)
        if last >= today:
            fc = self.cash_forecast(company_id, (last - today).days)
            for e in fc["events"]:
                if e["date"] >= first.isoformat():
                    d = day(e["date"])
                    d["in" if e["amount"] > 0 else "out"] += abs(e["amount"])
                    d["items"].append({"label": e["label"], "amount": e["amount"], "kind": e["kind"]})
        # Tax due dates (no amount: it's a reminder, not money that moves by itself)
        for name, _, _, (dm, dd), next_year in self.TAX_QUARTERS:
            for yr in (y - 1, y):
                due = date(yr + next_year, dm, dd)
                if first <= due <= last:
                    day(due.isoformat())["items"].append({"label": f"{name} {yr} estimated tax due", "amount": 0, "kind": "tax"})
        return {"month": f"{y:04d}-{m:02d}", "today": today.isoformat(), "first_weekday": first.weekday(),
                "days_in_month": last.day, "days": sorted(days.values(), key=lambda d: d["date"]),
                "total_in": sum(d["in"] for d in days.values()), "total_out": sum(d["out"] for d in days.values())}

    # ---------------------------------------------------------- customer portal
    def share_customer(self, company_id, customer_id):
        """One secret link per customer showing ALL their invoices and what
        they owe. Same idea as an invoice link: random, stable, revocable."""
        cust = self._one("SELECT * FROM customers WHERE id=? AND company_id=?", (customer_id, company_id))
        if not cust:
            raise LedgerError("Customer not found")
        if cust["portal_token"]:
            return cust["portal_token"]
        token = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("UPDATE customers SET portal_token=? WHERE id=?", (token, customer_id))
            self._log(company_id, "share", f"Portal link created for {cust['name']}")
        return token

    def unshare_customer(self, company_id, customer_id):
        with self.db:
            if not self.db.execute("UPDATE customers SET portal_token=NULL WHERE id=? AND company_id=?",
                                   (customer_id, company_id)).rowcount:
                raise LedgerError("Customer not found")

    def portal(self, token):
        """What a customer sees on their portal page, or None for a bad token."""
        if not token or len(token) < 20:
            return None
        cust = self._one("SELECT * FROM customers WHERE portal_token=?", (token,))
        if not cust:
            return None
        cid = cust["company_id"]
        invoices = [i for i in self.list_invoices(cid) if i["customer_id"] == cust["id"] and i["status"] != "void"]
        return {"customer": cust, "company": self._one("SELECT * FROM companies WHERE id=?", (cid,)),
                "invoices": invoices,
                "balance_due": sum(i["balance_due"] for i in invoices),
                "overdue": sum(i["balance_due"] for i in invoices if i["overdue"]),
                "credit_notes": self._rows(
                    """SELECT cn.number, cn.date, cn.amount, cn.reason, i.number AS invoice_number
                         FROM credit_notes cn JOIN invoices i ON i.id=cn.invoice_id
                        WHERE i.customer_id=? ORDER BY cn.date DESC""", (cust["id"],))}

    def portal_invoice(self, token, invoice_id):
        """One invoice through the portal: only if it belongs to that customer."""
        p = self.portal(token)
        if not p or not any(i["id"] == invoice_id for i in p["invoices"]):
            return None
        return self.get_invoice(p["company"]["id"], invoice_id)

    # ---------------------------------------------------------------- late fees
    def get_late_fee_settings(self, company_id):
        c = self._one("SELECT late_fee_percent, late_fee_flat, late_fee_grace_days FROM companies WHERE id=?",
                      (company_id,))
        return {"percent": c["late_fee_percent"], "flat": c["late_fee_flat"], "grace_days": c["late_fee_grace_days"]}

    def set_late_fee_settings(self, company_id, percent="0", flat_cents=0, grace_days=0):
        pct = Decimal(str(percent or "0"))
        if not 0 <= pct <= 25:
            raise LedgerError("Late fee percent must be between 0 and 25")
        if flat_cents < 0 or not 0 <= int(grace_days) <= 365:
            raise LedgerError("Flat fee can't be negative, and grace days must be 0-365")
        with self.db:
            self.db.execute("""UPDATE companies SET late_fee_percent=?, late_fee_flat=?, late_fee_grace_days=?
                                WHERE id=?""", (str(pct), flat_cents, int(grace_days), company_id))
            self._log(company_id, "settings", f"Late fees: {pct}% + {fmt(flat_cents)} after {grace_days} day(s)")

    def late_fee_preview(self, company_id, today=None):
        """Overdue invoices that would get a late fee, and how much.

        Rules (kept simple on purpose, and easy to explain to a customer):
          - an invoice must be overdue by MORE than the grace days,
          - fee = flat amount + percent of what's still owed,
          - one fee per invoice (a voided fee invoice doesn't count),
          - fee invoices themselves never get fees (no fees on fees).
        """
        today = today or date.today()
        st = self.get_late_fee_settings(company_id)
        pct, flat = Decimal(st["percent"]), st["flat"]
        if not pct and not flat:
            return {"settings": st, "rows": [], "total": 0}
        charged = {r["late_fee_for"] for r in self._rows(
            "SELECT late_fee_for FROM invoices WHERE company_id=? AND late_fee_for IS NOT NULL AND status!='void'",
            (company_id,))}
        rows = []
        for inv in self.list_invoices(company_id):
            if inv["balance_due"] <= 0 or inv["late_fee_for"] or inv["id"] in charged:
                continue
            late = (today - date.fromisoformat(inv["due_date"])).days
            if late <= st["grace_days"]:
                continue
            fee = flat + int((inv["balance_due"] * pct / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            rows.append({"invoice_id": inv["id"], "number": inv["number"], "customer": inv["customer_name"],
                         "balance_due": inv["balance_due"], "days_late": late, "fee": fee})
        return {"settings": st, "rows": rows, "total": sum(r["fee"] for r in rows)}

    def apply_late_fees(self, company_id, invoice_ids, today=None, due_days=14):
        """Create one small invoice per overdue invoice for its late fee.
        The fee is income (4200 Late Fee Income), billed to the same customer."""
        today = today or date.today()
        preview = {r["invoice_id"]: r for r in self.late_fee_preview(company_id, today)["rows"]}
        wanted = [int(i) for i in invoice_ids]
        if not wanted or any(i not in preview for i in wanted):
            raise LedgerError("Some of those invoices don't qualify for a late fee (already charged, paid, or not late enough)")
        self._ensure_account(company_id, "4200", "Late Fee Income", "income")
        created = []
        for inv_id in wanted:
            r = preview[inv_id]
            orig = self._one("SELECT customer_id FROM invoices WHERE id=?", (inv_id,))
            fee_id = self.create_invoice(
                company_id, orig["customer_id"], today.isoformat(), (today + timedelta(days=due_days)).isoformat(),
                [{"description": f"Late fee on {r['number']} ({r['days_late']} days overdue)",
                  "unit_price": str(Decimal(r["fee"]) / 100)}], "0", income_account_code="4200")
            with self.db:
                self.db.execute("UPDATE invoices SET late_fee_for=? WHERE id=?", (inv_id, fee_id))
            created.append(fee_id)
        return created

    # ------------------------------------------------------ estimated taxes
    # US federal estimated tax periods are uneven on purpose (IRS rules).
    TAX_QUARTERS = [("Q1", (1, 1), (3, 31), (4, 15), 0), ("Q2", (4, 1), (5, 31), (6, 15), 0),
                    ("Q3", (6, 1), (8, 31), (9, 15), 0), ("Q4", (9, 1), (12, 31), (1, 15), 1)]

    def set_tax_set_aside(self, company_id, percent):
        pct = Decimal(str(percent or "0"))
        if not 0 <= pct <= 60:
            raise LedgerError("Set-aside percent must be between 0 and 60")
        with self.db:
            self.db.execute("UPDATE companies SET tax_set_aside_percent=? WHERE id=?", (str(pct), company_id))

    def estimated_tax(self, company_id, year, today=None):
        """How much of each quarter's profit to put aside for income tax.

        This is a savings guide, not a tax calculation: it simply takes your
        chosen percent of profit. Payments you record go to equity account
        3200 "Estimated Tax Payments" (for a sole owner, paying personal
        income tax from the business account is like an owner draw).
        """
        today = today or date.today()
        pct = Decimal(self._one("SELECT tax_set_aside_percent FROM companies WHERE id=?",
                                (company_id,))["tax_set_aside_percent"])
        acct = self._ensure_account(company_id, "3200", "Estimated Tax Payments", "equity")
        quarters, total_aside, next_due = [], 0, None
        for name, (sm, sd), (em, ed), (dm, dd), next_year in self.TAX_QUARTERS:
            start, end = date(year, sm, sd), date(year, em, ed)
            due = date(year + next_year, dm, dd)
            if start > today:
                profit, status = 0, "future"
            else:
                profit = self.profit_and_loss(company_id, start.isoformat(), min(end, today).isoformat())["net_income"]
                status = "in progress" if today <= end else ("due" if today <= due else "past")
            aside = int((max(profit, 0) * pct / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            total_aside += aside
            q = {"quarter": name, "start": start.isoformat(), "end": end.isoformat(), "due": due.isoformat(),
                 "profit": profit, "set_aside": aside, "status": status}
            quarters.append(q)
            if next_due is None and due >= today and status != "future":
                next_due = q
        # Payments for a tax year run from mid-January to mid-January
        paid = self._one("""SELECT COALESCE(SUM(l.amount),0) AS s FROM lines l JOIN transactions t ON t.id=l.transaction_id
                             WHERE l.account_id=? AND t.date BETWEEN ? AND ?""",
                         (acct, f"{year}-01-16", f"{year + 1}-01-15"))["s"]
        return {"year": year, "percent": str(pct), "quarters": quarters, "total_set_aside": total_aside,
                "paid": paid, "remaining": max(total_aside - paid, 0), "next": next_due}

    def pay_estimated_tax(self, company_id, pay_date, amount_cents, from_account_id, label=""):
        if amount_cents <= 0:
            raise LedgerError("Amount must be more than zero")
        acct = self._ensure_account(company_id, "3200", "Estimated Tax Payments", "equity")
        return self.post(company_id, pay_date, f"Estimated tax payment {label}".strip(),
                         [(acct, amount_cents), (from_account_id, -amount_cents)])

    # ------------------------------------------------------------ time tracking
    def _time_customer(self, company_id, customer_id):
        if not self._one("SELECT id FROM customers WHERE id=? AND company_id=?", (customer_id, company_id)):
            raise LedgerError("Customer not found")

    def running_timer(self, company_id):
        return self._one("""SELECT t.*, c.name AS customer FROM time_entries t
                              JOIN customers c ON c.id=t.customer_id
                             WHERE t.company_id=? AND t.started_at IS NOT NULL""", (company_id,))

    def start_timer(self, company_id, customer_id, description, rate_cents, now=None):
        """Start the stopwatch. Only one timer runs at a time per company."""
        self._time_customer(company_id, customer_id)
        if rate_cents < 0:
            raise LedgerError("Rate can't be negative")
        if self.running_timer(company_id):
            raise LedgerError("A timer is already running. Stop it first.")
        now = now or datetime.now()
        with self.db:
            return self.db.execute(
                """INSERT INTO time_entries (company_id, customer_id, date, description, rate, started_at)
                   VALUES (?,?,?,?,?,?)""",
                (company_id, customer_id, now.date().isoformat(),
                 description.strip() or "Work", rate_cents, now.isoformat(timespec="seconds"))).lastrowid

    def stop_timer(self, company_id, now=None):
        """Stop the stopwatch and save the time, rounded UP to the next whole minute."""
        t = self.running_timer(company_id)
        if not t:
            raise LedgerError("No timer is running")
        now = now or datetime.now()
        seconds = (now - datetime.fromisoformat(t["started_at"])).total_seconds()
        minutes = max(1, -(-int(seconds) // 60))      # -(-a // b) = ceiling division
        with self.db:
            self.db.execute("UPDATE time_entries SET minutes=?, started_at=NULL WHERE id=?", (minutes, t["id"]))
        return t["id"]

    def add_time(self, company_id, customer_id, work_date, hours, description, rate_cents):
        """Type in time after the fact, e.g. hours="1.5" or "1:30"."""
        self._time_customer(company_id, customer_id)
        date.fromisoformat(work_date)
        minutes = _parse_hours(hours)
        if rate_cents < 0:
            raise LedgerError("Rate can't be negative")
        with self.db:
            return self.db.execute(
                """INSERT INTO time_entries (company_id, customer_id, date, description, minutes, rate)
                   VALUES (?,?,?,?,?,?)""",
                (company_id, customer_id, work_date, description.strip() or "Work", minutes, rate_cents)).lastrowid

    def delete_time(self, company_id, entry_id):
        t = self._one("SELECT * FROM time_entries WHERE id=? AND company_id=?", (entry_id, company_id))
        if not t:
            raise LedgerError("Time entry not found")
        if t["invoice_id"]:
            raise LedgerError("This time is on an invoice. Void the invoice first.")
        with self.db:
            self.db.execute("DELETE FROM time_entries WHERE id=?", (entry_id,))

    def list_time(self, company_id):
        rows = self._rows("""SELECT t.*, c.name AS customer, i.number AS invoice_number
                               FROM time_entries t JOIN customers c ON c.id=t.customer_id
                               LEFT JOIN invoices i ON i.id=t.invoice_id
                              WHERE t.company_id=? AND t.started_at IS NULL
                              ORDER BY t.date DESC, t.id DESC""", (company_id,))
        for r in rows:
            r["amount"] = _time_amount(r["minutes"], r["rate"])
        # Unbilled totals per customer, for the "Bill these hours" buttons
        unbilled = {}
        for r in rows:
            if not r["invoice_id"]:
                u = unbilled.setdefault(r["customer_id"], {"customer_id": r["customer_id"],
                                                           "customer": r["customer"], "minutes": 0, "amount": 0})
                u["minutes"] += r["minutes"]
                u["amount"] += r["amount"]
        running = self.running_timer(company_id)
        if running:
            # Seconds so far, worked out HERE so the browser's clock and time
            # zone don't matter: it just counts up from this number.
            running["elapsed"] = max(0, int((datetime.now() - datetime.fromisoformat(running["started_at"])).total_seconds()))
        return {"entries": rows, "unbilled": sorted(unbilled.values(), key=lambda u: -u["amount"]),
                "running": running}

    def bill_time(self, company_id, customer_id, issue_date, due_date, tax_rate="0", entry_ids=None):
        """Turn a customer's unbilled hours into one invoice (a line per entry).
        entry_ids=None bills all of their unbilled time."""
        self._time_customer(company_id, customer_id)
        sql = """SELECT * FROM time_entries WHERE company_id=? AND customer_id=?
                    AND invoice_id IS NULL AND started_at IS NULL"""
        rows = self._rows(sql + " ORDER BY date, id", (company_id, customer_id))
        if entry_ids is not None:
            wanted = {int(i) for i in entry_ids}
            rows = [r for r in rows if r["id"] in wanted]
            if len(rows) != len(wanted):
                raise LedgerError("Some of that time is already billed or belongs to another customer")
        if not rows:
            raise LedgerError("No unbilled time for this customer")
        # One invoice line per entry: quantity = hours, price = hourly rate.
        # (Decimal(cents) / 100 gives an exact "95.00"-style price, no floats.)
        items = [{"description": f"{r['date']} · {r['description']}",
                  "quantity": str(_hours(r["minutes"])), "unit_price": str(Decimal(r["rate"]) / 100)}
                 for r in rows]
        inv_id = self.create_invoice(company_id, customer_id, issue_date, due_date, items, tax_rate)
        with self.db:
            self.db.executemany("UPDATE time_entries SET invoice_id=? WHERE id=?", [(inv_id, r["id"]) for r in rows])
            self._log(company_id, "time", f"Billed {len(rows)} time entries on invoice #{inv_id}")
        # If all those hours belong to one project, so does the invoice
        projects = {r["project_id"] for r in rows}
        if len(projects) == 1 and None not in projects:
            self.tag_project(company_id, "invoice", inv_id, projects.pop())
        return inv_id

    # -------------------------------------------------- why did profit change?
    def profit_change(self, company_id, month=None, today=None):
        """Compare one month with the month before and explain the difference.

        Everything here is plain arithmetic, so it works without AI:
          - drivers: each income/expense account whose change moved profit,
                     biggest effect first. impact > 0 means it HELPED profit
                     (more income, or less spending).
          - customers: who you invoiced more or less.
          - summary: a few plain-English sentences built from the above.
        month: "YYYY-MM" (default: last full month). The current month is
        compared "so far" against the same days of the month before.
        """
        today = today or date.today()
        if month:
            y, m = (int(x) for x in month.split("-"))
        else:
            y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        start = date(y, m, 1)
        end = date(y, m, calendar.monthrange(y, m)[1])
        py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
        pstart = date(py, pm, 1)
        pend = date(py, pm, calendar.monthrange(py, pm)[1])
        partial = start <= today < end
        if partial:   # month in progress: compare like with like (days 1..today)
            end = today
            pend = date(py, pm, min(today.day, calendar.monthrange(py, pm)[1]))

        now = self.profit_and_loss(company_id, start.isoformat(), end.isoformat())
        before = self.profit_and_loss(company_id, pstart.isoformat(), pend.isoformat())
        def by_id(p):
            return {r["id"]: r for r in p["income"] + p["expenses"]}
        a, b = by_id(now), by_id(before)
        drivers = []
        for acct_id in set(a) | set(b):
            r = a.get(acct_id) or b.get(acct_id)
            this, prev = a.get(acct_id, {}).get("balance", 0), b.get(acct_id, {}).get("balance", 0)
            if this == prev:
                continue
            change = this - prev
            impact = change if r["type"] == "income" else -change
            drivers.append({"account": r["name"], "type": r["type"], "this": this,
                            "prev": prev, "change": change, "impact": impact})
        drivers.sort(key=lambda d: -abs(d["impact"]))

        def sales(s, e):
            return {r["name"]: r["total"] for r in self._rows(
                """SELECT c.name, SUM(i.subtotal) AS total FROM invoices i JOIN customers c ON c.id=i.customer_id
                    WHERE i.company_id=? AND i.status != 'void' AND i.issue_date BETWEEN ? AND ?
                    GROUP BY c.id""", (company_id, s.isoformat(), e.isoformat()))}
        sa, sb = sales(start, end), sales(pstart, pend)
        customers = sorted(({"name": n, "this": sa.get(n, 0), "prev": sb.get(n, 0),
                             "change": sa.get(n, 0) - sb.get(n, 0)} for n in set(sa) | set(sb)
                            if sa.get(n, 0) != sb.get(n, 0)), key=lambda c: -abs(c["change"]))

        diff = now["net_income"] - before["net_income"]
        label = start.strftime("%B %Y") + (" so far" if partial else "")
        plabel = pstart.strftime("%B")
        summary = []
        if not now["income"] and not now["expenses"] and not before["income"] and not before["expenses"]:
            summary.append(f"No income or expenses recorded in {label} or {plabel}.")
        else:
            word = "up" if diff > 0 else "down" if diff < 0 else "unchanged"
            summary.append(f"Profit in {label} was {usd(now['net_income'])}, "
                           + (f"{word} {usd(abs(diff))} from {plabel} ({usd(before['net_income'])})."
                              if diff else f"the same as {plabel}."))
            for d in drivers[:3]:
                if d["type"] == "income":
                    verb = "rose" if d["change"] > 0 else "fell"
                else:
                    verb = "went up" if d["change"] > 0 else "went down"
                effect = "helped" if d["impact"] > 0 else "hurt"
                summary.append(f"{d['account']} {verb} {usd(abs(d['change']))} "
                               f"({usd(d['prev'])} → {usd(d['this'])}), which {effect} profit.")
            if customers:
                c = customers[0]
                summary.append(f"Biggest customer change: you invoiced {c['name']} {usd(c['this'])}, "
                               f"compared with {usd(c['prev'])} in {plabel}.")
        return {"month": f"{y:04d}-{m:02d}", "label": label, "prev_label": pstart.strftime("%B %Y"),
                "partial": partial,
                "this": {"start": start.isoformat(), "end": end.isoformat(), "income": now["total_income"],
                         "expenses": now["total_expenses"], "net": now["net_income"]},
                "prev": {"start": pstart.isoformat(), "end": pend.isoformat(), "income": before["total_income"],
                         "expenses": before["total_expenses"], "net": before["net_income"]},
                "change": diff, "drivers": drivers, "customers": customers[:8], "summary": summary}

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
            "receivable": sum(i["balance_due"] for i in invoices),
            "overdue": sum(i["balance_due"] for i in invoices if i["overdue"]),
            "payable": sum(b["balance_due"] for b in self.list_bills(company_id)),
            "ytd_income": pnl["total_income"],
            "ytd_expenses": pnl["total_expenses"],
            "ytd_net": pnl["net_income"],
            "to_review": len(self.list_transactions(company_id, unreviewed_only=True)),
            "low_stock": [i for i in self.inventory_report(company_id)["rows"] if i["low"]],
            # Biggest expense accounts this year (for the "where the money goes" bars)
            "top_expenses": sorted(({"name": e["name"], "amount": e["balance"]} for e in pnl["expenses"]),
                                   key=lambda e: -e["amount"]),
            "months": months,
        }


def _parse_hours(text) -> int:
    """'1.5' -> 90 minutes, '1:30' -> 90, '45m' -> 45. Returns whole minutes."""
    raw = str(text or "").strip().lower()
    try:
        if re.fullmatch(r"\d+:\d{1,2}", raw):
            h, mi = raw.split(":")
            if int(mi) >= 60:
                raise LedgerError("Minutes must be under 60")
            minutes = int(h) * 60 + int(mi)
        elif raw.endswith("m"):
            minutes = int(Decimal(raw[:-1].strip()))
        else:
            minutes = int((Decimal(raw.rstrip("h").strip()) * 60).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        raise LedgerError(f"Couldn't read hours: {text!r} (try 1.5 or 1:30)")
    if minutes <= 0 or minutes > 24 * 60:
        raise LedgerError("Time must be between 1 minute and 24 hours")
    return minutes


def _hours(minutes: int) -> Decimal:
    """Minutes -> hours with 2 decimals (90 -> 1.50). Invoices bill these hours."""
    return (Decimal(minutes) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _time_amount(minutes: int, rate: int) -> int:
    """What the time is worth, the same way the invoice will price it."""
    return int((_hours(minutes) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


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

# 🪺 BookNest

A small, self-hosted bookkeeping app for small businesses. You pay nothing,
and your books are a single SQLite file you own.

Ideas taken from [Slashbooks](https://github.com/giltotherescue/slashbooks)
(code does the math, AI only suggests) and
[Bigcapital](https://github.com/bigcapitalhq/bigcapital) (invoices *and*
bills). All code here is original.

## Features
- **Multiple companies** in one database
- **Double-entry ledger**: every entry must balance. Money is stored as integer cents, never floats.
- **Chart of accounts** with a starter set, plus your own accounts; click any account for its **register** (running balance)
- **Bank/card CSV import**: keyword rules, duplicate detection, and a **review queue**
- **Journal entries** for transfers and corrections, with a live debits = credits check
- **Transaction search** by text, date range and account
- **Invoices & customers**: products & services, **sales tax**, **partial payments**, a **printable invoice / PDF**, and overdue tracking
- **Estimates (quotes)** that turn into invoices with one click
- **Bills & vendors**, with partial payments
- **Recurring transactions & invoices** (weekly, monthly, quarterly, yearly). Anything that came due while the app was closed is created when you next open it.
- **Budgets**: a monthly amount per income/expense account, with progress bars
- **Edit transactions** in a pop-up with a live balance check
- **Bank reconciliation**: tick items off your statement until the difference is $0.00. Reconciled entries are then locked so they can't be deleted.
- **Reports**: Profit & Loss, Balance Sheet, **Cash Flow**, **Budget vs. Actual**, receivables & payables aging, Trial Balance, and a CSV export for your accountant
- **Close the books** through a date so past periods can't be changed, plus an **audit log** of every change
- **One-click backup** of the whole database
- **Dark/light mode**
- **Optional AI (Claude)**: suggests categories for imported transactions (you still confirm them) and answers questions about your books in plain English

Upgrading from an earlier version? Just start the app. New database columns are added automatically.

## Run it
```sh
cd booknest
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python seed_demo.py      # optional: adds a made-up demo company
python app.py            # open http://127.0.0.1:5000
```

To turn on AI, sign in with `ant auth login` (or set `ANTHROPIC_API_KEY`) and restart.

## Tests
```sh
pip install pytest && python -m pytest tests
```

## Files
| File | What it does |
|---|---|
| `ledger.py` | Accounting engine: schema, double-entry rules, invoices, bills, imports, reports |
| `app.py` | Flask JSON API (a thin layer over `ledger.py`) |
| `ai.py` | Optional Claude helpers (categorize, ask) |
| `static/` | Front end: plain HTML/CSS/JS, no build step |
| `templates/invoice.html` | Printable invoice page |
| `seed_demo.py` | Demo data |
| `tests/` | pytest suite for the ledger |

> BookNest is a learning project, not tax advice. Have an accountant review
> your books before you file.

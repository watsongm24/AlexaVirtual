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
- **Chart of accounts** with a starter set, plus your own accounts
- **Bank/card CSV import**: keyword rules, duplicate detection, and a **review queue**
- **Invoices & customers** (Accounts Receivable), with overdue tracking
- **Bills & vendors** (Accounts Payable)
- **Reports**: Profit & Loss, Balance Sheet (with a balance check), Trial Balance, CSV export for your accountant
- **Dark/light mode**
- **Optional AI (Claude)**: suggests categories for imported transactions (you still confirm them) and answers questions about your books in plain English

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
| `seed_demo.py` | Demo data |
| `tests/` | pytest suite for the ledger |

> BookNest is a learning project, not tax advice. Have an accountant review
> your books before you file.

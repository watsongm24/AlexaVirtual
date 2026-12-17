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
- **Void invoices** sent by mistake: the entry is reversed, the history is kept
- **Shareable invoice links** 🔗: one click copies a private link your customer can open without logging in. Turn it off any time and the link stops working.
- **Payment habits**: each customer shows how many days they usually take to pay
- **Overdue reminders**: one click opens a polite, pre-written reminder email in your own mail app
- **Credit notes** for refunds, discounts and returns, which lower what the customer owes
- **Customer statements**: a printable statement of account per customer (opening balance, activity, amount due)
- **Estimates (quotes)** that turn into invoices with one click
- **Bills & vendors**, with partial payments; flag contractors as **1099** vendors
- **Inventory tracking** for physical products: receive stock, sell it on invoices (cost of goods sold is posted automatically at moving-average cost), stock counts that write off shrinkage, stock history, low-stock alerts, and an inventory value that ties to the balance sheet
- **Mileage log**: record business trips and get the standard-mileage deduction per year, with a CSV export
- **Snap a receipt** 📷: upload a photo or PDF of a receipt. With AI turned on, Claude reads the vendor, date, total and tax and suggests a category; you check the form, then save. The receipt is attached to the expense. (JPEG, PNG, GIF, WebP and PDF only; iPhone HEIC photos must be converted first.)
- **Receipt attachments** 📎: attach photos or PDFs to any transaction (PDF and image files only, up to 10 MB)
- **Recurring transactions & invoices** (weekly, monthly, quarterly, yearly). Anything that came due while the app was closed is created when you next open it.
- **Budgets**: a monthly amount per income/expense account, with progress bars
- **Edit transactions** in a pop-up with a live balance check
- **Bank reconciliation**: tick items off your statement until the difference is $0.00. Reconciled entries are then locked so they can't be deleted.
- **Reports**: Profit & Loss, Balance Sheet, **Cash Flow**, **Budget vs. Actual**, receivables & payables aging, Trial Balance, **Sales tax** (with a “record tax payment” button), **1099 contractors**, and a CSV export for your accountant
- **Cash forecast** 📈: a day-by-day chart of your bank balance for the next 30–180 days, built from unpaid invoices (on the day each customer usually pays), unpaid bills and recurring items. Hover or use the arrow keys for any day; there is also a table view. New sales aren't included, so it is the "if nothing new happens" line.
- **Insights** on the dashboard: spending spikes, possible double payments, customers who pay late, relying too much on one customer, profit margin, cash runway, and a warning if the forecast dips below $0
- **Where the money goes**: your biggest expense categories this year as a bar list
- **Close the books** through a date so past periods can't be changed, plus an **audit log** of every change
- **One-click backup**: a zip of the database plus all attached receipts
- **Optional password** so other people on your network can't open your books
- **Search everything** with Ctrl+K (or `/`): customers, invoices, bills, products, accounts, transactions and pages
- **Works on phones**: the sidebar folds into a ☰ menu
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

## Settings (environment variables)
| Variable | What it does |
|---|---|
| `BOOKNEST_DB` | Where the database file lives (default: `booknest.db` next to `app.py`) |
| `BOOKNEST_FILES` | Folder for receipt attachments (default: `booknest-attachments` next to the database) |
| `BOOKNEST_PASSWORD` | Turns on the login page with this password |
| `BOOKNEST_SECRET` | Key that signs the login cookie. Set it so logins survive a restart. |
| `PORT` | Port to listen on (default 5000) |

```sh
BOOKNEST_PASSWORD="choose-a-long-one" BOOKNEST_SECRET="$(python -c 'import secrets;print(secrets.token_hex(32))')" python app.py
```

**Sharing note:** a shared invoice link works for anyone who has it, even with a password set. Only share it with the customer, and turn it off when you no longer need it.

**Note on speed:** BookNest uses one SQLite file, so requests take turns on the database (one at a time). That is plenty for one small business; AI calls happen outside that queue so they don't block the rest of the app.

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
| `templates/` | Printable invoice and statement pages, login page |
| `seed_demo.py` | Demo data |
| `tests/` | pytest suite for the ledger and the web API |

> BookNest is a learning project, not tax advice. Have an accountant review
> your books before you file.

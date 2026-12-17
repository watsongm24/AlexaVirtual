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
- **Bank/card import** from CSV or **OFX/QFX** (the “Quicken/Money” download most banks offer): keyword rules, duplicate detection, and a **review queue**
- **Transfer matching** 🔁: money moved between your own accounts shows up in both bank files. The review queue spots the pairs (same amount, opposite direction, different accounts, within 4 days) and merges each into one transfer, so it isn't counted as income and an expense.
- **Split transactions** ✂: share one payment between several categories (a Costco run = supplies + team lunch), with a live “left to assign” check
- **Journal entries** for transfers and corrections, with a live debits = credits check
- **Transaction search** by text, date range and account
- **Invoices & customers**: products & services, **sales tax**, **partial payments**, a **printable invoice / PDF**, and overdue tracking
- **Sales receipts**: tick “Paid on the spot” on the invoice form for a counter, market or card-reader sale. It's recorded as paid straight into the account you pick (no customer needed: it goes to “Walk-in customer”), with stock and sales tax handled like any invoice.
- **Void invoices** sent by mistake: the entry is reversed, the history is kept
- **Shareable invoice links** 🔗: one click copies a private link your customer can open without logging in. Turn it off any time and the link stops working.
- **Customer portal** 🔗: one private link per customer showing all their invoices, credits and what they owe, made for phones. Turn it off any time.
- **Late fees** (optional): a percent of what's owed and/or a flat fee, after a grace period. BookNest shows which overdue invoices qualify and creates one small late-fee invoice each, once per invoice, never a fee on a fee.
- **Payment habits**: each customer shows how many days they usually take to pay
- **Overdue reminders**: one click opens a polite, pre-written reminder email in your own mail app
- **Credit notes** for refunds, discounts and returns, which lower what the customer owes
- **Customer statements**: a printable statement of account per customer (opening balance, activity, amount due)
- **Time tracking** ⏱: a start/stop timer (it keeps running if you close the page, and shows in the sidebar) or hours typed in as `1.5` or `1:30`. **Bill these hours** turns a customer's unbilled time into an invoice, one line per entry. Voiding that invoice makes the hours billable again.
- **Estimates (quotes)** that turn into invoices with one click
- **Projects (job costing)** 📁: tag invoices, bills, expenses, purchase orders and hours to a job and see its income, costs, profit, margin, how much of the cost budget is used, and hours not invoiced yet. Pick the project on any form, or add entries you already recorded. Billing a project's hours puts the invoice on the project too.
- **Progress billing**: invoice part of an estimate now (a 40% deposit, a milestone) and the rest later. The estimate shows a bar of how much is invoiced, and the invoices always add up to the estimate to the cent. Voiding one of them makes that part billable again.
- **Bills & vendors**, with partial payments; flag contractors as **1099** vendors
- **Purchase orders**: order from a vendor (a printable PO to send them), then turn it into a bill with one click when the goods arrive, with the real amount if it changed. POs aren't in your books until they're billed.
- **What can I pay now?** 💸: open bills due in the next two weeks, oldest first, marked “safe to pay” while your bank balance stays above a cushion you choose. Tick and pay them all in one click.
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
- **Why did profit change?** 📊: pick a month and see it next to the month before: a plain-English summary, the accounts that helped or hurt profit (biggest first, as bars and as a table) and which customers you invoiced more or less. The month in progress is compared “so far” with the same days of last month. Works without AI.
- **Books health check** 🩺: a 0–100 score with a to-do list, biggest problems first: unreviewed imports, “Uncategorized” entries, accounts not reconciled in 45 days, $75+ expenses without a receipt, overdue invoices and bills, bank accounts below zero, possible double payments, last year not closed, old unbilled hours. Each item shows the points it costs and a Fix → button.
- **Money calendar** 📅: a month view of money in and out. Past days show what really moved through your bank and cards; coming days show what's expected (invoices, bills, recurring items) plus estimated-tax due dates. Click a day for the details; there's also a table view.
- **Insights** on the dashboard: spending spikes, possible double payments, customers who pay late, relying too much on one customer, profit margin, cash runway, and a warning if the forecast dips below $0
- **Where the money goes**: your biggest expense categories this year as a bar list
- **Quarterly taxes** 🧾: what to put aside from each quarter's profit (you choose the percent), the IRS due dates, a reminder on the dashboard 30 days ahead, and a place to record payments (kept out of your expenses). A savings guide, not a tax calculation.
- **Close the books** through a date so past periods can't be changed, plus an **audit log** of every change
- **Accountant packet** 📦 (Reports page): one zip for the year with the P&L, balance sheet, trial balance, general ledger, unpaid invoices and bills, sales tax, 1099s, mileage, inventory, and every receipt, plus a README explaining each file
- **One-click backup**: a zip of the database plus all attached receipts
- **Automatic daily backups** 🛟: a backup when the app starts and every 24 hours, the newest 30 kept, listed with download links in Settings
- **Optional password** so other people on your network can't open your books
- **Grouped menu**: Sales, Spending, Banking, and Planning & reports
- **Search everything** with Ctrl+K (or `/`): customers, invoices, bills, products, accounts, transactions and pages
- **Works on phones**: the sidebar folds into a ☰ menu
- **Installable app** 📲: add BookNest to your phone's home screen or your computer's dock (Install in the browser's menu). It opens without a connection and shows a banner until you're back online. Only the app's own code is stored for offline use: your numbers always come live from the server.
- **Dark/light mode**
- **Optional AI (Claude)**: suggests categories for imported transactions (you still confirm them), reads receipts, and **chats about your books**: follow-up questions, answers in Markdown (tables, lists), any language, a copy button, and suggested questions to start. The chat is kept in your browser per company; ＋ New chat clears it.
  **Do things by typing**: “I spent $42.50 on printer ink”, “Invoice Riverside $300 for website updates” or “Log 2 hours for Acme”. Claude proposes the entry as a card; nothing is saved until you press **Do it**, which goes through the same checks as the normal forms. Ids Claude didn't get from your books are thrown away.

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
| `BOOKNEST_BACKUPS` | Folder for automatic backups (default: `booknest-backups` next to the database). A synced folder (Dropbox, iCloud, OneDrive) keeps copies off this computer. |
| `BOOKNEST_AUTO_BACKUP` | Set to `0` to turn automatic backups off |
| `PORT` | Port to listen on (default 5000) |

```sh
BOOKNEST_PASSWORD="choose-a-long-one" BOOKNEST_SECRET="$(python -c 'import secrets;print(secrets.token_hex(32))')" python app.py
```

**Sharing note:** a shared invoice or portal link works for anyone who has it, even with a password set. Only share it with the customer, and turn it off when you no longer need it.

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
| `ai.py` | Optional Claude helpers (categorize, chat, receipt reading) |
| `static/` | Front end: plain HTML/CSS/JS, no build step |
| `templates/` | Printable invoice and statement pages, login page |
| `seed_demo.py` | Demo data |
| `tests/` | pytest suite for the ledger and the web API |

> BookNest is a learning project, not tax advice. Have an accountant review
> your books before you file.

"""
seed_demo.py - Fill a database with a made-up company so you can explore.

    python seed_demo.py            # writes demo data into booknest.db
Then start the app with `python app.py`.
"""

import os
from datetime import date, timedelta

from ledger import Ledger

HERE = os.path.dirname(os.path.abspath(__file__))
lg = Ledger(os.environ.get("BOOKNEST_DB", os.path.join(HERE, "booknest.db")))
cid = lg.create_company("Maple Street Design (demo)")
A = lambda code: lg.account_by_code(cid, code)["id"]   # account id by code
d = lambda days_ago: (date.today() - timedelta(days=days_ago)).isoformat()

# Owner starts the business with $15,000
lg.simple_entry(cid, d(170), "Owner investment", 1_500_000, A("1000"), A("3000"))

# Rules so imports file themselves
for kw, code in [("adobe", "6500"), ("google ads", "6000"), ("comcast", "6700"), ("stripe", "4000")]:
    lg.add_rule(cid, kw, A(code))

# Six months of recurring activity
for month in range(6):
    base = 165 - month * 30
    lg.simple_entry(cid, d(base), "Rent - studio", -180_000, A("1000"), A("6400"))
    lg.simple_entry(cid, d(base - 2), "Adobe Creative Cloud", -5_999, A("2000"), A("6500"))
    lg.simple_entry(cid, d(base - 5), "Stripe payout", 220_000 + month * 35_000, A("1000"), A("4000"))
    lg.simple_entry(cid, d(base - 9), "Google Ads", -40_000, A("2000"), A("6000"))

# Products & services
logo = lg.create_item(cid, "Logo package", 180_000, A("4100"), "Logo design, 3 concepts + revisions")
page = lg.create_item(cid, "Website page", 35_000, A("4100"), "Designed and built web page")
prints = lg.create_item(cid, "Printed menus (box of 50)", 6_500, A("4000"))

# Customers and invoices (one paid, one open, one overdue)
acme = lg.create_customer(cid, "Acme Bakery", "owner@acme.example")
river = lg.create_customer(cid, "Riverside Dental", "office@riverside.example")
i1 = lg.create_invoice(cid, acme, d(60), d(30), [{"item_id": logo}])
lg.pay_invoice(cid, i1, d(35), A("1000"))
i2 = lg.create_invoice(cid, river, d(45), d(15), [{"item_id": page, "quantity": 6}])
lg.pay_invoice(cid, i2, d(12), A("1000"), amount=50_000)     # a partial payment
lg.create_invoice(cid, acme, d(5), (date.today() + timedelta(days=25)).isoformat(),
                  [{"description": "Menu redesign (hours)", "quantity": "12.5", "unit_price": "95"},
                   {"item_id": prints, "quantity": 4}], tax_rate="7")

# A vendor bill
printer = lg.create_vendor(cid, "Print Shop Co")
lg.create_bill(cid, printer, "PS-2231", d(10), (date.today() + timedelta(days=20)).isoformat(), 42_500, A("5000"))

# Physical products with inventory tracking. Stock comes in at a cost, and
# each sale moves that cost from Inventory to Cost of Goods Sold.
tote = lg.create_item(cid, "Branded tote bag", 1_800, A("4000"), "Canvas tote with your logo",
                      track_inventory=True, reorder_point=20)
stickers = lg.create_item(cid, "Sticker pack", 500, A("4000"), "10 vinyl stickers",
                          track_inventory=True, reorder_point=10)
lg.receive_inventory(cid, stickers, d(90), 20, 120, A("3000"), "Stock owned before using BookNest")
lg.receive_inventory(cid, tote, d(50), 40, 600, A("1000"), "Supplier order #881")
lg.receive_inventory(cid, tote, d(20), 25, 700, A("2000"), "Supplier order #904")
lg.create_invoice(cid, river, d(15), d(-15), [{"item_id": tote, "quantity": 12}, {"item_id": stickers, "quantity": 16}])

# Business driving for the mileage deduction
for days, miles, purpose, frm, to, rt in [
        (70, "14.2", "Logo presentation", "Studio", "Acme Bakery", True),
        (44, "8.5", "Photo shoot", "Studio", "Riverside Dental", True),
        (30, "22", "Print shop proof check", "Studio", "Print Shop Co", False),
        (6, "14.2", "Menu redesign kickoff", "Studio", "Acme Bakery", True)]:
    lg.add_trip(cid, d(days), miles, purpose, frm, to, rt)

# A freelance contractor (1099) who was paid this year, for the 1099 report.
# Their bill goes to 6800 (Contractors) and is paid in full from checking.
freelancer = lg.create_vendor(cid, "Jordan Lee (freelance illustrator)", "jordan@example.com", is_1099=True)
fb = lg.create_bill(cid, freelancer, "JL-07", d(40), d(25), 85_000, A("6800"))
lg.pay_bill(cid, fb, d(26), A("1000"))

# A $100 credit note on Riverside's partly paid invoice (a goodwill discount)
lg.create_credit_note(cid, i2, d(10), 10_000, "Goodwill discount for late delivery")

# A bank import with a couple of unknown transactions for the review queue
lg.import_bank_csv(cid, f"""Date,Description,Amount
{d(3)},COMCAST BUSINESS,-129.99
{d(2)},SQ *CORNER CAFE,-18.40
{d(1)},Venmo transfer from J Smith,250.00
""", A("1000"))

# An estimate waiting for the customer's answer
lg.create_estimate(cid, river, d(4), (date.today() + timedelta(days=26)).isoformat(),
                   [{"item_id": page, "quantity": 3}, {"description": "Photography (half day)", "unit_price": "600"}])

# A recurring expense: creates one transaction per month automatically
lg.create_recurring(cid, "transaction", "Web hosting", "monthly", d(150),
                    {"description": "Web hosting", "amount": -2_900,
                     "bank_account_id": A("2000"), "category_account_id": A("6500")})
lg.run_recurring(cid)

# Monthly budgets
for code, monthly in [("6000", 35_000), ("6400", 180_000), ("6500", 8_000), ("4000", 300_000)]:
    lg.set_budget(cid, A(code), monthly)

# Time tracking: hours for Acme, some already billed and some still to bill
for days, hours, what in [(12, "3", "Menu layout drafts"), (11, "1:45", "Client call + revisions")]:
    lg.add_time(cid, acme, d(days), hours, what, 9_500)
lg.bill_time(cid, acme, d(10), d(-20))
for days, hours, what in [(5, "2.5", "Spring promo poster"), (3, "0:40", "Social media sizes"), (1, "1.25", "Poster revisions")]:
    lg.add_time(cid, acme, d(days), hours, what, 9_500)
lg.add_time(cid, river, d(2), "2", "Brochure photo selection", 8_000)

# One card payment split between two categories
lg.split_entry(cid, d(8), "Costco run (supplies + team lunch)", -16_480, A("2000"), [(A("6300"), 11_230), (A("6200"), 5_250)])

# Late fees: 1.5% of what's owed, after 5 days of grace (not applied yet:
# the Invoices page shows which invoices would get one)
lg.set_late_fee_settings(cid, "1.5", 0, 5)

# A project (job costing): Acme's spring menu job. Its hours, the invoice for
# them and a printing bill are tagged, so the Projects page shows its profit.
menu = lg.create_project(cid, "Spring menu redesign", acme, 60_000)
for t in lg.list_time(cid)["entries"]:
    if t["customer_id"] == acme:
        lg.tag_project(cid, "time", t["id"], menu)
billed = next(i for i in lg.list_invoices(cid) if i["customer_id"] == acme and i["items"][0]["description"].endswith("Menu layout drafts"))
lg.tag_project(cid, "invoice", billed["id"], menu)
lg.tag_project(cid, "bill", next(b["id"] for b in lg.list_bills(cid) if b["reference"] == "PS-2231"), menu)

# A purchase order waiting for delivery (not in the books until it's billed)
lg.create_purchase_order(cid, printer, d(2), (date.today() + timedelta(days=9)).isoformat(),
                         [{"description": "Menu card stock, 100 sheets", "quantity": 4, "unit_cost": "38.50"}],
                         A("5000"), "Matte finish please", menu)

# Reconcile checking through ~2 months ago, so the reconcile screen has history
info = lg.reconcile_start(cid, A("1000"), d(60))
lg.reconcile_finish(cid, A("1000"), d(60), info["beginning_balance"] + sum(l["amount"] for l in info["lines"]),
                    [l["id"] for l in info["lines"]])

print(f"Demo company #{cid} created. Run: python app.py")

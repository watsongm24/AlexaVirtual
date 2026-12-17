// app.js - BookNest front end (plain JavaScript, no build step).
//
// How it works:
//   - `state` holds the current company, cached accounts/items, and the
//     filters each screen remembers.
//   - Each "view" is a function that fetches data from the Flask API and
//     returns HTML, which render() puts into <section id="view">.
//   - All user-supplied text goes through esc() before it's put in HTML,
//     so a transaction named "<script>" can't run code (XSS protection).

const state = {
  company: null, accounts: [], items: [], ai: false, view: "dashboard", chat: [],
  txFilter: {},            // transaction search filters
  registerAccount: null,   // account shown in the register view
  rec: null,               // reconciliation in progress
};
const $ = (sel) => document.querySelector(sel);
const today = () => new Date().toISOString().slice(0, 10);
const inDays = (n) => new Date(Date.now() + n * 864e5).toISOString().slice(0, 10);

// ---------------------------------------------------------------- utilities
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
// Cents (integer) -> "$1,234.56"
function money(cents) {
  return ((cents || 0) / 100).toLocaleString(undefined, { style: "currency", currency: "USD" });
}
// "1,234.56" -> 123456 cents (for live totals in the browser; the server re-checks)
const cents = (text) => Math.round(parseFloat(String(text).replace(/[$,]/g, "")) * 100) || 0;

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (isError ? " error" : "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.add("hidden"), 3500);
}
// One wrapper around fetch(): shows the spinner, parses JSON, surfaces errors.
async function api(path, options = {}) {
  $("#loader").classList.remove("hidden");
  try {
    // File uploads go as FormData: the browser then sets the multipart
    // Content-Type itself, so we must NOT set the JSON header for them.
    const isUpload = options.body instanceof FormData;
    const res = await fetch(path, {
      method: options.method || "GET",
      headers: isUpload ? {} : { "Content-Type": "application/json" },
      body: isUpload ? options.body : options.body ? JSON.stringify(options.body) : undefined,
    });
    if (res.status === 401) { location.href = "/login"; throw new Error("Please log in"); }
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data;
  } catch (err) {
    toast(err.message, true);
    throw err;
  } finally {
    $("#loader").classList.add("hidden");
  }
}
const cap = (p) => `/api/${state.company}${p}`; // company-scoped API path
const formData = (el) => Object.fromEntries(new FormData(el).entries());
const qs = (obj) => new URLSearchParams(Object.entries(obj).filter(([, v]) => v)).toString();

// <option> lists for account pickers. `types` filters AND orders the list:
// accounts are grouped under a heading per type, in the order given, so the
// first type's first account is the default choice.
const TYPE_LABELS = { asset: "Assets", liability: "Liabilities", equity: "Equity", income: "Income", expense: "Expenses" };
function accountOptions(types, selected, blank) {
  const order = types || ["asset", "liability", "equity", "income", "expense"];
  const option = (a) => `<option value="${a.id}" ${String(a.id) === String(selected) ? "selected" : ""}>${esc(a.code)} · ${esc(a.name)}</option>`;
  return (blank ? `<option value="">${blank}</option>` : "") + order.map((type) => {
    const list = state.accounts.filter((a) => a.type === type);
    return list.length ? `<optgroup label="${TYPE_LABELS[type]}">${list.map(option).join("")}</optgroup>` : "";
  }).join("");
}
const BANKS = ["asset", "liability"];          // where money moves in/out
const CATEGORIES = ["expense", "income", "equity"];  // expenses first: the most common choice
// Bank & card accounts (not A/R or A/P, which are handled by invoices/bills)
const bankAccounts = () => state.accounts.filter((a) =>
  (a.type === "asset" && a.code < "1200") || (a.type === "liability" && a.code === "2000"));

const statusPill = (doc) => doc.status === "void" ? `<span class="pill muted-pill">Void</span>`
  : doc.status === "paid" ? `<span class="pill">Paid</span>`
  : doc.overdue ? `<span class="pill bad">Overdue</span>`
  : doc.status === "partial" ? `<span class="pill warn">Partly paid</span>`
  : `<span class="pill warn">Open</span>`;

// ------------------------------------------------------------- tiny Markdown
// Enough Markdown for AI answers: headings, bold, bullets, paragraphs.
function markdown(text) {
  const lines = esc(text).split("\n");
  let html = "", inList = false;
  for (const line of lines) {
    const bullet = line.match(/^\s*[-*] (.*)/);
    if (bullet && !inList) { html += "<ul>"; inList = true; }
    if (!bullet && inList) { html += "</ul>"; inList = false; }
    if (bullet) html += `<li>${bullet[1]}</li>`;
    else if (/^#{1,3} /.test(line)) html += `<h3>${line.replace(/^#+ /, "")}</h3>`;
    else if (line.trim()) html += `<p>${line}</p>`;
  }
  if (inList) html += "</ul>";
  return html.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
}

// ===================================================================== VIEWS
const views = {
  // ---------------------------------------------------------------- dashboard
  async dashboard() {
    const [d, ins, fc] = await Promise.all([api(cap("/dashboard")), api(cap("/insights")), api(cap("/forecast?days=90"))]);
    const max = Math.max(1, ...d.months.flatMap((m) => [m.income, m.expenses]));
    return `
      <h1>Dashboard</h1>
      <div class="grid">
        ${stat("Cash in bank", d.cash)}
        ${stat("Customers owe you", d.receivable, d.overdue ? `${money(d.overdue)} overdue` : "")}
        ${stat("You owe vendors", d.payable)}
        ${stat("Net income (YTD)", d.ytd_net)}
      </div>
      <div class="two">
        <div class="card"><h2>Insights <span class="small muted">found in your numbers</span></h2>
          ${ins.length ? `<ul class="insights">${ins.slice(0, 6).map(insightItem).join("")}</ul>`
            : `<p class="muted">Nothing unusual. Insights appear as your books fill up.</p>`}</div>
        <div class="card"><h2>Where the money goes <span class="small muted">this year</span></h2>
          ${spendBars(d.top_expenses)}</div>
      </div>
      <div class="card link-card" onclick="go('forecast')" title="Open the cash forecast">
        <h2>Cash in 90 days <span class="small muted">if nothing new happens</span></h2>
        <div class="row" style="align-items:baseline">
          <div class="stat"><div class="value ${fc.ending_cash < 0 ? "neg" : ""}">${money(fc.ending_cash)}</div></div>
          <div class="small muted">Lowest point ${money(fc.low.balance)} on ${esc(fc.low.date)}
            ${fc.first_negative ? `<br><span class="pill bad">⚠ could go below $0 on ${esc(fc.first_negative)}</span>` : ""}</div>
          <button class="small ghost" style="flex:0 0 auto">See forecast →</button>
        </div></div>
      ${d.low_stock.length ? `<div class="card">📦 <strong>Running low:</strong>
        ${d.low_stock.map((i) => `${esc(i.name)} (${i.qty_on_hand} left)`).join(", ")}
        <button class="small" onclick="go('products')">Restock</button></div>` : ""}
      ${d.to_review ? `<div class="card">📥 <strong>${d.to_review}</strong> imported transaction(s) need review.
        <button class="small" onclick="go('review')">Review now</button></div>` : ""}
      <div class="card">
        <h2>Money in vs. money out (last 6 months)</h2>
        <div class="chart">
          ${d.months.map((m) => `
            <div class="m" title="${esc(m.month)}: in ${money(m.income)}, out ${money(m.expenses)}">
              <div class="bars">
                <div class="bar in" style="height:${(m.income / max) * 100}%"></div>
                <div class="bar out" style="height:${(m.expenses / max) * 100}%"></div>
              </div>
              <div class="small muted">${esc(m.month)}</div>
            </div>`).join("")}
        </div>
        <div class="small muted"><span class="pos">■</span> income &nbsp; <span class="neg">■</span> expenses</div>
      </div>`;
  },

  // ------------------------------------------------------------- transactions
  async transactions() {
    const f = state.txFilter;
    const txns = await api(cap("/transactions?" + qs(f)));
    state.lastTxns = txns;
    return `
      <h1>Transactions</h1>
      <div class="two">
        <form class="card" id="quickForm">
          <h2>Quick entry</h2>
          <div class="row"><input type="date" name="date" value="${today()}" required>
            <input name="amount" placeholder="Amount (-50.00 = spent)" required></div>
          <input name="description" placeholder="Description" style="width:100%;margin-bottom:8px" required>
          <div class="row">
            <select name="bank_account_id">${accountOptions(BANKS)}</select>
            <select name="category_account_id">${accountOptions(CATEGORIES)}</select>
          </div>
          <button>Save</button>
        </form>
        <form class="card" id="importForm">
          <h2>Import bank / card CSV</h2>
          <p class="small muted">Needs Date, Description, and Amount (or Debit/Credit) columns. Re-importing the same file is safe: duplicates are skipped.</p>
          <input type="file" id="csvFile" accept=".csv" style="width:100%;margin-bottom:8px">
          <div class="row"><select name="bank_account_id">${accountOptions(BANKS)}</select>
            ${state.ai ? `<label class="small"><input type="checkbox" name="use_ai" checked> Let AI suggest categories</label>` : ""}</div>
          <button>Import</button>
        </form>
      </div>

      <form class="card" id="receiptForm">
        <h2>📷 Snap a receipt <span class="small muted">${state.ai ? "Claude reads it and fills in the form. Check it, then save." : "Attach the photo and fill in the details."}</span></h2>
        <div class="two" style="margin:0">
          <div>
            <input type="file" id="receiptFile" accept="image/*,.pdf" capture="environment" style="width:100%;margin-bottom:8px">
            <div id="receiptPreview" class="receipt-preview muted small">No receipt chosen yet.</div>
          </div>
          <div>
            <div class="row"><input type="date" name="date" id="rDate" value="${today()}" required>
              <input name="amount" id="rTotal" placeholder="Total paid" required></div>
            <input name="description" id="rDesc" placeholder="Vendor and what you bought" style="width:100%;margin-bottom:8px" required>
            <div class="row"><select name="bank_account_id" title="Paid from">${accountOptions(BANKS)}</select>
              <select name="category_account_id" id="rCat">${accountOptions(CATEGORIES)}</select></div>
            <button>Save expense with receipt</button>
          </div>
        </div>
      </form>

      <form class="card" id="journalForm">
        <h2>Journal entry <span class="small muted">for anything else: transfers, corrections, depreciation…</span></h2>
        <div class="row"><input type="date" name="date" value="${today()}" required style="max-width:170px">
          <input name="description" placeholder="Description" required></div>
        <div id="jLines">${journalLine()}${journalLine()}</div>
        <div class="row" style="justify-content:space-between">
          <button type="button" class="ghost small" id="addJLine" style="flex:0 0 auto">+ Line</button>
          <span id="jDiff" class="small"></span>
        </div>
        <button>Post entry</button>
      </form>

      <div class="card"><h2>Journal</h2>
        <form id="txSearch" class="row">
          <input name="q" placeholder="Search description…" value="${esc(f.q)}">
          <input type="date" name="start" value="${esc(f.start)}" title="From">
          <input type="date" name="end" value="${esc(f.end)}" title="To">
          <select name="account_id">${accountOptions(null, f.account_id, "All accounts")}</select>
          <button>Search</button>
          <button type="button" class="ghost" id="clearSearch">Clear</button>
        </form>
        <div class="row" style="justify-content:space-between">
          <span class="small muted">${txns.length} transaction(s)</span>
          <a href="${cap("/export/transactions.csv")}"><button type="button" class="ghost small">⬇ Export CSV for accountant</button></a>
        </div>
        ${txnTable(txns, true)}
      </div>`;
  },

  // ------------------------------------------------------------- review queue
  async review() {
    const txns = await api(cap("/transactions?unreviewed=1"));
    if (!txns.length) return `<h1>Review queue</h1><div class="card">🎉 All caught up. Nothing to review.</div>`;
    return `
      <h1>Review queue</h1>
      <p class="muted">Imported transactions that no rule matched. Pick a category, and tick “remember” to create a rule so it's automatic next time.</p>
      <div class="card"><table>
        <tr><th>Date</th><th>Description</th><th class="num">Amount</th><th>Category</th><th></th></tr>
        ${txns.map((t) => {
          const bank = t.lines.find((l) => ["asset", "liability"].includes(l.type)) || t.lines[0];
          const cat = t.lines.find((l) => l !== bank);
          return `<tr data-id="${t.id}">
            <td>${esc(t.date)}</td><td>${esc(t.description)}</td>
            <td class="num ${bank.amount < 0 ? "neg" : "pos"}">${money(bank.amount)}</td>
            <td><select class="cat">${accountOptions(CATEGORIES, cat?.account_id)}</select>
              <label class="small muted"><input type="checkbox" class="remember"> remember</label></td>
            <td><button class="small" data-confirm="${t.id}">✓ Confirm</button></td></tr>`;
        }).join("")}
      </table></div>`;
  },

  // ------------------------------------------------------------------ invoices
  async invoices() {
    const [customers, invoices, creditNotes, habits] = await Promise.all([api(cap("/customers")), api(cap("/invoices")),
      api(cap("/credit-notes")), api(cap("/customers/habits"))]);
    state.items = await api(cap("/items"));
    return `
      <h1>Invoices &amp; customers</h1>
      <div class="two">
        <form class="card" id="invoiceForm">
          <h2>New invoice</h2>
          ${customers.length ? `
          <div class="row"><select name="customer_id">${customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select></div>
          <div class="row"><label class="small">Issued <input type="date" name="issue_date" value="${today()}"></label>
            <label class="small">Due <input type="date" name="due_date" value="${inDays(30)}"></label></div>
          <div id="items">${itemRow()}</div>
          <div class="row"><button type="button" class="ghost small" id="addItem" style="flex:0 0 auto">+ Line item</button>
            <label class="small" style="text-align:right">Sales tax % <input name="tax_rate" id="taxRate" value="0" style="max-width:80px"></label></div>
          <div class="totals-box small" id="invTotals"></div>
          <button>Create invoice</button>` : `<p class="muted">Add a customer first →</p>`}
        </form>
        <div class="card">
          <h2>Customers</h2>
          <form id="customerForm" class="row"><input name="name" placeholder="Name" required><input name="email" placeholder="Email"><button>Add</button></form>
          <table>${customers.map((c) => `<tr><td>${esc(c.name)}<div class="small muted">${esc(c.email)}</div>
            ${habits[c.id] ? `<div class="small ${habits[c.id].days_late >= 7 ? "neg" : "muted"}" title="Average over ${habits[c.id].invoices} paid invoice(s)">
              pays in ~${habits[c.id].days_to_pay} days${habits[c.id].days_late > 0 ? ` (${habits[c.id].days_late} late)` : " ✓ on time"}</div>` : ""}</td><td class="num">${money(c.balance)}</td>
            <td><a class="small" href="/statement/${state.company}/${c.id}" target="_blank" title="Printable statement of account">Statement</a></td></tr>`).join("")}</table>
        </div>
      </div>
      <div class="card"><h2>All invoices</h2><table>
        <tr><th>#</th><th>Customer</th><th>Issued</th><th>Due</th><th class="num">Total</th><th class="num">Balance due</th><th>Status</th><th></th></tr>
        ${invoices.map((i) => `<tr>
          <td><a href="/invoice/${state.company}/${i.id}" target="_blank" title="Open printable invoice">${esc(i.number)}</a></td>
          <td>${esc(i.customer_name)}</td><td>${esc(i.issue_date)}</td><td>${esc(i.due_date)}</td>
          <td class="num">${money(i.total)}</td><td class="num">${money(i.balance_due)}</td>
          <td>${statusPill(i)}</td>
          <td style="white-space:nowrap">${i.balance_due > 0 ? `<button class="small" data-pay="invoice" data-id="${i.id}" data-due="${i.balance_due}" data-label="${esc(i.number)}">Receive payment</button>
            <button class="small ghost" data-pay="credit" data-id="${i.id}" data-due="${i.balance_due}" data-label="${esc(i.number)}" title="Refund, discount or returned goods">Credit</button>` : ""}
            ${i.overdue && i.customer_email ? `<a class="small" href="${reminderLink(i)}" title="Opens a reminder email in your mail app">✉ Remind</a>` : ""}
            <button class="small ghost" data-share="${i.id}" data-label="${esc(i.number)}" title="${i.share_token ? "Shared: click to copy the link again" : "Make a link your customer can open"}">🔗${i.share_token ? " Shared" : ""}</button>
            ${i.share_token ? `<button class="small ghost" data-unshare="${i.id}" title="Turn the link off">✕ link</button>` : ""}
            ${i.status !== "void" && !i.paid && !i.credited ? `<button class="small ghost" data-void="${i.id}" data-label="${esc(i.number)}" title="Cancel an invoice sent by mistake">Void</button>` : ""}</td></tr>`).join("")}
      </table></div>
      ${creditNotes.length ? `<div class="card"><h2>Credit notes</h2><table>
        <tr><th>#</th><th>Date</th><th>Invoice</th><th>Customer</th><th>Reason</th><th class="num">Amount</th></tr>
        ${creditNotes.map((n) => `<tr><td>${esc(n.number)}</td><td>${esc(n.date)}</td><td>${esc(n.invoice_number)}</td>
          <td>${esc(n.customer_name)}</td><td>${esc(n.reason)}</td><td class="num">${money(n.amount)}</td></tr>`).join("")}
      </table></div>` : ""}`;
  },

  // ------------------------------------------------------- products & services
  async products() {
    const [items, inv] = await Promise.all([api(cap("/items")), api(cap("/inventory"))]);
    state.items = items;
    return `
      <h1>Products &amp; services</h1>
      <p class="muted">Save the things you sell so invoices fill in the description and price for you.
        Tick <em>track inventory</em> for physical products: BookNest then counts stock and records what each sale cost you.</p>
      <div class="two">
        <form class="card" id="itemForm"><h2>New product or service</h2>
          <div class="row"><input name="name" placeholder="Name" required><input name="price" placeholder="Sale price" required></div>
          <input name="description" placeholder="Description shown on invoices" style="width:100%;margin-bottom:8px">
          <div class="row"><select name="income_account_id">${accountOptions(["income"])}</select></div>
          <div class="row">
            <label class="small" style="flex:0 0 auto"><input type="checkbox" name="track_inventory" id="trackInv"> Track inventory</label>
            <label class="small">Reorder when at or below <input name="reorder_point" value="0" style="max-width:70px"></label>
            <button style="flex:0 0 auto">Add</button></div>
        </form>
        <div class="card"><h2>Inventory value</h2>
          <div class="stat"><div class="value">${money(inv.total_value)}</div></div>
          <p class="small muted">${inv.rows.length} tracked product(s) at average cost.
            ${inv.rows.length ? (inv.ties ? `<span class="pill">matches the Inventory account ✓</span>`
              : `<span class="pill bad">differs from the Inventory account (${money(inv.book_value)})</span>`) : ""}</p>
          <p class="small muted">Start by clicking <strong>Receive</strong> on a product to record the stock you have.
            For stock you already owned, choose <em>Owner's Equity</em> as how you paid.</p>
        </div>
      </div>
      <div class="card"><table>
        <tr><th>Name</th><th>Income account</th><th class="num">Price</th><th class="num">In stock</th>
          <th class="num">Avg. cost</th><th class="num">Stock value</th><th></th></tr>
        ${items.map((it) => `<tr><td>${esc(it.name)}<div class="small muted">${esc(it.description)}</div></td>
          <td>${esc(it.account_name)}</td><td class="num">${money(it.price)}</td>
          ${it.track_inventory ? `
            <td class="num">${it.qty_on_hand} ${it.qty_on_hand <= it.reorder_point ? `<span class="pill bad" title="At or below ${it.reorder_point}">low</span>` : ""}</td>
            <td class="num">${money(it.avg_cost)}</td><td class="num">${money(it.qty_on_hand * it.avg_cost)}</td>
            <td style="white-space:nowrap"><button class="small" data-stock="receive" data-id="${it.id}" data-name="${esc(it.name)}" data-cost="${it.avg_cost}">Receive</button>
              <button class="small ghost" data-stock="count" data-id="${it.id}" data-name="${esc(it.name)}" data-qty="${it.qty_on_hand}">Count</button>
              <button class="small ghost" data-history="${it.id}" data-name="${esc(it.name)}" title="Stock history">⏱</button></td>`
          : `<td class="num muted">-</td><td></td><td></td><td></td>`}</tr>`).join("") || `<tr><td class="muted">Nothing yet.</td></tr>`}
      </table></div>`;
  },

  // --------------------------------------------------------------------- bills
  async bills() {
    const [vendors, bills] = await Promise.all([api(cap("/vendors")), api(cap("/bills"))]);
    return `
      <h1>Bills &amp; vendors</h1>
      <div class="two">
        <form class="card" id="billForm">
          <h2>Enter a bill</h2>
          ${vendors.length ? `
          <div class="row"><select name="vendor_id">${vendors.map((v) => `<option value="${v.id}">${esc(v.name)}</option>`).join("")}</select>
            <input name="reference" placeholder="Vendor's bill #"></div>
          <div class="row"><label class="small">Bill date <input type="date" name="bill_date" value="${today()}"></label>
            <label class="small">Due <input type="date" name="due_date" value="${inDays(30)}"></label></div>
          <div class="row"><input name="amount" placeholder="Amount" required><select name="account_id">${accountOptions(["expense", "asset"])}</select></div>
          <button>Save bill</button>` : `<p class="muted">Add a vendor first →</p>`}
        </form>
        <div class="card">
          <h2>Vendors</h2>
          <form id="vendorForm" class="row"><input name="name" placeholder="Name" required><input name="email" placeholder="Email">
            <label class="small" title="Independent contractor you may need to send a 1099-NEC"><input type="checkbox" name="is_1099"> 1099</label><button>Add</button></form>
          <table>${vendors.map((v) => `<tr><td>${esc(v.name)}<div class="small muted">${esc(v.email)}</div></td><td class="num">${money(v.balance)}</td>
            <td><label class="small muted" title="Track payments for the 1099 contractor report"><input type="checkbox" data-v1099="${v.id}" ${v.is_1099 ? "checked" : ""}> 1099</label></td></tr>`).join("")}</table>
        </div>
      </div>
      <div class="card"><h2>All bills</h2><table>
        <tr><th>Vendor</th><th>Ref</th><th>Category</th><th>Due</th><th class="num">Amount</th><th class="num">Balance due</th><th>Status</th><th></th></tr>
        ${bills.map((b) => `<tr>
          <td>${esc(b.vendor_name)}</td><td>${esc(b.reference)}</td><td>${esc(b.account_name)}</td><td>${esc(b.due_date)}</td>
          <td class="num">${money(b.total)}</td><td class="num">${money(b.balance_due)}</td>
          <td>${statusPill(b)}</td>
          <td>${b.balance_due > 0 ? `<button class="small" data-pay="bill" data-id="${b.id}" data-due="${b.balance_due}" data-label="bill ${esc(b.reference)}">Pay</button>` : ""}</td></tr>`).join("")}
      </table></div>`;
  },

  // ----------------------------------------------------------------- estimates
  async estimates() {
    const [customers, ests] = await Promise.all([api(cap("/customers")), api(cap("/estimates"))]);
    state.items = await api(cap("/items"));
    const pill = (e) => e.status === "invoiced" ? `<span class="pill">Invoiced · ${esc(e.invoice_number)}</span>`
      : e.status === "declined" ? `<span class="pill bad">Declined</span>`
      : e.expired ? `<span class="pill warn">Expired</span>` : `<span class="pill warn">Open</span>`;
    return `
      <h1>Estimates</h1>
      <p class="muted">Quotes for customers. They don't affect your books until you turn one into an invoice.</p>
      <form class="card" id="estimateForm">
        <h2>New estimate</h2>
        ${customers.length ? `
        <div class="row"><select name="customer_id">${customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select>
          <label class="small">Date <input type="date" name="issue_date" value="${today()}"></label>
          <label class="small">Valid until <input type="date" name="expiry_date" value="${inDays(30)}"></label></div>
        <div id="estItems">${itemRow()}</div>
        <div class="row"><button type="button" class="ghost small" data-additem="#estItems" style="flex:0 0 auto">+ Line item</button>
          <label class="small" style="text-align:right">Sales tax % <input name="tax_rate" id="estTax" value="0" style="max-width:80px"></label></div>
        <div class="totals-box small" id="estTotals"></div>
        <button>Create estimate</button>` : `<p class="muted">Add a customer on the Invoices page first.</p>`}
      </form>
      <div class="card"><table>
        <tr><th>#</th><th>Customer</th><th>Date</th><th>Valid until</th><th class="num">Total</th><th>Status</th><th></th></tr>
        ${ests.map((e) => `<tr><td>${esc(e.number)}</td><td>${esc(e.customer_name)}</td><td>${esc(e.issue_date)}</td>
          <td>${esc(e.expiry_date)}</td><td class="num">${money(e.total)}</td><td>${pill(e)}</td>
          <td style="white-space:nowrap">${e.status === "open" ? `<button class="small" data-est-invoice="${e.id}">→ Invoice</button>
            <button class="ghost small" data-est-status="declined" data-est-id="${e.id}">Declined</button>`
            : e.status === "declined" ? `<button class="ghost small" data-est-status="open" data-est-id="${e.id}">Reopen</button>` : ""}</td></tr>`).join("") ||
          `<tr><td colspan="7" class="muted">No estimates yet.</td></tr>`}
      </table></div>`;
  },

  // ----------------------------------------------------------------- recurring
  async recurring() {
    const [list, customers] = await Promise.all([api(cap("/recurring")), api(cap("/customers"))]);
    state.items = await api(cap("/items"));
    const status = (r) => r.last_error ? `<span class="pill bad" title="${esc(r.last_error)}">Paused: error</span>`
      : r.active ? `<span class="pill">Active</span>` : `<span class="pill warn">${r.end_date && r.next_date > r.end_date ? "Finished" : "Paused"}</span>`;
    return `
      <h1>Recurring</h1>
      <p class="muted">Set up things that repeat. When you open BookNest, anything that has come due is created automatically, including any it missed while the app was closed.</p>
      <div class="two">
        <form class="card" id="recTxnForm"><h2>Repeating expense or income</h2>
          <div class="row"><input name="name" placeholder="Description (e.g. Office rent)" required>
            <input name="amount" placeholder="Amount (-1500 = spent)" required></div>
          <div class="row"><select name="bank_account_id">${accountOptions(BANKS)}</select>
            <select name="category_account_id">${accountOptions(CATEGORIES)}</select></div>
          <div class="row"><select name="frequency">${freqOptions}</select>
            <label class="small">Starts <input type="date" name="start_date" value="${today()}" required></label>
            <label class="small">Ends (optional) <input type="date" name="end_date"></label></div>
          <button>Save schedule</button>
        </form>
        <form class="card" id="recInvForm"><h2>Repeating invoice</h2>
          ${customers.length ? `
          <div class="row"><input name="name" placeholder="Name (e.g. Monthly retainer)" required>
            <select name="customer_id">${customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select></div>
          <div id="recItems">${itemRow()}</div>
          <div class="row"><button type="button" class="ghost small" data-additem="#recItems" style="flex:0 0 auto">+ Line item</button>
            <label class="small">Tax % <input name="tax_rate" id="recTax" value="0"></label>
            <label class="small">Due after (days) <input name="due_days" value="30"></label></div>
          <div class="totals-box small" id="recTotals"></div>
          <div class="row"><select name="frequency">${freqOptions}</select>
            <label class="small">Starts <input type="date" name="start_date" value="${today()}" required></label>
            <label class="small">Ends (optional) <input type="date" name="end_date"></label></div>
          <button>Save schedule</button>` : `<p class="muted">Add a customer on the Invoices page first.</p>`}
        </form>
      </div>
      <div class="card"><h2>Schedules</h2><table>
        <tr><th>Name</th><th>Type</th><th>Repeats</th><th>Next</th><th class="num">Created</th><th>Status</th><th></th></tr>
        ${list.map((r) => `<tr><td>${esc(r.name)}${r.last_error ? `<div class="small neg">${esc(r.last_error)}</div>` : ""}</td>
          <td>${r.kind === "invoice" ? "Invoice" : "Transaction"}</td><td>${esc(r.frequency)}</td>
          <td>${r.active ? esc(r.next_date) : "–"}</td><td class="num">${r.runs_done}</td><td>${status(r)}</td>
          <td style="white-space:nowrap">${r.active ? `<button class="ghost small" data-rec-toggle="${r.id}" data-on="0">Pause</button>`
            : `<button class="ghost small" data-rec-toggle="${r.id}" data-on="1">Resume</button>`}
            <button class="ghost small" data-rec-delete="${r.id}">✕</button></td></tr>`).join("") ||
          `<tr><td colspan="7" class="muted">No schedules yet.</td></tr>`}
      </table></div>`;
  },

  // ------------------------------------------------------------------- budgets
  async budgets() {
    const year = new Date().getFullYear();
    const r = await api(cap(`/reports/budget?start=${year}-01-01&end=${today()}`));
    const byId = Object.fromEntries(r.rows.map((x) => [x.account_id, x]));
    const section = (type, title) => `<tr class="section-title"><td colspan="5">${title}</td></tr>` +
      state.accounts.filter((a) => a.type === type).map((a) => {
        const row = byId[a.id] || { monthly: 0, budget: 0, actual: 0, on_track: true };
        const pct = row.budget ? Math.min(100, Math.round((row.actual / row.budget) * 100)) : 0;
        const over = type === "expense" ? row.actual > row.budget : false;
        return `<tr><td>${esc(a.name)}</td>
          <td><input data-budget="${a.id}" value="${row.monthly ? (row.monthly / 100).toFixed(2) : ""}" placeholder="0.00" style="width:110px">
            <button class="ghost small" data-budget-save="${a.id}">Save</button></td>
          <td class="num">${row.budget ? money(row.budget) : ""}</td><td class="num">${money(row.actual)}</td>
          <td>${row.budget ? `<div class="meter ${over ? "over" : ""}" title="${Math.round((row.actual / row.budget) * 100)}%"><div style="width:${pct}%"></div></div>` : ""}</td></tr>`;
      }).join("");
    return `
      <h1>Budgets</h1>
      <p class="muted">Set a monthly amount for any income or expense account, then compare it with what really happened. Totals below are for ${year} so far (${r.months} month${r.months === 1 ? "" : "s"}).</p>
      <div class="card"><table>
        <tr><th>Account</th><th>Monthly budget</th><th class="num">Budget YTD</th><th class="num">Actual YTD</th><th>Progress</th></tr>
        ${section("income", "Income")}${section("expense", "Expenses")}
      </table></div>`;
  },

  // ------------------------------------------------------------------ settings
  async settings() {
    const s = await api(cap("/settings"));
    return `
      <h1>Settings &amp; audit log</h1>
      <form class="card" id="lockForm">
        <h2>Close the books</h2>
        <p class="small muted">After you file taxes for a period, close it so nothing dated on or before this day can be added, changed or deleted by accident.</p>
        <div class="row"><label class="small">Closed through <input type="date" name="lock_date" value="${esc(s.lock_date || "")}"></label>
          <button style="flex:0 0 auto">Save</button>
          ${s.lock_date ? `<button type="button" class="ghost" id="unlock" style="flex:0 0 auto">Reopen all periods</button>` : ""}</div>
        <p class="small">${s.lock_date ? `🔒 Currently closed through <strong>${esc(s.lock_date)}</strong>.` : "🔓 All periods are open."}</p>
      </form>
      <div class="card"><h2>Audit log</h2>
        <p class="small muted">Every change, newest first. Entries are only ever added, never edited.</p>
        <table><tr><th>When (UTC)</th><th>Action</th><th>Details</th></tr>
        ${s.audit_log.map((a) => `<tr><td style="white-space:nowrap">${esc(a.at)}</td><td>${esc(a.action)}</td><td>${esc(a.detail)}</td></tr>`).join("") ||
          `<tr><td colspan="3" class="muted">Nothing yet.</td></tr>`}</table>
      </div>`;
  },

  // ----------------------------------------------------------------- reconcile
  async reconcile() {
    const history = await api(cap("/reconciliations"));
    const r = state.rec;
    let body = "";
    if (r?.data) {
      body = `
        <div class="card">
          <h2>${esc(r.data.account.name)} · statement ending ${esc(r.date)}</h2>
          <p class="small muted">Tick every transaction that appears on your statement. When the difference is $0.00, you're done.</p>
          <table>
            <tr><th></th><th>Date</th><th>Description</th><th class="num">Amount</th></tr>
            ${r.data.lines.map((l) => `<tr>
              <td><input type="checkbox" class="recLine" value="${l.id}" data-amount="${l.amount}" ${r.checked.has(l.id) ? "checked" : ""}></td>
              <td>${esc(l.date)}</td><td>${esc(l.description)}</td>
              <td class="num ${l.amount < 0 ? "neg" : "pos"}">${money(l.amount)}</td></tr>`).join("") ||
              `<tr><td colspan="4" class="muted">No uncleared transactions up to this date.</td></tr>`}
          </table>
          <div class="totals-box" id="recSummary"></div>
          <div class="row"><button type="button" class="ghost" id="recCancel" style="flex:0 0 auto">Cancel</button>
            <button type="button" id="recFinish" style="flex:0 0 auto">Finish reconciliation</button></div>
        </div>`;
    }
    return `
      <h1>Reconcile</h1>
      <p class="muted">Check your books against a bank or credit card statement, so you know every transaction is recorded once and only once.</p>
      <form class="card row" id="recForm">
        <select name="account_id">${bankAccounts().map((a) => `<option value="${a.id}" ${String(r?.account_id) === String(a.id) ? "selected" : ""}>${esc(a.name)}</option>`).join("")}</select>
        <label class="small">Statement end date <input type="date" name="date" value="${esc(r?.date || today())}"></label>
        <input name="balance" placeholder="Statement ending balance" value="${esc(r?.balance || "")}" required>
        <button>Start</button>
      </form>
      ${body}
      <div class="card"><h2>History</h2><table>
        <tr><th>Account</th><th>Statement date</th><th class="num">Balance</th><th class="num">Items</th></tr>
        ${history.map((h) => `<tr><td>${esc(h.account_name)}</td><td>${esc(h.statement_date)}</td>
          <td class="num">${money(h.statement_balance)}</td><td class="num">${h.items}</td></tr>`).join("") ||
          `<tr><td colspan="4" class="muted">No reconciliations yet.</td></tr>`}
      </table></div>`;
  },

  // ------------------------------------------------------------------ accounts
  async accounts() {
    state.accounts = await api(cap("/accounts"));
    const rules = await api(cap("/rules"));
    const groups = ["asset", "liability", "equity", "income", "expense"];
    return `
      <h1>Chart of accounts</h1>
      <div class="two">
        <div class="card"><p class="small muted">Click an account to see its register.</p><table>
          <tr><th>Code</th><th>Name</th><th class="num">Balance</th></tr>
          ${groups.map((g) => `<tr><td colspan="3"><strong>${g[0].toUpperCase() + g.slice(1)}</strong></td></tr>` +
            state.accounts.filter((a) => a.type === g).map((a) =>
              `<tr><td>${esc(a.code)}</td><td><span class="link" data-register="${a.id}">${esc(a.name)}</span></td><td class="num">${money(a.balance)}</td></tr>`).join("")).join("")}
        </table></div>
        <div>
          <form class="card" id="accountForm"><h2>Add account</h2>
            <div class="row"><input name="code" placeholder="Code (e.g. 6550)" required><input name="name" placeholder="Name" required></div>
            <div class="row"><select name="type">${groups.map((g) => `<option>${g}</option>`).join("")}</select><button>Add</button></div>
          </form>
          <div class="card"><h2>Categorization rules</h2>
            <form id="ruleForm" class="row"><input name="keyword" placeholder="If description contains…" required>
              <select name="account_id">${accountOptions(CATEGORIES)}</select><button>Add</button></form>
            <table>${rules.map((r) => `<tr><td>“${esc(r.keyword)}”</td><td>→ ${esc(r.account_name)}</td></tr>`).join("") || `<tr><td class="muted">No rules yet.</td></tr>`}</table>
          </div>
        </div>
      </div>`;
  },

  // ----------------------------------------------------- one account's register
  async register() {
    const reg = await api(cap(`/accounts/${state.registerAccount}/register`));
    return `
      <h1>${esc(reg.account.code)} · ${esc(reg.account.name)}</h1>
      <p><button class="ghost small" onclick="go('accounts')">← Chart of accounts</button></p>
      <div class="card"><table>
        <tr><th>Date</th><th>Description</th><th class="num">Amount</th><th class="num">Balance</th><th></th></tr>
        ${reg.rows.map((r) => `<tr><td>${esc(r.date)}</td><td>${esc(r.description)}</td>
          <td class="num ${r.amount < 0 ? "neg" : ""}">${money(r.amount)}</td><td class="num">${money(r.balance)}</td>
          <td>${r.reconciliation_id ? `<span class="pill" title="Reconciled">R</span>` : ""}</td></tr>`).join("") ||
          `<tr><td colspan="5" class="muted">No activity.</td></tr>`}
        <tr class="total"><td colspan="3">Ending balance</td><td class="num">${money(reg.closing_balance)}</td><td></td></tr>
      </table></div>`;
  },

  // ----------------------------------------------------------- cash forecast
  async forecast() {
    const days = state.fcDays || 90;
    const fc = await api(cap(`/forecast?days=${days}`));
    state.forecast = fc;                       // the chart's hover reads this
    const KIND = { invoice: "Customer payment", bill: "Bill", recurring: "Recurring" };
    return `
      <h1>Cash forecast</h1>
      <p class="muted">Your bank balance, day by day, from what's already on the books: unpaid invoices
        (on the day each customer usually pays), unpaid bills, and recurring items. New sales aren't included,
        so this is the "if nothing new happens" line.</p>
      <div class="row" style="margin-bottom:12px">
        ${[30, 60, 90, 180].map((n) => `<button class="small ${n === days ? "" : "ghost"}" data-fc-days="${n}" style="flex:0 0 auto">${n} days</button>`).join("")}
      </div>
      <div class="grid">
        ${stat("Cash today", fc.starting_cash)}
        ${stat("Expected in", fc.money_in)}
        ${stat("Expected out", -fc.money_out)}
        ${stat(`Cash in ${days} days`, fc.ending_cash, fc.first_negative ? `Below $0 from ${fc.first_negative}` : "")}
      </div>
      <div class="card"><h2>Projected bank balance</h2>
        <div class="chart-wrap">${forecastChart(fc)}<div class="tip hidden" id="fcTip" role="status"></div></div>
        <details class="small"><summary>Show as a table</summary>
          <table><tr><th>Week starting</th><th class="num">Balance</th></tr>
          ${fc.series.filter((p, i) => i % 7 === 0).map((p) => `<tr><td>${esc(p.date)}</td><td class="num">${money(p.balance)}</td></tr>`).join("")}
          </table></details>
      </div>
      <div class="card"><h2>What's coming</h2><table>
        <tr><th>Expected</th><th>What</th><th>Type</th><th class="num">Amount</th></tr>
        ${fc.events.map((e) => `<tr><td>${esc(e.date)}</td><td>${esc(e.label)}</td><td class="small muted">${KIND[e.kind] || ""}</td>
          <td class="num ${e.amount < 0 ? "neg" : "pos"}">${money(e.amount)}</td></tr>`).join("")
          || `<tr><td colspan="4" class="muted">Nothing scheduled. Add invoices, bills or recurring items to see them here.</td></tr>`}
      </table></div>`;
  },

  // ------------------------------------------------------------------- mileage
  async mileage() {
    const year = state.mileageYear || new Date().getFullYear();
    const m = await api(cap(`/mileage?year=${year}`));
    const most = Math.max(1, ...m.months.map(Number));
    const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return `
      <h1>Mileage log</h1>
      <p class="muted">Log business driving as you go. At tax time the IRS standard mileage rate turns your miles into a deduction.
        Keep the purpose of every trip: it's what an auditor asks for.</p>
      <div class="two">
        <form class="card" id="tripForm"><h2>Add a trip</h2>
          <div class="row"><input type="date" name="date" value="${today()}" required style="flex:0 0 160px">
            <input name="purpose" placeholder="Business purpose, e.g. Client meeting" required></div>
          <div class="row"><input name="start_place" placeholder="From"><input name="end_place" placeholder="To"></div>
          <div class="row"><input name="miles" placeholder="Miles" required style="flex:0 0 110px">
            <label class="small" style="flex:0 0 auto"><input type="checkbox" name="round_trip"> Round trip (doubles the miles)</label>
            <button style="flex:0 0 auto">Add trip</button></div>
        </form>
        <div class="card"><h2>${year} deduction</h2>
          <div class="stat"><div class="value">${money(m.deduction)}</div></div>
          <p class="small muted">${esc(m.total_miles)} miles × ${money(m.rate)} a mile</p>
          <form id="rateForm" class="row">
            <label class="small">Rate per mile <input name="rate" value="${(m.rate / 100).toFixed(2)}" style="max-width:80px"></label>
            <button class="small ghost" style="flex:0 0 auto">Save rate</button></form>
          <p class="small muted">The IRS sets a new rate every year. Check the current one at irs.gov before you file.</p>
          <form id="yearForm" class="row"><label class="small">Year <input name="year" value="${year}" style="max-width:80px"></label>
            <button class="small ghost" style="flex:0 0 auto">Show</button>
            <a href="${cap(`/mileage.csv?year=${year}`)}" style="flex:0 0 auto"><button type="button" class="small ghost">⬇ CSV</button></a></form>
        </div>
      </div>
      <div class="card"><h2>Miles per month</h2>
        <table>${m.months.map((mi, i) => Number(mi) ? `<tr><td style="width:60px">${MONTHS[i]}</td>
          <td><div class="meter"><div style="width:${(Number(mi) / most) * 100}%"></div></div></td>
          <td class="num" style="width:90px">${esc(mi)} mi</td></tr>` : "").join("") || `<tr><td class="muted">No trips in ${year} yet.</td></tr>`}</table>
      </div>
      <div class="card"><h2>Trips</h2><table>
        <tr><th>Date</th><th>Purpose</th><th>From → To</th><th class="num">Miles</th><th></th></tr>
        ${m.trips.map((t) => `<tr><td>${esc(t.date)}</td><td>${esc(t.purpose)}</td>
          <td class="small">${esc(t.start_place)}${t.end_place ? " → " + esc(t.end_place) : ""}</td>
          <td class="num">${esc(t.miles)}</td>
          <td><button class="ghost small" data-del-trip="${t.id}" title="Delete">✕</button></td></tr>`).join("")
          || `<tr><td colspan="5" class="muted">No trips yet.</td></tr>`}
      </table></div>`;
  },

  // ------------------------------------------------------------------- reports
  async reports() {
    const start = state.rStart || `${new Date().getFullYear()}-01-01`;
    const end = state.rEnd || today();
    const q = `?start=${start}&end=${end}`;
    const [pnl, bs, ar, ap, tb, cf, bud, tax, c1099] = await Promise.all(
      ["pnl", "balance", "receivable", "payable", "trial", "cashflow", "budget", "salestax", "1099"].map((n) => api(cap(`/reports/${n}${q}`))));
    const cfRows = (list) => list.map((r) => `<tr><td>${esc(r.name)}</td><td class="num ${r.cash < 0 ? "neg" : "pos"}">${money(r.cash)}</td></tr>`).join("") ||
      `<tr><td class="muted" colspan="2">None</td></tr>`;
    const rows = (list) => list.map((r) => `<tr><td>${esc(r.name)}</td><td class="num">${money(r.balance)}</td></tr>`).join("");
    return `
      <h1>Reports</h1>
      <form class="card row" id="rangeForm">
        <label class="small">From <input type="date" name="start" value="${start}"></label>
        <label class="small">To <input type="date" name="end" value="${end}"></label>
        <button>Run</button><button type="button" class="ghost" onclick="window.print()">🖨 Print</button>
      </form>
      <div class="two">
        <div class="card"><h2>Profit &amp; Loss <span class="small muted">${start} → ${end}</span></h2><table>
          <tr><th colspan="2">Income</th></tr>${rows(pnl.income)}
          <tr class="total"><td>Total income</td><td class="num">${money(pnl.total_income)}</td></tr>
          <tr><th colspan="2">Expenses</th></tr>${rows(pnl.expenses)}
          <tr class="total"><td>Total expenses</td><td class="num">${money(pnl.total_expenses)}</td></tr>
          <tr class="total"><td>Net income</td><td class="num ${pnl.net_income < 0 ? "neg" : "pos"}">${money(pnl.net_income)}</td></tr>
        </table></div>
        <div class="card"><h2>Balance Sheet <span class="small muted">as of ${end}</span>
          ${bs.balanced ? `<span class="pill">balanced ✓</span>` : `<span class="pill bad">out of balance</span>`}</h2><table>
          <tr><th colspan="2">Assets</th></tr>${rows(bs.assets)}
          <tr class="total"><td>Total assets</td><td class="num">${money(bs.total_assets)}</td></tr>
          <tr><th colspan="2">Liabilities</th></tr>${rows(bs.liabilities)}
          <tr class="total"><td>Total liabilities</td><td class="num">${money(bs.total_liabilities)}</td></tr>
          <tr><th colspan="2">Equity</th></tr>${rows(bs.equity)}
          <tr class="total"><td>Total liabilities + equity</td><td class="num">${money(bs.total_liabilities + bs.total_equity)}</td></tr>
        </table></div>
      </div>
      <div class="two">
        <div class="card"><h2>Cash flow <span class="small muted">${start} → ${end}</span>
          ${cf.balanced ? `<span class="pill">ties to bank ✓</span>` : `<span class="pill bad">doesn't tie</span>`}</h2><table>
          <tr><td>Cash at start</td><td class="num">${money(cf.opening_cash)}</td></tr>
          <tr><th colspan="2">Operating (day-to-day business)</th></tr>${cfRows(cf.operating)}
          <tr class="total"><td>Net operating</td><td class="num">${money(cf.totals.operating)}</td></tr>
          <tr><th colspan="2">Investing (equipment, assets)</th></tr>${cfRows(cf.investing)}
          <tr class="total"><td>Net investing</td><td class="num">${money(cf.totals.investing)}</td></tr>
          <tr><th colspan="2">Financing (owner, loans)</th></tr>${cfRows(cf.financing)}
          <tr class="total"><td>Net financing</td><td class="num">${money(cf.totals.financing)}</td></tr>
          <tr class="total"><td>Cash at end</td><td class="num">${money(cf.closing_cash)}</td></tr>
        </table></div>
        <div class="card"><h2>Budget vs. actual <span class="small muted">${bud.months} month(s)</span></h2><table>
          <tr><th>Account</th><th class="num">Budget</th><th class="num">Actual</th><th class="num">Difference</th></tr>
          ${bud.rows.filter((r) => r.budget).map((r) => `<tr><td>${esc(r.name)}</td><td class="num">${money(r.budget)}</td>
            <td class="num">${money(r.actual)}</td><td class="num ${r.on_track ? "pos" : "neg"}">${money(r.difference)}</td></tr>`).join("") ||
            `<tr><td colspan="4" class="muted">No budgets set. Add them on the Budgets page.</td></tr>`}
        </table></div>
      </div>
      <div class="two">
        <div class="card"><h2>Sales tax <span class="small muted">${start} → ${end}</span></h2><table>
          <tr><td>Collected on invoices</td><td class="num">${money(tax.collected)}</td></tr>
          <tr><td>Paid to the tax agency</td><td class="num">${money(tax.paid)}</td></tr>
          <tr class="total"><td>Net for this period</td><td class="num">${money(tax.net_for_period)}</td></tr>
          <tr class="total"><td>Owed right now (all time)</td><td class="num ${tax.balance_owed > 0 ? "neg" : ""}">${money(tax.balance_owed)}</td></tr>
        </table>
        ${tax.balance_owed > 0 ? `<button class="small" data-pay="salestax" data-id="0" data-due="${tax.balance_owed}" data-label="sales tax">Record tax payment</button>` : ""}</div>
        <div class="card"><h2>1099 contractors <span class="small muted">${c1099.year}</span></h2>
          <p class="small muted">Vendors marked “1099” on the Bills page. Anyone paid ${money(c1099.threshold)} or more in the year usually needs a 1099-NEC. Check the current rules with your accountant.</p>
          <table><tr><th>Vendor</th><th class="num">Paid</th><th></th></tr>
          ${c1099.rows.map((r) => `<tr><td>${esc(r.name)}<div class="small muted">${esc(r.email)}</div></td><td class="num">${money(r.paid)}</td>
            <td>${r.needs_1099 ? `<span class="pill warn">needs 1099</span>` : `<span class="small muted">under limit</span>`}</td></tr>`).join("") ||
            `<tr><td colspan="3" class="muted">No 1099 vendors yet.</td></tr>`}
          </table></div>
      </div>
      ${agingTable("Who owes you (receivables aging)", ar)}
      ${agingTable("Who you owe (payables aging)", ap)}
      <div class="card"><h2>Trial balance <span class="small muted">as of ${end}</span>
        ${tb.balanced ? `<span class="pill">debits = credits ✓</span>` : `<span class="pill bad">out of balance</span>`}</h2><table>
        <tr><th>Account</th><th class="num">Debit</th><th class="num">Credit</th></tr>
        ${tb.rows.map((r) => `<tr><td>${esc(r.code)} · ${esc(r.name)}</td>
          <td class="num">${r.raw > 0 ? money(r.raw) : ""}</td><td class="num">${r.raw < 0 ? money(-r.raw) : ""}</td></tr>`).join("")}
        <tr class="total"><td>Totals</td><td class="num">${money(tb.total_debits)}</td><td class="num">${money(tb.total_credits)}</td></tr>
      </table></div>`;
  },

  // ----------------------------------------------------------------------- ask
  async ask() {
    return `
      <h1>Ask your books ✨</h1>
      ${state.ai ? "" : `<div class="card muted">AI is off. Install the <code>anthropic</code> package and run <code>ant auth login</code> (or set ANTHROPIC_API_KEY), then restart the app.</div>`}
      <p class="muted small">Numbers are calculated by BookNest first. Claude only explains them, so it doesn't do the math itself.</p>
      <div class="chat" id="chat">${state.chat.map((m) =>
        `<div class="bubble ${m.role}">${m.role === "bot" ? markdown(m.text) : esc(m.text)}</div>`).join("")}</div>
      <form id="askForm" class="row"><input name="question" placeholder="e.g. Who owes me the most money?" required ${state.ai ? "" : "disabled"}><button ${state.ai ? "" : "disabled"}>Ask</button></form>`;
  },
};

// Small HTML builders reused by several views
function stat(label, value, note = "") {
  return `<div class="card stat"><div class="label">${label}</div>
    <div class="value ${value < 0 ? "neg" : ""}">${money(value)}</div>
    ${note ? `<div class="small neg">${note}</div>` : ""}</div>`;
}
function itemRow() {
  const opts = state.items.map((it) => `<option value="${it.id}" data-desc="${esc(it.description || it.name)}" data-price="${it.price}">${esc(it.name)}</option>`).join("");
  return `<div class="row item">
    ${state.items.length ? `<select class="itemSel" style="flex:1 1 110px"><option value="">Custom…</option>${opts}</select>` : ""}
    <input class="d" placeholder="Description" style="flex:2 1 140px">
    <input class="q" value="1" title="Quantity" style="flex:0 0 55px">
    <input class="p" placeholder="Price" style="flex:0 0 85px"></div>`;
}
function journalLine(accountId, debit = "", credit = "") {
  return `<div class="row jLine"><select class="ja">${accountOptions(null, accountId)}</select>
    <input class="jd" placeholder="Debit" value="${debit}" style="flex:0 0 120px">
    <input class="jc" placeholder="Credit" value="${credit}" style="flex:0 0 120px"></div>`;
}
// Read journal lines out of a container (the journal form or the edit dialog)
const readLines = (box) => [...box.querySelectorAll(".jLine")].map((r) => ({
  account_id: r.querySelector(".ja").value, debit: r.querySelector(".jd").value, credit: r.querySelector(".jc").value,
})).filter((l) => l.debit || l.credit);
// Read invoice/estimate line items out of a container
const readItems = (box) => [...box.querySelectorAll(".item")].map((r) => ({
  item_id: r.querySelector(".itemSel")?.value || null,
  description: r.querySelector(".d").value, quantity: r.querySelector(".q").value, unit_price: r.querySelector(".p").value,
})).filter((i) => i.unit_price || i.item_id);
const freqOptions = ["monthly", "weekly", "quarterly", "yearly"].map((f) => `<option>${f}</option>`).join("");
function agingTable(title, a) {
  const cols = a.buckets;
  return `<div class="card"><h2>${title}</h2><table>
    <tr><th>Name</th>${cols.map((c) => `<th class="num">${c === "current" ? "Not yet due" : c + " days"}</th>`).join("")}<th class="num">Total</th></tr>
    ${a.rows.map((r) => `<tr><td>${esc(r.name)}</td>${cols.map((c) => `<td class="num">${r[c] ? money(r[c]) : ""}</td>`).join("")}
      <td class="num">${money(r.total)}</td></tr>`).join("") || `<tr><td colspan="7" class="muted">Nothing outstanding.</td></tr>`}
    <tr class="total"><td>Total</td>${cols.map((c) => `<td class="num">${money(a.totals[c])}</td>`).join("")}<td class="num">${money(a.totals.total)}</td></tr>
  </table></div>`;
}
// One insight line: an icon AND a word carry the level, never color alone
const LEVEL = { warn: ["⚠", "Heads up"], info: ["💡", "Good to know"], good: ["✓", "Nice"] };
function insightItem(i) {
  const [icon, word] = LEVEL[i.level];
  return `<li class="insight ${i.level}"><span class="ico" aria-hidden="true">${icon}</span>
    <div><strong>${esc(i.title)}</strong><span class="sr-only"> (${word})</span><div class="small muted">${esc(i.detail)}</div></div></li>`;
}

// Horizontal bars: the top 6 expense accounts plus "Everything else".
// One hue (the values are magnitudes of the same kind of thing), thin bars,
// the amount written beside every bar so nothing depends on reading length.
function spendBars(list) {
  if (!list.length) return `<p class="muted">No expenses yet this year.</p>`;
  const top = list.slice(0, 6);
  const rest = list.slice(6).reduce((sum, e) => sum + e.amount, 0);
  if (rest) top.push({ name: "Everything else", amount: rest });
  const total = list.reduce((sum, e) => sum + e.amount, 0);
  const max = Math.max(...top.map((e) => e.amount));
  return `<div class="hbars">${top.map((e) => `
    <div class="hbar" title="${esc(e.name)}: ${money(e.amount)} (${Math.round(e.amount * 100 / total)}% of spending)">
      <span class="hb-label">${esc(e.name)}</span>
      <span class="hb-track"><span class="hb-fill" style="width:${Math.max(1, e.amount / max * 100)}%"></span></span>
      <span class="hb-value">${money(e.amount)}</span></div>`).join("")}</div>`;
}

// The forecast as an inline SVG line chart. Drawn by hand (no library):
// x = day number, y = balance. Hover (or arrow keys) moves a crosshair.
const CH = { w: 760, h: 260, left: 70, right: 16, top: 16, bottom: 30 };
function forecastChart(fc) {
  const pts = fc.series;
  const vals = pts.map((p) => p.balance);
  let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
  if (hi === lo) hi = lo + 10000;
  const pad = (hi - lo) * 0.08; lo -= lo < 0 ? pad : 0; hi += pad;
  const X = (i) => CH.left + (i / (pts.length - 1)) * (CH.w - CH.left - CH.right);
  const Y = (v) => CH.top + (hi - v) / (hi - lo) * (CH.h - CH.top - CH.bottom);
  state.fcScale = { X, Y };
  // "Nice" gridline values: 4 steps rounded to 1, 2 or 5 x a power of ten
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  const ticks = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push(v);
  const short = (c) => { const d = Math.abs(c) / 100; const t = d >= 1000 ? `$${(d / 1000).toFixed(d >= 10000 ? 0 : 1)}k` : `$${d.toFixed(0)}`; return c < 0 ? "-" + t : t; };
  const line = pts.map((p, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(p.balance).toFixed(1)}`).join("");
  const area = `${line}L${X(pts.length - 1).toFixed(1)},${Y(lo)}L${X(0)},${Y(lo)}Z`;
  const months = pts.map((p, i) => [p, i]).filter(([p, i]) => p.date.endsWith("-01") || i === 0);
  const lowI = pts.findIndex((p) => p.date === fc.low.date);
  const lowX = X(lowI), lowY = Y(fc.low.balance);
  const labelLeft = lowX > CH.w - 200;   // keep the label inside the chart
  return `<svg viewBox="0 0 ${CH.w} ${CH.h}" class="fc-chart" id="fcChart" tabindex="0" role="img"
      aria-label="Projected bank balance over ${pts.length - 1} days, from ${money(fc.starting_cash)} to ${money(fc.ending_cash)}. Lowest ${money(fc.low.balance)} on ${fc.low.date}. Use left and right arrow keys to read each day.">
    ${ticks.map((v) => `<line class="grid" x1="${CH.left}" x2="${CH.w - CH.right}" y1="${Y(v)}" y2="${Y(v)}"/>
      <text class="axis" x="${CH.left - 8}" y="${Y(v) + 4}" text-anchor="end">${short(v)}</text>`).join("")}
    ${months.map(([p, i]) => `<text class="axis" x="${X(i)}" y="${CH.h - 8}" text-anchor="${i === 0 ? "start" : "middle"}">${
      new Date(p.date + "T00:00").toLocaleDateString(undefined, { month: "short", day: i === 0 ? "numeric" : undefined })}</text>`).join("")}
    <path class="area" d="${area}"/>
    <line class="zero" x1="${CH.left}" x2="${CH.w - CH.right}" y1="${Y(0)}" y2="${Y(0)}"/>
    <text class="zero-label" x="${CH.w - CH.right}" y="${Y(0) - 5}" text-anchor="end">$0</text>
    <path class="line" d="${line}"/>
    <circle class="low" cx="${lowX}" cy="${lowY}" r="5"/>
    <text class="low-label" x="${lowX + (labelLeft ? -10 : 10)}" y="${lowY + (lowY > CH.h - 60 ? -10 : 18)}" text-anchor="${labelLeft ? "end" : "start"}">Lowest ${money(fc.low.balance)}</text>
    <line class="cross hidden" id="fcCross" y1="${CH.top}" y2="${CH.h - CH.bottom}"/>
    <circle class="cross-dot hidden" id="fcDot" r="5"/>
    <rect class="hit" x="${CH.left}" y="0" width="${CH.w - CH.left - CH.right}" height="${CH.h}"/>
  </svg>`;
}
// Show the crosshair + tooltip for day i (from the mouse or the keyboard)
function showForecastDay(i) {
  const fc = state.forecast, svg = $("#fcChart");
  if (!fc || !svg) return;
  i = Math.max(0, Math.min(fc.series.length - 1, i));
  state.fcIndex = i;
  const p = fc.series[i], { X, Y } = state.fcScale;
  const cross = $("#fcCross"), dot = $("#fcDot"), tip = $("#fcTip");
  cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i));
  dot.setAttribute("cx", X(i)); dot.setAttribute("cy", Y(p.balance));
  [cross, dot, tip].forEach((el) => el.classList.remove("hidden"));
  // Tooltip text comes from data, so it is set with textContent (never innerHTML)
  tip.replaceChildren();
  const strong = document.createElement("strong"); strong.textContent = money(p.balance);
  const when = document.createElement("div"); when.className = "small muted";
  when.textContent = new Date(p.date + "T00:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  tip.append(strong, when);
  for (const e of fc.events.filter((ev) => ev.date === p.date)) {
    const row = document.createElement("div"); row.className = "small";
    row.textContent = `${money(e.amount)} · ${e.label}`;
    tip.append(row);
  }
  // Position the tooltip next to the crosshair, flipping left near the right edge
  const box = svg.getBoundingClientRect(), x = X(i) / CH.w * box.width;
  tip.style.left = (x > box.width * 0.65 ? x - tip.offsetWidth - 12 : x + 12) + "px";
}
function hideForecastDay() { ["#fcCross", "#fcDot", "#fcTip"].forEach((s) => $(s)?.classList.add("hidden")); }
document.addEventListener("pointermove", (e) => {
  if (!e.target.closest?.("#fcChart")) return;
  const box = $("#fcChart").getBoundingClientRect();
  const x = (e.clientX - box.left) / box.width * CH.w;
  const n = state.forecast.series.length - 1;
  showForecastDay(Math.round((x - CH.left) / (CH.w - CH.left - CH.right) * n));
});
document.addEventListener("pointerout", (e) => { if (e.target.closest?.("#fcChart") && !e.relatedTarget?.closest?.("#fcChart")) hideForecastDay(); });
document.addEventListener("keydown", (e) => {
  if (document.activeElement?.id !== "fcChart") return;
  const step = { ArrowRight: 1, ArrowLeft: -1, PageDown: 7, PageUp: -7 }[e.key];
  if (step) { e.preventDefault(); showForecastDay((state.fcIndex ?? -1) + step); }
});
document.addEventListener("focusout", (e) => { if (e.target.id === "fcChart") hideForecastDay(); });

// Receipt chosen: show a preview, and if AI is on, let Claude read it
async function onReceiptChosen(file) {
  const box = $("#receiptPreview");
  if (!file) return;
  box.replaceChildren();
  if (file.type.startsWith("image/")) {
    const img = document.createElement("img");
    img.src = URL.createObjectURL(file); img.alt = "Receipt preview";
    box.append(img);
  } else box.textContent = `📄 ${file.name}`;
  if (!state.ai) return;
  const status = document.createElement("div");
  status.className = "small muted scanning"; status.textContent = "✨ Claude is reading the receipt…";
  box.append(status);
  const fd = new FormData(); fd.append("file", file);
  try {
    const r = await api(cap("/receipts/scan"), { method: "POST", body: fd });
    if (r.date) $("#rDate").value = r.date;
    if (r.total) $("#rTotal").value = r.total;
    $("#rDesc").value = [r.vendor, r.description].filter(Boolean).join(" - ");
    if (r.account_id) $("#rCat").value = r.account_id;
    status.textContent = `✨ Filled in from the receipt${r.tax && Number(r.tax) ? ` (includes $${r.tax} tax)` : ""}. Please check before saving.`;
  } catch {
    status.textContent = "Couldn't read it automatically. Please fill in the form.";
  }
}

// A mailto: link that opens the user's own mail app with a polite reminder
// already written. Nothing is sent until they press Send themselves.
function reminderLink(inv) {
  const company = $("#company").selectedOptions[0]?.textContent || "us";
  const days = Math.round((Date.now() - new Date(inv.due_date)) / 864e5);
  const body = `Hi ${inv.customer_name},

This is a friendly reminder that invoice ${inv.number} for ${money(inv.balance_due)} was due on ${inv.due_date} (${days} day(s) ago).

You can view the invoice here: ${location.origin}/invoice/${state.company}/${inv.id}

If you've already sent payment, thank you, and please ignore this message.

Best regards,
${company}`;
  return `mailto:${encodeURIComponent(inv.customer_email)}?subject=${encodeURIComponent(`Reminder: invoice ${inv.number} is overdue`)}&body=${encodeURIComponent(body)}`;
}

function txnTable(txns, deletable) {
  // Entries created by invoices/bills/credit notes are changed from those pages instead
  const locked = ["invoice", "payment", "bill", "bill-payment", "credit", "inventory", "void"];
  return `<table><tr><th>Date</th><th>Description</th><th>Accounts</th><th class="num">Debit</th><th class="num">Credit</th><th></th></tr>
    ${txns.map((t) => `<tr>
      <td>${esc(t.date)}</td>
      <td>${esc(t.description)} ${t.reviewed ? "" : `<span class="pill warn">review</span>`}</td>
      <td>${t.lines.map((l) => esc(l.name)).join("<br>")}</td>
      <td class="num">${t.lines.map((l) => (l.amount > 0 ? money(l.amount) : "")).join("<br>")}</td>
      <td class="num">${t.lines.map((l) => (l.amount < 0 ? money(-l.amount) : "")).join("<br>")}</td>
      <td style="white-space:nowrap">${deletable ? `<button class="ghost small" data-attach="${t.id}" title="Receipts &amp; files">📎${t.attachments ? " " + t.attachments : ""}</button> ` : ""}${deletable && !locked.includes(t.source) && !t.lines.some((l) => l.reconciliation_id)
        ? `<button class="ghost small" data-edit="${t.id}" title="Edit">✎</button> <button class="ghost small" data-del="${t.id}" title="Delete">✕</button>` : ""}</td>
    </tr>`).join("")}</table>`;
}

// --------------------------------------------------------- live calculations
// These only update numbers on screen; the server does the real math.
// [items container, tax input, totals box] for each form that has line items
const ITEM_FORMS = [["#items", "#taxRate", "#invTotals"], ["#estItems", "#estTax", "#estTotals"], ["#recItems", "#recTax", "#recTotals"]];
function updateInvoiceTotals() {
  for (const [itemsSel, taxSel, boxSel] of ITEM_FORMS) {
    const box = $(boxSel);
    if (!box) continue;
    const sub = [...document.querySelectorAll(`${itemsSel} .item`)].reduce((sum, r) =>
      sum + Math.round((parseFloat(r.querySelector(".q").value) || 0) * cents(r.querySelector(".p").value)), 0);
    const tax = Math.round(sub * (parseFloat($(taxSel).value) || 0) / 100);
    box.innerHTML = `<div>Subtotal ${money(sub)}</div>${tax ? `<div>Tax ${money(tax)}</div>` : ""}<div><strong>Total ${money(sub + tax)}</strong></div>`;
  }
}
function updateJournalDiff() {
  for (const [linesSel, outSel] of [["#jLines", "#jDiff"], ["#eLines", "#eDiff"]]) {
    const el = $(outSel), box = $(linesSel);
    if (!el || !box) continue;
    let dr = 0, cr = 0;
    box.querySelectorAll(".jLine").forEach((r) => { dr += cents(r.querySelector(".jd").value); cr += cents(r.querySelector(".jc").value); });
    el.innerHTML = dr === cr ? `<span class="diff-ok">Balanced: ${money(dr)}</span>`
      : `<span class="diff-bad">Debits ${money(dr)} ≠ credits ${money(cr)}</span>`;
  }
}
function updateRecSummary() {
  const r = state.rec, box = $("#recSummary");
  if (!r?.data || !box) return;
  const cleared = r.data.beginning_balance + [...document.querySelectorAll(".recLine:checked")]
    .reduce((s, c) => s + Number(c.dataset.amount), 0);
  const diff = cents(r.balance) - cleared;
  box.innerHTML = `<div>Beginning balance ${money(r.data.beginning_balance)}</div>
    <div>Cleared balance ${money(cleared)}</div><div>Statement balance ${money(cents(r.balance))}</div>
    <div class="${diff === 0 ? "diff-ok" : "diff-bad"}">Difference ${money(diff)}</div>`;
  $("#recFinish").disabled = diff !== 0;
}
document.addEventListener("input", () => { updateInvoiceTotals(); updateJournalDiff(); });
document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.id === "receiptFile") onReceiptChosen(t.files[0]);
  if (t.classList.contains("itemSel")) {          // picked a product: fill in its details
    const o = t.selectedOptions[0], row = t.closest(".item");
    if (o.value) { row.querySelector(".d").value = o.dataset.desc; row.querySelector(".p").value = (o.dataset.price / 100).toFixed(2); }
    updateInvoiceTotals();
  }
  if (t.classList.contains("recLine")) {
    const id = Number(t.value);
    t.checked ? state.rec.checked.add(id) : state.rec.checked.delete(id);
    updateRecSummary();
  }
});

// ============================================================ event handling
// One listener for the whole page ("event delegation"): it works for
// elements that views create later, so we don't re-attach handlers.
// api() already showed any error in a toast, so .catch() just stops it from
// also surfacing as an "uncaught promise" error in the browser console.
document.addEventListener("submit", (e) => { e.preventDefault(); handleSubmit(e).catch(() => {}); });
document.addEventListener("click", (e) => { handleClick(e).catch(() => {}); });

async function handleSubmit(e) {
  const f = e.target, d = formData(f);
  const post = (path, body) => api(cap(path), { method: "POST", body });
  switch (f.id) {
    case "quickForm": await post("/transactions", d); toast("Saved"); break;
    case "receiptForm": {
      // A receipt is money spent, so the amount is saved as negative
      const amount = "-" + String(d.amount).replace(/^[-$\s]+/, "");
      const r = await post("/transactions", { ...d, amount });
      const file = $("#receiptFile").files[0];
      if (file) {
        const fd = new FormData(); fd.append("file", file);
        await api(cap(`/transactions/${r.id}/attachments`), { method: "POST", body: fd });
      }
      toast(file ? "Expense saved with its receipt 📎" : "Expense saved");
      break;
    }
    case "customerForm": await post("/customers", d); break;
    case "vendorForm": await post("/vendors", { ...d, is_1099: !!d.is_1099 }); break;
    case "itemForm": await post("/items", { ...d, track_inventory: !!d.track_inventory }); toast("Saved"); break;
    case "tripForm": await post("/mileage", { ...d, round_trip: !!d.round_trip }); toast("Trip added"); break;
    case "rateForm": await post("/mileage/rate", d); toast("Rate saved"); break;
    case "yearForm": state.mileageYear = Number(d.year) || null; break;
    case "stockForm": {
      const dlg = $("#stockDialog");
      if (dlg.dataset.mode === "receive") await post(`/items/${dlg.dataset.id}/receive`, d);
      else await post(`/items/${dlg.dataset.id}/adjust`, { counted: d.quantity, date: d.date, note: d.note });
      dlg.close();
      toast(dlg.dataset.mode === "receive" ? "Stock added" : "Stock count saved");
      break;
    }
    case "billForm": await post("/bills", d); toast("Bill saved"); break;
    case "accountForm": await post("/accounts", d); break;
    case "ruleForm": await post("/rules", d); toast("Rule added"); break;
    case "rangeForm": state.rStart = d.start; state.rEnd = d.end; break;
    case "txSearch": state.txFilter = d; break;
    case "recForm": {
      const data = await api(cap(`/reconcile?account_id=${d.account_id}&date=${d.date}`));
      state.rec = { account_id: d.account_id, date: d.date, balance: d.balance, data, checked: new Set() };
      break;
    }
    case "journalForm": {
      await post("/transactions", { date: d.date, description: d.description, lines: readLines($("#jLines")) });
      toast("Entry posted");
      break;
    }
    case "editForm": {
      const dlg = $("#editDialog");
      await api(cap(`/transactions/${dlg.dataset.id}`), { method: "PUT",
        body: { date: d.date, description: d.description, lines: readLines($("#eLines")) } });
      dlg.close();
      toast("Transaction updated");
      break;
    }
    case "estimateForm": await post("/estimates", { ...d, items: readItems($("#estItems")) }); toast("Estimate created"); break;
    case "recTxnForm": {
      const r = await post("/recurring", { kind: "transaction", name: d.name, frequency: d.frequency,
        start_date: d.start_date, end_date: d.end_date,
        template: { description: d.name, amount: d.amount, bank_account_id: d.bank_account_id, category_account_id: d.category_account_id } });
      toast(`Schedule saved${r.created ? `, ${r.created} created so far` : ""}`);
      break;
    }
    case "recInvForm": {
      const r = await post("/recurring", { kind: "invoice", name: d.name, frequency: d.frequency,
        start_date: d.start_date, end_date: d.end_date,
        template: { customer_id: d.customer_id, items: readItems($("#recItems")), tax_rate: d.tax_rate, due_days: d.due_days } });
      toast(`Schedule saved${r.created ? `, ${r.created} invoice(s) created so far` : ""}`);
      break;
    }
    case "lockForm": await post("/settings/lock", { lock_date: d.lock_date }); toast(d.lock_date ? "Books closed" : "Books reopened"); break;
    case "payForm": {
      const dlg = $("#payDialog");
      const kind = dlg.dataset.kind;
      // The same pop-up serves four jobs; each has its own API endpoint
      const url = { salestax: "/salestax/pay", credit: `/invoices/${dlg.dataset.id}/credit` }[kind]
        || `/${kind}s/${dlg.dataset.id}/pay`;
      const r = await post(url, d);
      dlg.close();
      toast(kind === "credit" ? `Credit note ${r.number} issued` : "Payment recorded");
      break;
    }
    case "filesForm": {
      const file = $("#fileInput").files[0];
      if (!file) return toast("Choose a file first", true);
      const fd = new FormData();
      fd.append("file", file);
      const dlg = $("#filesDialog");
      await api(cap(`/transactions/${dlg.dataset.id}/attachments`), { method: "POST", body: fd });
      toast("File attached");
      await openFilesDialog(Number(dlg.dataset.id));
      break;
    }
    case "importForm": {
      const file = $("#csvFile").files[0];
      if (!file) return toast("Choose a CSV file first", true);
      const r = await post("/import", { csv: await file.text(), bank_account_id: d.bank_account_id, use_ai: !!d.use_ai });
      toast(`Imported ${r.imported}, skipped ${r.skipped_duplicates} duplicates` + (r.ai_suggested ? `, AI suggested ${r.ai_suggested}` : ""));
      break;
    }
    case "invoiceForm": {
      await post("/invoices", { ...d, items: readItems($("#items")) });
      toast("Invoice created");
      break;
    }
    case "askForm": {
      state.chat.push({ role: "user", text: d.question });
      await render();
      $("#chat").insertAdjacentHTML("beforeend", `<div class="bubble bot typing"><span></span><span></span><span></span></div>`);
      try {
        const r = await fetch(cap("/ask"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d) }).then((x) => x.json());
        state.chat.push({ role: "bot", text: r.answer || r.error });
      } catch (err) { state.chat.push({ role: "bot", text: "Error: " + err.message }); }
      break;
    }
  }
  await refreshAccounts();
  render();
}

async function handleClick(e) {
  const t = e.target;
  const navLink = t.closest("nav a");          // also works when the badge inside is clicked
  if (navLink) return go(navLink.dataset.view);
  if (t.id === "addItem") { $("#items").insertAdjacentHTML("beforeend", itemRow()); return; }
  if (t.id === "addJLine") { $("#jLines").insertAdjacentHTML("beforeend", journalLine()); return; }
  if (t.id === "addELine") { $("#eLines").insertAdjacentHTML("beforeend", journalLine()); return; }
  if (t.dataset.additem) { $(t.dataset.additem).insertAdjacentHTML("beforeend", itemRow()); return; }
  if (t.dataset.edit) return openEditDialog(Number(t.dataset.edit));
  if (t.id === "themeToggle") return toggleTheme();
  if (t.id === "clearSearch") { state.txFilter = {}; return render(); }
  if (t.id === "recCancel") { state.rec = null; return render(); }
  if (t.dataset.register) { state.registerAccount = t.dataset.register; return go("register"); }
  if (t.dataset.pay) return openPayDialog(t.dataset);
  if (t.dataset.attach) return openFilesDialog(Number(t.dataset.attach));
  if (t.dataset.fcDays) { state.fcDays = Number(t.dataset.fcDays); return render(); }
  if (t.dataset.share) {
    const { url } = await api(cap(`/invoices/${t.dataset.share}/share`), { method: "POST", body: {} });
    try { await navigator.clipboard.writeText(url); toast(`Link to ${t.dataset.label} copied. Paste it into an email to your customer.`); }
    catch { prompt(`Copy this link for ${t.dataset.label}:`, url); }   // clipboard blocked: show it instead
    return render();
  }
  if (t.dataset.stock) return openStockDialog(t.dataset);
  if (t.dataset.history) return openHistory(t.dataset.history, t.dataset.name);
  if (t.closest("#openSearch")) return openSearch();
  if (t.id === "menuToggle") return document.body.classList.toggle("menu-open");
  if (t.dataset.v1099) {
    await api(cap(`/vendors/${t.dataset.v1099}/1099`), { method: "POST", body: { is_1099: t.checked } });
    return toast(t.checked ? "Marked as 1099 contractor" : "No longer tracked for 1099");
  }
  if (t.dataset.delFile && confirm("Delete this file?")) {
    await api(cap(`/attachments/${t.dataset.delFile}`), { method: "DELETE" });
    return openFilesDialog(Number($("#filesDialog").dataset.id));
  }
  if (t.id === "newCompany") {
    const name = prompt("Company name?");
    if (name) { const r = await api("/api/companies", { method: "POST", body: { name } }); await loadCompanies(r.id); }
    return;
  }
  if (t.dataset.estInvoice) {
    await api(cap(`/estimates/${t.dataset.estInvoice}/invoice`), { method: "POST", body: {} });
    toast("Invoice created from estimate");
  } else if (t.dataset.estStatus) {
    await api(cap(`/estimates/${t.dataset.estId}/status`), { method: "POST", body: { status: t.dataset.estStatus } });
  } else if (t.dataset.recToggle) {
    const r = await api(cap(`/recurring/${t.dataset.recToggle}/active`), { method: "POST", body: { active: t.dataset.on === "1" } });
    if (r.created) toast(`${r.created} item(s) created`);
  } else if (t.dataset.recDelete && confirm("Delete this schedule? Items it already created are kept.")) {
    await api(cap(`/recurring/${t.dataset.recDelete}`), { method: "DELETE" });
  } else if (t.dataset.budgetSave) {
    const input = document.querySelector(`input[data-budget="${t.dataset.budgetSave}"]`);
    await api(cap("/budgets"), { method: "POST", body: { account_id: t.dataset.budgetSave, monthly: input.value } });
    toast("Budget saved");
  } else if (t.id === "unlock") {
    await api(cap("/settings/lock"), { method: "POST", body: { lock_date: null } });
    toast("Books reopened");
  } else if (t.id === "recFinish") {
    const r = state.rec;
    await api(cap("/reconcile"), { method: "POST", body: {
      account_id: r.account_id, date: r.date, statement_balance: r.balance, line_ids: [...r.checked] } });
    state.rec = null;
    toast("Reconciled ✓");
  } else if (t.dataset.void && confirm(`Void ${t.dataset.label}? This reverses it in your books (the record is kept).`)) {
    await api(cap(`/invoices/${t.dataset.void}/void`), { method: "POST", body: {} });
    toast(`${t.dataset.label} voided`);
  } else if (t.dataset.unshare && confirm("Turn this link off? Anyone who has it won't be able to open the invoice.")) {
    await api(cap(`/invoices/${t.dataset.unshare}/share`), { method: "DELETE" });
    toast("Link turned off");
  } else if (t.dataset.delTrip && confirm("Delete this trip?")) {
    await api(cap(`/mileage/${t.dataset.delTrip}`), { method: "DELETE" });
  } else if (t.dataset.del && confirm("Delete this transaction?")) {
    await api(cap(`/transactions/${t.dataset.del}`), { method: "DELETE" });
  } else if (t.dataset.confirm) {
    const row = t.closest("tr");
    const remember = row.querySelector(".remember").checked;
    const desc = row.children[1].textContent;
    // "remember" makes a rule from the description's first word, editable in the prompt
    const keyword = remember ? prompt("Create a rule for descriptions containing:", desc.split(/[\s*#]/)[0]) : null;
    await api(cap(`/transactions/${t.dataset.confirm}/categorize`), { method: "POST", body: { account_id: row.querySelector(".cat").value, keyword } });
  } else return;
  await refreshAccounts();
  render();
}

// Open the edit pop-up, pre-filled with the transaction's current lines
async function openEditDialog(id) {
  const t = state.lastTxns.find((x) => x.id === id);
  const dlg = $("#editDialog");
  dlg.dataset.id = id;
  $("#eDate").value = t.date;
  $("#eDesc").value = t.description;
  $("#eLines").innerHTML = t.lines.map((l) => journalLine(l.account_id,
    l.amount > 0 ? (l.amount / 100).toFixed(2) : "", l.amount < 0 ? (-l.amount / 100).toFixed(2) : "")).join("");
  updateJournalDiff();
  dlg.showModal();
}

// Receipts & files pop-up for one transaction: list, view, delete, upload
async function openFilesDialog(id) {
  const dlg = $("#filesDialog");
  dlg.dataset.id = id;
  const files = await api(cap(`/transactions/${id}/attachments`));
  const t = state.lastTxns.find((x) => x.id === id);
  $("#filesTitle").textContent = t ? `Files · ${t.description}` : "Files";
  $("#fileInput").value = "";
  $("#filesList").innerHTML = files.map((f) => `<tr>
      <td><a href="${cap(`/attachments/${f.id}`)}" target="_blank">${esc(f.filename)}</a></td>
      <td class="small muted">${f.size < 1024 ? "< 1" : (f.size / 1024).toFixed(0)} KB</td>
      <td style="white-space:nowrap"><a href="${cap(`/attachments/${f.id}`)}?download=1" class="small">⬇</a>
        <button type="button" class="ghost small" data-del-file="${f.id}" title="Delete">✕</button></td></tr>`).join("")
    || `<tr><td class="muted">No files yet. Snap a photo of the receipt and attach it here.</td></tr>`;
  if (!dlg.open) dlg.showModal();
}

// Receive stock (buying) or count stock (fixing the number on hand)
function openStockDialog({ stock, id, name, cost, qty }) {
  const dlg = $("#stockDialog");
  const receiving = stock === "receive";
  dlg.dataset.mode = stock;
  dlg.dataset.id = id;
  $("#stockTitle").textContent = receiving ? `Receive stock · ${name}` : `Count stock · ${name}`;
  $("#stockQtyLabel").firstChild.textContent = receiving ? "Quantity received " : "Counted on the shelf ";
  $("#stockQty").value = receiving ? "" : qty;
  $("#stockCost").value = receiving && Number(cost) ? (cost / 100).toFixed(2) : "";
  $("#stockCostRow").classList.toggle("hidden", !receiving);
  $("#stockAccountRow").classList.toggle("hidden", !receiving);
  $("#stockCost").required = receiving;
  $("#stockDate").value = today();
  $("#stockNote").value = "";
  // How you paid: a bank or card, on account (A/P), or stock you already owned (equity)
  const choices = [...bankAccounts(), ...state.accounts.filter((a) => a.code === "2100" || a.code === "3000")];
  $("#stockAccount").innerHTML = choices.map((a) => `<option value="${a.id}">${esc(a.code)} · ${esc(a.name)}</option>`).join("");
  dlg.showModal();
}

async function openHistory(id, name) {
  const moves = await api(cap(`/items/${id}/history`));
  const KIND = { purchase: "Received", sale: "Sold", adjust: "Count", void: "Returned (void)" };
  $("#infoTitle").textContent = `Stock history · ${name}`;
  $("#infoBody").innerHTML = `<table><tr><th>Date</th><th>What</th><th class="num">Qty</th><th class="num">Unit cost</th><th>Note</th></tr>
    ${moves.map((m) => `<tr><td>${esc(m.date)}</td><td>${KIND[m.kind] || esc(m.kind)}</td>
      <td class="num ${m.quantity < 0 ? "neg" : "pos"}">${m.quantity > 0 ? "+" : ""}${m.quantity}</td>
      <td class="num">${money(m.unit_cost)}</td><td class="small">${esc(m.note)}</td></tr>`).join("")
      || `<tr><td colspan="5" class="muted">No stock movements yet.</td></tr>`}</table>`;
  $("#infoDialog").showModal();
}

// ------------------------------------------------------------ Ctrl+K search
// One box that finds anything: customers, invoices, accounts, transactions...
// plus "go to" shortcuts for every page. Arrow keys move, Enter opens.
const PAGES = [...document.querySelectorAll("nav a")].map((a) => ({ kind: "page", view: a.dataset.view, label: a.textContent.trim() }));
const KIND_ICON = { page: "↪", customer: "👤", vendor: "🏪", invoice: "🧾", bill: "📄", item: "📦", account: "📒", transaction: "💳" };
let searchResults = [], searchIndex = 0, searchTimer;

function openSearch() {
  $("#searchInput").value = "";
  renderSearch(PAGES);
  $("#searchDialog").showModal();
  $("#searchInput").focus();
}
function renderSearch(list) {
  searchResults = list.slice(0, 40);
  searchIndex = 0;
  $("#searchList").innerHTML = searchResults.map((r, n) => `<li data-n="${n}" class="${n ? "" : "sel"}">
      <span>${KIND_ICON[r.kind] || ""}</span><span class="grow">${esc(r.label)}</span>
      <span class="small muted">${esc(r.sub || (r.kind === "page" ? "Go to page" : r.kind))}</span></li>`).join("")
    || `<li class="muted">Nothing found</li>`;
}
async function runSearch() {
  const q = $("#searchInput").value.trim();
  const pages = PAGES.filter((p) => p.label.toLowerCase().includes(q.toLowerCase()));
  if (q.length < 2) return renderSearch(pages);
  const found = await fetch(cap(`/search?q=${encodeURIComponent(q)}`)).then((r) => r.json());
  if ($("#searchInput").value.trim() === q) renderSearch([...pages, ...found]);   // ignore stale answers
}
function moveSearch(step) {
  if (!searchResults.length) return;
  searchIndex = (searchIndex + step + searchResults.length) % searchResults.length;
  document.querySelectorAll("#searchList li").forEach((li, n) => li.classList.toggle("sel", n === searchIndex));
  document.querySelector("#searchList li.sel")?.scrollIntoView({ block: "nearest" });
}
// Open what was picked: each kind of result lives on a different page
function pickSearch(r) {
  if (!r) return;
  $("#searchDialog").close();
  if (r.kind === "page") return go(r.view);
  if (r.kind === "account") { state.registerAccount = String(r.id); return go("register"); }
  if (r.kind === "transaction") { state.txFilter = { q: r.label }; return go("transactions"); }
  go({ customer: "invoices", invoice: "invoices", vendor: "bills", bill: "bills", item: "products" }[r.kind]);
}
$("#searchInput").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 150); });
$("#searchInput").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { e.preventDefault(); moveSearch(1); }
  if (e.key === "ArrowUp") { e.preventDefault(); moveSearch(-1); }
  if (e.key === "Enter") { e.preventDefault(); pickSearch(searchResults[searchIndex]); }
});
$("#searchList").addEventListener("click", (e) => pickSearch(searchResults[e.target.closest("li")?.dataset.n]));
document.addEventListener("keydown", (e) => {
  // Ctrl+K on Windows/Linux, Cmd+K on Mac, or "/" when not typing in a field
  const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName);
  if (((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") || (e.key === "/" && !typing)) {
    e.preventDefault();
    if (!$("#searchDialog").open) openSearch();
  }
});

// Fill in and open the payment pop-up for an invoice or a bill
function openPayDialog({ pay, id, due, label }) {
  const dlg = $("#payDialog");
  dlg.dataset.kind = pay;
  dlg.dataset.id = id;
  $("#payTitle").textContent = { invoice: `Receive payment · ${label}`, credit: `Credit note for ${label}` }[pay] || `Pay ${label}`;
  // Credit notes don't move money, so they ask for a reason instead of a bank account
  const isCredit = pay === "credit";
  $("#payAccountRow").classList.toggle("hidden", isCredit);
  $("#payReasonRow").classList.toggle("hidden", !isCredit);
  $("#payReason").value = "";
  $("#payAmount").value = (due / 100).toFixed(2);   // default: the full balance
  $("#payDate").value = today();
  $("#payAccount").innerHTML = bankAccounts().map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");
  dlg.showModal();
}

// ================================================================ navigation
async function render() {
  if (!state.company) { $("#view").innerHTML = ""; return; }
  try { $("#view").innerHTML = await views[state.view](); } catch { /* toast already shown */ }
  updateInvoiceTotals(); updateJournalDiff(); updateRecSummary();
  const pending = await fetch(cap("/transactions?unreviewed=1")).then((r) => r.json());
  $("#reviewBadge").textContent = pending.length || "";
}
function go(view) {
  state.view = view;
  document.body.classList.remove("menu-open");   // phones: hide the menu again
  const navView = view === "register" ? "accounts" : view;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === navView));
  render();
}
window.go = go; // used by inline onclick handlers

async function refreshAccounts() {
  if (state.company) state.accounts = await fetch(cap("/accounts")).then((r) => r.json());
}

async function loadCompanies(selectId) {
  const data = await api("/api/companies");
  state.ai = data.ai;
  $("#logout").classList.toggle("hidden", !data.auth);   // only shown when a password is set
  if (!data.companies.length) {
    // First run: create a starter company so the app isn't empty
    const r = await api("/api/companies", { method: "POST", body: { name: "My Business" } });
    return loadCompanies(r.id);
  }
  const sel = $("#company");
  sel.innerHTML = data.companies.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  state.company = Number(selectId || localStorage.company || data.companies[0].id);
  if (!data.companies.some((c) => c.id === state.company)) state.company = data.companies[0].id;
  sel.value = state.company;
  localStorage.company = state.company;
  state.txFilter = {}; state.rec = null;
  await refreshAccounts();
  state.items = await fetch(cap("/items")).then((r) => r.json());
  // Create any recurring transactions/invoices that have come due since last time
  const run = await api(cap("/recurring/run"), { method: "POST", body: {} });
  if (run.created) toast(`${run.created} recurring item(s) created`);
  render();
}
$("#company").addEventListener("change", (e) => { state.chat = []; loadCompanies(e.target.value); });

// ================================================================ dark mode
function toggleTheme(force) {
  const dark = force ?? document.documentElement.dataset.theme !== "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $("#themeToggle").textContent = dark ? "☀️ Light mode" : "🌙 Dark mode";
  localStorage.theme = dark ? "dark" : "light";
}
toggleTheme(localStorage.theme ? localStorage.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);

loadCompanies();

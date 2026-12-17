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
    // A failed fetch while offline gets a plain-English message
    toast(navigator.onLine ? err.message : "You're offline, so this can't be loaded or saved right now.", true);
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
  : doc.kind === "receipt" ? `<span class="pill">Paid · sales receipt</span>`
  : doc.status === "paid" ? `<span class="pill">Paid</span>`
  : doc.overdue ? `<span class="pill bad">Overdue</span>`
  : doc.status === "partial" ? `<span class="pill warn">Partly paid</span>`
  : `<span class="pill warn">Open</span>`;

// ------------------------------------------------------------- tiny Markdown
// Enough Markdown for AI answers: headings, bold/italic, `code`, bullet and
// numbered lists, tables and code blocks.
// SAFETY: the text is escaped FIRST (esc), so any HTML Claude or a user
// writes shows up as plain text. Only the tags added below are real HTML.
function inline(s) {   // s is already escaped
  return s.replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])[*_]([^*_\s][^*_]*?)[*_](?=[\s.,;:!?)]|$)/g, "$1<em>$2</em>");
}
const looksLikeNumber = (c) => /^[-−+]?\$?[\d,]+(\.\d+)?%?$/.test(c.replace(/<\/?strong>/g, "").trim());
function markdown(text) {
  const lines = esc(text).split("\n");
  let html = "", list = null, i = 0;
  const closeList = () => { if (list) { html += `</${list}>`; list = null; } };
  const isRow = (l) => /^\s*\|.*\|\s*$/.test(l || "");
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {                       // ``` code block ```
      closeList();
      const code = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
      html += `<pre><code>${code.join("\n")}</code></pre>`;
      i++; continue;
    }
    if (isRow(line) && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || "")) {   // a table
      closeList();
      const head = cells(line);
      let body = "";
      for (i += 2; isRow(lines[i]); i++) {
        body += `<tr>${cells(lines[i]).map((c) => `<td${looksLikeNumber(c) ? ' class="num"' : ""}>${c}</td>`).join("")}</tr>`;
      }
      html += `<div class="md-table"><table><tr>${head.map((c) => `<th>${c}</th>`).join("")}</tr>${body}</table></div>`;
      continue;
    }
    const ul = line.match(/^\s*[-*•] (.*)/), ol = line.match(/^\s*\d+[.)] (.*)/);
    const kind = ul ? "ul" : ol ? "ol" : null;
    if (kind !== list) { closeList(); if (kind) { html += `<${kind}>`; list = kind; } }
    if (kind) html += `<li>${inline((ul || ol)[1])}</li>`;
    else if (/^#{1,6} /.test(line)) html += `<h3>${inline(line.replace(/^#+ /, ""))}</h3>`;
    else if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) html += "<hr>";
    else if (line.trim()) html += `<p>${inline(line)}</p>`;
    i++;
  }
  closeList();
  return html;
}

// ===================================================================== VIEWS
const views = {
  // ---------------------------------------------------------------- dashboard
  async dashboard() {
    const [d, ins, fc, pc, hc] = await Promise.all([api(cap("/dashboard")), api(cap("/insights")),
      api(cap("/forecast?days=90")), api(cap("/profit-change")), api(cap("/health"))]);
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
      <div class="two">
      <div class="card link-card" onclick="go('profit')" title="See why profit changed">
        <h2>${esc(pc.label)} vs. ${esc(pc.prev_label.split(" ")[0])}</h2>
        <div class="row" style="align-items:baseline">
          <div class="stat"><div class="value ${pc.change < 0 ? "neg" : pc.change > 0 ? "pos" : ""}">${pc.change > 0 ? "▲ " : pc.change < 0 ? "▼ " : ""}${money(Math.abs(pc.change))}</div></div>
          <div class="small muted">profit ${pc.change > 0 ? "up" : pc.change < 0 ? "down" : "unchanged"}</div>
          <button class="small ghost" style="flex:0 0 auto">Why? →</button>
        </div>
        <p class="small muted" style="margin:6px 0 0">${esc(pc.summary[1] || pc.summary[0])}</p></div>
      <div class="card link-card" onclick="go('forecast')" title="Open the cash forecast">
        <h2>Cash in 90 days <span class="small muted">if nothing new happens</span></h2>
        <div class="row" style="align-items:baseline">
          <div class="stat"><div class="value ${fc.ending_cash < 0 ? "neg" : ""}">${money(fc.ending_cash)}</div></div>
          <div class="small muted">Lowest point ${money(fc.low.balance)} on ${esc(fc.low.date)}
            ${fc.first_negative ? `<br><span class="pill bad">⚠ could go below $0 on ${esc(fc.first_negative)}</span>` : ""}</div>
          <button class="small ghost" style="flex:0 0 auto">See forecast →</button>
        </div></div>
      </div>
      <div class="card link-card health-teaser" onclick="go('health')" title="Open the books health check">
        ${scoreRing(hc.score, 56)}
        <div><strong>Books health: ${esc(hc.grade)}</strong>
          <div class="small muted">${hc.to_fix ? `${hc.to_fix} thing(s) to tidy up, biggest first` : "Nothing to fix. Nice work!"}</div></div>
        <button class="small ghost" style="flex:0 0 auto;margin-left:auto">Check →</button></div>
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
            <select name="category_account_id" id="qCategory">${accountOptions(CATEGORIES)}</select>
          </div>
          ${projectSelect() ? `<div class="row">${projectSelect()}</div>` : ""}
          <!-- Split: one payment shared between several categories -->
          <div id="splitBox" class="split-box hidden">
            <div id="splitRows">${splitRow()}${splitRow()}</div>
            <div class="row" style="align-items:center">
              <button type="button" class="ghost small" id="addSplit" style="flex:0 0 auto">+ Category</button>
              <span id="splitLeft" class="small muted" aria-live="polite"></span>
            </div>
          </div>
          <div class="row" style="align-items:center">
            <button>Save</button>
            <button type="button" class="ghost small" id="splitToggle" style="flex:0 0 auto">✂ Split</button>
          </div>
        </form>
        <form class="card" id="importForm">
          <h2>Import bank / card file</h2>
          <p class="small muted">CSV (with Date, Description and Amount or Debit/Credit columns), or the OFX / QFX file
            most banks offer as "Quicken" or "Money" download. Re-importing the same file is safe: duplicates are skipped.</p>
          <input type="file" id="csvFile" accept=".csv,.ofx,.qfx" style="width:100%;margin-bottom:8px">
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
    const [txns, transfers] = await Promise.all([api(cap("/transactions?unreviewed=1")), api(cap("/transfers"))]);
    if (!txns.length) return `<h1>Review queue</h1><div class="card">🎉 All caught up. Nothing to review.</div>`;
    // Money moved between your own accounts shows up in BOTH files. Counting it
    // as income + expense would inflate both, so offer to merge each pair.
    const transferCard = transfers.length ? `
      <div class="card" id="transferCard">
        <h2>🔁 These look like transfers between your accounts</h2>
        <p class="small muted">Same amount leaving one account and arriving in another within a few days. A transfer isn't income or an expense, so matching them keeps your profit right.</p>
        <table><tr><th>Out of</th><th>Into</th><th class="num">Amount</th><th>Dates</th><th></th></tr>
        ${transfers.map((p) => `<tr>
          <td>${esc(p.from)}<div class="small muted">${esc(p.out_desc)}</div></td>
          <td>${esc(p.to)}<div class="small muted">${esc(p.in_desc)}</div></td>
          <td class="num">${money(p.amount)}</td>
          <td class="small">${esc(p.out_date)}${p.in_date !== p.out_date ? ` → ${esc(p.in_date)}` : ""}</td>
          <td><button class="small" data-transfer-out="${p.out_id}" data-transfer-in="${p.in_id}">Match as transfer</button></td></tr>`).join("")}
        </table></div>` : "";
    return `
      <h1>Review queue</h1>
      <p class="muted">Imported transactions that no rule matched. Pick a category, and tick “remember” to create a rule so it's automatic next time.</p>
      ${transferCard}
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
    const [customers, invoices, creditNotes, habits, fees] = await Promise.all([api(cap("/customers")), api(cap("/invoices")),
      api(cap("/credit-notes")), api(cap("/customers/habits")), api(cap("/late-fees"))]);
    const lf = fees.settings;
    state.items = await api(cap("/items"));
    return `
      <h1>Invoices &amp; customers</h1>
      <div class="two">
        <form class="card" id="invoiceForm">
          <h2>New invoice</h2>
          ${customers.length ? `
          <div class="row"><select name="customer_id">${customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select>
            ${projectSelect()}</div>
          <!-- Paid now = a sales receipt: invoice + payment in one step -->
          <div class="row paid-now"><label class="small"><input type="checkbox" name="paid_now" id="paidNow"> Paid on the spot (sales receipt)</label>
            <select name="deposit_account_id" id="depositTo" class="hidden" disabled aria-label="Deposit to">${accountOptions(BANKS)}</select></div>
          <div class="row" id="dueDates"><label class="small">Issued <input type="date" name="issue_date" value="${today()}"></label>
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
            <td style="white-space:nowrap"><a class="small" href="/statement/${state.company}/${c.id}" target="_blank" title="Printable statement of account">Statement</a>
              <button class="small ghost" data-portal="${c.id}" data-label="${esc(c.name)}"
                title="${c.portal_token ? "Portal is on: click to copy the link again" : "A private page where this customer sees all their invoices"}">🔗 Portal${c.portal_token ? " ✓" : ""}</button>
              ${c.portal_token ? `<button class="small ghost" data-unportal="${c.id}" title="Turn the portal link off">✕</button>` : ""}</td></tr>`).join("")}</table>
        </div>
      </div>
      <div class="card"><h2>Late fees <span class="small muted">optional: charged once per overdue invoice, as a separate small invoice</span></h2>
        <form id="lateFeeForm" class="row" style="align-items:end">
          <label class="small">Percent of what's owed <input name="percent" value="${esc(lf.percent)}" style="max-width:90px"></label>
          <label class="small">Plus a flat fee <input name="flat" value="${(lf.flat / 100).toFixed(2)}" style="max-width:90px"></label>
          <label class="small">After this many days late <input name="grace_days" value="${lf.grace_days}" style="max-width:90px"></label>
          <button class="small ghost" style="flex:0 0 auto">Save</button>
        </form>
        ${fees.rows.length ? `<table>
          <tr><th>Invoice</th><th>Customer</th><th class="num">Days late</th><th class="num">Still owed</th><th class="num">Late fee</th></tr>
          ${fees.rows.map((r) => `<tr><td>${esc(r.number)}</td><td>${esc(r.customer)}</td><td class="num">${r.days_late}</td>
            <td class="num">${money(r.balance_due)}</td><td class="num">${money(r.fee)}</td></tr>`).join("")}</table>
          <button class="small" id="applyLateFees" data-ids="${fees.rows.map((r) => r.invoice_id).join(",")}">Add ${fees.rows.length} late fee${fees.rows.length > 1 ? "s" : ""} · ${money(fees.total)}</button>
          <span class="small muted">Check your local rules and your payment terms before charging late fees.</span>`
        : `<p class="small muted">${Number(lf.percent) || lf.flat ? "No invoices are due a late fee right now." : "Late fees are off. Set a percent or a flat fee to turn them on."}</p>`}
      </div>
      <div class="card"><h2>All invoices</h2><table>
        <tr><th>#</th><th>Customer</th><th>Issued</th><th>Due</th><th class="num">Total</th><th class="num">Balance due</th><th>Status</th><th></th></tr>
        ${invoices.map((i) => `<tr>
          <td><a href="/invoice/${state.company}/${i.id}" target="_blank" title="Open printable invoice">${esc(i.number)}</a></td>
          <td>${esc(i.customer_name)}</td><td>${esc(i.issue_date)}</td><td>${esc(i.due_date)}</td>
          <td class="num">${money(i.total)}</td><td class="num">${money(i.balance_due)}</td>
          <td>${statusPill(i)}${i.late_fee_for ? ` <span class="pill muted-pill">late fee</span>` : ""}</td>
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
    const [vendors, bills, plan] = await Promise.all([api(cap("/vendors")), api(cap("/bills")), api(cap("/bill-plan"))]);
    const advice = { pay: `<span class="pill">✓ Safe to pay</span>`, wait: `<span class="pill warn">⏸ Wait</span>`,
                     later: `<span class="pill muted-pill">Later</span>` };
    const planCard = plan.rows.length ? `
      <form class="card" id="billPlanForm">
        <h2>What can I pay now?</h2>
        <p class="small muted">Bills due in the next two weeks, oldest first, paid only while your bank balance stays above your cushion.
          Money you're still waiting to receive isn't counted.</p>
        <div class="grid">
          ${stat("Cash in the bank", plan.cash, "", "muted")}
          ${stat("Safe to pay now", plan.to_pay, `${plan.rows.filter((r) => r.advice === "pay").length} bill(s)`, "muted")}
          ${stat("Cash left after", plan.after_paying, `cushion ${money(plan.cushion)}`, "muted")}
        </div>
        <table><tr><th></th><th>Vendor</th><th>Due</th><th class="num">Amount</th><th>Advice</th></tr>
        ${plan.rows.map((r) => `<tr>
          <td><input type="checkbox" name="bill" value="${r.bill_id}" ${r.advice === "pay" ? "checked" : ""} aria-label="Pay ${esc(r.vendor)} ${esc(r.reference)}"></td>
          <td>${esc(r.vendor)} <span class="small muted">${esc(r.reference)}</span></td>
          <td>${esc(r.due_date)}${r.overdue ? ` <span class="pill bad">overdue</span>` : ""}</td>
          <td class="num">${money(r.amount)}</td>
          <td>${advice[r.advice]} <div class="small muted">${esc(r.reason)}</div></td></tr>`).join("")}
        </table>
        <div class="row"><select name="account_id" title="Pay from">${accountOptions(BANKS)}</select>
          <button style="flex:0 0 auto" id="payPlanned">Pay ticked bills</button></div>
      </form>
      <form class="card row" id="cushionForm">
        <label class="small">Always keep at least <input name="cushion" value="${(plan.cushion / 100).toFixed(2)}" style="max-width:120px"> in the bank</label>
        <button class="ghost" style="flex:0 0 auto">Save cushion</button>
      </form>` : "";
    return `
      <h1>Bills &amp; vendors</h1>
      ${planCard}
      <div class="two">
        <form class="card" id="billForm">
          <h2>Enter a bill</h2>
          ${vendors.length ? `
          <div class="row"><select name="vendor_id">${vendors.map((v) => `<option value="${v.id}">${esc(v.name)}</option>`).join("")}</select>
            <input name="reference" placeholder="Vendor's bill #"></div>
          <div class="row"><label class="small">Bill date <input type="date" name="bill_date" value="${today()}"></label>
            <label class="small">Due <input type="date" name="due_date" value="${inDays(30)}"></label></div>
          <div class="row"><input name="amount" placeholder="Amount" required><select name="account_id">${accountOptions(["expense", "asset"])}</select></div>
          ${projectSelect() ? `<div class="row">${projectSelect()}</div>` : ""}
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

  // ----------------------------------------------------------------- projects
  async projects() {
    if (state.project) return views.project();
    const [list, customers] = await Promise.all([api(cap("/projects")), api(cap("/customers"))]);
    const pct = (n) => (n === null || n === undefined ? "–" : `${n}%`);
    return `
      <h1>Projects</h1>
      <p class="muted">Tag invoices, bills, expenses and hours to a job and see whether it actually made money (job costing).</p>
      <form class="card" id="projectForm">
        <h2>New project</h2>
        <div class="row"><input name="name" placeholder="Project name, e.g. Kitchen remodel" required>
          <select name="customer_id"><option value="">No customer</option>${customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select>
          <input name="budget" placeholder="Cost budget (optional)" inputmode="decimal" style="max-width:180px">
          <button style="flex:0 0 auto">Create</button></div>
      </form>
      <div class="card"><table>
        <tr><th>Project</th><th class="num">Income</th><th class="num">Costs</th><th class="num">Profit</th><th class="num">Margin</th><th>Budget used</th><th class="num">Unbilled</th></tr>
        ${list.map((p) => `<tr class="clickable" data-project="${p.id}" tabindex="0">
          <td><strong>${esc(p.name)}</strong> ${p.status === "done" ? `<span class="pill muted-pill">Done</span>` : ""}
            <div class="small muted">${esc(p.customer || "")}</div></td>
          <td class="num">${money(p.total_income)}</td><td class="num">${money(p.total_costs)}</td>
          <td class="num ${p.profit < 0 ? "neg" : "pos"}">${p.profit < 0 ? "▼ " : p.profit > 0 ? "▲ " : ""}${money(p.profit)}</td>
          <td class="num">${pct(p.margin)}</td>
          <td>${p.budget_used === null ? `<span class="small muted">no budget</span>` : `<div class="progress ${p.budget_used > 100 ? "over" : ""}"><span style="width:${Math.min(100, p.budget_used)}%"></span></div>
            <span class="small ${p.budget_used > 100 ? "neg" : "muted"}">${p.budget_used}% of ${money(p.budget)}${p.budget_used > 100 ? " ⚠ over" : ""}</span>`}</td>
          <td class="num">${p.unbilled_amount ? money(p.unbilled_amount) : "–"}</td></tr>`).join("") ||
          `<tr><td colspan="7" class="muted">No projects yet. Create one above, then pick it on invoices, bills, expenses and time.</td></tr>`}
      </table></div>`;
  },
  async project() {
    const [p, invs, bills, txns] = await Promise.all([api(cap(`/projects/${state.project}`)), api(cap("/invoices")),
      api(cap("/bills")), api(cap("/transactions?limit=200"))]);
    // Things that could be added: not on any project yet
    // (for a customer's project, only that customer's invoices make sense)
    const freeInv = invs.filter((i) => !i.project_id && i.status !== "void" && (!p.customer_id || i.customer_id === p.customer_id));
    const freeBills = bills.filter((b) => !b.project_id);
    const freeTx = txns.filter((t) => !t.project_id && !t.invoice_id && !t.bill_id && t.lines.some((l) => l.type === "expense"));
    const bar = (rows, total) => rows.map((r) => `<tr><td>${esc(r.name)}</td><td class="num">${money(r.amount)}</td>
      <td style="width:40%"><div class="progress"><span style="width:${total ? Math.round((r.amount / total) * 100) : 0}%"></span></div></td></tr>`).join("");
    return `
      <p><button class="ghost small" id="backToProjects">← All projects</button></p>
      <h1>📁 ${esc(p.name)} ${p.status === "done" ? `<span class="pill muted-pill">Done</span>` : ""}</h1>
      <p class="muted">${p.customer ? `For ${esc(p.customer)} · ` : ""}started ${esc(p.created_at)}</p>
      <div class="grid">
        ${stat("Income", p.total_income, "", "muted")}
        ${stat("Costs", p.total_costs, p.budget ? `${p.budget_used}% of the ${money(p.budget)} budget` : "no budget set", p.budget_used > 100 ? "neg" : "muted")}
        ${stat("Profit", p.profit, p.margin === null ? "" : `${p.margin}% margin`, p.profit < 0 ? "neg" : "pos")}
        ${stat("Not invoiced yet", p.unbilled_amount, `${p.unbilled_hours} h of ${p.hours} h logged`, "muted")}
      </div>
      ${p.still_owed ? `<div class="card small">💬 The customer still owes <strong>${money(p.still_owed)}</strong> on this project's invoices.</div>` : ""}
      <div class="two">
        <div class="card"><h2>Income</h2><table>${bar(p.income, p.total_income) || `<tr><td class="muted">No income yet.</td></tr>`}</table></div>
        <div class="card"><h2>Costs</h2><table>${bar(p.costs, p.total_costs) || `<tr><td class="muted">No costs yet.</td></tr>`}</table></div>
      </div>
      <div class="card"><h2>Entries</h2><table>
        <tr><th>Date</th><th>Description</th><th class="num">Effect on profit</th></tr>
        ${p.transactions.map((t) => `<tr><td>${esc(t.date)}</td><td>${esc(t.description)}</td>
          <td class="num ${t.effect < 0 ? "neg" : "pos"}">${t.effect > 0 ? "+" : ""}${money(t.effect)}</td></tr>`).join("") ||
          `<tr><td colspan="3" class="muted">Nothing tagged yet.</td></tr>`}
      </table></div>
      <div class="two">
        <form class="card" id="projectAddForm"><h2>Add existing</h2>
          <p class="small muted">Put an invoice, bill or expense you already recorded on this project.</p>
          <div class="row"><select name="target"><option value="">Choose…</option>
            ${freeInv.length ? `<optgroup label="Invoices">${freeInv.map((i) => `<option value="invoice:${i.id}">${esc(i.number)} · ${esc(i.customer_name)} · ${money(i.total)}</option>`).join("")}</optgroup>` : ""}
            ${freeBills.length ? `<optgroup label="Bills">${freeBills.map((b) => `<option value="bill:${b.id}">${esc(b.vendor_name)} ${esc(b.reference)} · ${money(b.total)}</option>`).join("")}</optgroup>` : ""}
            ${freeTx.length ? `<optgroup label="Expenses">${freeTx.slice(0, 60).map((t) => `<option value="transaction:${t.id}">${esc(t.date)} · ${esc(t.description)}</option>`).join("")}</optgroup>` : ""}
          </select><button style="flex:0 0 auto">Add</button></div></form>
        <form class="card" id="projectBudgetForm"><h2>Budget &amp; status</h2>
          <div class="row"><label class="small">Cost budget <input name="budget" value="${(p.budget / 100).toFixed(2)}" style="max-width:120px"></label>
            <button class="ghost" style="flex:0 0 auto">Save</button>
            <button type="button" class="ghost" id="projectStatus" data-status="${p.status === "done" ? "active" : "done"}" style="flex:0 0 auto">
              ${p.status === "done" ? "Reopen" : "✓ Mark done"}</button></div></form>
      </div>`;
  },

  // ---------------------------------------------------------- purchase orders
  async pos() {
    const [vendors, pos] = await Promise.all([api(cap("/vendors")), api(cap("/purchase-orders"))]);
    const pill = (po) => po.status === "billed" ? `<span class="pill">Billed</span>`
      : po.status === "cancelled" ? `<span class="pill muted-pill">Cancelled</span>`
      : po.late ? `<span class="pill bad">Late</span>` : `<span class="pill warn">Open</span>`;
    return `
      <h1>Purchase orders</h1>
      <p class="muted">Order from a vendor before you're billed. A PO isn't in your books yet: when the goods and the bill arrive, one click turns it into a bill.</p>
      <form class="card" id="poForm">
        <h2>New purchase order</h2>
        ${vendors.length ? `
        <div class="row"><select name="vendor_id">${vendors.map((v) => `<option value="${v.id}">${esc(v.name)}</option>`).join("")}</select>
          <label class="small">Ordered <input type="date" name="order_date" value="${today()}"></label>
          <label class="small">Needed by <input type="date" name="expected_date" value="${inDays(14)}"></label></div>
        <div id="poLines">${poRow()}</div>
        <div class="row"><button type="button" class="ghost small" id="addPoLine" style="flex:0 0 auto">+ Line</button>
          <select name="account_id" title="Category for the bill">${accountOptions(["expense", "asset"])}</select>${projectSelect()}</div>
        <input name="note" placeholder="Note to the vendor (optional)" style="width:100%;margin-bottom:8px">
        <button>Create purchase order</button>` : `<p class="muted">Add a vendor on the Bills page first.</p>`}
      </form>
      <div class="card"><table>
        <tr><th>#</th><th>Vendor</th><th>Ordered</th><th>Needed by</th><th class="num">Total</th><th>Status</th><th></th></tr>
        ${pos.map((po) => `<tr><td><a href="/po/${state.company}/${po.id}" target="_blank" rel="noopener">${esc(po.number)}</a></td>
          <td>${esc(po.vendor_name)}<div class="small muted">${esc(po.items.map((i) => i.description).join(", "))}</div></td>
          <td>${esc(po.order_date)}</td><td>${esc(po.expected_date)}</td><td class="num">${money(po.total)}</td><td>${pill(po)}</td>
          <td style="white-space:nowrap">${po.status === "open" ? `
            <input class="po-amt" data-po-amt="${po.id}" placeholder="${(po.total / 100).toFixed(2)}" aria-label="Bill amount if different" title="Bill amount if different" style="max-width:90px">
            <button class="small" data-po-bill="${po.id}">→ Bill</button>
            <button class="ghost small" data-po-cancel="${po.id}">Cancel</button>` : ""}</td></tr>`).join("") ||
          `<tr><td colspan="7" class="muted">No purchase orders yet.</td></tr>`}
      </table></div>`;
  },

  // ------------------------------------------------------------- books health
  async health() {
    const h = await api(cap("/health"));
    return `
      <h1>Books health check</h1>
      <div class="card health-head">
        ${scoreRing(h.score, 132)}
        <div><h2 style="margin:0">${esc(h.grade)}</h2>
          <p class="muted">${h.to_fix ? `Fix the items below, biggest first, and your score goes up. Each shows how many points it costs.` :
            "Everything checks out. Your accountant will love you."}</p></div>
      </div>
      <div class="card"><ul class="checklist">
        ${h.checks.map((c) => `<li class="${c.ok ? "ok" : "bad"}">
          <span class="check-icon" aria-hidden="true">${c.ok ? "✓" : "!"}</span>
          <div><strong>${esc(c.title)}</strong>${c.ok ? "" : `<div class="small muted">${esc(c.detail)}</div>`}</div>
          ${c.ok ? `<span class="small muted">ok</span>` : `<span class="small neg">−${c.penalty} pts</span>
            <button class="small" data-go="${esc(c.view)}">Fix →</button>`}</li>`).join("")}
      </ul></div>`;
  },

  // ----------------------------------------------------------- money calendar
  async calendar() {
    const month = state.calMonth || today().slice(0, 7);
    const c = await api(cap(`/calendar?month=${month}`));
    const byDate = Object.fromEntries(c.days.map((d) => [d.date, d]));
    const [y, m] = month.split("-").map(Number);
    const shift = (n) => { const d = new Date(y, m - 1 + n, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; };
    const short = (cents) => { const v = Math.abs(cents) / 100; return v >= 1000 ? `$${(v / 1000).toFixed(1)}k` : `$${Math.round(v)}`; };
    const cells = [];
    for (let i = 0; i < c.first_weekday; i++) cells.push(`<div class="cal-cell empty" aria-hidden="true"></div>`);
    for (let n = 1; n <= c.days_in_month; n++) {
      const iso = `${month}-${String(n).padStart(2, "0")}`, d = byDate[iso];
      const tax = d && d.items.some((i) => i.kind === "tax");
      cells.push(`<button type="button" class="cal-cell ${iso === c.today ? "today" : ""} ${iso < c.today ? "past" : ""} ${state.calDay === iso ? "sel" : ""}"
        data-cal-day="${iso}" aria-label="${iso}${d ? `: in ${money(d.in)}, out ${money(d.out)}` : ": nothing"}">
        <span class="cal-n">${n}</span>
        ${d && d.in ? `<span class="cal-in">▲ ${short(d.in)}</span>` : ""}
        ${d && d.out ? `<span class="cal-out">▼ ${short(d.out)}</span>` : ""}
        ${tax ? `<span class="cal-tax">🧾 tax</span>` : ""}</button>`);
    }
    const sel = state.calDay && byDate[state.calDay];
    return `
      <h1>Money calendar</h1>
      <p class="muted">Past days show what really moved through your bank and cards; today onward shows what's expected (the same as the cash forecast).</p>
      <form class="card row" id="calForm" style="align-items:center">
        <button type="button" class="ghost" data-cal-month="${shift(-1)}" style="flex:0 0 auto" aria-label="Previous month">←</button>
        <input type="month" name="month" value="${month}" style="max-width:180px" aria-label="Month">
        <button type="button" class="ghost" data-cal-month="${shift(1)}" style="flex:0 0 auto" aria-label="Next month">→</button>
        <span class="small" style="margin-left:auto"><span class="pos">▲ In ${money(c.total_in)}</span> · <span class="neg">▼ Out ${money(c.total_out)}</span></span>
      </form>
      <div class="card">
        <div class="cal-grid cal-head" aria-hidden="true">${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((w) => `<div>${w}</div>`).join("")}</div>
        <div class="cal-grid">${cells.join("")}</div>
      </div>
      ${sel ? `<div class="card" id="calDetail"><h2>${esc(sel.date)} ${sel.date < c.today ? `<span class="small muted">actual</span>` : `<span class="small muted">expected</span>`}</h2>
        <table>${sel.items.map((i) => `<tr><td>${esc(i.label)}</td>
          <td class="num ${i.amount < 0 ? "neg" : i.amount > 0 ? "pos" : ""}">${i.amount ? money(i.amount) : ""}</td></tr>`).join("")}</table></div>` : ""}
      <details class="card"><summary>Table view</summary><table>
        <tr><th>Date</th><th class="num">In</th><th class="num">Out</th><th>What</th></tr>
        ${c.days.map((d) => `<tr><td>${esc(d.date)}</td><td class="num">${d.in ? money(d.in) : ""}</td><td class="num">${d.out ? money(d.out) : ""}</td>
          <td class="small">${d.items.map((i) => esc(i.label)).join("; ")}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">Nothing this month.</td></tr>`}
      </table></details>`;
  },

  // ---------------------------------------------------------------- estimates
  async estimates() {
    const [customers, ests] = await Promise.all([api(cap("/customers")), api(cap("/estimates"))]);
    state.items = await api(cap("/items"));
    const pill = (e) => e.status === "partial" ? `<span class="pill warn">Part invoiced</span>`
      : e.status === "invoiced" ? `<span class="pill">Invoiced · ${esc(e.invoices.length > 1 ? e.invoices.join(", ") : e.invoice_number)}</span>`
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
        ${ests.map((e) => {
          // Progress billing: how much of the estimate (before tax) is invoiced so far
          const pct = e.subtotal ? Math.round((e.billed / e.subtotal) * 100) : 0;
          const progress = e.status === "partial" ? `<div class="progress" role="img" aria-label="${pct}% invoiced">
              <span style="width:${pct}%"></span></div>
            <div class="small muted">${money(e.billed)} of ${money(e.subtotal)} invoiced (${pct}%) · ${esc(e.invoices.join(", "))}</div>` : "";
          const partForm = `<span class="part-bill"><input class="est-pct" data-est-pct="${e.id}" value="${e.status === "partial" ? "" : "50"}"
              placeholder="%" inputmode="decimal" aria-label="Percent to invoice now" style="max-width:60px">%
            <button class="ghost small" data-est-part="${e.id}">Invoice part</button></span>`;
          return `<tr><td>${esc(e.number)}</td><td>${esc(e.customer_name)}</td><td>${esc(e.issue_date)}</td>
          <td>${esc(e.expiry_date)}</td><td class="num">${money(e.total)}</td><td>${pill(e)}${progress}</td>
          <td style="white-space:nowrap">${e.status === "open" ? `<button class="small" data-est-invoice="${e.id}">→ Invoice</button>
            ${partForm}
            <button class="ghost small" data-est-status="declined" data-est-id="${e.id}">Declined</button>`
            : e.status === "partial" ? `<button class="small" data-est-rest="${e.id}">Invoice the rest</button> ${partForm}`
            : e.status === "declined" ? `<button class="ghost small" data-est-status="open" data-est-id="${e.id}">Reopen</button>` : ""}</td></tr>`;
        }).join("") ||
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
    const [s, bk] = await Promise.all([api(cap("/settings")), api("/api/backups")]);
    const size = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
    return `
      <h1>Settings &amp; audit log</h1>
      <div class="card" id="backupCard">
        <h2>🛟 Backups</h2>
        <p class="small muted">BookNest saves a copy of your books and receipts when it starts and every day after,
          and keeps the newest ${bk.keep}. Folder: <code>${esc(bk.folder)}</code>
          (set <code>BOOKNEST_BACKUPS</code> to a synced folder to keep copies off this computer).</p>
        <div class="row"><button style="flex:0 0 auto" id="backupNow">Back up now</button>
          <a class="button ghost" href="/api/backup" style="flex:0 0 auto">⬇ Download a fresh copy</a></div>
        <table><tr><th>Saved</th><th class="num">Size</th><th></th></tr>
        ${bk.backups.slice(0, 10).map((b) => `<tr><td>${esc(b.made.replace("T", " "))}</td><td class="num">${size(b.bytes)}</td>
          <td><a href="/api/backups/${encodeURIComponent(b.name)}" download>⬇ Download</a></td></tr>`).join("") ||
          `<tr><td colspan="3" class="muted">No automatic backups yet. Press “Back up now”.</td></tr>`}
        </table>
        ${bk.backups.length > 10 ? `<p class="small muted">…and ${bk.backups.length - 10} older.</p>` : ""}
      </div>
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
      <div class="card row packet" style="align-items:center">
        <div style="flex:1 1 260px"><strong>📦 Accountant packet</strong>
          <div class="small muted">One zip with the year's P&amp;L, balance sheet, general ledger, unpaid invoices and bills,
            sales tax, 1099s, mileage, inventory and every receipt. Send it to your accountant.</div></div>
        ${[0, 1].map((n) => { const y = new Date().getFullYear() - n;
          return `<a href="${cap(`/export/accountant-${y}.zip`)}" style="flex:0 0 auto"><button type="button" class="${n ? "ghost " : ""}small">⬇ ${y}</button></a>`; }).join("")}
      </div>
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

  // ---------------------------------------------------------- quarterly taxes
  async taxes() {
    const year = state.taxYear || new Date().getFullYear();
    const tx = await api(cap(`/taxes?year=${year}`));
    const STATUS = { future: ["muted-pill", "not started"], "in progress": ["", "in progress"],
                     due: ["warn", "payment due"], past: ["muted-pill", "due date passed"] };
    const nxt = tx.next;
    return `
      <h1>Quarterly taxes</h1>
      <p class="muted">If you work for yourself, nobody takes tax out of your pay, so the IRS expects payments four times a year.
        BookNest suggests what to put aside from each quarter's profit. It's a savings guide, not a tax calculation:
        your accountant can tell you the right percent and the exact amounts.</p>
      <div class="grid">
        ${stat(`Put aside for ${year}`, tx.total_set_aside, `${esc(tx.percent)}% of profit`, "muted")}
        ${stat("Paid so far", tx.paid)}
        ${stat("Still to pay", tx.remaining)}
        ${nxt ? stat(`Next: ${nxt.quarter}, due ${nxt.due}`, nxt.set_aside, "or the next business day", "muted") : ""}
      </div>
      <div class="card"><h2>${year} by quarter</h2><table>
        <tr><th>Quarter</th><th>Profit from</th><th>Due</th><th class="num">Profit</th><th class="num">Put aside</th><th></th></tr>
        ${tx.quarters.map((q) => `<tr><td><strong>${q.quarter}</strong></td><td class="small">${q.start} → ${q.end}</td>
          <td>${q.due}</td><td class="num ${q.profit < 0 ? "neg" : ""}">${money(q.profit)}</td><td class="num">${money(q.set_aside)}</td>
          <td><span class="pill ${STATUS[q.status][0]}">${STATUS[q.status][1]}</span></td></tr>`).join("")}
      </table>
      <p class="small muted">The quarters are uneven (2, 3 and 4 months) because that's how the IRS sets them. A loss in one quarter means nothing to put aside for it.</p></div>
      <div class="two">
        <form class="card" id="taxPayForm"><h2>Record a tax payment</h2>
          <div class="row"><input type="date" name="date" value="${today()}" required>
            <input name="amount" placeholder="Amount" value="${nxt ? (nxt.set_aside / 100).toFixed(2) : ""}" required></div>
          <div class="row"><select name="account_id" title="Paid from">${accountOptions(BANKS)}</select>
            <input name="label" value="${nxt ? `${nxt.quarter} ${year}` : ""}" placeholder="e.g. Q2 ${year}"></div>
          <button>Record payment</button>
          <p class="small muted">Recorded as "Estimated Tax Payments" (an owner's equity account), not as a business expense.</p></form>
        <div class="card"><h2>Settings</h2>
          <form id="taxPctForm" class="row" style="align-items:end"><label class="small">Percent of profit to put aside
            <input name="percent" value="${esc(tx.percent)}" style="max-width:90px"></label><button class="small ghost" style="flex:0 0 auto">Save</button></form>
          <form id="taxYearForm" class="row" style="align-items:end"><label class="small">Year <input name="year" value="${year}" style="max-width:90px"></label>
            <button class="small ghost" style="flex:0 0 auto">Show</button></form>
          <p class="small muted">25–30% is a common starting point for US sole owners (federal income tax plus self-employment tax). State tax is extra.</p>
        </div>
      </div>`;
  },

  // --------------------------------------------------------------- time
  async time() {
    const [t, customers] = await Promise.all([api(cap("/time")), api(cap("/customers"))]);
    setTimer(t.running);
    const custOptions = customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
    const rate = localStorage[`rate:${state.company}`] || "";
    if (!customers.length) {
      return `<h1>Time tracking</h1><div class="card">Add a customer first (on <a onclick="go('invoices')">Invoices &amp; customers</a>), then track time for them here.</div>`;
    }
    const r = t.running;
    return `
      <h1>Time tracking</h1>
      <p class="muted">Track hours with the timer, or type them in afterwards. When you're ready,
        "Bill these hours" turns a customer's unbilled time into an invoice: one line per entry.</p>
      <div class="two">
        ${r ? `<div class="card timer-card running">
            <h2>⏱ Timer running</h2>
            <div class="timer-clock" id="timerClock" aria-live="off">${clock(r.elapsed)}</div>
            <p><strong>${esc(r.customer)}</strong> · ${esc(r.description)} <span class="small muted">at ${money(r.rate)}/h</span></p>
            <button id="stopTimer">■ Stop and save</button></div>`
        : `<form class="card timer-card" id="timerForm"><h2>⏱ Start a timer</h2>
            <div class="row"><select name="customer_id">${custOptions}</select>
              <input name="rate" placeholder="Rate / hour" value="${esc(rate)}" style="flex:0 0 120px"></div>
            <input name="description" placeholder="What are you working on?" style="width:100%;margin-bottom:8px">
            <button>▶ Start</button>
            <p class="small muted">The timer keeps running if you close the page. Time is rounded up to the next minute.</p></form>`}
        <form class="card" id="timeForm"><h2>Add time by hand</h2>
          <div class="row"><select name="customer_id">${custOptions}</select>
            <input type="date" name="date" value="${today()}" required style="flex:0 0 160px"></div>
          <div class="row"><input name="hours" placeholder="Hours (1.5 or 1:30)" required>
            <input name="rate" placeholder="Rate / hour" value="${esc(rate)}"></div>
          <input name="description" placeholder="Description" style="width:100%;margin-bottom:8px">
          ${projectSelect() ? `<div class="row">${projectSelect()}</div>` : ""}
          <button>Add time</button></form>
      </div>
      <div class="card"><h2>Ready to bill</h2><table>
        <tr><th>Customer</th><th class="num">Hours</th><th class="num">Amount</th><th></th></tr>
        ${t.unbilled.map((u) => `<tr><td>${esc(u.customer)}</td><td class="num">${hm(u.minutes)}</td><td class="num">${money(u.amount)}</td>
          <td class="num"><button class="small" data-bill-time="${u.customer_id}" data-label="${esc(u.customer)}">Bill these hours →</button></td></tr>`).join("")
          || `<tr><td colspan="4" class="muted">No unbilled time. 🎉</td></tr>`}
      </table></div>
      <div class="card"><h2>Time entries</h2><table>
        <tr><th>Date</th><th>Customer</th><th>Description</th><th class="num">Time</th><th class="num">Rate</th><th class="num">Amount</th><th></th></tr>
        ${t.entries.map((e) => `<tr><td>${esc(e.date)}</td><td>${esc(e.customer)}</td><td>${esc(e.description)}</td>
          <td class="num">${hm(e.minutes)}</td><td class="num">${money(e.rate)}</td><td class="num">${money(e.amount)}</td>
          <td>${e.invoice_id ? `<span class="pill">billed · ${esc(e.invoice_number)}</span>`
            : `<button class="ghost small" data-del-time="${e.id}" title="Delete">✕</button>`}</td></tr>`).join("")
          || `<tr><td colspan="7" class="muted">No time yet.</td></tr>`}
      </table></div>`;
  },

  // -------------------------------------------------- why did profit change?
  async profit() {
    const pc = await api(cap(`/profit-change${state.profitMonth ? `?month=${state.profitMonth}` : ""}`));
    state.profitMonth = pc.month;
    const most = Math.max(1, ...pc.drivers.map((d) => Math.abs(d.impact)));
    const signed = (c) => (c > 0 ? "+" : c < 0 ? "−" : "") + money(Math.abs(c));
    return `
      <h1>Why did profit change?</h1>
      <form class="card row" id="profitForm" style="align-items:center">
        <label class="small" style="flex:0 0 auto">Month <input type="month" name="month" value="${esc(pc.month)}" max="${today().slice(0, 7)}"></label>
        <button class="small" style="flex:0 0 auto">Compare</button>
        <span class="small muted">compared with ${esc(pc.prev_label)}${pc.partial ? " (same days, since this month isn't over)" : ""}</span>
        ${state.ai ? `<button type="button" class="ghost small" id="askProfit" style="flex:0 0 auto">✨ Ask Claude about it</button>` : ""}
      </form>
      <div class="grid">
        ${stat(`Profit · ${pc.label}`, pc.this.net)}
        ${stat(`Profit · ${pc.prev_label}`, pc.prev.net)}
        ${stat("Change", pc.change, pc.change > 0 ? "▲ up" : pc.change < 0 ? "▼ down" : "no change", pc.change > 0 ? "pos" : pc.change < 0 ? "neg" : "muted")}
      </div>
      <div class="card"><h2>In plain English</h2>
        <ul class="explain">${pc.summary.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      <div class="card"><h2>What moved profit <span class="small muted">biggest effect first</span></h2>
        ${pc.drivers.length ? `<div class="dv" role="list">
          ${pc.drivers.slice(0, 10).map((d) => `<div class="dv-row" role="listitem"
              title="${esc(d.account)}: ${money(d.prev)} → ${money(d.this)}">
            <span class="dv-name">${esc(d.account)}</span>
            <span class="dv-left">${d.impact < 0 ? `<i class="dv-bar hurt" style="width:${(Math.abs(d.impact) / most) * 100}%"></i>` : ""}</span>
            <span class="dv-right">${d.impact > 0 ? `<i class="dv-bar helped" style="width:${(d.impact / most) * 100}%"></i>` : ""}</span>
            <span class="dv-val">${d.impact > 0 ? "▲" : "▼"} ${signed(d.impact)} <span class="small muted">${d.impact > 0 ? "helped" : "hurt"}</span></span>
          </div>`).join("")}</div>
          <div class="small muted dv-legend"><span>◀ hurt profit</span><span>helped profit ▶</span></div>
          <details class="small"><summary>Show as a table</summary><table>
            <tr><th>Account</th><th class="num">${esc(pc.prev_label)}</th><th class="num">${esc(pc.label)}</th><th class="num">Effect on profit</th></tr>
            ${pc.drivers.map((d) => `<tr><td>${esc(d.account)} <span class="small muted">${d.type}</span></td><td class="num">${money(d.prev)}</td>
              <td class="num">${money(d.this)}</td><td class="num ${d.impact < 0 ? "neg" : "pos"}">${signed(d.impact)}</td></tr>`).join("")}
          </table></details>`
        : `<p class="muted">Nothing changed between these months.</p>`}
      </div>
      ${pc.customers.length ? `<div class="card"><h2>Invoiced by customer</h2><table>
        <tr><th>Customer</th><th class="num">${esc(pc.prev_label)}</th><th class="num">${esc(pc.label)}</th><th class="num">Change</th></tr>
        ${pc.customers.map((c) => `<tr><td>${esc(c.name)}</td><td class="num">${money(c.prev)}</td><td class="num">${money(c.this)}</td>
          <td class="num ${c.change < 0 ? "neg" : "pos"}">${signed(c.change)}</td></tr>`).join("")}</table></div>` : ""}`;
  },

  // ----------------------------------------------------------------------- ask
  // A chat about your books. Messages are kept in this browser (localStorage,
  // per company), and the last few are sent along so follow-ups work.
  async ask() {
    const suggestions = ["Who owes me the most money?", "Why was profit different last month?",
      "What are my biggest expenses this year?", "Will I have enough cash for next month's bills?",
      "How much unbilled time do I have?", "¿Cuánto gané este año?"];
    return `
      <div class="chat-page">
        <div class="chat-head">
          <h1>Ask your books ✨</h1>
          ${state.chat.length ? `<button class="ghost small" id="newChat" style="flex:0 0 auto">＋ New chat</button>` : ""}
        </div>
        ${state.ai ? "" : `<div class="card muted">AI is off. Install the <code>anthropic</code> package and run <code>ant auth login</code> (or set ANTHROPIC_API_KEY), then restart the app.</div>`}
        <div class="chat" id="chat" aria-live="polite">
          ${state.chat.length ? state.chat.map(chatMessage).join("") : `
            <div class="chat-welcome">
              <div class="avatar big">🪺</div>
              <h2>What would you like to know?</h2>
              <p class="small muted">BookNest works out the numbers first; Claude explains them. Ask in any language.</p>
              <div class="chips">${suggestions.map((q) => `<button class="chip" data-suggest="${esc(q)}" ${state.ai ? "" : "disabled"}>${esc(q)}</button>`).join("")}</div>
            </div>`}
        </div>
        <form id="askForm" class="composer">
          <textarea name="question" id="askInput" rows="1" placeholder="Message your books… (Enter to send, Shift+Enter for a new line)"
            required ${state.ai ? "" : "disabled"}></textarea>
          <button aria-label="Send" title="Send" ${state.ai ? "" : "disabled"}>➤</button>
        </form>
      </div>`;
  },
};

// ------------------------------------------------------------- chat helpers
function chatMessage(m, i) {
  const bot = m.role === "assistant";
  return `<div class="msg ${bot ? "bot" : "user"}">
    ${bot ? `<div class="avatar" aria-hidden="true">🪺</div>` : ""}
    <div class="msg-body">
      <div class="bubble ${bot ? "bot" : "user"} ${m.error ? "error" : ""}">${bot ? markdown(m.text) : esc(m.text).replace(/\n/g, "<br>")}</div>
      ${bot && m.action ? actionCard(m, i) : ""}
      ${bot && !m.error ? `<div class="msg-actions"><button class="ghost small" data-copy="${i}" title="Copy answer">⧉ Copy</button></div>` : ""}
    </div></div>`;
}

// ------------------------------------------------------------- chat actions
// Claude can PROPOSE an entry ("I spent $42 on ink"). It's shown as a card;
// nothing is saved until you press "Do it", which calls the same endpoints
// (and checks) as the normal forms. m.actionState: undefined | "done" | "skipped"
const ACTION_LABELS = { record_expense: "Record expense", create_invoice: "Create invoice", add_time: "Log time" };
function actionCard(m, i) {
  const a = m.action;
  const rows = [
    ["Date", a.date],
    a.customer && ["Customer", a.customer],
    a.amount && ["Amount", money(Math.round(Number(a.amount) * 100))],
    a.hours && ["Hours", a.hours],
    a.account && ["Category", a.account],
    a.bank && ["Paid from", a.bank],
    a.description && ["Description", a.description],
  ].filter(Boolean);
  const status = m.actionState === "done" ? `<p class="small pos" role="status">✓ Saved${m.actionNote ? ` · ${esc(m.actionNote)}` : ""}</p>`
    : m.actionState === "skipped" ? `<p class="small muted">Not saved</p>`
    : `<div class="row"><button data-act-do="${i}">✓ Do it</button><button class="ghost" data-act-skip="${i}">Not now</button></div>`;
  return `<div class="action-card ${m.actionState || ""}">
    <div class="small muted">Proposed: <strong>${esc(ACTION_LABELS[a.type] || a.type)}</strong></div>
    <dl>${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
    ${status}</div>`;
}
async function doChatAction(i) {
  const m = state.chat[i], a = m.action;
  if (a.type === "record_expense") {
    await api(cap("/transactions"), { method: "POST", body: { date: a.date, description: a.description || "Expense",
      amount: "-" + a.amount, bank_account_id: a.bank_account_id, category_account_id: a.account_id } });
    m.actionNote = "in Transactions";
  } else if (a.type === "create_invoice") {
    const due = new Date(a.date + "T00:00:00"); due.setDate(due.getDate() + 30);
    const r = await api(cap("/invoices"), { method: "POST", body: { customer_id: a.customer_id, issue_date: a.date,
      due_date: due.toISOString().slice(0, 10), items: [{ description: a.description || "Services", quantity: "1", unit_price: a.amount }] } });
    const inv = (await api(cap("/invoices"))).find((x) => x.id === r.id);
    m.actionNote = inv ? `${inv.number}, due ${inv.due_date}` : "in Invoices";
  } else if (a.type === "add_time") {
    // Use the rate from this customer's most recent time entry, if any
    const t = await api(cap("/time"));
    const last = t.entries.find((e) => e.customer_id === a.customer_id);
    await api(cap("/time"), { method: "POST", body: { customer_id: a.customer_id, date: a.date, hours: a.hours,
      description: a.description, rate: last ? String(last.rate / 100) : "0" } });
    m.actionNote = last ? `at ${money(last.rate)}/h` : "no rate yet: set it in Time tracking";
  }
  m.actionState = "done";
  saveChat();
}
const chatKey = () => `chat:${state.company}`;
function loadChat() {
  try {
    state.chat = (JSON.parse(localStorage[chatKey()] || "[]"))
      .map((m) => ({ ...m, role: m.role === "bot" ? "assistant" : m.role }));   // older saves used "bot"
  } catch { state.chat = []; }
}
const saveChat = () => { localStorage[chatKey()] = JSON.stringify(state.chat.slice(-40)); };

async function sendChat(question) {
  question = question.trim();
  if (!question) return;
  // Errors aren't real answers, so they aren't sent back as history
  const history = state.chat.filter((m) => !m.error).map(({ role, text }) => ({ role, text }));
  state.chat.push({ role: "user", text: question });
  saveChat();
  await render();
  $("#chat").insertAdjacentHTML("beforeend",
    `<div class="msg bot" id="typing"><div class="avatar" aria-hidden="true">🪺</div><div class="bubble bot typing" aria-label="Thinking"><span></span><span></span><span></span></div></div>`);
  scrollChat();
  try {
    const r = await fetch(cap("/ask"), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, history }) }).then((x) => x.json());
    state.chat.push(r.answer ? { role: "assistant", text: r.answer, action: r.action || null }
                             : { role: "assistant", text: r.error || "No answer", error: true });
  } catch (err) {
    state.chat.push({ role: "assistant", text: "Couldn't reach BookNest: " + err.message, error: true });
  }
  saveChat();
  await render();
}
function scrollChat() {
  const c = $("#chat");
  if (c) c.scrollTop = c.scrollHeight;
}

// ------------------------------------------------------------- time helpers
const clock = (sec) => { sec = Math.max(0, Math.floor(sec)); const p = (n) => String(n).padStart(2, "0");
  return `${Math.floor(sec / 3600)}:${p(Math.floor(sec / 60) % 60)}:${p(sec % 60)}`; };
const hm = (min) => `${Math.floor(min / 60)}h ${String(min % 60).padStart(2, "0")}m`;
// The server says how many seconds the timer has run; we count up from there
// using our own clock, so the two computers' clocks never need to agree.
function setTimer(running) {
  state.timer = running ? { ...running, base: running.elapsed, since: Date.now() } : null;
  $("#timerChip").classList.toggle("hidden", !running);
  tickTimer();
}
function tickTimer() {
  if (!state.timer) return;
  const text = clock(state.timer.base + (Date.now() - state.timer.since) / 1000);
  $("#timerChipClock").textContent = text;
  const big = $("#timerClock");
  if (big) big.textContent = text;
}
setInterval(tickTimer, 1000);

// One row of a split: category + amount
function splitRow() {
  return `<div class="row splitRow"><select class="spCat">${accountOptions(CATEGORIES)}</select>
    <input class="spAmt" placeholder="0.00" style="flex:0 0 110px" inputmode="decimal">
    <button type="button" class="ghost small spDel" title="Remove" style="flex:0 0 auto">✕</button></div>`;
}
// Live "left to assign" under the split rows
function updateSplitLeft() {
  const box = $("#splitBox");
  if (!box || box.classList.contains("hidden")) return;
  const total = Math.abs(cents($("#quickForm [name=amount]").value));
  const used = [...box.querySelectorAll(".spAmt")].reduce((s, i) => s + cents(i.value), 0);
  const left = total - used, el = $("#splitLeft");
  el.textContent = !total ? "Enter the full amount above first"
    : left === 0 ? "✓ Fully assigned" : left > 0 ? `${money(left)} left to assign` : `Over by ${money(-left)}`;
  el.className = "small " + (left === 0 && total ? "pos" : left < 0 ? "neg" : "muted");
}

// Small HTML builders reused by several views
// tone colors the note: "neg" for warnings (the default), "pos" for good news, "muted" for plain info
function stat(label, value, note = "", tone = "neg") {
  return `<div class="card stat"><div class="label">${label}</div>
    <div class="value ${value < 0 ? "neg" : ""}">${money(value)}</div>
    ${note ? `<div class="small ${tone}">${note}</div>` : ""}</div>`;
}
function itemRow() {
  const opts = state.items.map((it) => `<option value="${it.id}" data-desc="${esc(it.description || it.name)}" data-price="${it.price}">${esc(it.name)}</option>`).join("");
  return `<div class="row item">
    ${state.items.length ? `<select class="itemSel" style="flex:1 1 110px"><option value="">Custom…</option>${opts}</select>` : ""}
    <input class="d" placeholder="Description" style="flex:2 1 140px">
    <input class="q" value="1" title="Quantity" style="flex:0 0 55px">
    <input class="p" placeholder="Price" style="flex:0 0 85px"></div>`;
}
// Optional "which project?" picker for create forms. Empty when there are no
// active projects, so people who don't use projects never see it.
function projectSelect(selected) {
  const active = (state.projects || []).filter((p) => p.status === "active");
  if (!active.length) return "";
  return `<select name="project_id" title="Project (optional)" aria-label="Project"><option value="">No project</option>
    ${active.map((p) => `<option value="${p.id}" ${p.id === selected ? "selected" : ""}>📁 ${esc(p.name)}</option>`).join("")}</select>`;
}
function poRow() {
  return `<div class="row poLine"><input class="d" placeholder="What you're ordering" style="flex:2 1 160px">
    <input class="q" value="1" title="Quantity" aria-label="Quantity" style="flex:0 0 60px">
    <input class="p" placeholder="Unit cost" aria-label="Unit cost" style="flex:0 0 100px"></div>`;
}
// A score ring for the health check: an SVG circle whose stroke length shows the score
function scoreRing(score, size = 120) {
  const r = size / 2 - 8, c = 2 * Math.PI * r;
  const tone = score >= 90 ? "var(--income)" : score >= 75 ? "var(--accent)" : score >= 50 ? "#c98a00" : "var(--expense)";
  return `<svg class="ring" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="Score ${score} out of 100">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--border)" stroke-width="8"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${tone}" stroke-width="8" stroke-linecap="round"
      stroke-dasharray="${(c * score) / 100} ${c}" transform="rotate(-90 ${size / 2} ${size / 2})"/>
    <text x="50%" y="50%" text-anchor="middle" dominant-baseline="central" class="ring-text" style="font-size:${size / 4}px">${score}</text></svg>`;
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
      <td>${esc(t.description)} ${t.reviewed ? "" : `<span class="pill warn">review</span>`}
        ${t.lines.length > 2 && ["manual", "import"].includes(t.source) ? `<span class="pill muted-pill">split</span>` : ""}</td>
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
document.addEventListener("input", (e) => {
  updateInvoiceTotals(); updateJournalDiff(); updateSplitLeft();
  if (e.target.id === "askInput") {        // grow the chat box with its text (up to a limit)
    e.target.style.height = "auto";
    e.target.style.height = Math.min(e.target.scrollHeight, 180) + "px";
  }
});
// In the chat box, Enter sends and Shift+Enter starts a new line
document.addEventListener("keydown", (e) => {
  if (e.target.id === "askInput" && e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    e.target.form.requestSubmit();
  }
});
document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.id === "receiptFile") onReceiptChosen(t.files[0]);
  if (t.id === "paidNow") {      // a sales receipt has no due date, but needs a deposit account
    $("#depositTo").classList.toggle("hidden", !t.checked);
    $("#depositTo").disabled = !t.checked;
    $("#dueDates [name=due_date]").closest("label").classList.toggle("hidden", t.checked);
    $("#invoiceForm button:not([type])").textContent = t.checked ? "Save sales receipt" : "Create invoice";
  }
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
    case "quickForm": {
      if (!$("#splitBox").classList.contains("hidden")) {
        // Split mode: send the parts instead of one category
        d.splits = [...document.querySelectorAll(".splitRow")]
          .map((r) => ({ account_id: r.querySelector(".spCat").value, amount: r.querySelector(".spAmt").value }))
          .filter((sp) => sp.amount);
        delete d.category_account_id;
      }
      await post("/transactions", d);
      toast(d.splits ? `Saved, split ${d.splits.length} ways` : "Saved");
      break;
    }
    case "timerForm":
      localStorage[`rate:${state.company}`] = d.rate;          // remember the rate for next time
      await post("/time/start", d); toast("Timer started"); break;
    case "timeForm":
      localStorage[`rate:${state.company}`] = d.rate;
      await post("/time", d); toast("Time added"); break;
    case "profitForm": state.profitMonth = d.month; break;
    case "lateFeeForm": await post("/late-fees/settings", d); toast("Late fee settings saved"); break;
    case "taxPctForm": await post("/taxes/percent", d); toast("Saved"); break;
    case "taxYearForm": state.taxYear = Number(d.year) || null; break;
    case "taxPayForm": await post("/taxes/pay", d); toast("Tax payment recorded"); break;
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
      if (!file) return toast("Choose a CSV, OFX or QFX file first", true);
      const r = await post("/import", { csv: await file.text(), bank_account_id: d.bank_account_id, use_ai: !!d.use_ai });
      toast(`Imported ${r.imported}, skipped ${r.skipped_duplicates} duplicates` + (r.ai_suggested ? `, AI suggested ${r.ai_suggested}` : ""));
      break;
    }
    case "invoiceForm": {
      if (d.paid_now) {
        await post("/sales-receipts", { ...d, date: d.issue_date, items: readItems($("#items")) });
        toast("Sales receipt saved: paid in full");
      } else {
        await post("/invoices", { ...d, items: readItems($("#items")) });
        toast("Invoice created");
      }
      break;
    }
    case "projectForm": await post("/projects", d); toast("Project created"); break;
    case "projectBudgetForm": await post(`/projects/${state.project}`, d); toast("Budget saved"); break;
    case "projectAddForm": {
      if (!d.target) return toast("Pick something to add", true);
      const [kind, id] = d.target.split(":");
      await post("/tag-project", { kind, id: Number(id), project_id: state.project });
      toast("Added to the project");
      break;
    }
    case "poForm": {
      const items = [...document.querySelectorAll(".poLine")].map((r) => ({ description: r.querySelector(".d").value,
        quantity: r.querySelector(".q").value, unit_cost: r.querySelector(".p").value }));
      await post("/purchase-orders", { ...d, items });
      toast("Purchase order created");
      break;
    }
    case "calForm": state.calMonth = d.month; break;
    case "billPlanForm": {
      const ids = [...f.querySelectorAll("[name=bill]:checked")].map((x) => Number(x.value));
      if (!ids.length) return toast("Tick at least one bill", true);
      const r = await post("/bills/pay-many", { bill_ids: ids, account_id: d.account_id });
      toast(`Paid ${r.paid} bill(s)`);
      break;
    }
    case "cushionForm": await post("/bill-plan/cushion", d); toast("Cushion saved"); break;
    case "askForm": return sendChat(d.question);   // sendChat re-renders itself
  }
  await refreshAccounts();
  render();
}

async function handleClick(e) {
  const t = e.target;
  const navLink = t.closest("nav a");          // also works when the badge inside is clicked
  if (navLink) { state.project = null; return go(navLink.dataset.view); }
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
  if (t.closest("#timerChip")) return go("time");
  if (t.dataset.suggest) return sendChat(t.dataset.suggest);
  const projRow = t.closest("[data-project]");
  if (projRow) { state.project = Number(projRow.dataset.project); return render(); }
  if (t.id === "backToProjects") { state.project = null; return render(); }
  if (t.id === "projectStatus") {
    await api(cap(`/projects/${state.project}`), { method: "POST", body: { status: t.dataset.status } });
    toast(t.dataset.status === "done" ? "Marked done" : "Reopened");
    return render();
  }
  if (t.id === "addPoLine") { $("#poLines").insertAdjacentHTML("beforeend", poRow()); return; }
  if (t.dataset.poBill) {
    const amount = $(`[data-po-amt="${t.dataset.poBill}"]`).value.trim();
    await api(cap(`/purchase-orders/${t.dataset.poBill}/bill`), { method: "POST", body: { amount } });
    toast("Bill created from the purchase order");
    return render();
  }
  if (t.dataset.poCancel) {
    if (!confirm("Cancel this purchase order?")) return;
    await api(cap(`/purchase-orders/${t.dataset.poCancel}/cancel`), { method: "POST", body: {} });
    return render();
  }
  if (t.dataset.go) return go(t.dataset.go);
  const calDay = t.closest("[data-cal-day]");
  if (calDay) { state.calDay = state.calDay === calDay.dataset.calDay ? null : calDay.dataset.calDay; return render(); }
  if (t.dataset.calMonth) { state.calMonth = t.dataset.calMonth; state.calDay = null; return render(); }
  if (t.dataset.transferOut) {
    await api(cap("/transfers/match"), { method: "POST", body: { out_id: Number(t.dataset.transferOut), in_id: Number(t.dataset.transferIn) } });
    toast("Matched as a transfer");
    return render();
  }
  if (t.id === "backupNow") {
    await api("/api/backups", { method: "POST" });
    toast("Backup saved");
    return render();
  }
  if (t.dataset.estPart || t.dataset.estRest) {
    const id = t.dataset.estPart || t.dataset.estRest;
    const percent = t.dataset.estPart ? $(`[data-est-pct="${id}"]`).value.trim() : null;
    if (t.dataset.estPart && !percent) return toast("Type a percent first", true);
    const r = await api(cap(`/estimates/${id}/invoice-part`), { method: "POST", body: { percent } });
    toast(`Invoice created`);
    return render();
  }
  if (t.dataset.actDo) {
    t.disabled = true;                                  // no double-saves on a double click
    try { await doChatAction(Number(t.dataset.actDo)); toast("Saved"); } catch { t.disabled = false; return; }
    return render();
  }
  if (t.dataset.actSkip) { state.chat[t.dataset.actSkip].actionState = "skipped"; saveChat(); return render(); }
  if (t.id === "newChat") { state.chat = []; saveChat(); return render(); }
  if (t.dataset.copy) {
    await navigator.clipboard.writeText(state.chat[t.dataset.copy].text).then(() => toast("Copied"), () => toast("Couldn't copy", true));
    return;
  }
  if (t.id === "askProfit") {
    const month = $("#profitForm [name=month]").value || state.profitMonth;
    go("ask", false);    // switch page without drawing it: sendChat draws it once
    return sendChat(`Why did my profit change in ${month} compared with the month before? What should I watch?`);
  }
  if (t.id === "splitToggle") {
    const box = $("#splitBox"), on = box.classList.toggle("hidden") === false;
    $("#qCategory").classList.toggle("hidden", on);
    $("#qCategory").disabled = on;        // disabled fields aren't sent with the form
    t.textContent = on ? "✕ No split" : "✂ Split";
    return updateSplitLeft();
  }
  if (t.id === "addSplit") { $("#splitRows").insertAdjacentHTML("beforeend", splitRow()); return; }
  if (t.classList.contains("spDel")) {
    if (document.querySelectorAll(".splitRow").length > 2) t.closest(".splitRow").remove();
    return updateSplitLeft();
  }
  if (t.dataset.share) {
    const { url } = await api(cap(`/invoices/${t.dataset.share}/share`), { method: "POST", body: {} });
    try { await navigator.clipboard.writeText(url); toast(`Link to ${t.dataset.label} copied. Paste it into an email to your customer.`); }
    catch { prompt(`Copy this link for ${t.dataset.label}:`, url); }   // clipboard blocked: show it instead
    return render();
  }
  if (t.dataset.portal) {
    const { url } = await api(cap(`/customers/${t.dataset.portal}/portal`), { method: "POST", body: {} });
    try { await navigator.clipboard.writeText(url); toast(`Portal link for ${t.dataset.label} copied. They'll see all their invoices there.`); }
    catch { prompt(`Copy this portal link for ${t.dataset.label}:`, url); }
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
  } else if (t.dataset.unportal && confirm("Turn this customer's portal link off? The old link will stop working.")) {
    await api(cap(`/customers/${t.dataset.unportal}/portal`), { method: "DELETE" });
    toast("Portal link turned off");
  } else if (t.id === "applyLateFees" && confirm("Create these late-fee invoices? Each one is a separate invoice to the customer.")) {
    const r = await api(cap("/late-fees/apply"), { method: "POST", body: { invoice_ids: t.dataset.ids.split(",") } });
    toast(`${r.created.length} late-fee invoice(s) created`);
  } else if (t.id === "stopTimer") {
    await api(cap("/time/stop"), { method: "POST", body: {} });
    toast("Time saved");
  } else if (t.dataset.billTime && confirm(`Create an invoice for ${t.dataset.label}'s unbilled hours? It's dated today and due in 30 days.`)) {
    await api(cap("/time/bill"), { method: "POST", body: { customer_id: t.dataset.billTime, issue_date: today(), due_date: inDays(30) } });
    toast(`Invoice created for ${t.dataset.label}. Find it under Invoices & customers.`);
  } else if (t.dataset.delTime && confirm("Delete this time entry?")) {
    await api(cap(`/time/${t.dataset.delTime}`), { method: "DELETE" });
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
  if (state.view === "ask") { scrollChat(); $("#askInput")?.focus(); }
  const pending = await fetch(cap("/transactions?unreviewed=1")).then((r) => r.json()).catch(() => []);
  $("#reviewBadge").textContent = pending.length || "";
}
// Rows you can click (projects) also open with Enter/Space from the keyboard
document.addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.matches("tr[data-project]")) { e.preventDefault(); e.target.click(); }
});

function go(view, draw = true) {
  state.view = view;
  document.body.classList.remove("menu-open");   // phones: hide the menu again
  const navView = view === "register" ? "accounts" : view;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === navView));
  if (draw) render();
}
window.go = go; // used by inline onclick handlers

async function refreshAccounts() {
  if (!state.company) return;
  [state.accounts, state.projects] = await Promise.all([fetch(cap("/accounts")).then((r) => r.json()),
    fetch(cap("/projects")).then((r) => r.json())]);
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
  loadChat();
  setTimer((await fetch(cap("/time")).then((r) => r.json())).running);
  // Create any recurring transactions/invoices that have come due since last time
  const run = await api(cap("/recurring/run"), { method: "POST", body: {} });
  if (run.created) toast(`${run.created} recurring item(s) created`);
  render();
}
$("#company").addEventListener("change", (e) => { state.profitMonth = null; loadCompanies(e.target.value); });

// ================================================================ dark mode
function toggleTheme(force) {
  const dark = force ?? document.documentElement.dataset.theme !== "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $("#themeToggle").textContent = dark ? "☀️ Light mode" : "🌙 Dark mode";
  localStorage.theme = dark ? "dark" : "light";
}
toggleTheme(localStorage.theme ? localStorage.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);

loadCompanies().catch(() => {});   // offline at start: the banner explains, "online" retries

// ============================================================ installable app
// Register the service worker (see sw.js). It only caches the app's code, so
// BookNest opens without a connection, but your numbers always come live
// from the server.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}
// A banner while the connection is down, so failed saves aren't a mystery
function showOnline() { $("#offline").classList.toggle("hidden", navigator.onLine); }
// Back online: if the app started offline, nothing was loaded yet, so load it all
window.addEventListener("online", () => { showOnline(); state.company ? render() : loadCompanies().catch(() => {}); });
window.addEventListener("offline", showOnline);
showOnline();

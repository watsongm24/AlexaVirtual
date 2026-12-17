// app.js - BookNest front end (plain JavaScript, no build step).
//
// How it works:
//   - `state` holds the current company and cached accounts.
//   - Each "view" is a function that fetches data from the Flask API and
//     writes HTML into <section id="view">.
//   - All user-supplied text goes through esc() before it's put in HTML,
//     so a transaction named "<script>" can't run code (XSS protection).

const state = { company: null, accounts: [], ai: false, view: "dashboard", chat: [] };
const $ = (sel) => document.querySelector(sel);
const today = () => new Date().toISOString().slice(0, 10);

// ---------------------------------------------------------------- utilities
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
// Cents (integer) -> "$1,234.56"
function money(cents) {
  const v = (cents || 0) / 100;
  return v.toLocaleString(undefined, { style: "currency", currency: "USD" });
}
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
    const res = await fetch(path, {
      method: options.method || "GET",
      headers: { "Content-Type": "application/json" },
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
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
// Read all named inputs inside a form element into an object
const formData = (el) => Object.fromEntries(new FormData(el).entries());

// <option> lists for account pickers, optionally filtered by type
function accountOptions(types, selected) {
  return state.accounts
    .filter((a) => !types || types.includes(a.type))
    .map((a) => `<option value="${a.id}" ${a.id === selected ? "selected" : ""}>${esc(a.code)} · ${esc(a.name)}</option>`)
    .join("");
}
const BANKS = ["asset", "liability"];          // where money moves in/out
const CATEGORIES = ["income", "expense", "equity"];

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
    const d = await api(cap("/dashboard"));
    const max = Math.max(1, ...d.months.flatMap((m) => [m.income, m.expenses]));
    return `
      <h1>Dashboard</h1>
      <div class="grid">
        ${stat("Cash in bank", d.cash)}
        ${stat("Customers owe you", d.receivable, d.overdue ? `${money(d.overdue)} overdue` : "")}
        ${stat("You owe vendors", d.payable)}
        ${stat("Net income (YTD)", d.ytd_net)}
      </div>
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
    const txns = await api(cap("/transactions"));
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
      <div class="card"><h2>Journal</h2>
        <div class="row" style="justify-content:space-between">
          <span class="small muted">${txns.length} most recent</span>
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
    const [customers, invoices] = await Promise.all([api(cap("/customers")), api(cap("/invoices"))]);
    return `
      <h1>Invoices &amp; customers</h1>
      <div class="two">
        <form class="card" id="invoiceForm">
          <h2>New invoice</h2>
          ${customers.length ? `
          <div class="row"><select name="customer_id">${customers.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select></div>
          <div class="row"><label class="small">Issued <input type="date" name="issue_date" value="${today()}"></label>
            <label class="small">Due <input type="date" name="due_date" value="${new Date(Date.now() + 30 * 864e5).toISOString().slice(0, 10)}"></label></div>
          <div id="items">${itemRow()}</div>
          <div class="row"><button type="button" class="ghost small" id="addItem">+ Line item</button></div>
          <button>Create invoice</button>` : `<p class="muted">Add a customer first →</p>`}
        </form>
        <div class="card">
          <h2>Customers</h2>
          <form id="customerForm" class="row"><input name="name" placeholder="Name" required><input name="email" placeholder="Email"><button>Add</button></form>
          <table>${customers.map((c) => `<tr><td>${esc(c.name)}<div class="small muted">${esc(c.email)}</div></td><td class="num">${money(c.balance)}</td></tr>`).join("")}</table>
        </div>
      </div>
      <div class="card"><h2>All invoices</h2><table>
        <tr><th>#</th><th>Customer</th><th>Issued</th><th>Due</th><th class="num">Total</th><th>Status</th><th></th></tr>
        ${invoices.map((i) => `<tr>
          <td>${esc(i.number)}</td><td>${esc(i.customer_name)}</td><td>${esc(i.issue_date)}</td><td>${esc(i.due_date)}</td>
          <td class="num">${money(i.total)}</td>
          <td>${i.status === "paid" ? `<span class="pill">Paid</span>` : i.overdue ? `<span class="pill bad">Overdue</span>` : `<span class="pill warn">Open</span>`}</td>
          <td>${i.status === "open" ? `<button class="small" data-payinv="${i.id}">Record payment</button>` : ""}</td></tr>`).join("")}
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
            <label class="small">Due <input type="date" name="due_date" value="${new Date(Date.now() + 30 * 864e5).toISOString().slice(0, 10)}"></label></div>
          <div class="row"><input name="amount" placeholder="Amount" required><select name="account_id">${accountOptions(["expense", "asset"])}</select></div>
          <button>Save bill</button>` : `<p class="muted">Add a vendor first →</p>`}
        </form>
        <div class="card">
          <h2>Vendors</h2>
          <form id="vendorForm" class="row"><input name="name" placeholder="Name" required><input name="email" placeholder="Email"><button>Add</button></form>
          <table>${vendors.map((v) => `<tr><td>${esc(v.name)}<div class="small muted">${esc(v.email)}</div></td><td class="num">${money(v.balance)}</td></tr>`).join("")}</table>
        </div>
      </div>
      <div class="card"><h2>All bills</h2><table>
        <tr><th>Vendor</th><th>Ref</th><th>Category</th><th>Due</th><th class="num">Amount</th><th>Status</th><th></th></tr>
        ${bills.map((b) => `<tr>
          <td>${esc(b.vendor_name)}</td><td>${esc(b.reference)}</td><td>${esc(b.account_name)}</td><td>${esc(b.due_date)}</td>
          <td class="num">${money(b.total)}</td>
          <td>${b.status === "paid" ? `<span class="pill">Paid</span>` : b.overdue ? `<span class="pill bad">Overdue</span>` : `<span class="pill warn">Open</span>`}</td>
          <td>${b.status === "open" ? `<button class="small" data-paybill="${b.id}">Pay</button>` : ""}</td></tr>`).join("")}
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
        <div class="card"><table>
          <tr><th>Code</th><th>Name</th><th class="num">Balance</th></tr>
          ${groups.map((g) => `<tr><td colspan="3"><strong>${g[0].toUpperCase() + g.slice(1)}</strong></td></tr>` +
            state.accounts.filter((a) => a.type === g).map((a) =>
              `<tr><td>${esc(a.code)}</td><td>${esc(a.name)}</td><td class="num">${money(a.balance)}</td></tr>`).join("")).join("")}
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

  // ------------------------------------------------------------------- reports
  async reports() {
    const start = state.rStart || `${new Date().getFullYear()}-01-01`;
    const end = state.rEnd || today();
    const q = `?start=${start}&end=${end}`;
    const [pnl, bs] = await Promise.all([api(cap("/reports/pnl" + q)), api(cap("/reports/balance" + q))]);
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
      </div>`;
  },

  // ----------------------------------------------------------------------- ask
  async ask() {
    return `
      <h1>Ask your books ✨</h1>
      ${state.ai ? "" : `<div class="card muted">AI is off. Install the <code>anthropic</code> package and run <code>ant auth login</code> (or set ANTHROPIC_API_KEY), then restart the app.</div>`}
      <p class="muted small">Numbers are calculated by BookNest first. Claude only explains them, so it doesn't do the math itself.</p>
      <div class="chat" id="chat">${state.chat.map((m) =>
        `<div class="bubble ${m.role}">${m.role === "bot" ? markdown(m.text) : esc(m.text)}</div>`).join("")}</div>
      <form id="askForm" class="row"><input name="question" placeholder="e.g. What were my biggest expenses this year?" required ${state.ai ? "" : "disabled"}><button ${state.ai ? "" : "disabled"}>Ask</button></form>`;
  },
};

// Small HTML builders reused by several views
function stat(label, cents, note = "") {
  return `<div class="card stat"><div class="label">${label}</div>
    <div class="value ${cents < 0 ? "neg" : ""}">${money(cents)}</div>
    ${note ? `<div class="small neg">${note}</div>` : ""}</div>`;
}
function itemRow() {
  return `<div class="row item"><input class="d" placeholder="Description"><input class="q" value="1" style="max-width:70px"><input class="p" placeholder="Price"></div>`;
}
function txnTable(txns, deletable) {
  return `<table><tr><th>Date</th><th>Description</th><th>Accounts</th><th class="num">Debit</th><th class="num">Credit</th><th></th></tr>
    ${txns.map((t) => `<tr>
      <td>${esc(t.date)}</td>
      <td>${esc(t.description)} ${t.reviewed ? "" : `<span class="pill warn">review</span>`}</td>
      <td>${t.lines.map((l) => esc(l.name)).join("<br>")}</td>
      <td class="num">${t.lines.map((l) => (l.amount > 0 ? money(l.amount) : "")).join("<br>")}</td>
      <td class="num">${t.lines.map((l) => (l.amount < 0 ? money(-l.amount) : "")).join("<br>")}</td>
      <td>${deletable && !["invoice", "payment", "bill", "bill-payment"].includes(t.source) ? `<button class="ghost small" data-del="${t.id}">✕</button>` : ""}</td>
    </tr>`).join("")}</table>`;
}

// ============================================================ event handling
// One listener for the whole page ("event delegation"): it works for
// elements that views create later, so we don't re-attach handlers.
document.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target, d = formData(f);
  const post = (path, body) => api(cap(path), { method: "POST", body });
  switch (f.id) {
    case "quickForm": await post("/transactions", d); toast("Saved"); break;
    case "customerForm": await post("/customers", d); break;
    case "vendorForm": await post("/vendors", d); break;
    case "billForm": await post("/bills", d); toast("Bill saved"); break;
    case "accountForm": await post("/accounts", d); break;
    case "ruleForm": await post("/rules", d); toast("Rule added"); break;
    case "rangeForm": state.rStart = d.start; state.rEnd = d.end; break;
    case "importForm": {
      const file = $("#csvFile").files[0];
      if (!file) return toast("Choose a CSV file first", true);
      const r = await post("/import", { csv: await file.text(), bank_account_id: d.bank_account_id, use_ai: !!d.use_ai });
      toast(`Imported ${r.imported}, skipped ${r.skipped_duplicates} duplicates` + (r.ai_suggested ? `, AI suggested ${r.ai_suggested}` : ""));
      break;
    }
    case "invoiceForm": {
      const items = [...document.querySelectorAll("#items .item")]
        .map((r) => ({ description: r.querySelector(".d").value, quantity: r.querySelector(".q").value, unit_price: r.querySelector(".p").value }))
        .filter((i) => i.unit_price);
      await post("/invoices", { ...d, items });
      toast("Invoice created");
      break;
    }
    case "askForm": {
      state.chat.push({ role: "user", text: d.question });
      await render();
      $("#chat").insertAdjacentHTML("beforeend", `<div class="bubble bot typing" id="typing"><span></span><span></span><span></span></div>`);
      try {
        const r = await fetch(cap("/ask"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d) }).then((x) => x.json());
        state.chat.push({ role: "bot", text: r.answer || r.error });
      } catch (err) { state.chat.push({ role: "bot", text: "Error: " + err.message }); }
      break;
    }
  }
  await refreshAccounts();
  render();
});

document.addEventListener("click", async (e) => {
  const t = e.target;
  if (t.matches("nav a")) return go(t.dataset.view);
  if (t.id === "addItem") return $("#items").insertAdjacentHTML("beforeend", itemRow());
  if (t.id === "themeToggle") return toggleTheme();
  if (t.id === "newCompany") {
    const name = prompt("Company name?");
    if (name) { const r = await api("/api/companies", { method: "POST", body: { name } }); await loadCompanies(r.id); }
    return;
  }
  if (t.dataset.del && confirm("Delete this transaction?")) {
    await api(cap(`/transactions/${t.dataset.del}`), { method: "DELETE" });
  } else if (t.dataset.confirm) {
    const row = t.closest("tr");
    const remember = row.querySelector(".remember").checked;
    const desc = row.children[1].textContent;
    // "remember" makes a rule from the description's first word, editable later
    const keyword = remember ? prompt("Create a rule for descriptions containing:", desc.split(/[\s*#]/)[0]) : null;
    await api(cap(`/transactions/${t.dataset.confirm}/categorize`), { method: "POST", body: { account_id: row.querySelector(".cat").value, keyword } });
  } else if (t.dataset.payinv || t.dataset.paybill) {
    const banks = state.accounts.filter((a) => a.type === "asset" && a.code < "1200");
    const choice = prompt(`Paid with which account?\n${banks.map((a, i) => `${i + 1}. ${a.name}`).join("\n")}`, "1");
    const acct = banks[Number(choice) - 1];
    if (!acct) return;
    const path = t.dataset.payinv ? `/invoices/${t.dataset.payinv}/pay` : `/bills/${t.dataset.paybill}/pay`;
    await api(cap(path), { method: "POST", body: { account_id: acct.id, date: today() } });
    toast("Payment recorded");
  } else return;
  await refreshAccounts();
  render();
});

// ================================================================ navigation
async function render() {
  if (!state.company) { $("#view").innerHTML = ""; return; }
  try { $("#view").innerHTML = await views[state.view](); } catch { /* toast already shown */ }
  const pending = await fetch(cap("/transactions?unreviewed=1")).then((r) => r.json());
  $("#reviewBadge").textContent = pending.length || "";
}
function go(view) {
  state.view = view;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  render();
}
window.go = go; // used by inline onclick in the dashboard

async function refreshAccounts() {
  if (state.company) state.accounts = await fetch(cap("/accounts")).then((r) => r.json());
}

async function loadCompanies(selectId) {
  const data = await api("/api/companies");
  state.ai = data.ai;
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
  await refreshAccounts();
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

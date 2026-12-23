/* Sell screen. The server prices every change; this file only keeps the cart and the keyboard flow. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const P = window.POS;
  const state = { lines: [], customer: null, redeem: false, coupon: "", saleDiscPct: 0, priced: null, sel: -1, results: [], ri: 0,
                  payTab: "cash", incSel: null, split: [], pending: null, lastSale: null, pollT: null };
  const fmt = (c) => (c / 100).toLocaleString("en-KE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const toC = (v) => Math.round(parseFloat(String(v || "0").replace(/,/g, "")) * 100) || 0;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));

  async function api(url, data, poll) {
    const opt = { headers: { "X-CSRFToken": P.csrf, "Content-Type": "application/json" } };
    if (poll) opt.headers["X-Poll"] = "1";
    if (data !== undefined) { opt.method = "POST"; opt.body = JSON.stringify(data); }
    const r = await fetch(url, opt);
    let j = {};
    try { j = await r.json(); } catch (e) { j = { error: "Server error (" + r.status + ")" }; }
    if (r.status === 401 && j.locked) { location.href = "/lock/?next=/till/"; throw new Error("locked"); }
    j._status = r.status;
    return j;
  }
  const cartPayload = () => ({ lines: state.lines.map((l) => ({ product_id: l.product_id, qty: l.qty, manual_pct: l.manual_pct || 0, reward: l.reward || null })),
                               customer_phone: state.customer ? state.customer.phone : "", redeem: state.redeem,
                               coupon_code: state.coupon, sale_disc_pct: state.saleDiscPct });

  // ------------------------------------------------------------------ pricing & render
  let priceTimer = null, priceSeq = 0;
  function reprice() { clearTimeout(priceTimer); priceTimer = setTimeout(doPrice, 60); }
  async function doPrice() {
    const seq = ++priceSeq;
    if (!state.lines.length) { state.priced = null; render(); return; }
    const j = await api("/api/price/", cartPayload());
    if (seq !== priceSeq) return;
    if (j.error) { showWarn(j.error); return; }
    state.priced = j;
    if (j.customer) state.customer = Object.assign(state.customer || {}, j.customer);
    render();
  }
  function showWarn(t) { const w = $("warn"); if (!t) { w.classList.add("hidden"); return; } w.innerHTML = t; w.classList.remove("hidden"); }

  function render() {
    const tb = $("lines");
    if (!state.lines.length) {
      tb.innerHTML = '<tr class="empty"><td colspan="6">Scan or search to add items</td></tr>';
      ["tItems"].forEach((i) => ($(i).textContent = "0"));
      ["tSub", "tDisc", "tPts", "tVat", "tTotal"].forEach((i) => ($(i).textContent = "0.00"));
      ["rowDisc", "rowPts", "rowEarn", "rowCoupon"].forEach((i) => $(i).classList.add("hidden"));
      showWarn(""); renderCustomer(); toDisplay(); return;
    }
    const pl = state.priced ? state.priced.lines : [];
    tb.innerHTML = state.lines.map((l, i) => {
      const p = pl[i] || {};
      const qtyLabel = l.measured ? (l.qty * l.step_ml) + " ml" : l.qty;
      const disc = p.discount_c ? "-" + fmt(p.discount_c) : (l.manual_pct > 0 ? l.manual_pct + "%" : "");
      const tags = (p.promo ? ' <span class="tag info">' + esc(p.promo) + "</span>" : "") +
                   (l.reward ? ' <span class="tag warn">Reward ' + (p.reward_points || "") + " pts" + (p.reward_cash_c ? " + KSh " + fmt(p.reward_cash_c) : "") + "</span>" : "") +
                   (l.manual_pct > 0 ? ' <span class="tag">' + l.manual_pct + "% off</span>" : "");
      return '<tr data-i="' + i + '" class="' + (i === state.sel ? "sel" : "") + '"><td><b>' + esc(l.name) + "</b>" + tags + '<div class="small muted">' + esc(l.sku) +
        (l.measured ? " · KSh " + fmt(l.price_c) + " per " + l.step_ml + " ml" : "") + "</div></td>" +
        '<td class="n">' + fmt(l.price_c) + '</td><td><div class="qty"><button data-a="minus" data-i="' + i + '">−</button><input data-a="qty" data-i="' + i + '" value="' + qtyLabel + '"' + (l.measured ? " readonly" : "") + '><button data-a="plus" data-i="' + i + '">+</button></div></td>' +
        '<td class="n">' + disc + '</td><td class="n"><b>' + (p.total_c !== undefined ? fmt(p.total_c) : "…") + '</b></td><td><button class="del" data-a="del" data-i="' + i + '" title="Remove (Del)">✕</button></td></tr>';
    }).join("");
    const pr = state.priced;
    if (pr) {
      $("tItems").textContent = state.lines.reduce((a, l) => a + (l.measured ? 1 : l.qty), 0);
      $("tSub").textContent = fmt(pr.lines.reduce((a, l) => a + l.regular_c, 0));
      const disc = pr.lines.reduce((a, l) => a + (l.discount_c || 0), 0) + (pr.sale_discount_c || 0);
      $("rowDisc").classList.toggle("hidden", !disc); $("tDisc").textContent = "-" + fmt(disc);
      $("rowPts").classList.toggle("hidden", !pr.points_discount_c); $("tPts").textContent = "-" + fmt(pr.points_discount_c || 0);
      $("tVat").textContent = fmt(pr.vat_c); $("tTotal").textContent = fmt(pr.total_c);
      const cp = pr.coupon;
      $("rowCoupon").classList.toggle("hidden", !cp && !state.saleDiscPct);
      $("tCouponL").textContent = cp ? "Coupon " + cp.code : "Sale discount " + state.saleDiscPct + "%";
      $("tCoupon").innerHTML = cp && !cp.ok ? '<span style="color:var(--red)">' + esc(cp.error) + "</span>" : (pr.sale_discount_c ? "-" + fmt(pr.sale_discount_c) : (cp ? esc(cp.label) : ""));
      $("rowEarn").classList.toggle("hidden", !state.customer); $("tEarn").textContent = pr.points_earned || 0;
      const w = (pr.warnings || []).filter((x) => x);
      showWarn(w.length ? w.map(esc).join("<br>") + (w.some((x) => /owner's PIN/.test(x)) ? ' <button class="btn sm" id="btnOwnerOk">Owner approve</button>' : "") : "");
      const b = $("btnOwnerOk"); if (b) b.onclick = () => askPin("below_cost", "owner", "Owner PIN to allow the discount below the promotion / cost floor");
    }
    renderCustomer(); toDisplay();
  }
  // customer-facing second screen (same browser, opened with "Customer screen")
  const disp = "BroadcastChannel" in window ? new BroadcastChannel("pos-display") : null;
  function toDisplay() {
    if (!disp) return;
    const pr = state.priced;
    if (!pr || !state.lines.length) { disp.postMessage({ lines: [] }); return; }
    const saving = pr.lines.reduce((a, l) => a + (l.discount_c || 0), 0) + (pr.sale_discount_c || 0) + (pr.points_discount_c || 0);
    disp.postMessage({ lines: pr.lines.map((l) => ({ name: l.name, qty_label: l.qty_label, total_c: l.total_c, promo: l.promo })),
                       total_c: pr.total_c, points_earned: pr.points_earned, saving,
                       customer: state.customer ? (state.customer.first_name || state.customer.name) : "" });
  }
  $("btnDisplay").onclick = () => window.open("/display/", "posdisplay", "width=1024,height=700");
  $("btnCoupon").onclick = () => {
    const v = prompt("Coupon code (leave empty to remove)", state.coupon || ""); if (v === null) return;
    state.coupon = v.trim().toUpperCase(); reprice();
  };
  $("btnSaleDisc").onclick = () => {
    const v = prompt("Discount % on the whole sale (0 to remove)", state.saleDiscPct || ""); if (v === null) return;
    state.saleDiscPct = Math.max(0, Math.min(100, parseFloat(v) || 0)); reprice();
  };
  function renderCustomer() {
    const c = state.customer, box = $("custbox");
    if (!c) { box.innerHTML = '<div class="muted">No member on this sale</div><button class="btn sm" id="btnCust">Member (F4)</button>'; $("btnCust").onclick = openPrompt; return; }
    box.innerHTML = "<div><b>" + esc(c.name || c.first_name) + ' <span class="tag info">' + esc(c.tier || "") + '</span></b><span class="small muted">' + esc(c.masked || c.phone) +
      " · " + (c.balance ?? 0).toLocaleString() + " pts" + (state.redeem ? " · using points" : "") + '</span></div><button class="btn sm" id="btnCustX">Remove</button>';
    $("btnCustX").onclick = () => { state.customer = null; state.redeem = false; state.lines.forEach((l) => (l.reward = null)); reprice(); };
  }

  // ------------------------------------------------------------------ cart actions
  function addProduct(p, qty) {
    const ex = state.lines.findIndex((l) => l.product_id === p.id && !l.reward && !(l.manual_pct > 0));
    if (ex >= 0) { state.lines[ex].qty += qty || 1; state.sel = ex; }
    else { state.lines.push({ product_id: p.id, sku: p.sku, name: p.name, price_c: p.price_c, measured: p.measured, step_ml: p.step_ml, qty: qty || 1, manual_pct: 0 }); state.sel = state.lines.length - 1; }
    reprice(); render();
  }
  function changeQty(i, d) {
    const l = state.lines[i]; if (!l) return;
    l.qty += d;
    if (l.qty <= 0) state.lines.splice(i, 1);
    state.sel = Math.min(i, state.lines.length - 1);
    reprice(); render();
  }
  $("lines").addEventListener("click", (e) => {
    const t = e.target.closest("[data-a]"); const tr = e.target.closest("tr[data-i]");
    if (tr) state.sel = +tr.dataset.i;
    if (!t) { render(); return; }
    const i = +t.dataset.i;
    if (t.dataset.a === "plus") changeQty(i, 1);
    else if (t.dataset.a === "minus") changeQty(i, -1);
    else if (t.dataset.a === "del") changeQty(i, -state.lines[i].qty);
  });
  $("lines").addEventListener("change", (e) => {
    const t = e.target; if (t.dataset.a !== "qty") return;
    const i = +t.dataset.i, v = parseInt(t.value, 10);
    if (!(v > 0)) { render(); return; }
    state.lines[i].qty = v; reprice();
  });
  document.querySelectorAll("#quick [data-pid]").forEach((b) => (b.onclick = async () => {
    const j = await api("/api/search/?q=" + encodeURIComponent(b.dataset.sku));
    const p = (j.results || []).find((r) => r.id === +b.dataset.pid); if (p) addProduct(p, 1);
  }));

  // ------------------------------------------------------------------ search + scanner in parallel
  const q = $("q"); let keyTimes = [], searchT = null;
  q.addEventListener("keydown", (e) => {
    const now = performance.now();
    if (e.key.length === 1) keyTimes.push(now);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (state.results.length) { state.ri = (state.ri + (e.key === "ArrowDown" ? 1 : -1) + state.results.length) % state.results.length; showResults(); } return; }
    if (e.key === "Enter") {
      e.preventDefault();
      const text = q.value.trim(); if (!text) return;
      const fast = keyTimes.length >= 4 && keyTimes.slice(1).every((t, k) => t - keyTimes[k] < P.scanMs);
      const code = P.prefix && text.startsWith(P.prefix) ? text.slice(P.prefix.length) : text;
      keyTimes = [];
      clearTimeout(searchT);
      if (fast || /^\d{6,}$/.test(code)) scanCode(code);
      else if (state.results.length && state.resultsFor === text) { pick(state.ri); }
      else doSearch(text, true);
    } else if (e.key === "Escape") { hideResults(); q.value = ""; }
  });
  // typing, pasting or a phone keyboard: search as the text changes (a scanner burst is left for Enter)
  q.addEventListener("input", () => {
    clearTimeout(searchT);
    searchT = setTimeout(() => {
      const t = q.value.trim();
      const fast = keyTimes.length >= 4 && keyTimes.slice(1).every((x, k) => x - keyTimes[k] < P.scanMs);
      if (t.length >= 2 && !fast) doSearch(t, false); else if (t.length < 2) hideResults();
    }, 180);
  });
  async function scanCode(code) {
    const j = await api("/api/search/?q=" + encodeURIComponent(code));
    q.value = ""; hideResults();
    if (j.exact && j.results.length) addProduct(j.results[0], 1);
    else if (j.results && j.results.length === 1) addProduct(j.results[0], 1);
    else { beep(); showWarn("Not found: " + esc(code) + " – type the name to search"); }
  }
  async function doSearch(text, enter) {
    const j = await api("/api/search/?q=" + encodeURIComponent(text));
    if (q.value.trim() !== text) return;
    state.results = j.results || []; state.ri = 0; state.resultsFor = text;
    if (enter && state.results.length === 1) { pick(0); return; }
    showResults();
  }
  function showResults() {
    const r = $("results");
    if (!state.results.length) { r.innerHTML = '<div class="s">Nothing found</div>'; r.classList.remove("hidden"); return; }
    r.innerHTML = state.results.map((p, i) => '<div data-i="' + i + '" class="' + (i === state.ri ? "on" : "") + '"><span><b>' + esc(p.name) + '</b> <span class="s">' + esc(p.sku) + " · " + esc(p.category) + " · stock " + p.stock + " " + p.unit +
      "</span></span><b>" + (p.price_c == null ? "no price" : fmt(p.price_c) + (p.measured ? " / " + p.step_ml + " ml" : "")) + "</b></div>").join("");
    r.classList.remove("hidden");
  }
  function hideResults() { $("results").classList.add("hidden"); state.results = []; }
  $("results").addEventListener("click", (e) => { const d = e.target.closest("[data-i]"); if (d) pick(+d.dataset.i); });
  function pick(i) { const p = state.results[i]; if (!p) return; q.value = ""; hideResults(); addProduct(p, 1); q.focus(); }
  function beep() { try { const a = new AudioContext(), o = a.createOscillator(); o.frequency.value = 330; o.connect(a.destination); o.start(); setTimeout(() => { o.stop(); a.close(); }, 180); } catch (e) {} }
  // a scanner used while focus is elsewhere still lands in the search box
  let gBuf = "", gT = 0;
  document.addEventListener("keydown", (e) => {
    if (document.activeElement && ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    if (anyModal()) return;
    const now = performance.now();
    if (e.key === "Enter" && gBuf.length >= 4) { scanCode(gBuf); gBuf = ""; return; }
    if (e.key.length === 1 && /[0-9A-Za-z]/.test(e.key)) { gBuf = now - gT < P.scanMs * 2 ? gBuf + e.key : e.key; gT = now; }
  }, true);

  // ------------------------------------------------------------------ modals helpers
  const anyModal = () => document.querySelector(".modal:not(.hidden)");
  function open(id) { $(id).classList.remove("hidden"); }
  function close(id) { $(id).classList.add("hidden"); if (id === "mPay") stopPoll(); if (!anyModal()) q.focus(); }
  document.querySelectorAll("[data-close]").forEach((b) => (b.onclick = () => close(b.closest(".modal").id)));

  // ------------------------------------------------------------------ points prompt and members
  let promptThenPay = false;
  function openPrompt(thenPay) { promptThenPay = thenPay === true; $("pPhone").value = ""; $("pFound").classList.add("hidden"); open("mPrompt"); setTimeout(() => $("pPhone").focus(), 30); }
  let found = null;
  $("pOk").onclick = findMember;
  $("pPhone").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); found ? useMember() : findMember(); } });
  $("pPhone").addEventListener("input", () => { found = null; $("pFound").classList.add("hidden"); $("pOk").textContent = "Find (Enter)"; });
  async function findMember() {
    const j = await api("/api/customer/?phone=" + encodeURIComponent($("pPhone").value));
    const f = $("pFound"); f.classList.remove("hidden");
    if (j.error) { f.innerHTML = esc(j.error); found = null; return; }
    if (!j.found) { f.innerHTML = "This number is not registered. Press <b>Join now</b> or <b>Esc</b> to continue without points."; found = null; return; }
    found = j;
    f.innerHTML = "Ask: <b>Is your first name " + esc(j.first_name) + "?</b> " + esc(j.masked) + ' · <span class="tag info">' + esc(j.tier) + "</span> · " + j.balance.toLocaleString() + " points. Press Enter to add.";
    $("pOk").textContent = "Add to sale (Enter)"; $("pOk").onclick = useMember;
  }
  function useMember() { state.customer = found; found = null; $("pOk").onclick = findMember; close("mPrompt"); reprice(); if (promptThenPay) setTimeout(openPay, 150); }
  $("pNo").onclick = () => { close("mPrompt"); if (promptThenPay) openPay(true); };
  $("pJoin").onclick = () => { close("mPrompt"); $("jPhone").value = $("pPhone").value; ["jFirst", "jLast", "jBday", "jRef"].forEach((i) => ($(i).value = "")); open("mJoin"); $("jFirst").focus(); };
  $("jOk").onclick = async () => {
    const j = await api("/api/customer/join/", { phone: $("jPhone").value, first_name: $("jFirst").value, last_name: $("jLast").value, birthday: $("jBday").value,
                                                  referral: $("jRef").value, consent_sms: $("jSms").checked });
    if (j.error) { alertMsg(j.error); return; }
    state.customer = j; close("mJoin"); reprice(); if (promptThenPay) setTimeout(openPay, 150);
  };
  function alertMsg(t) { showWarn(esc(t)); }

  // ------------------------------------------------------------------ rewards
  $("btnRewards").onclick = async () => {
    if (!state.customer) { openPrompt(false); return; }
    await doPrice();
    const list = (state.priced && state.priced.rewards) || [];
    $("rwList").innerHTML = list.length ? list.map((r) => "<tr><td>" + esc(r.name) + '</td><td class="n"><b>' + r.points.toLocaleString() + " pts</b></td><td>" +
      (r.can ? '<button class="btn sm p" data-rw="points" data-sku="' + esc(r.sku) + '" data-p="' + r.product_id + '">Take for points</button> ' : '<span class="muted small">needs ' + r.points.toLocaleString() + "</span> ") +
      r.mixes.map((m) => '<button class="btn sm" data-rw="mix' + m.points + '" data-sku="' + esc(r.sku) + '" data-p="' + r.product_id + '">' + m.points + " pts + KSh " + fmt(m.cash_c) + "</button>").join(" ") + "</td></tr>").join("")
      : '<tr><td class="muted">No rewards set up yet (owner: tick "Reward" on products)</td></tr>';
    open("mRewards");
  };
  $("rwList").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-rw]"); if (!b) return;
    const j = await api("/api/search/?q=" + encodeURIComponent(b.dataset.sku));
    const p = (j.results || []).find((r) => r.id === +b.dataset.p);
    if (!p) return;
    state.lines.push({ product_id: p.id, sku: p.sku, name: p.name, price_c: p.price_c, measured: p.measured, step_ml: p.step_ml, qty: 1, manual_pct: 0, reward: b.dataset.rw });
    close("mRewards"); reprice();
  });

  // ------------------------------------------------------------------ discount, hold, recall, void
  $("btnDisc").onclick = () => {
    const l = state.lines[state.sel]; if (!l) { alertMsg("Select a line first"); return; }
    const v = prompt("Discount % for " + l.name + " (0 to remove)", l.manual_pct || ""); if (v === null) return;
    const n = Math.max(0, Math.min(100, parseFloat(v) || 0)); l.manual_pct = n; reprice();
  };
  $("btnHold").onclick = async () => {
    if (!state.lines.length) return;
    const note = prompt("Note for this held sale (e.g. customer name)", "") ?? null; if (note === null) return;
    const j = await api("/api/hold/", Object.assign(cartPayload(), { note }));
    if (j.error) { alertMsg(j.error); return; }
    newSale(); alertMsg("Held as " + j.number);
  };
  $("btnRecall").onclick = async () => {
    const j = await api("/api/held/");
    $("heldList").innerHTML = j.held.length ? j.held.map((h) => "<tr><td>" + esc(h.number) + "</td><td>" + esc(h.note) + "</td><td>" + h.items + " items</td><td>" + h.at + " · " + esc(h.user) +
      '</td><td><button class="btn sm p" data-h="' + h.id + '">Recall</button></td></tr>').join("") : '<tr><td class="muted">No held sales</td></tr>';
    open("mHeld");
  };
  $("heldList").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-h]"); if (!b) return;
    if (state.lines.length && !confirm("The current sale will be replaced. Continue?")) return;
    const j = await api("/api/held/" + b.dataset.h + "/recall/", {});
    if (j.error) { alertMsg(j.error); return; }
    state.lines = j.lines.map((l) => ({ product_id: l.id, sku: l.sku, name: l.name, price_c: l.price_c, measured: l.measured, step_ml: l.step_ml, qty: l.qty, manual_pct: parseFloat(l.manual_pct) || 0, reward: l.reward }));
    state.customer = null;
    if (j.customer_phone) { const c = await api("/api/customer/?phone=" + j.customer_phone); if (c.found) state.customer = c; }
    close("mHeld"); state.sel = 0; reprice();
  });
  $("btnVoid").onclick = async () => {
    if (!state.lines.length || !confirm("Void this unpaid order?")) return;
    const j = await api("/api/void/", cartPayload());
    if (j._status === 409) { state.pending = () => $("btnVoid").click(); askPin(j.approval.action, j.approval.level, j.error); return; }
    if (j.error) { alertMsg(j.error); return; }
    newSale();
  };
  function newSale() { state.lines = []; state.customer = null; state.redeem = false; state.coupon = ""; state.saleDiscPct = 0; state.priced = null; state.sel = -1; state.split = []; render(); q.focus(); }

  // ------------------------------------------------------------------ approvals
  function askPin(action, level, msg) {
    $("pinTitle").textContent = (level === "owner" ? "Owner" : "Supervisor") + " approval"; $("pinMsg").textContent = msg || "";
    $("pinIn").value = ""; $("pinIn").dataset.action = action; open("mPin"); setTimeout(() => $("pinIn").focus(), 30);
  }
  async function sendPin() {
    const j = await api("/api/approve/", { action: $("pinIn").dataset.action, pin: $("pinIn").value });
    if (j.error) { $("pinMsg").textContent = j.error; $("pinIn").value = ""; return; }
    close("mPin"); reprice();
    if (state.pending) { const f = state.pending; state.pending = null; setTimeout(f, 100); }
  }
  $("pinOk").onclick = sendPin; $("pinIn").addEventListener("keydown", (e) => { if (e.key === "Enter") sendPin(); });

  // ------------------------------------------------------------------ payment
  $("btnPay").onclick = () => startPay();
  function startPay() {
    if (!state.lines.length) return;
    if (!state.customer && P.prompt) { openPrompt(true); return; }
    openPay();
  }
  async function openPay() {
    await doPrice();
    if (!state.priced) return;
    $("payErr").classList.add("hidden"); state.split = []; state.incSel = null;
    setTab(P.mpesaDefault === "match" && false ? "mpesa" : "cash");
    const c = state.customer;
    $("tabCreditBtn").classList.toggle("hidden", !c);
    if (c) { $("credName").textContent = c.first_name || c.name; $("credInfo").textContent = "The till checks the credit limit; above it the owner's PIN is needed."; }
    renderPay(); open("mPay"); setTimeout(() => $("cashIn").focus(), 40);
  }
  function due() { return state.priced ? state.priced.total_c : 0; }
  function renderPay() {
    $("payDue").textContent = fmt(due());
    const c = state.customer, rb = $("redeemBox");
    if (c && c.balance >= P.threshold) {
      rb.classList.remove("hidden");
      rb.innerHTML = state.redeem
        ? "<span>Using " + (state.priced.points_used || 0).toLocaleString() + " points: <b>KSh " + fmt(state.priced.points_discount_c || 0) + " off</b></span><button class='btn sm' id='rbOff'>Don't use points</button>"
        : "<span>" + esc(c.first_name || "") + " has <b>" + c.balance.toLocaleString() + " points</b> – can use them now</span><button class='btn sm p' id='rbOn'>Use points</button>";
      const on = $("rbOn"), off = $("rbOff");
      if (on) on.onclick = async () => { state.redeem = true; await doPrice(); renderPay(); };
      if (off) off.onclick = async () => { state.redeem = false; await doPrice(); renderPay(); };
    } else rb.classList.add("hidden");
    const d = due(), qc = [d, Math.ceil(d / 10000) * 10000, Math.ceil(d / 50000) * 50000, Math.ceil(d / 100000) * 100000].filter((v, i, a) => v > 0 && a.indexOf(v) === i);
    $("quickcash").innerHTML = qc.map((v) => '<button class="btn" data-v="' + v + '">' + fmt(v) + "</button>").join("");
    updateChange(); renderSplit();
  }
  $("quickcash").addEventListener("click", (e) => { const b = e.target.closest("[data-v]"); if (b) { $("cashIn").value = (b.dataset.v / 100).toFixed(2); updateChange(); } });
  $("cashIn").addEventListener("input", updateChange);
  function updateChange() { const t = toC($("cashIn").value); $("cashChange").textContent = fmt(Math.max(0, t - due())); }
  document.querySelectorAll(".tabs [data-tab]").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
  function setTab(t) {
    state.payTab = t;
    document.querySelectorAll(".tabs [data-tab]").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
    ["cash", "mpesa", "card", "credit", "split"].forEach((x) => $("tab-" + x).classList.toggle("hidden", x !== t));
    if (t === "mpesa" || t === "split") startPoll(); else stopPoll();
    if (t === "cash") setTimeout(() => $("cashIn").focus(), 20);
  }
  document.querySelectorAll("input[name=mm]").forEach((r) => (r.onchange = () => {
    const m = document.querySelector("input[name=mm]:checked").value;
    $("mMatch").classList.toggle("hidden", m === "manual"); $("mManual").classList.toggle("hidden", m !== "manual");
    $("mStk").classList.toggle("hidden", m !== "stk");
    if (m === "stk") { $("stkPhone").value = state.customer ? state.customer.phone : $("stkPhone").value; setTimeout(() => $("stkPhone").focus(), 20); }
    if (m === "manual") setTimeout(() => $("mCode").focus(), 20);
  }));
  function startPoll() { stopPoll(); loadIncoming(); state.pollT = setInterval(loadIncoming, 3000); }
  function stopPoll() { if (state.pollT) clearInterval(state.pollT); state.pollT = null; }
  async function loadIncoming() {
    const want = state.payTab === "split" ? null : due();
    const j = await api("/api/mpesa/incoming/" + (want ? "?amount=" + (want / 100).toFixed(2) : ""), undefined, true);
    const rows = j.incoming || [];
    if (state.incSel && !rows.find((r) => r.id === state.incSel)) state.incSel = null;
    if (!state.incSel) { const ex = rows.find((r) => r.match); if (ex) state.incSel = ex.id; }
    $("incList").innerHTML = rows.length ? rows.map((r) => '<div data-inc="' + r.id + '" class="' + (r.id === state.incSel ? "on " : "") + (r.match ? "ex" : "") + '"><span>' + esc(r.at) + " · " + esc(r.sender) + ' · <span class="muted">' + esc(r.code) + "</span></span><b>KSh " + fmt(r.amount_c) + (r.match ? " ✓ exact" : "") + "</b></div>").join("")
      : '<div class="muted">Waiting for the customer\'s M-Pesa payment…</div>';
    state.incoming = rows;
  }
  $("incList").addEventListener("click", (e) => { const d = e.target.closest("[data-inc]"); if (d) { state.incSel = +d.dataset.inc; loadIncoming(); } });
  $("btnStk").onclick = async () => {
    $("stkMsg").textContent = "Sending…";
    const j = await api("/api/mpesa/stk/", { phone: $("stkPhone").value, amount_c: due() });
    $("stkMsg").textContent = j.error || j.message; loadIncoming();
  };
  const sim = $("btnSim"); if (sim) sim.onclick = async () => { await api("/api/mpesa/simulate/", { amount: (due() / 100).toFixed(2) }); loadIncoming(); };

  // split
  $("sAdd").onclick = () => {
    const kind = $("sKind").value, amt = toC($("sAmt").value); if (amt <= 0) return;
    const p = { kind, amount_c: amt, tendered_c: amt };
    if (kind === "mpesa") {
      const inc = (state.incoming || []).find((r) => r.amount_c === amt && !state.split.some((s) => s.incoming_id === r.id));
      if (!inc) { payErr("No incoming M-Pesa payment of KSh " + fmt(amt) + " yet"); return; }
      p.method = "match"; p.incoming_id = inc.id; p.label = inc.code;
    }
    state.split.push(p); $("sAmt").value = ""; renderSplit();
  };
  function renderSplit() {
    const paid = state.split.reduce((a, s) => a + s.amount_c, 0);
    $("sList").innerHTML = state.split.map((s, i) => "<tr><td>" + s.kind + (s.label ? " " + esc(s.label) : "") + '</td><td class="n">' + fmt(s.amount_c) + '</td><td><button class="del" data-s="' + i + '">✕</button></td></tr>').join("");
    $("sLeft").textContent = fmt(Math.max(0, due() - paid));
  }
  $("sList").addEventListener("click", (e) => { const b = e.target.closest("[data-s]"); if (b) { state.split.splice(+b.dataset.s, 1); renderSplit(); } });

  function payErr(t) { const e = $("payErr"); e.textContent = t; e.classList.remove("hidden"); }
  function buildPayments() {
    const d = due(), t = state.payTab;
    if (t === "cash") { const tend = toC($("cashIn").value) || d; return [{ kind: "cash", amount_c: d, tendered_c: tend }]; }
    if (t === "card") return [{ kind: "card", amount_c: d, reference: $("cardRef").value }];
    if (t === "credit") return [{ kind: "credit", amount_c: d }];
    if (t === "mpesa") {
      const m = document.querySelector("input[name=mm]:checked").value;
      if (m === "manual") return [{ kind: "mpesa", method: "manual", amount_c: d, reference: $("mCode").value.trim().toUpperCase() }];
      if (m === "stk" && !state.incSel) { payErr("Waiting for the customer to accept the prompt…"); return null; }
      if (!state.incSel) { payErr("Choose the customer's M-Pesa payment (or wait for it to arrive)"); return null; }
      const inc = state.incoming.find((r) => r.id === state.incSel);
      if (inc && inc.amount_c !== d) { payErr("That payment is KSh " + fmt(inc.amount_c) + " – use Split if the customer paid part by M-Pesa"); return null; }
      return [{ kind: "mpesa", method: "match", amount_c: d, incoming_id: state.incSel }];
    }
    const paid = state.split.reduce((a, s) => a + s.amount_c, 0);
    if (paid < d) { payErr("KSh " + fmt(d - paid) + " still to pay"); return null; }
    return state.split.map((s) => ({ kind: s.kind, amount_c: s.amount_c, tendered_c: s.tendered_c, method: s.method, incoming_id: s.incoming_id }));
  }
  let paying = false;
  async function completeSale() {
    if (paying) return;
    $("payErr").classList.add("hidden");
    const pays = buildPayments(); if (!pays) return;
    if (state.payTab === "split") { const cash = pays.filter((p) => p.kind === "cash"); const other = pays.filter((p) => p.kind !== "cash").reduce((a, p) => a + p.amount_c, 0);
      cash.forEach((c) => { c.tendered_c = c.amount_c; c.amount_c = Math.max(0, due() - other); }); }
    paying = true; $("payOk").disabled = true;
    try {
      const j = await api("/api/complete/", Object.assign(cartPayload(), { payments: pays }));
      if (j._status === 409 && j.approval) { state.pending = completeSale; askPin(j.approval.action, j.approval.level, j.error); return; }
      if (j.error) { payErr(j.error); return; }
      close("mPay"); state.lastSale = j;
      $("dChange").textContent = j.change_c ? "Change KSh " + fmt(j.change_c) : "KSh " + fmt(j.total_c);
      $("dInfo").textContent = j.number + (j.balance !== null ? " · " + j.points_earned + " points earned · balance " + j.balance.toLocaleString() + " (SMS sent)" : "");
      open("mDone"); newSale(); setTimeout(() => $("dNew").focus(), 30);
      if (disp) disp.postMessage({ type: "done", change: j.change_c, points: j.balance !== null ? j.points_earned : 0, balance: j.balance || 0 });
    } finally { paying = false; $("payOk").disabled = false; }
  }
  $("payOk").onclick = completeSale;
  $("dPrint").onclick = () => { if (state.lastSale) window.open(state.lastSale.receipt + "?print=1", "_blank", "width=380,height=640"); };
  $("dNew").onclick = () => close("mDone");

  // ------------------------------------------------------------------ keyboard
  document.addEventListener("keydown", (e) => {
    const m = anyModal();
    if (e.key === "Escape" && m) {
      e.preventDefault();
      if (m.id === "mPrompt") { $("pNo").click(); return; }
      close(m.id); return;
    }
    if (m && m.id === "mPay") {
      if (e.key === "Enter" && e.target.id !== "sAmt") { e.preventDefault(); completeSale(); }
      else if (e.key === "F1") { e.preventDefault(); setTab("cash"); } else if (e.key === "F2") { e.preventDefault(); setTab("mpesa"); } else if (e.key === "F3") { e.preventDefault(); setTab("card"); }
      return;
    }
    if (m && m.id === "mDone") { if (e.key === "Enter") { e.preventDefault(); close("mDone"); } if (e.key.toLowerCase() === "p") $("dPrint").click(); return; }
    if (m) return;
    const keys = { F2: () => q.focus(), F4: () => openPrompt(false), F6: () => $("btnDisc").click(), F8: () => $("btnHold").click(), F9: () => $("btnRecall").click(), F10: startPay, F12: startPay };
    if (keys[e.key]) { e.preventDefault(); keys[e.key](); return; }
    const inQ = e.target === q && q.value;
    if (!inQ && state.sel >= 0 && (e.key === "+" || e.key === "-" || e.key === "Delete") && e.target.tagName !== "INPUT" || (e.target === q && !q.value && (e.key === "+" || e.key === "-" || e.key === "Delete") && state.sel >= 0)) {
      e.preventDefault();
      if (e.key === "+") changeQty(state.sel, 1); else if (e.key === "-") changeQty(state.sel, -1); else changeQty(state.sel, -state.lines[state.sel].qty);
    }
    if (!inQ && (e.key === "ArrowUp" || e.key === "ArrowDown") && state.lines.length && !state.results.length) {
      e.preventDefault(); state.sel = Math.max(0, Math.min(state.lines.length - 1, state.sel + (e.key === "ArrowDown" ? 1 : -1))); render();
    }
  });
  render();
})();

const $ = s => document.querySelector(s);
const WA = { sent: "📤 WhatsApp sent", dry_run: "🧪 WhatsApp dry-run", not_on_whatsapp: "⚠ not on WhatsApp — not sent",
  invalid_number: "⚠ invalid number — not sent", error: "⚠ WhatsApp error" };
const waBadge = s => s ? `<span class="wab ${s}">${WA[s] || s}</span>` : "";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const rs = x => "Rs " + Number(x || 0).toLocaleString(undefined, { maximumFractionDigits: 2 });
const api = (u, o = {}) => fetch(u, o).then(r => r.json());
const post = (u, body) => api(u, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function toast(t) { const el = $("#toast"); el.textContent = t; el.classList.add("show"); clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove("show"), 2600); }

let phone = null, view = "chat", lastMsgId = 0, products = [], busy = false;
const EMPTY_CHAT = $("#chatBody").innerHTML.trim();
const speechAvailable = "speechSynthesis" in window && "SpeechSynthesisUtterance" in window;
let speakRepliesEnabled = speechAvailable && localStorage.getItem("speakReplies") === "true";

function updateSpeakButton() {
  const button = $("#speakBtn");
  button.disabled = !speechAvailable;
  button.classList.toggle("on", speakRepliesEnabled);
  button.setAttribute("aria-pressed", String(speakRepliesEnabled));
  button.setAttribute("aria-label", speechAvailable
    ? `Speak replies ${speakRepliesEnabled ? "on" : "off"}`
    : "Spoken replies unavailable in this browser");
  button.title = speechAvailable
    ? `Speak replies ${speakRepliesEnabled ? "on" : "off"}`
    : "Spoken replies are unavailable in this browser";
}

function speakReply(replies) {
  if (!speakRepliesEnabled || !speechAvailable || !Array.isArray(replies)) return;
  const text = replies.map(reply => String(reply || "").trim()).filter(Boolean).join(" ");
  if (!text) return;
  window.speechSynthesis.cancel();
  const utterance = new window.SpeechSynthesisUtterance(text);
  utterance.lang = /[\u0600-\u06ff]/.test(text) ? "ur-PK" : "en-PK";
  utterance.onerror = event => {
    if (event.error !== "canceled" && event.error !== "interrupted") toast("Speech playback failed");
  };
  window.speechSynthesis.speak(utterance);
}

updateSpeakButton();
$("#speakBtn").onclick = () => {
  if (!speechAvailable) return;
  speakRepliesEnabled = !speakRepliesEnabled;
  localStorage.setItem("speakReplies", String(speakRepliesEnabled));
  if (!speakRepliesEnabled) window.speechSynthesis.cancel();
  updateSpeakButton();
};

function applyTheme(theme) {
  const dark = theme === "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const toggle = $("#themeToggle");
  toggle.setAttribute("aria-label", `Switch to ${dark ? "light" : "dark"} mode`);
  toggle.setAttribute("aria-pressed", String(dark));
  $("#themeLabel").textContent = dark ? "Dark mode" : "Light mode";
}
applyTheme(document.documentElement.dataset.theme || "dark");
$("#themeToggle").onclick = () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("theme", theme);
  applyTheme(theme);
};

/* ---------------- views ---------------- */
document.querySelectorAll(".tab").forEach(b => b.onclick = () => {
  document.querySelectorAll(".tab").forEach(x => {
    const active = x === b;
    x.classList.toggle("active", active);
    if (active) x.setAttribute("aria-current", "page");
    else x.removeAttribute("aria-current");
  });
  view = b.dataset.view;
  document.querySelectorAll(".view").forEach(v => v.classList.toggle("active", v.id === "view-" + view));
  refresh();
});

/* ---------------- customers ---------------- */
async function loadCustomers(keep) {
  const cs = await api("/api/customers");
  const sel = $("#custSel");
  const opts = cs.map(c => `<option value="${esc(c.phone)}">${esc(c.name || "New")} · ${esc(c.phone)}</option>`).join("");
  sel.innerHTML = opts; $("#traceFilter").innerHTML = `<option value="">All customers</option>` + opts;
  if (keep && !cs.some(c => c.phone === keep)) sel.insertAdjacentHTML("beforeend", `<option value="${esc(keep)}">New · ${esc(keep)}</option>`);
  if (keep) sel.value = keep;
  phone = keep || sel.value;  // a typed new number must stay the active sender
  renderCustInfo(cs.find(c => c.phone === phone));
}
function renderCustInfo(c) {
  $("#custInfo").innerHTML = c ? `<b>${esc(c.name || "New number")}</b> <span class="pill ${c.is_new ? "needs_clarification" : "new"}">${c.is_new ? "new number" : esc(c.type)}</span>
    <div class="line"><span>Credit limit</span><b>${rs(c.credit_limit)}</b></div>
    <div class="line"><span>Khata balance</span><b>${rs(c.balance)}</b></div>
    <div style="margin-top:8px"><div class="bar" style="width:${c.credit_limit > 0 ? Math.min(100, c.balance / c.credit_limit * 100) : 0}%"></div></div>
    <div class="line"><span>WhatsApp</span><span id="custWa" class="muted">…</span></div>`
    : "New number — will be created on first message.";
  if (c) api("/api/whatsapp/check?cached=1&phone=" + encodeURIComponent(c.phone)).then(r => {
    const el = $("#custWa"); if (!el) return;
    const label = { on_whatsapp: "✓ on WhatsApp", not_on_whatsapp: "✗ not on WhatsApp", invalid: "✗ invalid number",
      landline: "✗ landline", unknown: "not checked yet" }[r.status] || r.message;
    el.textContent = label;
    el.className = r.status === "on_whatsapp" ? "wab sent" : ["not_on_whatsapp", "invalid", "landline"].includes(r.status) ? "wab error" : "muted";
  }).catch(() => {});
}
$("#custSel").onchange = () => { phone = $("#custSel").value; lastMsgId = 0; $("#chatBody").innerHTML = ""; loadCustomers(phone); refresh(); };
/* ---------------- live WhatsApp number check ---------------- */
function phoneShape(v) {
  let d = (v || "").replace(/\D/g, "");
  if (d.startsWith("0092")) d = d.slice(2);
  if (d.startsWith("03")) d = "92" + d.slice(1);
  else if (d.startsWith("3") && d.length === 10) d = "92" + d;
  if (!d) return { state: "empty" };
  if (d.startsWith("923")) return d.length === 12 ? { state: "complete", number: d } : d.length < 12 ? { state: "typing" } : { state: "invalid" };
  if (d.startsWith("92") || (d.startsWith("0") && !d.startsWith("03")))
    return d.length >= 10 ? { state: "landline" } : { state: "typing" };
  if (/^[1-9]\d{9,14}$/.test(d)) return { state: "complete", number: d };
  return d.length < 10 ? { state: "typing" } : { state: "invalid" };
}
let numSeq = 0, numTimer = null;
function showNumCheck(cls, text, note = "") {
  const el = $("#numCheck"), inp = $("#newPhone");
  el.className = "numcheck " + (cls ? "show " + cls : "");
  el.innerHTML = cls ? `<i></i><span>${esc(text)}</span>${note ? `<small>${esc(note)}</small>` : ""}` : "";
  inp.classList.toggle("ok", cls === "on_whatsapp");
  inp.classList.toggle("bad", ["not_on_whatsapp", "invalid", "landline"].includes(cls));
}
$("#newPhone").addEventListener("input", () => {
  const v = $("#newPhone").value, s = phoneShape(v), seq = ++numSeq;
  clearTimeout(numTimer);
  if (s.state === "empty") return showNumCheck("");
  if (s.state === "typing") return showNumCheck("typing", "Keep typing… (e.g. 0333 1234567)");
  if (s.state === "invalid") return showNumCheck("invalid", "Invalid number");
  if (s.state === "landline") return showNumCheck("landline", "Landline — no WhatsApp");
  showNumCheck("checking", "Checking WhatsApp…");
  numTimer = setTimeout(async () => {
    try {
      const r = await api("/api/whatsapp/check?phone=" + encodeURIComponent(v));
      if (seq !== numSeq) return;  // user kept typing; ignore stale answer
      showNumCheck(r.status, r.message, r.cached ? "saved check" : r.status.includes("whatsapp") ? "checked live" : "");
    } catch (e) { if (seq === numSeq) showNumCheck("error", "Couldn't verify WhatsApp right now"); }
  }, 500);
});
$("#newPhone").addEventListener("keydown", e => { if (e.key === "Enter") $("#useNum").click(); });

$("#useNum").onclick = () => { const v = $("#newPhone").value.trim(); if (!v) return; phone = v; lastMsgId = 0; $("#chatBody").innerHTML = ""; loadCustomers(v); refresh(); };
$("#chatBody").onclick = e => {
  if (!e.target.closest("#emptyPractice")) return;
  const practice = $("#practice");
  practice.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
  practice.querySelector(".chip")?.focus();
};

/* ---------------- chat ---------------- */
function bubble(m) {
  const t = new Date(m.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  let media = "";
  if (m.media && m.kind === "photo") media = `<span class="kind">Handwritten list</span><img src="${esc(m.media)}">`;
  if (m.media && m.kind === "voice") media = `<span class="kind">Voice note</span><audio controls src="${esc(m.media)}"></audio>`;
  let body = esc(m.body || "").replace(/\/invoice\/(\d+)\.pdf/g, (_, id) =>
    `<a href="#" data-rcpt="${id}" data-lang="en">🧾 Preview receipt</a> · <a href="#" data-rcpt="${id}" data-lang="ur">رسید اردو</a>`);
  body = body.replace(/\*(.+?)\*/g, "<b>$1</b>").replace(/~(.+?)~/g, "<s>$1</s>");
  return `<div class="msg ${m.direction}">${media}${m.kind !== "text" && m.body ? `<span class="kind">transcript:</span>` : ""}${body}<time>${t}</time></div>`;
}
async function loadChat() {
  if (!phone) return;
  const ms = await api("/api/chat/" + encodeURIComponent(phone));
  const body = $("#chatBody");
  if (!ms.length) {
    if (!lastMsgId) body.innerHTML = EMPTY_CHAT;
    return;
  }
  const fresh = ms.filter(m => m.id > lastMsgId);
  if (!fresh.length && lastMsgId) return;
  if (!lastMsgId) body.innerHTML = "";
  // re-render media messages whose transcript arrived later
  fresh.forEach(m => body.insertAdjacentHTML("beforeend", bubble(m)));
  if (fresh.length) { lastMsgId = Math.max(...ms.map(m => m.id)); body.scrollTop = body.scrollHeight; }
  const oid = [...ms].reverse().find(m => m.order_id)?.order_id;
  if (oid) loadCurOrder(oid);
}
async function loadCurOrder(oid) {
  const d = await api("/api/orders/" + oid);
  if (!d.order) return;
  const o = d.order;
  $("#curOrder").innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center"><b>Order #${o.id} ${o.version ? "· v" + o.version : ""}</b><span class="pill ${o.status}">${o.status.replace("_", " ")}</span></div>
    ${(o.lines || []).map(l => `<div class="line ${l.removed ? "removed" : l.changed ? "changed" : ""}"><span>${esc(l.display || "?")} ${esc(l.name || l.raw_item || "")}${l.prev ? ` <small class="muted">(was ${esc(l.prev.display)})</small>` : ""}</span><b>${l.amount != null ? rs(l.removed ? 0 : l.amount) : "…"}</b></div>`).join("")}
    <div class="tot"><span>Total</span><span>${rs(o.total)}</span></div>
    <div class="muted" style="font-size:12px">${esc(o.payment)} · delivery ${esc(o.delivery)}</div>
    ${d.deliveries && d.deliveries[0] ? `<div style="margin-top:6px">${waBadge(d.deliveries[0].status)} <small class="muted">${esc(d.deliveries[0].detail)}</small></div>` : ""}
    ${o.version ? `<div class="btnrow"><button class="btn sm" data-rcpt="${o.id}" data-lang="en">🧾 Preview receipt</button><a class="btn sm ghost" href="/invoice/${o.id}.pdf?lang=en&dl=1">⬇ PDF EN</a><a class="btn sm ghost" href="/invoice/${o.id}.pdf?lang=ur&dl=1">⬇ PDF اردو</a></div>` : ""}`;
}
function typing(on) {
  $("#typing").innerHTML = on ? `<span class="dots"><span></span><span></span><span></span></span> processing` : "online";
  if (on) $("#chatBody").insertAdjacentHTML("beforeend", `<div class="msg out" id="typingBubble"><span class="dots"><span></span><span></span><span></span></span></div>`);
  else $("#typingBubble")?.remove();
  $("#chatBody").scrollTop = 1e9;
}
async function send(text, file) {
  if (!phone) { phone = $("#newPhone").value.trim(); if (!phone) return toast("Pick or type a customer number"); }
  if (busy) return; busy = true;
  const fd = new FormData(); fd.append("phone", phone);
  if (text) fd.append("text", text);
  if (file) fd.append("file", file, file.name || "voice.webm");
  const local = { id: 0, direction: "in", kind: file ? (file.type.startsWith("audio") ? "voice" : "photo") : "text", body: text || "", created_at: new Date(), media: file ? URL.createObjectURL(file) : null };
  $("#chatBody").insertAdjacentHTML("beforeend", bubble(local)); typing(true);
  try {
    const response = await fetch("/api/message", { method: "POST", body: fd });
    const result = await response.json();
    if (!response.ok) toast(result.error || "Send failed");
    else speakReply(result.replies);
  } catch (e) { toast("Send failed"); }
  typing(false); busy = false;
  lastMsgId = 0; await loadChat(); loadCustomers(phone);
  if (view !== "chat") refresh();
}
$("#sendBtn").onclick = () => { const t = $("#msgIn").value.trim(); if (!t) return; $("#msgIn").value = ""; send(t); };
$("#msgIn").onkeydown = e => { if (e.key === "Enter") $("#sendBtn").click(); };
$("#fileIn").onchange = e => { const f = e.target.files[0]; if (f) send($("#msgIn").value.trim() || null, f); e.target.value = ""; $("#msgIn").value = ""; };

/* voice recording */
let rec = null, chunks = [];
$("#recBtn").onclick = async () => {
  if (rec && rec.state === "recording") { rec.stop(); return; }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    rec = new MediaRecorder(stream); chunks = [];
    rec.ondataavailable = e => chunks.push(e.data);
    rec.onstop = () => {
      const button = $("#recBtn");
      button.classList.remove("on");
      button.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-label", "Record a voice note");
      button.title = "Record a voice note";
      $("#typing").classList.remove("listening");
      $("#typing").textContent = "online";
      stream.getTracks().forEach(t => t.stop());
      const blob = new Blob(chunks, { type: "audio/webm" }); send(null, new File([blob], "voice.webm", { type: "audio/webm" })); };
    rec.start();
    const button = $("#recBtn");
    button.classList.add("on");
    button.setAttribute("aria-pressed", "true");
    button.setAttribute("aria-label", "Listening. Tap to send voice note");
    button.title = "Listening — tap to send";
    $("#typing").classList.add("listening");
    $("#typing").textContent = "listening";
    toast("Listening… tap microphone to send");
  } catch (e) { toast("Microphone not available — attach an audio file"); }
};

/* practice inputs (read from data file via API) */
async function loadPractice() {
  const ps = await api("/api/practice");
  $("#practice").innerHTML = ps.map((p, i) => `<button class="chip" data-i="${i}"><small>${esc(p.from)}</small>${esc(p.text)}</button>`).join("");
  document.querySelectorAll("#practice .chip").forEach(b => b.onclick = async () => {
    const p = ps[b.dataset.i];
    if (p.from !== phone) { phone = p.from; lastMsgId = 0; $("#chatBody").innerHTML = ""; await loadCustomers(phone); await loadChat(); }
    send(p.text);
  });
}

/* ---------------- dashboard ---------------- */
let prevKpi = {};
function countUp(el, to, fmt) {
  const from = prevKpi[el.id] || 0; prevKpi[el.id] = to; const t0 = performance.now();
  (function f(t) { const k = Math.min(1, (t - t0) / 700); el.textContent = fmt(from + (to - from) * (1 - Math.pow(1 - k, 3))); if (k < 1) requestAnimationFrame(f); })(t0);
}
async function loadBoard() {
  const d = await api("/api/board");
  products = d.products;
  const s = d.summary;
  const kp = [["k1", "Today's sales", +s.sales, rs, "var(--accent)", "↗"], ["k2", "On credit (khata)", +s.credit, rs, "var(--warn)", "◷"],
    ["k3", "Cash", +s.cash, rs, "var(--cyan)", "◉"], ["k4", "Orders today", +s.orders, x => Math.round(x), "var(--coral)", "▦"],
    ["k5", "LLM tokens (in/out)", +s.tin + +s.tout, x => Math.round(x).toLocaleString(), "var(--packed)", "✳"]];
  if (!$("#k1")) $("#kpis").innerHTML = kp.map(k => `<div class="kpi glass" style="--c:${k[4]}"><span class="kpi-glyph" aria-hidden="true">${k[5]}</span><b id="${k[0]}">0</b><span>${k[1]}</span></div>`).join("");
  kp.forEach(k => countUp($("#" + k[0]), k[2], k[3]));

  document.querySelectorAll(".col").forEach(col => {
    const list = col.querySelector(".list");
    const os = d.orders.filter(o => o.status === col.dataset.st);
    const sig = os.map(o => o.id + ":" + o.version + ":" + o.updated_at + ":" + o.wa_status).join("|");
    if (list.dataset.sig === sig) return; list.dataset.sig = sig;
    list.innerHTML = os.map(o => `<div class="ocard" data-id="${o.id}">
      <div class="top"><span>#${o.id} ${esc(o.customer || o.phone)}</span>${o.version > 1 ? `<span class="ver">v${o.version} edited</span>` : ""}</div>
      <div class="muted">${(o.lines || []).filter(l => !l.removed).map(l => esc((l.display || "") + " " + (l.name || l.raw_item || ""))).join(", ")}</div>
      <div class="amt">${rs(o.total)} <small class="muted">${esc(o.payment)}</small></div>${waBadge(o.wa_status)}
      <div class="btnrow">${o.status === "new" ? `<button class="btn sm" data-act="packed">📦 Mark packed</button>` : ""}
        ${o.status === "packed" ? `<button class="btn sm ok" data-act="delivered">🚚 Delivered</button>` : ""}
        ${o.version ? `<button class="btn sm ghost" data-rcpt="${o.id}" data-lang="en">🧾 Receipt</button>` : ""}</div></div>`).join("") || `<div class="muted" style="font-size:12px">—</div>`;
  });
  document.querySelectorAll(".ocard").forEach(c => c.onclick = async e => {
    const act = e.target.dataset.act;
    if (e.target.tagName === "A" || e.target.dataset.rcpt) return;
    if (act) { e.stopPropagation(); const r = await post(`/api/orders/${c.dataset.id}/status`, { status: act }); toast(r.ok ? `Order #${c.dataset.id} → ${act}` : r.error); window.Scene3D.burst?.(0xb57bff); return loadBoard(); }
    openOrder(c.dataset.id);
  });

  const decs = d.decisions;
  $("#decBadge").textContent = decs.length; $("#decBadge").classList.toggle("hidden", !decs.length);
  const dsig = decs.map(x => x.id).join(",");
  if ($("#decList").dataset.sig !== dsig) {
    $("#decList").dataset.sig = dsig;
    $("#decList").innerHTML = decs.map(x => `<div class="dec ${x.kind}" data-id="${x.id}">
      <div class="kind">${x.kind.replace("_", " ")} · ${esc(x.customer || x.phone)}</div><div>${esc(x.summary)}</div>
      ${["complaint", "question", "price_dispute"].includes(x.kind) ? `<input placeholder="Reply to customer (optional)">` : ""}
      <div class="btnrow"><button class="btn sm ok" data-a="approve">${["complaint", "question", "price_dispute"].includes(x.kind) ? "✔ Resolve" : x.kind === "duplicate" || x.kind === "quantity_review" ? "✔ OK" : "✔ Approve"}</button>
      ${["new_credit", "credit_limit", "packed_edit"].includes(x.kind) ? `<button class="btn sm no" data-a="reject">✖ Reject</button>` : ""}
      ${x.order_id ? `<button class="btn sm ghost" data-a="view">Order #${x.order_id}</button>` : ""}</div></div>`).join("") || `<div class="muted">All clear ✨</div>`;
    document.querySelectorAll(".dec button").forEach(b => b.onclick = async () => {
      const card = b.closest(".dec"), id = card.dataset.id, a = b.dataset.a;
      if (a === "view") return openOrder(decs.find(x => x.id == id).order_id);
      const note = card.querySelector("input")?.value || null;
      card.style.transition = ".2s"; card.style.transform = "translateY(4px)"; card.style.opacity = 0;
      await post("/api/decisions/" + id, { action: a, note });
      toast(a === "approve" ? "Approved" : "Rejected");
      loadBoard();
    });
  }

  window.Scene3D.setStock(products);
  const cnt = k => products.filter(p => k === "all" || p.alert === k).length;
  $("#fAll").textContent = cnt("all"); $("#fLow").textContent = cnt("low"); $("#fOut").textContent = cnt("out");
  $("#shelfSummary").textContent = "Stock levels: " + products.map(p =>
    `${p.name} ${fmtQ(p.stock)} of ${fmtQ(p.full)} ${p.unit}${p.alert ? " (" + (p.alert === "out" ? "out of stock" : "low") + ")" : ""}`).join("; ");
  $("#alerts").innerHTML = products.filter(p => p.alert).map(p => `<span class="alert ${p.alert}">${p.alert === "out" ? "OUT OF STOCK" : "LOW STOCK"}: ${esc(p.name)} (${fmtQ(p.stock)} ${p.unit})</span>`).join("");
  renderStockTable();
  const max = Math.max(1, ...s.items.map(i => +i.amount));
  $("#sumItems").innerHTML = s.items.map(i => `<div style="margin:6px 0"><div class="line" style="border:0;padding:0"><span>${esc(i.name)}</span><b>${rs(i.amount)}</b></div><div class="bar" style="width:${i.amount / max * 100}%"></div></div>`).join("") || `<div class="muted">No sales yet today.</div>`;
}

/* ---------------- stock & sales PDF report ---------------- */
(() => {
  const d = $("#reportDay"); if (!d) return;
  const today = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  d.value = today; d.max = today;
  const upd = () => { const q = "day=" + encodeURIComponent(d.value || today);
    $("#reportView").href = "/report/stock-sales.pdf?" + q; $("#reportDl").href = "/report/stock-sales.pdf?dl=1&" + q; };
  d.onchange = upd; upd();
})();

/* ---------------- live stock: table, filters, product popup ---------------- */
const fmtQ = x => { x = +x; return x === Math.round(x) ? String(x) : x.toFixed(2).replace(/0$/, ""); };
const stStatus = p => p.alert === "out" ? ["out", "Out"] : p.alert === "low" ? ["low", "Low"] : ["ok", "OK"];
function renderStockTable() {
  const tbl = $("#stockTbl");
  const ssig = products.map(p => [p.sku, p.stock, p.today_price, p.reorder, p.alert].join(":")).join();
  if (tbl.dataset.sig === ssig) return;
  if (tbl.contains(document.activeElement) && document.activeElement.tagName === "INPUT") { tbl.dataset.pending = "1"; return; }  // don't wipe what the owner is typing
  tbl.dataset.sig = ssig; tbl.dataset.pending = "";
  const prevStock = tbl._prev || {}; tbl._prev = Object.fromEntries(products.map(p => [p.sku, +p.stock]));
  tbl.innerHTML = `<tr><th>SKU</th><th>Item</th><th>Stock</th><th>Reorder at</th><th>Today Rs</th><th>Status</th><th></th></tr>` + products.map(p => {
    const [cls, label] = stStatus(p);
    return `<tr data-sku="${p.sku}">
      <td>${p.sku}</td><td>${esc(p.name)}<br><small class="muted">${esc(p.bulk_rule || "")}${p.daily_price != null ? " · today's price override" : ""}</small></td>
      <td><input type="number" min="0" step="any" value="${fmtQ(p.stock)}" data-f="stock" aria-label="Stock of ${esc(p.name)}"> ${p.unit}</td>
      <td><input type="number" min="0" step="any" value="${fmtQ(p.reorder)}" data-f="reorder" aria-label="Reorder level of ${esc(p.name)}"></td>
      <td><input type="number" min="0" step="any" value="${fmtQ(p.today_price)}" data-f="price" aria-label="Today's price of ${esc(p.name)}"></td>
      <td><span class="st ${cls}">${label}</span></td>
      <td><button class="btn sm ghost" data-a="save">Save</button> <button class="btn sm ghost" data-a="more">+ Restock</button></td></tr>`;
  }).join("");
  products.forEach(p => {
    const was = prevStock[p.sku]; if (was === undefined || was === +p.stock) return;
    const tr = tbl.querySelector(`tr[data-sku="${p.sku}"]`); if (tr) tr.classList.add(+p.stock > was ? "flash-up" : "flash-down");
  });
  tbl.querySelectorAll("input").forEach(i => i.oninput = () => i.classList.toggle("bad", i.value === "" || +i.value < 0));
  tbl.querySelectorAll("button").forEach(b => b.onclick = async () => {
    const tr = b.closest("tr");
    if (b.dataset.a === "more") return openStock(tr.dataset.sku);
    const body = {}; let bad = false;
    tr.querySelectorAll("input").forEach(i => { const v = i.value.trim(); if (v === "" || isNaN(+v) || +v < 0) { i.classList.add("bad"); bad = true; } else body[i.dataset.f] = +v; });
    if (bad) return toast("Enter a number of 0 or more");
    const r = await post("/api/stock/" + tr.dataset.sku, body);
    if (r.ok === false) return toast(r.error);
    toast(`${tr.dataset.sku} saved`); document.activeElement.blur(); tbl.dataset.sig = ""; loadBoard();
  });
}
$("#stockTbl").addEventListener("focusout", () => setTimeout(() => { if ($("#stockTbl").dataset.pending && !$("#stockTbl").contains(document.activeElement)) { $("#stockTbl").dataset.sig = ""; renderStockTable(); } }, 50));
document.querySelectorAll(".shelf-filters [data-f]").forEach(b => b.onclick = () => {
  document.querySelectorAll(".shelf-filters [data-f]").forEach(x => x.classList.toggle("on", x === b));
  window.Scene3D.setFilter?.(b.dataset.f);
});
$("#shelfPause").onclick = () => {
  const p = window.Scene3D.setPaused?.($("#shelfPause").getAttribute("aria-pressed") !== "true");
  $("#shelfPause").setAttribute("aria-pressed", String(!!p));
  $("#shelfPause").textContent = p ? "▶" : "❚❚"; $("#shelfPause").setAttribute("aria-label", p ? "Resume motion" : "Pause motion");
};
window.Scene3D.onPick?.(sku => openStock(sku));

/* ---------------- shelf zoom, scroll bar, auto size ---------------- */
(() => {
  const sc = $("#shelfScroll"), inner = $("#shelfScrollInner"); if (!sc) return;
  window.Scene3D.onView?.(v => {
    const zoomed = v.zoom > 1.001;
    $("#zoomLbl").textContent = v.auto ? (zoomed ? `Auto ${Math.round(v.zoom * 100)}%` : "Fit") : Math.round(v.zoom * 100) + "%";
    $("#zoomOut").disabled = !zoomed; $("#zoomIn").disabled = v.zoom >= v.maxZoom - 0.001;
    sc.classList.toggle("off", !zoomed);
    inner.style.width = (v.zoom * 100).toFixed(2) + "%";
    const max = sc.scrollWidth - sc.clientWidth;
    if (max > 0 && Math.abs(sc.scrollLeft - v.pan * max) > 1) { sc._sync = true; sc.scrollLeft = v.pan * max; }
    $("#shelfHint").textContent = !v.n ? "" : zoomed
      ? `Showing about ${Math.max(1, Math.round(v.n / v.zoom))} of ${v.n} items · drag, scroll bar or Shift + scroll to move · Ctrl + scroll to zoom`
      : `All ${v.n} items shown · use + or Ctrl + scroll to zoom in`;
  });
  sc.addEventListener("scroll", () => {
    if (sc._sync) { sc._sync = false; return; }
    const max = sc.scrollWidth - sc.clientWidth; if (max <= 0) return;
    const p = sc.scrollLeft / max;
    if (Math.abs(p - window.Scene3D.view().pan) > 0.002) window.Scene3D.setPan(p);
  });
  $("#zoomIn").onclick = () => window.Scene3D.zoomBy(1.4);
  $("#zoomOut").onclick = () => window.Scene3D.zoomBy(1 / 1.4);
  $("#zoomFit").onclick = () => window.Scene3D.fit();
})();

/* ---------------- add a new item ---------------- */
$("#addItemBtn") && ($("#addItemBtn").onclick = () => {
  $("#modalBody").innerHTML = `<h3>Add new item</h3>
    <p class="muted" style="margin:4px 0 0;font-size:12px">It appears on the shelf, in the stock table and reports, and the chat bot can sell it straight away.</p>
    <form class="item-form" id="itemForm" novalidate>
      <label class="wide">Item name *<input name="name" maxlength="80" placeholder="Nestle Milkpak (1L Pack)" required><span class="err" data-for="name"></span></label>
      <label>Sold by *<select name="unit"><option value="">Choose…</option><option value="kg">kg</option><option value="pack">pack</option><option value="dozen">dozen</option><option value="piece">piece</option></select><span class="err" data-for="unit"></span></label>
      <label>Price per unit (Rs) *<input name="price" type="number" min="0" step="any" inputmode="decimal" placeholder="300"><span class="err" data-for="price"></span></label>
      <label>Opening stock *<input name="stock" type="number" min="0" step="any" inputmode="decimal" placeholder="24"><span class="err" data-for="stock"></span></label>
      <label>Reorder at<input name="reorder" type="number" min="0" step="any" placeholder="default by unit"><span class="err" data-for="reorder"></span></label>
      <label>Full shelf level<input name="full" type="number" min="0" step="any" placeholder="= opening stock"><span class="err" data-for="full"></span></label>
      <label>SKU<input name="sku" maxlength="20" placeholder="auto, e.g. MILK-03"><span class="err" data-for="sku"></span></label>
      <label class="wide">Words customers use (comma separated)<input name="aliases" placeholder="doodh, milkpak, nestle"><span class="hint">Helps the bot match Urdu / Roman Urdu orders.</span><span class="err" data-for="aliases"></span></label>
      <fieldset><legend>Optional pricing</legend>
        <label>Bulk from (qty)<input name="bulk_min" type="number" min="0" step="any" placeholder="12"><span class="err" data-for="bulk_min"></span></label>
        <label>Bulk price (Rs/unit)<input name="bulk_price" type="number" min="0" step="any" placeholder="280"><span class="err" data-for="bulk_price"></span></label>
        <label id="pieceWrap" hidden>Per-piece price (Rs)<input name="piece_price" type="number" min="0" step="any" placeholder="30"><span class="err" data-for="piece_price"></span></label>
      </fieldset>
      <div class="actions"><span class="err" id="formErr"></span><button type="button" class="btn sm ghost" id="itemCancel">Cancel</button><button class="btn sm ok" id="itemSave">Add item</button></div>
    </form>`;
  $("#modal").classList.remove("hidden");
  const f = $("#itemForm");
  f.name.focus();
  f.unit.onchange = () => { $("#pieceWrap").hidden = f.unit.value !== "dozen"; if (f.unit.value !== "dozen") f.piece_price.value = ""; };
  f.oninput = e => { if (e.target.name) { e.target.removeAttribute("aria-invalid"); const el = f.querySelector(`.err[data-for="${e.target.name}"]`); if (el) el.textContent = ""; } $("#formErr").textContent = ""; };
  $("#itemCancel").onclick = () => $("#modal").classList.add("hidden");
  f.onsubmit = async e => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(f).entries()), errs = {};
    if ((data.name || "").trim().length < 2) errs.name = "Enter the item name";
    if (!data.unit) errs.unit = "Choose how it's sold";
    if (data.price === "" || !(+data.price > 0)) errs.price = "Enter a price above 0";
    if (data.stock === "" || +data.stock < 0 || isNaN(+data.stock)) errs.stock = "Enter 0 or more";
    ["reorder", "full", "bulk_min", "bulk_price", "piece_price"].forEach(k => { if (data[k] !== "" && data[k] != null && (isNaN(+data[k]) || +data[k] < 0)) errs[k] = "Must be 0 or more"; });
    const show = es => { f.querySelectorAll(".err[data-for]").forEach(el => el.textContent = es[el.dataset.for] || "");
      Object.keys(es).forEach(k => f[k] && f[k].setAttribute("aria-invalid", "true"));
      const first = Object.keys(es).find(k => f[k]); if (first) f[first].focus(); };
    if (Object.keys(errs).length) return show(errs);
    $("#itemSave").disabled = true;
    try {
      const r = await post("/api/products", data);
      if (!r.ok) { show(r.errors || {}); $("#formErr").textContent = r.errors ? "" : (r.error || "Couldn't add the item"); return; }
      $("#modal").classList.add("hidden");
      toast(`${data.name.trim()} added as ${r.sku}`);
      $("#stockTbl").dataset.sig = ""; await loadBoard();
    } catch (err) { $("#formErr").textContent = "Couldn't reach the server. Try again."; }
    finally { const b = $("#itemSave"); if (b) b.disabled = false; }
  };
});
async function openStock(sku) {
  const p = products.find(x => x.sku === sku); if (!p) return;
  const hist = await api(`/api/stock/${encodeURIComponent(sku)}/history`);
  const [cls, label] = stStatus(p);
  $("#modalBody").innerHTML = `<h3>${esc(p.name)} <span class="st ${cls}" style="font-size:12px;padding:2px 8px;border-radius:8px">${label}</span></h3>
    <div class="line"><span>Stock</span><b>${fmtQ(p.stock)} of ${fmtQ(p.full)} ${p.unit} (${Math.round(p.stock / (p.full || 1) * 100)}%)</b></div>
    <div class="line"><span>Reorder at</span><b>${fmtQ(p.reorder)} ${p.unit}</b></div>
    <div class="line"><span>Sold today</span><b>${fmtQ(p.sold_today || 0)} ${p.unit}${p.days_left != null ? ` · about ${fmtQ(p.days_left)} days left` : ""}</b></div>
    <div class="line"><span>Price today</span><b>${rs(p.today_price)} / ${p.unit}</b></div>
    <div class="stock-form"><label for="rsQty">Delivered</label><input id="rsQty" type="number" min="0" step="any" placeholder="0"> ${p.unit}
      <button class="btn sm ok" id="rsBtn">+ Restock</button><span id="rsErr" style="color:var(--bad);font-size:12px"></span></div>
    <div class="btnrow" style="justify-content:flex-end"><button class="btn sm ghost" id="rmItem">Remove item</button></div>
    <h3 style="margin-top:12px">Stock history</h3>
    <div class="stock-hist">${hist.map(h => `<div><span>${new Date(h.created_at).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })} · ${esc(h.reason)}</span><b style="color:${+h.delta < 0 ? "var(--bad)" : "#1d9e75"}">${+h.delta > 0 ? "+" : ""}${fmtQ(h.delta)} ${p.unit}</b></div>`).join("") || `<div class="muted">No movements yet.</div>`}</div>`;
  $("#modal").classList.remove("hidden");
  $("#rsQty").oninput = () => { $("#rsErr").textContent = ""; };
  $("#rmItem").onclick = async () => {
    if (!confirm(`Remove ${p.name} (${p.sku}) from the catalog? This can't be undone.`)) return;
    const r = await api(`/api/products/${encodeURIComponent(sku)}`, { method: "DELETE" });
    if (!r.ok) { $("#rsErr").textContent = r.error; return; }
    $("#modal").classList.add("hidden"); toast(`${p.sku} removed`); $("#stockTbl").dataset.sig = ""; loadBoard();
  };
  $("#rsBtn").onclick = async () => {
    const q = +$("#rsQty").value;
    if (!$("#rsQty").value || isNaN(q) || q <= 0) { $("#rsErr").textContent = "Enter a quantity above 0"; return; }
    const r = await post(`/api/stock/${encodeURIComponent(sku)}/restock`, { qty: q });
    if (r.ok === false) { $("#rsErr").textContent = r.error; return; }
    toast(`${p.sku} restocked +${fmtQ(q)} ${p.unit}`); $("#stockTbl").dataset.sig = ""; await loadBoard(); openStock(sku);
  };
}

async function openOrder(id) {
  const d = await api("/api/orders/" + id);
  const o = d.order;
  const opts = sku => products.map(p => `<option value="${p.sku}" ${p.sku === sku ? "selected" : ""}>${esc(p.name)}</option>`).join("");
  $("#modalBody").innerHTML = `<h3>Order #${o.id} <span class="pill ${o.status}">${o.status.replace("_", " ")}</span> ${o.version ? "· v" + o.version : ""}</h3>
    <div class="muted" style="margin-bottom:8px">${esc(o.phone)} · ${esc(o.payment)} · delivery ${esc(o.delivery)}</div>
    ${(o.lines || []).map(l => `<div class="line ${l.removed ? "removed" : l.changed ? "changed" : ""}"><span>${esc(l.display || "")} ${esc(l.name || l.raw_item || "")}
      ${l.raw_item ? `<small class="muted">said: "${esc(l.raw_item)}"${l.match_reason ? " · " + esc(l.match_reason) : ""}</small>` : ""}</span>
      <span>${l.sku && !l.removed ? `<select data-line="${l.id}" title="Correct item (bot learns)">${opts(l.sku)}</select>` : ""} <b>${rs(l.removed ? 0 : l.amount)}</b></span></div>`).join("")}
    <div class="tot"><span>Total</span><span>${rs(o.total)}</span></div>
    ${d.versions.length ? `<h3 style="margin-top:14px">Versions</h3>` + d.versions.map(v => `<div class="line"><span>v${v.version} · ${rs(v.total)} ${(v.changes || []).length ? "· " + esc(v.changes.join("; ")) : ""}</span>
      <span><button class="btn sm ghost" data-rcpt="${o.id}" data-lang="en" data-v="${v.version}">🧾 EN</button> <button class="btn sm ghost" data-rcpt="${o.id}" data-lang="ur" data-v="${v.version}">🧾 اردو</button></span></div>`).join("") : ""}
    ${d.whatsapp ? `<h3 style="margin-top:14px">WhatsApp confirmation</h3><div class="wa-preview">${esc(d.whatsapp)}</div>
      <div class="btnrow"><button class="btn sm" id="copyWa">Copy</button>
        <button class="btn sm ok" data-send="en">📤 Send receipt (EN)</button><button class="btn sm ghost" data-send="ur">📤 اردو</button></div>
      <h3 style="margin-top:14px">WhatsApp receipt deliveries</h3>
      ${(d.deliveries || []).map(x => `<div class="dl">${waBadge(x.status)} v${x.version} · ${new Date(x.created_at).toLocaleTimeString()} · <span class="muted">${esc(x.detail)}</span></div>`).join("") || `<div class="muted">No delivery attempts yet.</div>`}` : ""}`;
  document.querySelectorAll("#modalBody [data-send]").forEach(b => b.onclick = async () => {
    b.disabled = true; const r = await post(`/api/orders/${o.id}/send-receipt`, { lang: b.dataset.send });
    toast(WA[r.status] || r.status); openOrder(o.id); loadBoard();
  });
  $("#modal").classList.remove("hidden");
  $("#copyWa") && ($("#copyWa").onclick = () => { navigator.clipboard.writeText(d.whatsapp); toast("Copied"); });
  document.querySelectorAll("#modalBody select").forEach(s => s.onchange = async () => {
    const r = await post(`/api/orders/${o.id}/correct`, { line_id: s.dataset.line, sku: s.value });
    toast(r.ok ? `Learned: "${r.learned.phrase}" → ${r.learned.sku}` : "Failed"); openOrder(o.id); loadBoard();
  });
}
/* ---------------- receipt preview ---------------- */
const R = { id: null, lang: "en", v: null, versions: [] };
function rcptUrl(dl) { return `/invoice/${R.id}.pdf?lang=${R.lang}${R.v ? "&v=" + R.v : ""}${dl ? "&dl=1" : ""}#toolbar=0&view=FitH`; }
function renderRcpt(anim) {
  $("#rcptFrame").src = rcptUrl(false);
  $("#rcptDl").href = rcptUrl(true).split("#")[0];
  document.querySelectorAll("#rcptLang button").forEach(b => b.classList.toggle("on", b.dataset.l === R.lang));
  $("#rcptVer").value = R.v || (R.versions.at(-1)?.version ?? "");
  const cur = R.versions.find(x => x.version == $("#rcptVer").value);
  $("#rcptFoot").innerHTML = cur ? esc(`v${cur.version} · ${rs(cur.total)}${(cur.changes || []).length ? " · changes: " + cur.changes.join("; ") : ""}`)
    + (cur.verify_url ? ` · <a href="${esc(cur.verify_url)}" target="_blank" rel="noopener">QR verify page ↗</a>` : "") : "";
  if (anim) { const p = $(".paper"); p.classList.remove("swap"); void p.offsetWidth; p.classList.add("swap"); }
}
async function openReceipt(id, lang = "en", v = null) {
  const d = await api("/api/orders/" + id);
  if (!d.order || !d.order.version) return toast("Receipt is available after the order is confirmed");
  Object.assign(R, { id, lang, v: v ? +v : null, versions: d.versions });
  $("#rcptTitle").textContent = `Receipt · Order #${id}`;
  $("#rcptVer").innerHTML = d.versions.map(x => `<option value="${x.version}">v${x.version}${x.version === d.order.version ? " (latest)" : ""}</option>`).join("");
  $("#rcpt").classList.remove("hidden");
  const p = $(".paper"); p.style.animation = "none"; void p.offsetWidth; p.style.animation = "";
  renderRcpt(false);
  window.Scene3D.burst?.(0x5b8cff);
}
document.addEventListener("click", e => {
  const t = e.target.closest("[data-rcpt]");
  if (!t) return;
  e.preventDefault(); e.stopPropagation();
  openReceipt(t.dataset.rcpt, t.dataset.lang || "en", t.dataset.v || null);
}, true);
document.querySelectorAll("#rcptLang button").forEach(b => b.onclick = () => { R.lang = b.dataset.l; renderRcpt(true); });
$("#rcptVer").onchange = () => { R.v = +$("#rcptVer").value; renderRcpt(true); };
$("#rcptPrint").onclick = () => { try { $("#rcptFrame").contentWindow.print(); } catch (err) { window.open(rcptUrl(false), "_blank"); } };
$("#rcptX").onclick = () => $("#rcpt").classList.add("hidden");
$("#rcpt").onclick = e => { if (e.target.id === "rcpt") $("#rcpt").classList.add("hidden"); };
document.addEventListener("keydown", e => { if (e.key === "Escape") { $("#rcpt").classList.add("hidden"); $("#modal").classList.add("hidden"); } });

$("#modalX").onclick = () => $("#modal").classList.add("hidden");
$("#modal").onclick = e => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); };

$("#loadForm").onsubmit = async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  for (const [k, v] of [...fd.entries()]) if (!v.size) fd.delete(k);
  if (![...fd.keys()].length) return toast("Choose at least one file");
  const r = await api("/api/admin/load", { method: "POST", body: fd }); toast("Loaded: " + JSON.stringify(r));
  $("#stockTbl").dataset.sig = ""; loadCustomers(phone); loadBoard();
};
$("#resetBtn").onclick = async () => { if (!confirm("Reset ALL data to the sample input files?")) return;
  await api("/api/admin/load", { method: "POST" }); toast("Reset to sample files"); lastMsgId = 0; $("#chatBody").innerHTML = ""; $("#curOrder").innerHTML = "No order yet."; $("#stockTbl").dataset.sig = ""; loadCustomers(); loadBoard(); };
$("#inboxForm").onsubmit = async e => {
  e.preventDefault(); const fd = new FormData(e.target); if (!fd.get("file").size) return toast("Choose a JSON file");
  toast("Replaying messages…"); const r = await api("/api/inbox", { method: "POST", body: fd }); toast(`Processed ${r.length} messages`); loadBoard();
};

/* ---------------- trace ---------------- */
async function loadTrace() {
  const f = $("#traceFilter").value;
  const rows = await api("/api/traces" + (f ? "?phone=" + encodeURIComponent(f) : ""));
  const by = {};
  rows.forEach(r => (by[r.message_id] = by[r.message_id] || []).push(r));
  const ids = Object.keys(by).sort((a, b) => b - a);
  $("#traceList").innerHTML = ids.map(id => {
    const st = by[id].sort((a, b) => a.id - b.id);
    const ti = st.reduce((a, r) => a + r.tokens_in, 0), to = st.reduce((a, r) => a + r.tokens_out, 0);
    const lat = st.find(r => r.step === "done")?.payload.latency_ms;
    return `<div class="tmsg"><header><b>Message #${id} · ${esc(st[0].phone)}</b><span class="muted">${new Date(st[0].created_at).toLocaleTimeString()} · tokens in ${ti} / out ${to}${lat ? " · " + lat + " ms" : ""}</span></header>
      ${st.map(r => `<div class="tstep ${r.step.startsWith("risk") ? "risk" : ""}"><b>${esc(r.step)}</b><pre>${esc(JSON.stringify(r.payload, null, 1))}</pre><span class="tok">${r.tokens_in || r.tokens_out ? `${r.tokens_in}→${r.tokens_out} tok<br>${r.ms} ms` : ""}</span></div>`).join("")}</div>`;
  }).join("") || `<div class="muted">No traces yet.</div>`;
}
$("#traceFilter").onchange = loadTrace;

/* ---------------- loop ---------------- */
function refresh() {
  if (view === "chat") loadChat();
  if (view === "dash") loadBoard();
  if (view === "trace") loadTrace();
}
async function loadWaState() {
  try { const s = await api("/api/whatsapp/status"); const el = $("#waState");
    el.innerHTML = "<i></i>" + esc(s.mode === "dry_run" ? "WhatsApp: dry-run (no key)" : `WhatsApp: ${s.state}`);
    el.className = "system-status wa-state " + (s.mode === "dry_run" ? "dry" : s.state === "authorized" ? "live" : "down");
  } catch (e) {}
}
(async () => {
  loadWaState(); setInterval(loadWaState, 30000);
  await loadCustomers();
  loadPractice(); loadChat(); loadBoard();
  setInterval(() => { if (!busy) { if (view === "chat") loadChat(); if (view === "dash") loadBoard(); } api("/api/board").then(d => { $("#decBadge").textContent = d.decisions.length; $("#decBadge").classList.toggle("hidden", !d.decisions.length); }); }, 3000);
})();

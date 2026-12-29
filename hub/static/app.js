"use strict";
// Every value from the server reaches the page as text, never as HTML.

const $ = (s) => document.querySelector(s);
const main = $("#main"), dialog = $("#dialog");
let timer = 0, view = 0, forms = [], fetched = "", shown = "";

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "class") n.className = v;
    else if (k in n) n[k] = v;
    else n.setAttribute(k, v);
  }
  n.append(...kids.flat(9).filter((x) => x != null && x !== false));
  return n;
}

// Line icons (Lucide shapes), drawn in the text colour.
const ICONS = {
  overview: "M4 4h6v7H4z M14 4h6v4h-6z M14 12h6v8h-6z M4 15h6v5H4z", accounts: "M16 20v-1.5a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4V20 M9.5 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z M21 20v-1.5a4 4 0 0 0-3-3.8 M15.5 4.2a3.5 3.5 0 0 1 0 6.6",
  create: "M12 3l1.9 5.6a2 2 0 0 0 1.3 1.3L21 12l-5.8 2.1a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.6a2 2 0 0 0-1.3-1.3L3 12l5.8-2.1a2 2 0 0 0 1.3-1.3z", jobs: "M3 12a9 9 0 1 0 3-6.7L3 8 M3 3v5h5 M12 7v5l3.5 2",
  connect: "M9 3v5 M15 3v5 M6 8h12v3a6 6 0 0 1-12 0z M12 17v4", close: "M6 6l12 12 M18 6 6 18", power: "M12 3v9 M6.3 6.8a8 8 0 1 0 11.4 0",
  edit: "M4 20h4L19 9l-4-4L4 16z M13.5 6.5l4 4", trash: "M4 7h16 M9 7V4h6v3 M6.5 7l1 13h9l1-13 M10 11v5 M14 11v5", login: "M10 17l5-5-5-5 M15 12H3 M14 4h6v16h-6",
  more: "M12 5.5v.01 M12 12v.01 M12 18.5v.01", done: "M20 6 9 17l-5-5", help: "M9.2 9a3 3 0 0 1 5.8 1c0 2-3 2.6-3 4 M12 17.5v.01 M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z", download: "M12 4v11 M7 10.5l5 5 5-5 M4 20h16", refresh: "M20 11a8 8 0 0 0-14.3-4L3 9.5 M3 4v5.5h5.5 M4 13a8 8 0 0 0 14.3 4l2.7-2.5 M21 20v-5.5h-5.5",
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "icon"); svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", ICONS[name]); svg.append(path);
  return svg;
}

async function api(method, path, body) {
  let r;
  try {
    r = await fetch(path, { method, headers: { "X-Hub-UI": "1", ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
  } catch { throw new Error("Không kết nối được Video Hub. Chạy lại run-hub.bat."); }
  const data = await r.json().catch(() => ({}));
  if (method === "GET" && path !== "/admin/attention") fetched += JSON.stringify(data);
  if (!r.ok) throw new Error(data.error || data.message || (data.detail ? "Dữ liệu nhập chưa đúng" : `Lỗi ${r.status}`));
  return data;
}

let toastTimer;
function toast(msg) {
  const t = $("#toast");
  if (t.matches(":popover-open")) t.hidePopover();
  t.textContent = msg; t.showPopover(); // a popover opened last lies above an open dialog
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidePopover(), 5000);
}

// A button that shows it is working and reports failure.
function btn(label, fn, cls = "") {
  return el("button", { type: "button", class: `btn ${cls}`, onclick: async (e) => {
    const b = e.currentTarget; b.disabled = true;
    try { await fn(b); } catch (x) { toast(x.message); } finally { b.disabled = false; }
  } }, label);
}

const STATUS = {
  queued: ["Đang chờ", ""], submitting: ["Đang gửi", ""], running: ["Đang tạo", ""], downloading: ["Đang tải về", ""],
  done: ["Xong", "ok"], failed: ["Lỗi", "bad"], cancelled: ["Đã huỷ", "off"],
  unknown: ["Chưa rõ kết quả", "warn"], download_failed: ["Tải về lỗi", "warn"],
};
const KIND = { video: "Video", image: "Ảnh", voice: "Voice" };
const tag = (text, cls = "") => el("span", { class: `tag ${cls}` }, text);
const statusTag = (s) => tag(...(STATUS[s] || [s]));
const when = (t) => (t ? new Date(t * 1000).toLocaleString("vi-VN", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");
const head = (title, ...right) => el("div", { class: "head" }, el("h1", {}, title), el("div", { class: "row" }, right));
const empty = (text, ...more) => el("div", { class: "card empty" }, el("p", {}, text), more);
const table = (cols, rows) => el("div", { class: "table" }, el("table", { class: "stack" },
  el("thead", {}, el("tr", {}, cols.map((t) => el("th", { scope: "col" }, t)))), el("tbody", {}, rows)));

let ids = 0;
function field({ label, hint, options, type, default: _default, ...rest }, value) {
  const id = `f${++ids}`, hintId = hint ? `${id}h` : null;
  if (type === "checkbox") return el("label", { class: "check" }, el("input", { ...rest, type, id, checked: !!value }), label);
  const common = { ...rest, id, "aria-describedby": hintId };
  const input = options ? el("select", common, options.map(([v, t]) => el("option", { value: v }, t)))
    : type === "textarea" ? el("textarea", common)
    // A password input makes the browser fill saved logins into the form, so a secret is masked text instead.
    : type === "password" ? el("input", { type: "text", class: "secret", spellcheck: false, ...common })
    : el("input", { type: type || "text", ...common });
  if (value != null) input.value = value;
  return el("div", {}, el("label", { htmlFor: id }, label), input, hint && el("p", { class: "hint", id: hintId }, hint));
}

function openDialog(title, body, onsubmit, submitLabel = "Lưu") {
  const err = el("p", { class: "error", role: "alert" });
  const form = el("form", { method: "dialog", onsubmit: async (e) => {
    if (!onsubmit) return;
    e.preventDefault(); err.textContent = "";
    const b = form.querySelector(".primary"); b.disabled = true;
    try { if ((await onsubmit(form)) !== false) dialog.close(); } catch (x) { err.textContent = x.message; } finally { b.disabled = false; }
  } }, el("div", { class: "bar" }, el("h2", { id: "dialog-title" }, title),
    el("button", { type: "button", class: "btn round", "aria-label": "Đóng", title: "Đóng (Esc)", onclick: () => dialog.close() }, icon("close"))),
  el("div", { class: "body" }, body), err,
  el("div", { class: "foot" }, el("button", { type: "button", class: "btn", onclick: () => dialog.close() }, onsubmit ? "Huỷ" : "Đóng"),
    onsubmit && el("button", { type: "submit", class: "btn primary" }, submitLabel)));
  // A wrong value inside a closed "Tuỳ chọn thêm" would block saving without any visible message.
  form.addEventListener("invalid", (e) => { const d = e.target.closest("details"); if (d) d.open = true; }, true);
  dialog.className = form.querySelector(".split") ? "wide" : "";
  dialog.dataset.view = onsubmit ? "" : "1";
  dialog.replaceChildren(form);
  if (!dialog.open) dialog.showModal();
  const first = form.querySelector(".body :is(input, textarea, select)");
  if (first) first.focus();
}
// Clicking the dark area closes a dialog that only shows something; a form stays, so typed text is not lost.
dialog.addEventListener("mousedown", (e) => { if (e.target === dialog && dialog.dataset.view) dialog.close(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !e.isComposing && dialog.open) { e.preventDefault(); dialog.close(); } });
dialog.addEventListener("close", () => { for (const m of dialog.querySelectorAll("video, audio")) m.pause(); });
const confirmBox = (title, text, label, fn) => openDialog(title, el("p", {}, text), fn, label);

function copyBox(label, text) {
  return el("div", {}, el("div", { class: "row between" }, el("span", { class: "label" }, label),
    btn("Sao chép", async (b) => { await navigator.clipboard.writeText(text); b.textContent = "Đã sao chép"; })), el("pre", {}, text));
}

// Reload the page by itself while jobs are moving, unless the user is typing or has a dialog open.
function autoRefresh(rows, mine) {
  if (mine !== view || !rows.some((j) => !j.finished)) return;
  timer = setTimeout(() => {
    const a = document.activeElement;
    if (mine !== view) return;
    if (dialog.open || (a !== main && main.contains(a) && a.matches("input,select,textarea"))) autoRefresh(rows, mine); else render(true);
  }, 5000);
}

// ---------------------------------------------------------------- Tổng quan
async function overview() {
  const mine = view, d = await api("GET", "/admin/overview"), c = d.counts;
  const active = (c.queued || 0) + (c.submitting || 0) + (c.running || 0) + (c.downloading || 0);
  const stat = (n, t, href, pic, cls = "") => el("a", { class: "card stat", href }, el("span", { class: `chip ${cls}` }, icon(pic)),
    el("div", {}, el("div", { class: "nums big" }, String(n)), el("span", { class: "muted" }, t)));
  autoRefresh(d.recent, mine);
  return [head("Tổng quan"),
    el("div", { class: "grid stats" }, stat(active, "job đang chạy hoặc chờ", "#jobs", "refresh"), stat(c.done || 0, "job đã xong", "#jobs/done", "done", "ok"),
      stat(c.unknown || 0, "job chưa rõ kết quả", "#jobs/unknown", "help", "warn"), stat(c.download_failed || 0, "job tải về lỗi", "#jobs/download_failed", "download", "bad")),
    el("h2", {}, "Nguồn tạo video và ảnh"),
    el("div", { class: "grid" }, d.providers.map((p) => el("section", { class: "card" },
      el("div", { class: "row between" }, el("strong", {}, p.label), p.accounts_ready ? tag("Đang bật", "ok") : tag(p.accounts_total ? "Đang dừng" : "Chưa có tài khoản", "warn")),
      el("p", { class: "muted small" }, `${p.accounts_ready}/${p.accounts_total} tài khoản đang bật`),
      p.status.map((s) => el("p", { class: "small clip flat" }, s.replace(/^(ok|lỗi): /, "")))))),
    el("h2", {}, "Job gần đây"), jobTable(d.recent)];
}

// ---------------------------------------------------------------- Tài khoản
const SOURCES = {
  muse2api: ["Muse", "Đăng nhập 1 hoặc nhiều tài khoản muse.ai và cấu hình danh sách proxy (NordVPN / SOCKS5 / HTTPS / HTTP).", "Thêm tài khoản muse.ai"],
};
const cards = (list) => el("div", { class: "cards" }, list);
// The three dots of a card: a list of [icon, label, action, class]. The dots show that the chosen action is still working.
function moreMenu(name, items) {
  items = items.filter(Boolean);
  const list = el("div", { class: "menu", popover: "auto" }, items.map(([pic, label, fn, cls = ""]) => el("button", { type: "button", class: cls, onclick: async () => {
    list.hidePopover(); dots.disabled = true;
    try { await fn(); } catch (x) { toast(x.message); } finally { dots.disabled = false; }
  } }, icon(pic), label)));
  const dots = el("button", { type: "button", class: "btn mini", title: "Tuỳ chọn", "aria-label": `Tuỳ chọn của ${name}`, popoverTargetElement: list }, icon("more"));
  const close = () => list.hidePopover();
  list.addEventListener("beforetoggle", (e) => {
    if (e.newState !== "open") return removeEventListener("scroll", close);
    const r = dots.getBoundingClientRect(), page = document.documentElement, up = r.bottom + items.length * 44 + 20 > page.clientHeight;
    Object.assign(list.style, { right: `${page.clientWidth - r.right}px`, top: up ? "auto" : `${r.bottom + 4}px`, bottom: up ? `${page.clientHeight - r.top + 4}px` : "auto" });
    addEventListener("scroll", close, { once: true, passive: true });
  });
  return [dots, list];
}
// One account as a small card, so many fit on a screen. Its name opens everything else about it.
function accountShell({ name, state, enabled, toggle, usage, line, detail, actions }) {
  const sw = el("input", { type: "checkbox", role: "switch", class: "switch", checked: enabled, title: enabled ? "Đang bật, bấm để tắt" : "Đang tắt, bấm để bật",
    "aria-label": `Bật ${name}`, onchange: async () => { sw.disabled = true; try { await toggle(sw.checked); } catch (x) { sw.checked = enabled; toast(x.message); } finally { sw.disabled = false; } } });
  return el("article", { class: `acct ${state[1]}` },
    el("div", { class: "acct-top" }, el("button", { type: "button", class: "acct-name", title: `${name}: xem chi tiết`, onclick: () => openDialog(name, [el("p", {}, tag(...state)), detail()]) }, name), moreMenu(name, actions)),
    usage, el("p", { class: "acct-line" }, line),
    el("div", { class: "acct-foot" }, tag(...state), sw));
}
const facts = (...rows) => el("dl", { class: "facts" }, rows.filter(Boolean).map(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
const ago = (t) => {
  const m = Math.floor((Date.now() / 1000 - t) / 60);
  return !t ? "chưa dùng" : m < 1 ? "vừa xong" : m < 60 ? `${m} phút trước` : m < 1440 ? `${Math.floor(m / 60)} giờ trước` : `${Math.floor(m / 1440)} ngày trước`;
};
const none = () => el("p", { class: "item muted" }, "Chưa có tài khoản.");
const section = (name, actions, ...rows) => el("section", { class: "card" },
  el("div", { class: "row between top" }, el("div", { class: "grow" }, el("h2", { class: "flat" }, SOURCES[name][0]), el("p", { class: "muted small flat" }, SOURCES[name][1])),
    el("div", { class: "row" }, actions)), rows);

async function accounts() {
  forms = (await api("GET", "/admin/providers")).providers;
  const list = (await api("GET", "/admin/accounts")).accounts, muse = list.find((a) => a.provider === "muse2api"), box = el("div");
  // Read the muse.ai list before drawing, so the page does not grow under the user's cursor. A gateway still starting gets a button.
  const sub = await Promise.race([api("GET", `/admin/accounts/${muse.id}/sub`).catch((x) => ({ error: x.message })), new Promise((ok) => setTimeout(ok, 8000))]);
  drawMuse(muse, box, sub);
  return [head("Tài khoản & Proxy"), box];
}

function accountState(a) {
  if (!a.enabled) return ["Đang tắt", "off"];
  if (a.paused) return ["Cần xử lý", "bad"];
  if (!a.last_status) return ["Chưa kiểm tra", "warn"];
  return a.last_status.startsWith("ok") ? ["Dùng được", "ok"] : ["Có lỗi", "warn"];
}

function accountCard(a) {
  const url = `/admin/accounts/${a.id}`, status = (a.last_status || "").replace(/^(ok|lỗi): /, "");
  const key = a.has_secret ? `API key …${a.secret_tail}` : a.secret_env ? `API key lấy từ ${a.secret_env}` : null;
  return accountShell({ name: a.label, state: accountState(a), enabled: !!a.enabled,
    toggle: async (enabled) => { await api("PATCH", url, { enabled }); await render(true); },
    usage: el("p", { class: "acct-status", title: status }, status || "Chưa kiểm tra"),
    line: `${a.used_this_month}${a.monthly_limit ? `/${a.monthly_limit}` : ""} lượt tháng này`,
    detail: () => facts(a.config.email && ["Tài khoản", a.config.email], key && ["Khoá", key], ["Tình trạng", status || "Chưa kiểm tra"], ["Kiểm tra lúc", when(a.last_check) || "chưa"], ["Thứ tự dùng", String(a.priority)],
      a.paused && ["Lưu ý", "Khi có lệnh, hub vẫn thử tài khoản này sau các tài khoản khác."]),
    actions: [
      a.needs_login && ["login", "Đăng nhập", async () => { await api("POST", `${url}/login`); toast("Đã mở Chrome. Đăng nhập xong thì quay lại bấm Kiểm tra quota."); }],
      ["refresh", "Kiểm tra quota", async () => { const r = await api("POST", `${url}/check`); toast(r.summary); await render(true); }],
      ["edit", "Sửa", () => accountForm(a.provider, a)],
      ["trash", "Xoá", () => confirmBox("Xoá tài khoản", `Xoá "${a.label}" khỏi Video Hub? Tài khoản ở phía nguồn vẫn còn.`, "Xoá", async () => { await api("DELETE", url); await render(true); }), "danger"]] });
}

function accountForm(name, a) {
  const prov = forms.find((f) => f.provider === name), keepKey = a && (a.has_secret || a.secret_env);
  const own = name === "muse2api"; // one fixed source: only its proxy and limits can be changed
  const inputs = prov.fields.map((x) => {
    const secret = x.name === "secret";
    return [x.name === "max_credits", field({ ...x, autocomplete: "off",
      hint: secret && keepKey ? (own ? "Đang dùng một proxy đã lưu. Để trống để giữ nguyên, hoặc dán proxy khác để thay." : "Để trống để giữ khoá đang dùng.") : x.hint }, secret ? "" : a ? a.config[x.name] : x.default)];
  });
  const body = [!own && field({ name: "label", label: "Tên gợi nhớ", maxLength: 80, autocomplete: "off", placeholder: SOURCES[name][0] }, a ? a.label : ""),
    inputs.filter(([more]) => !more).map(([, x]) => x),
    own && el("details", { class: "more" }, el("summary", {}, "Tạo nhanh proxy (NordVPN / SOCKS5 / HTTPS)"),
      field({ name: "_px_proto", label: "Loại proxy", options: [
        ["nordvpn_https", "NordVPN HTTPS (cổng 89)"],
        ["nordvpn_socks5", "NordVPN SOCKS5 (cổng 1080)"],
        ["socks5", "SOCKS5"],
        ["https", "HTTPS"],
        ["http", "HTTP"],
      ] }, "nordvpn_https"),
      field({ name: "_px_host", label: "Server / Host", autocomplete: "off", placeholder: "us8245.nordvpn.com hoặc us.socks.nordhold.net" }, ""),
      field({ name: "_px_port", label: "Cổng (bỏ trống để mặc định 89/1080 với NordVPN)", type: "number", min: 1, max: 65535 }, ""),
      field({ name: "_px_user", label: "Username (Service username với NordVPN)", autocomplete: "off" }, ""),
      field({ name: "_px_pass", label: "Password (Service password với NordVPN)", type: "password", autocomplete: "off" }, ""),
      btn("Thêm vào danh sách Proxy", (b) => {
        const f = b.form, proto = f._px_proto.value, host = f._px_host.value.trim();
        if (!host) throw new Error("Nhập Server / Host trước");
        const isNordHttps = proto === "nordvpn_https", isNordSocks = proto === "nordvpn_socks5";
        const scheme = isNordHttps ? "https" : isNordSocks ? "socks5" : proto;
        const port = f._px_port.value.trim() || (isNordHttps ? "89" : isNordSocks ? "1080" : "");
        if (!port) throw new Error("Nhập cổng proxy");
        const u = f._px_user.value.trim(), p = f._px_pass.value;
        const auth = u ? `${encodeURIComponent(u)}:${encodeURIComponent(p)}@` : "";
        const line = `${scheme}://${auth}${host}:${port}`;
        const cur = f.secret.value.trim();
        f.secret.value = cur ? `${cur}\n${line}` : line;
        f._px_host.value = ""; f._px_port.value = "";
      })),
    el("details", { class: "more" }, el("summary", {}, own ? "Giới hạn" : "Tuỳ chọn thêm"),
      inputs.filter(([more]) => more).map(([, x]) => x),
      field({ name: "priority", type: "number", min: 0, max: 999, required: true, label: "Thứ tự dùng", hint: "Số nhỏ hơn được dùng trước." }, a ? a.priority : 10),
      name !== "gflow" && field({ name: "max_concurrency", type: "number", min: 1, max: 16, required: true, label: "Số job chạy cùng lúc" }, a ? a.max_concurrency : 1),
      field({ name: "monthly_limit", type: "number", min: 0, max: 100000, required: true, label: "Giới hạn lượt mỗi tháng", hint: "0 là không giới hạn." }, a ? a.monthly_limit : 0),
      a && a.has_secret && field({ name: "clear_secret", type: "checkbox", label: own ? "Bỏ proxy, đi thẳng bằng mạng của máy" : "Xoá khoá đã lưu" }))];
  openDialog(own ? "Proxy và giới hạn của Muse" : a ? `Sửa ${a.label}` : SOURCES[name][2], body, async (form) => {
    const v = Object.fromEntries(new FormData(form));
    const out = { provider: name, priority: v.priority, monthly_limit: v.monthly_limit, config: {} };
    if (!own) out.label = v.label;
    if (v.max_concurrency) out.max_concurrency = v.max_concurrency;
    for (const f of prov.fields) if (f.name !== "secret") out.config[f.name] = v[f.name];
    if (v.secret) out.secret = v.secret;
    else if (!a && prov.secret_env.length) out.secret_env = prov.secret_env[0];
    if (v.clear_secret) out.clear_secret = true;
    await api(a ? "PATCH" : "POST", a ? `/admin/accounts/${a.id}` : "/admin/accounts", out);
    if (own && (v.secret || v.clear_secret)) { const c = await api("POST", `/admin/accounts/${a.id}/check`); toast(c.summary); await render(true); return; }
    toast(name === "gflow" && !a ? "Đã lưu. Bấm Đăng nhập để mở Chrome." : "Đã lưu"); await render(true);
  });
}

const resetDay = (text) => { // "Dec 29" -> 29/12
  const day = /^([A-Z][a-z]{2}) (\d{1,2})$/.exec(text || "");
  return day ? `${day[2]}/${"JanFebMarAprMayJunJulAugSepOctNovDec".indexOf(day[1]) / 3 + 1}` : text;
};
function quotaBar(q) {
  if (q.weekly_used_pct == null) return el("p", { class: "acct-status" }, "Chưa đọc quota");
  const pct = Math.round(q.weekly_used_pct);
  return el("div", { class: "quota", title: `Đã dùng ${pct}% quota tuần, đọc ${ago(q.checked_at)}` },
    el("progress", { max: 100, value: pct, class: pct >= 100 ? "bad" : pct >= 80 ? "warn" : "", "aria-label": "Quota tuần đã dùng" }), el("strong", { class: "nums" }, `${pct}%`));
}

function drawMuse(a, box, d) {
  const base = `/admin/accounts/${a.id}/sub`, url = (s) => `${base}/${encodeURIComponent(s.id)}`;
  const reload = async () => drawMuse(a, box, await api("GET", base));
  const edit = (s) => openDialog(s ? `Sửa ${s.label || s.id}` : SOURCES.muse2api[2], [
    field({ name: "label", label: "Tên gợi nhớ", maxLength: 80, autocomplete: "off", required: true }, s ? s.label : ""),
    field({ name: "cookies", type: "textarea", label: s ? "Cookie mới (để trống nếu không đổi)" : "Cookie muse.ai", autocomplete: "off", spellcheck: false, required: !s,
      hint: "Đăng nhập muse.ai trên trình duyệt, xuất cookie dạng JSON bằng tiện ích như Cookie-Editor, rồi dán vào đây. Dán cả dòng Cookie trong DevTools cũng được." }),
  ], async (form) => {
    const v = Object.fromEntries(new FormData(form));
    const r = await api(s ? "PATCH" : "POST", s ? url(s) : base, v);
    toast(r.missing_cookies && r.missing_cookies.length ? `Đã thêm, nhưng thiếu cookie: ${r.missing_cookies.join(", ")}` : "Đã lưu"); await reload();
  });
  const usable = (s) => s.enabled && s.status !== "invalid", later = (t) => t > Date.now() / 1000;
  const noVideo = (s) => usable(s) && later(s.video_limit_until);
  const resting = (s) => usable(s) && !noVideo(s) && later(s.rest_until);
  const state = (s) => (!s.enabled ? ["Đang tắt", "off"] : noVideo(s) ? ["Hết lượt video", "warn"] : resting(s) ? ["Tạm nghỉ do lỗi", "warn"] : s.available ? ["Dùng được", "ok"] : s.status === "invalid" ? ["Cần cookie mới", "bad"] : ["Đang nghỉ", "warn"]);
  const check = async (s) => { s.quota = (await api("POST", `${url(s)}/quota`)).quota; if (nodes.get(s.id)) { const n = card(s); nodes.get(s.id).replaceWith(n); nodes.set(s.id, n); } };
  const nodes = new Map();
  const cookieDays = (s) => (s.login_ends ? Math.floor((s.login_ends - Date.now() / 1000) / 86400) : null);
  const card = (s) => {
    const signedOut = s.enabled && s.status === "invalid";
    const days = cookieDays(s), q = s.quota, soon = days != null && days < 3;
    return accountShell({ name: s.label || s.id, state: state(s), enabled: s.enabled,
      toggle: async (enabled) => { await api("PATCH", url(s), { enabled }); await reload(); },
      usage: signedOut ? btn("Dán cookie mới", () => edit(s), "tint slim") : quotaBar(q),
      line: soon ? el("span", { class: "soon" }, days < 0 ? "Cookie đã hết hạn" : `Cookie còn ${days} ngày`) : `${s.proxy_slot || "Mạng trực tiếp"} · ${s.success_count || 0} xong · ${s.fail_count || 0} lỗi`,
      detail: () => [facts(["Proxy", s.proxy_slot || "Mạng trực tiếp"], ["Quota tuần", q.weekly_used_pct == null ? "Chưa đọc" : `Đã dùng ${Math.round(q.weekly_used_pct)}%, đọc ${ago(q.checked_at)}`], q.resets_at && ["Làm mới", resetDay(q.resets_at)],
        ["Kết quả", `${s.success_count || 0} xong, ${s.fail_count || 0} lỗi`], ["Dùng gần nhất", ago(s.last_used_at)], days != null && ["Cookie", days < 0 ? "Đã hết hạn, cần cookie mới" : `Còn ${days} ngày`],
        s.enabled && !noVideo(s) && !resting(s) && !s.available && s.cooldown_until > Date.now() / 1000 && ["Nghỉ tới", when(s.cooldown_until)],
        noVideo(s) && ["Video", `muse.ai báo hết lượt video trong 7 ngày. Hub ưu tiên tài khoản khác tới ${when(s.video_limit_until)}; tài khoản này vẫn tạo ảnh được.`],
        resting(s) && ["Nghỉ tới", `${when(s.rest_until)}, vì lỗi nhiều lần liên tiếp. Trước giờ đó chỉ dùng khi các tài khoản khác đều không dùng được.`],
        s.last_error && ["Lỗi gần nhất", s.last_error], ["Mã", s.id]),
      (s.last_error || noVideo(s) || resting(s)) && btn("Xoá lỗi, dùng lại ngay", async () => { await api("POST", `${url(s)}/reset`); dialog.close(); await reload(); })],
      actions: [["refresh", "Kiểm tra quota", async () => { await check(s); toast(`${s.label || s.id}: đã dùng ${Math.round(s.quota.weekly_used_pct)}% quota tuần`); }],
        ["edit", "Sửa", () => edit(s)],
        ["trash", "Xoá", () => confirmBox("Xoá tài khoản muse.ai", `Xoá "${s.label || s.id}" khỏi Video Hub? Tài khoản trên muse.ai vẫn còn.`, "Xoá", async () => { await api("DELETE", url(s)); await reload(); }), "danger"]] });
  };
  const checkAll = async (b) => { // one at a time: each check opens a page of that account
    const mine = view, list = d.accounts.filter((s) => s.enabled), failed = [];
    for (const [i, s] of list.entries()) {
      if (mine !== view) return;
      b.textContent = `Đang kiểm tra ${i + 1}/${list.length}`;
      try { await check(s); } catch (x) { failed.push(`${s.label || s.id}: ${x.message}`); }
    }
    b.textContent = "Kiểm tra quota tất cả";
    toast(failed.length ? `Xong ${list.length - failed.length}/${list.length}. ${failed.join(" ")}` : `Đã kiểm tra ${list.length} tài khoản`);
  };
  const ok = d && !d.error, checked = (a.last_status || "").replace(/^(ok|lỗi): /, "");
  // The count is read now; the line saved at the last check adds what it said about the proxy.
  const summary = ok && d.summary && !/^Proxy/.test(checked) ? d.summary + (/, đi qua proxy.*$/.exec(checked) || [""])[0] : checked;
  const inOrder = ok ? [...d.accounts].sort((x, y) => (y.enabled && y.status === "invalid") - (x.enabled && x.status === "invalid")) : [];
  box.replaceChildren(section("muse2api", [ok && d.accounts.length > 0 && btn("Kiểm tra quota tất cả", checkAll), btn("Proxy và giới hạn", () => accountForm("muse2api", a)),
    btn(a.enabled ? "Tắt nguồn này" : "Bật nguồn này", async () => { await api("PATCH", `/admin/accounts/${a.id}`, { enabled: !a.enabled }); await render(true); }),
    btn(SOURCES.muse2api[2], () => edit(), ok && !d.accounts.length ? "primary" : "")],
  !a.enabled && el("p", { class: "note" }, "Nguồn Muse đang tắt, hub không dùng các tài khoản dưới đây."),
  summary && el("p", { class: "small muted flat" }, summary),
  !ok ? el("div", { class: "item row" }, el("span", { class: "muted clip" }, d ? d.error : "Gateway đang khởi động."), btn("Đọc lại", reload))
    : d.accounts.length ? [cards(inOrder.map((s) => { const n = card(s); nodes.set(s.id, n); return n; })),
      el("p", { class: "hint" }, "Proxy được phân bổ đều cho các tài khoản. Nếu số tài khoản > số proxy, các tài khoản dư sẽ tự động dừng để chỉ chạy đúng số proxy hiện có. Khi tạo nhiều request, hub tự chia đều cho các tài khoản đang chạy.")] : none()));
}

// ---------------------------------------------------------------- Lịch sử job
function media(j) {
  if (!j.file) return null;
  const src = `/admin/jobs/${j.id}/file`;
  const m = j.kind === "video" ? el("video", { src, controls: true, playsInline: true, preload: "metadata" }) : j.kind === "image" ? el("img", { src, alt: "Ảnh kết quả" }) : el("audio", { src, controls: true });
  const box = el("div", { class: "media" }, m, el("a", { class: "btn", href: src, download: "" }, icon("download"), "Tải file"));
  box.style.setProperty("--ratio", ratio(j));
  return box;
}

function ratio(j) {
  const { width, height } = j.result || {}, [w, h] = width && height ? [width, height] : (j.params.aspect_ratio || "9:16").split(":").map(Number);
  return w / h || 9 / 16;
}

function jobDetail(j, again) {
  const secs = j.finished_at && j.started_at ? `, mất ${Math.round(j.finished_at - j.started_at)} giây` : "";
  const act = (what) => async () => { toast((await api("POST", `/admin/jobs/${j.id}/${what}`)).message); if (dialog.open) { dialog.close(); render(true); } else if (again) again(); };
  const info = [el("div", { class: "row" }, el("strong", {}, KIND[j.kind] || j.kind), statusTag(j.status), el("code", { class: "muted" }, j.id)),
    el("p", { class: "small muted" }, `${j.account || (j.provider === "local" ? "Máy này" : j.provider)} · tạo lúc ${when(j.created_at)}${secs}`),
    j.error && el("p", { class: "note clip" }, j.error),
    j.file && el("p", { class: "small clip" }, "File: ", el("code", {}, j.file)),
    el("div", { class: "row actions" }, !j.finished && btn("Huỷ job", act("cancel")), j.can_recheck && btn("Hỏi lại nguồn", act("recheck")),
      j.status === "unknown" && btn("Đã kiểm tra, cho tạo lại", act("allow-resend"))),
    el("details", {}, el("summary", {}, "Thông số"), el("pre", {}, JSON.stringify({ ...j.params, result: j.result }, null, 2)))];
  // An upright clip leaves room beside it; a wide one, or a voice, goes above the text.
  return j.file && j.kind !== "voice" && ratio(j) <= 1 ? el("div", { class: "split" }, media(j), el("div", {}, info)) : [media(j), info];
}

const jobRow = (j) => el("tr", {},
  el("td", { "data-label": "Thời gian", class: "nums" }, when(j.created_at)),
  el("td", { "data-label": "Loại" }, KIND[j.kind] || j.kind),
  el("td", { "data-label": "Trạng thái" }, statusTag(j.status)),
  el("td", { "data-label": "Nguồn" }, [j.account || (j.provider === "local" ? "Máy này" : j.provider), j.owner].filter(Boolean).join(" · ")),
  el("td", { "data-label": "Nội dung", class: "small clip" }, (j.params.prompt || j.params.text || j.params.product || "").slice(0, 90)),
  el("td", {}, el("div", { class: "row tight" }, btn("Xem", async () => openDialog("Chi tiết job", jobDetail(await api("GET", `/admin/jobs/${j.id}`)))),
    j.finished && j.owner && j.file && btn("Xoá file", () => confirmBox("Xoá file của job", "Xoá file kết quả trong hub? Bản đã chép sang project khác không bị ảnh hưởng.", "Xoá", async () => { await api("DELETE", `/admin/jobs/${j.id}`); render(true); }), "danger"))));

function jobTable(rows, more) {
  if (!rows.length) return empty("Chưa có job nào.", el("a", { class: "btn", href: "#connect" }, "Xem hướng dẫn kết nối"));
  return el("div", { class: "card" }, table(["Thời gian", "Loại", "Trạng thái", "Nguồn", "Nội dung", "Thao tác"], rows.map(jobRow)), more);
}

const PAGE = 10;
let jobCount = PAGE; // how many rows the history shows; a refresh asks for as many again, opening the page starts over

async function jobs(filter) {
  const mine = view;
  // Always counted from the newest job, so jobs created meanwhile cannot shift a page. One extra row tells whether more exist.
  const load = async (n) => {
    const got = (await api("GET", `/admin/jobs?${new URLSearchParams({ limit: n + 1, ...(filter ? { status: filter } : {}) })}`)).jobs;
    return [got.slice(0, n), got.length <= n];
  };
  const [rows, all] = await load(jobCount);
  const f = field({ label: "Trạng thái", options: [["", "Tất cả"], ...Object.entries(STATUS).map(([k, v]) => [k, v[0]])] }, filter || "");
  f.querySelector("select").addEventListener("change", (e) => { location.hash = e.target.value ? `jobs/${e.target.value}` : "jobs"; });
  const foot = el("div", { class: "load-more", hidden: all }), list = jobTable(rows, foot);
  foot.append(btn("Tải thêm", async () => {
    const [next, end] = await load(jobCount + PAGE);
    if (mine !== view) return;
    jobCount += PAGE; rows.splice(0, rows.length, ...next); foot.hidden = end;
    list.querySelector("tbody").replaceChildren(...rows.map(jobRow));
    clearTimeout(timer); autoRefresh(rows, mine);
  }));
  autoRefresh(rows, mine);
  return [head("Lịch sử"), el("div", { class: "filter" }, f, btn("Tải lại", () => render(true))), list];
}

// ---------------------------------------------------------------- Kết nối
async function connect(how) {
  const api_ = how === "api", base = location.origin;
  const tab = (href, text, on) => el("a", { href, class: "btn", "aria-current": on ? "true" : null }, text);
  if (!how) how = "prompt";
  const ai = async () => [el("p", {}, "Cách nhanh nhất: sao chép đoạn này, dán vào chat với AI trong dự án cần tích hợp. AI tự kết nối và biết cách nhận lệnh."),
    copyBox("Prompt tích hợp", (await api("GET", "/admin/integration-prompt")).text)];
  const mcp = () => [el("p", {}, "Dành cho Claude Code và các app AI hỗ trợ MCP. Chạy lệnh này một lần là mọi project trên máy đều dùng được."),
    copyBox("Claude Code", `claude mcp add --transport http --scope user video-hub ${base}/mcp`),
    copyBox("App khác: dán vào file cấu hình MCP", JSON.stringify({ mcpServers: { "video-hub": { type: "http", url: `${base}/mcp` } } }, null, 2)),
    copyBox("Sau đó nói với AI trong project của bạn", "Dùng video-hub, tạo các video bằng Muse cho kịch bản ...")];
  const rest = () => [el("p", {}, "Dành cho code của bạn (Python, Node, n8n…). Gửi yêu cầu, nhận mã job, rồi hỏi lại tới khi xong."),
    copyBox("Địa chỉ", `${base}/v1`),
    copyBox("1. Tạo video", `curl -X POST ${base}/v1/videos -H "Content-Type: application/json" -d "{\\"provider\\":\\"muse\\",\\"prompt\\":\\"a cat on a sofa\\",\\"duration\\":8}"`),
    copyBox("2. Xem kết quả (thay MA_JOB bằng id vừa nhận)", `curl "${base}/v1/jobs/MA_JOB?wait=50"`),
    copyBox("3. Tải file về", `curl -o video.mp4 ${base}/v1/jobs/MA_JOB/file`),
    el("p", { class: "hint" }, "Lệnh mẫu chạy trong CMD hoặc Git Bash.")];
  return [head("Kết nối"), el("nav", { class: "tabs", "aria-label": "Cách kết nối" }, tab("#connect", "Prompt cho AI", how === "prompt"), tab("#connect/mcp", "MCP", how === "mcp"), tab("#connect/api", "API", api_)),
    el("section", { class: "card connect" }, api_ ? rest() : how === "mcp" ? mcp() : await ai()),
    el("p", { class: "small muted" }, "Dùng nguồn Muse (muse.ai). Không cần khoá, hub chỉ nhận kết nối từ máy này.")];
}

// ---------------------------------------------------------------- khung trang
const PAGES = { overview: ["Tổng quan", overview], accounts: ["Tài khoản", accounts], jobs: ["Lịch sử", jobs], connect: ["Kết nối", connect] };

let needCookies = 0;
function markMenu() {
  const draw = () => {
    const a = $('#nav a[href="#accounts"]'), old = a && a.querySelector(".count");
    if (old) old.remove();
    if (a && needCookies) a.append(el("span", { class: "count", title: `${needCookies} tài khoản muse.ai cần cookie mới` }, String(needCookies), el("span", { class: "sr" }, " tài khoản cần cookie mới")));
  };
  draw(); // what is known, at once; then the fresh number
  api("GET", "/admin/attention").then((r) => { needCookies = r.accounts || 0; draw(); }).catch(() => {});
}

async function render(quiet = false) {
  const [name, arg] = location.hash.slice(1).split("/"), page = PAGES[name] ? name : "overview", mine = ++view;
  clearTimeout(timer);
  $("#nav").replaceChildren(...Object.entries(PAGES).map(([k, [t]]) => el("a", { href: `#${k}`, "aria-current": k === page ? "page" : null }, icon(k), t)));
  markMenu();
  // The old page stays until the new one is ready: no blank flash, no jump.
  if (!main.firstChild) main.append(el("p", { class: "muted" }, "Đang tải…"));
  let nodes;
  fetched = "";
  try {
    nodes = await PAGES[page][1](arg);
  } catch (x) {
    nodes = [el("div", { class: "card" }, el("p", { class: "error", role: "alert" }, x.message), btn("Thử lại", () => render()))];
  }
  if (mine !== view) return;
  if (quiet && fetched && fetched === shown) return; // nothing changed: leave focus, scroll and players alone
  shown = fetched;
  main.classList.toggle("enter", !quiet); // a page opened by the user fades in, a page refreshing itself does not
  main.replaceChildren(...nodes.flat(9).filter(Boolean));
  document.title = `${PAGES[page][0]} - Video Hub`;
  $("#app").hidden = false;
}

$("#stop").prepend(icon("power"));
$("#stop").addEventListener("click", () => confirmBox("Tắt Video Hub", "Các project khác sẽ không gọi được hub tới khi bạn chạy lại run-hub.bat. Clip Muse đang tạo dở sẽ bị mất.", "Tắt hub", async () => {
  await api("POST", "/admin/shutdown");
  clearTimeout(timer); view++;
  $("#app").replaceChildren(el("main", {}, el("h1", {}, "Đã tắt Video Hub"), el("p", {}, "Chạy lại run-hub.bat khi cần dùng.")));
}));
window.addEventListener("hashchange", () => {
  if (location.hash === "#main") return main.focus(); // skip link
  if (dialog.open) dialog.close(); // Back leaves the page the dialog belongs to
  jobCount = PAGE;
  render(); main.focus({ preventScroll: true }); scrollTo(0, 0);
});
render();

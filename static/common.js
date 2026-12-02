// ใช้ร่วมกันทุกหน้า
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const baht = n => "฿" + Number(n || 0).toLocaleString("th-TH");
const fmtTime = iso => iso ? new Date(iso).toLocaleTimeString("th-TH", {hour:"2-digit", minute:"2-digit"}) : "";

function toast(msg, err) {
  let t = document.getElementById("toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; t.className = "toast"; document.body.appendChild(t); }
  t.textContent = msg; t.classList.toggle("err", !!err); t.classList.add("on");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2400);
}

// tokenKey: แยก token ของหน้า partner กับ admin
function makeApi(tokenKey) {
  const store = {
    get() { try { return localStorage.getItem(tokenKey); } catch { return null; } },
    set(v) { try { v ? localStorage.setItem(tokenKey, v) : localStorage.removeItem(tokenKey); } catch {} },
  };
  async function api(path, opts = {}) {
    const headers = {"Content-Type": "application/json", ...(opts.headers || {})};
    const tok = tokenKey && store.get();
    if (tok) headers.Authorization = "Bearer " + tok;
    const res = await fetch(path, {...opts, headers, body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body});
    if (res.status === 401 && tokenKey) { store.set(null); location.reload(); throw new Error("401"); }
    const data = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
    if (!res.ok) {
      let msg = data?.detail;
      if (Array.isArray(msg)) msg = "ข้อมูลไม่ถูกต้อง";
      throw new Error(msg || "เกิดข้อผิดพลาด ลองใหม่อีกครั้ง");
    }
    return data;
  }
  api.token = store;
  return api;
}

// เงินในระบบเป็นสตางค์ (จำนวนเต็ม)
const money = s => "฿" + (Number(s || 0) / 100).toLocaleString("th-TH", {minimumFractionDigits: 0, maximumFractionDigits: 2});
const toSatang = v => Math.round(parseFloat(String(v).replace(/,/g, "")) * 100);
const fmtDT = iso => iso ? new Date(iso).toLocaleString("th-TH", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"}) : "";
const ROLE = {admin: "Admin", manager: "ผู้จัดการ", staff: "พนักงาน", accountant: "บัญชี"};
const KIND = {hour: "รายชั่วโมง", tray: "รายถาด", ball: "รายลูก"};
const PAY = {wallet: "กระเป๋าเงิน", cash: "เงินสด", transfer: "โอน", card: "บัตร"};

function modal(html, onMount) {
  const m = document.createElement("div");
  m.className = "modal";
  m.innerHTML = `<div class="box" role="dialog" aria-modal="true">${html}</div>`;
  m.addEventListener("click", e => { if (e.target === m || e.target.closest("[data-close]")) m.remove(); });
  document.body.appendChild(m);
  onMount && onMount(m, () => m.remove());
  m.querySelector("input,select,textarea,button")?.focus();
  return m;
}

// หน้า login ใช้ร่วมกัน: เรียก onDone(user) เมื่อสำเร็จ
function loginView(root, api, title, onDone) {
  root.innerHTML = `<form class="login" id="lf"><h2>${esc(title)}</h2>
    <label class="f" for="lu">ชื่อผู้ใช้</label><input id="lu" type="text" autocomplete="username" required>
    <label class="f" for="lp">รหัสผ่าน</label><input id="lp" type="password" autocomplete="current-password" required>
    <button class="btn full" style="margin-top:16px">เข้าสู่ระบบ</button></form>`;
  root.querySelector("#lf").onsubmit = async e => {
    e.preventDefault();
    try {
      const r = await api("/api/auth/login", {method: "POST", body: {username: lu.value, password: lp.value}});
      api.token.set(r.token); onDone(r.user);
    } catch (err) { toast(err.message, 1); }
  };
}

/* ============================================================
   基础设施：DOM 小工具、请求封装、CSRF、会话 id。
   所有模块共用，不含任何业务判断。
   ============================================================ */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const COLS = ["#22c55e","#3b82f6","#f59e0b","#ef4444","#06b6d4","#a855f7","#10b981","#f97316","#6366f1","#64748b"];
const isNum = (v) => typeof v === "number";
const bit = (v) => (isNum(v) ? (v >= 0.5 ? 1 : 0) : (v ? 1 : 0));

/* ================= 双风格 × 双明暗（黑白工程台 / ClearDay 液态玻璃） ================= */
function updateThemeButtons() {
  const isLight = document.documentElement.dataset.theme === "light";
  const isClear = document.documentElement.dataset.ui === "clear";
  const tBtn = $("btnThemeToggle");
  if (tBtn) {
    tBtn.textContent = isClear
      ? (isLight ? "☾ 深色空灵" : "☀ 自然天光白")
      : (isLight ? "☾ 黑底白字" : "☀ 白底黑字");
  }
  const sBtn = $("btnStyleToggle");
  if (sBtn) sBtn.textContent = isClear ? "◈ 切回黑白工程台" : "❖ Clear 液态玻璃";
}
function applyUiStyle(style) {
  const s = style === "clear" ? "clear" : "mono";
  document.documentElement.dataset.ui = s;
  try { localStorage.setItem("gk_ui_style", s); } catch (e) {}
  updateThemeButtons();
}
function applyTheme(theme) {
  const t = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("gk_theme", t); } catch (e) {}
  updateThemeButtons();
}
(() => {
  let ui = "mono", th = "dark";
  try {
    ui = localStorage.getItem("gk_ui_style") || "mono";
    th = localStorage.getItem("gk_theme") || "dark";
  } catch (e) {}
  applyUiStyle(ui);
  applyTheme(th);
})();

document.addEventListener("pointermove", (e) => {
  if (document.documentElement.dataset.ui !== "clear") return;
  const el = e.target && e.target.closest && e.target.closest("button");
  if (!el) return;
  const r = el.getBoundingClientRect();
  el.style.setProperty("--mx", `${e.clientX - r.left}px`);
  el.style.setProperty("--my", `${e.clientY - r.top}px`);
}, { passive: true });

/* ================= 自定义统一黑白/玻璃下拉组件 ================= */
const ENHANCED_SELECTS = new WeakMap();
function closeAllSelects() {
  document.querySelectorAll(".cselect.open").forEach(x => x.classList.remove("open"));
}
function syncEnhancedSelect(sel) {
  const wrap = ENHANCED_SELECTS.get(sel);
  if (!wrap) return;
  const label = wrap.querySelector(".cselect-val");
  const menu = wrap.querySelector(".cselect-menu");
  const opts = Array.from(sel.options || []);
  const active = opts.find(o => o.value === sel.value) || opts[0];
  label.textContent = active ? active.textContent : "";
  menu.innerHTML = "";
  opts.forEach(o => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "cselect-opt" + (o.value === sel.value ? " active" : "");
    item.textContent = o.textContent;
    item.disabled = !!o.disabled;
    item.onclick = (e) => {
      e.stopPropagation();
      if (o.disabled) return;
      sel.value = o.value;
      closeAllSelects();
      syncEnhancedSelect(sel);
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    };
    menu.appendChild(item);
  });
}
function enhanceSelect(sel) {
  if (!sel || ENHANCED_SELECTS.has(sel)) return;
  const wrap = document.createElement("div");
  wrap.className = "cselect";
  sel.parentNode.insertBefore(wrap, sel);
  sel.classList.add("cselect-native");
  wrap.appendChild(sel);
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "cselect-btn";
  btn.innerHTML = '<span class="cselect-val"></span><span class="cselect-arrow">▾</span>';
  const menu = document.createElement("div");
  menu.className = "cselect-menu";
  wrap.appendChild(btn);
  wrap.appendChild(menu);
  ENHANCED_SELECTS.set(sel, wrap);
  btn.onclick = (e) => {
    e.stopPropagation();
    const was = wrap.classList.contains("open");
    closeAllSelects();
    if (!was) { syncEnhancedSelect(sel); wrap.classList.add("open"); }
  };
  sel.addEventListener("change", () => syncEnhancedSelect(sel));
  new MutationObserver(() => syncEnhancedSelect(sel)).observe(sel, { childList: true, attributes: true, subtree: true });
  syncEnhancedSelect(sel);
}
document.addEventListener("click", closeAllSelects);
document.addEventListener("DOMContentLoaded", () => {
  updateThemeButtons();
  const sBtn = $("btnStyleToggle");
  if (sBtn) sBtn.onclick = () => {
    applyUiStyle(document.documentElement.dataset.ui === "clear" ? "mono" : "clear");
    if (typeof refreshThemeCharts === "function") refreshThemeCharts();
  };
  const tBtn = $("btnThemeToggle");
  if (tBtn) tBtn.onclick = () => {
    applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
    if (typeof refreshThemeCharts === "function") refreshThemeCharts();
  };
  ["dirSel", "projSel", "modelSel", "sigDs", "llmPreset", "mcpPreset"].forEach(id => enhanceSelect($(id)));
});

window.addEventListener("error", (e) => {
  const el = $("speak");
  if (el) { el.textContent = "脚本错误：" + e.message + " @" + (e.filename || "").split("/").pop() + ":" + e.lineno; el.className = "err"; }
});
window.addEventListener("unhandledrejection", (e) => {
  const el = $("speak");
  if (el) { el.textContent = "异步错误：" + (e.reason && e.reason.message || e.reason); el.className = "err"; }
});

/* 写接口要带启动时生成的令牌（后端注入在 index.html 的 meta 里）；别的网页读不到它 */
const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

/* 会话 id：使用 CSPRNG 生成，每个标签页一个，后端状态按 (session, task) 隔离 */
const SESSION = sessionStorage.getItem("gk_session") || (() => {
  const buf = new Uint8Array(16);
  crypto.getRandomValues(buf);
  const s = Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
  sessionStorage.setItem("gk_session", s);
  return s;
})();

/* 所有请求自动带上 session */
function withSession(url) {
  if (!url || url.includes("session=")) return url;
  return url + (url.includes("?") ? "&" : "?") + "session=" + encodeURIComponent(SESSION);
}
async function getJSON(url) {
  const r = await fetch(withSession(url), {cache: "no-store"});
  if (r.status === 401 && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("auth:expired", {detail: {url}}));
  }
  const txt = await r.text();
  try {
    const d = txt ? JSON.parse(txt) : {};
    if (!r.ok && !d.error) d.error = "HTTP " + r.status + " " + r.statusText;
    return d;
  } catch (e) { throw new Error("HTTP " + r.status + "：" + (txt || r.statusText).slice(0, 120)); }
}
async function postJSON(url, body) {
  const b = Object.assign({session: SESSION}, body || {});
  const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": CSRF}, body: JSON.stringify(b)});
  if (r.status === 401 && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("auth:expired", {detail: {url}}));
  }
  const txt = await r.text();
  try {
    const d = txt ? JSON.parse(txt) : {};
    if (!r.ok && !d.error) d.error = "HTTP " + r.status + " " + r.statusText;
    return d;
  } catch (e) { return {error: "HTTP " + r.status + "：" + (txt || r.statusText).slice(0, 120)}; }
}

let _speakTimer = null;
function hideSpeakToast() {
  const t = $("speakToast");
  if (t) t.classList.remove("show");
  if (_speakTimer) { clearTimeout(_speakTimer); _speakTimer = null; }
}
function speak(msg, err) {
  const el = $("speak");
  if (el) {
    el.textContent = msg;
    el.className = err ? "err" : "";
    el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");   // 每条消息都淡入一次
  }
  const dock = $("simDock");
  const visibleInDock = !!(el && dock && dock.classList.contains("open") && el.offsetParent !== null);
  const toast = $("speakToast");
  if (toast) {
    if (visibleInDock || !msg) {
      hideSpeakToast();
    } else {
      toast.textContent = msg;
      toast.className = "speak-toast show" + (err ? " err" : "");
      toast.onclick = hideSpeakToast;
      if (_speakTimer) clearTimeout(_speakTimer);
      _speakTimer = setTimeout(hideSpeakToast, err ? 6000 : 4200);
    }
  }
}
/* 按钮忙碌态：禁用 + 转圈，结束后恢复原文字 */
function busy(btn, on, label) {
  if (!btn) return;
  if (on) { btn.dataset.label = btn.textContent; btn.disabled = true; btn.innerHTML = '<span class="spin"></span>' + (label || "处理中"); }
  else { btn.disabled = false; if (btn.dataset.label) btn.textContent = btn.dataset.label; }
}

/* ============================================================
   基础设施：DOM 小工具、请求封装、CSRF、会话 id。
   所有模块共用，不含任何业务判断。
   ============================================================ */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const COLS = ["#7c6cff","#3ecf8e","#f5a524","#ff5c6c","#a394ff","#5fd4e0","#f78ac0","#ffd76a","#ffb26b","#c4a8ff"];
const isNum = (v) => typeof v === "number";
const bit = (v) => (isNum(v) ? (v >= 0.5 ? 1 : 0) : (v ? 1 : 0));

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

/* 会话 id：每个标签页一个，后端状态按 (session, task) 隔离 */
const SESSION = sessionStorage.getItem("gk_session") || (() => {
  const s = (Math.random().toString(36) + Math.random().toString(36)).replace(/[^a-z0-9]/g, "").slice(0, 16);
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
  const txt = await r.text();
  try {
    const d = txt ? JSON.parse(txt) : {};
    if (!r.ok && !d.error) d.error = "HTTP " + r.status + " " + r.statusText;
    return d;
  } catch (e) { return {error: "HTTP " + r.status + "：" + (txt || r.statusText).slice(0, 120)}; }
}

function speak(msg, err) {
  const el = $("speak"); el.textContent = msg; el.className = err ? "err" : "";
  el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");   // 每条消息都淡入一次
}
/* 按钮忙碌态：禁用 + 转圈，结束后恢复原文字 */
function busy(btn, on, label) {
  if (!btn) return;
  if (on) { btn.dataset.label = btn.textContent; btn.disabled = true; btn.innerHTML = '<span class="spin"></span>' + (label || "处理中"); }
  else { btn.disabled = false; if (btn.dataset.label) btn.textContent = btn.dataset.label; }
}

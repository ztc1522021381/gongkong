/* ============================================================
   账户区（阶段 5-G）

   核心规则（用户需求）：
     只有配了自己的 API key 或反代时才显示登录、登出、余额。
     平台默认模型（自用）不显示任何账户 UI —— 单人自用，不需要这些。

   判据来自后端 /api/auth/status 的 scope.needs_identity，
   前端不自己判断（不要用「地址是不是本机」去猜）。
   ============================================================ */

const AUTH = {scope: null, ctx: null, balance: null, required: false};

async function loadAuthStatus() {
  try {
    const r = await getJSON("/api/auth/status");
    AUTH.scope = r.scope || null;
    AUTH.required = !!r.required;
  } catch (e) {
    AUTH.scope = null;
    AUTH.required = false;
  }
  applyAuthUI();
}

function needsAccount() {
  return !!(AUTH.scope && AUTH.scope.needs_identity);
}

function applyAuthUI() {
  const box = $("acctBox");
  const mask = $("loginMask");
  if (!box) return;
  if (!needsAccount()) {
    // 平台默认模型：完全隐藏账户 UI
    box.style.display = "none";
    if (mask) mask.style.display = "none";
    return;
  }
  box.style.display = "";
  if (AUTH.ctx && !AUTH.ctx.is_anonymous) {
    $("acctUser").textContent = `${AUTH.ctx.tenant_id} / ${AUTH.ctx.user_id.slice(0, 8)}`;
    if (mask) mask.style.display = "none";
  } else {
    $("acctUser").textContent = "未登录";
    // required 模式且未登录 → 强制登录
    if (mask) mask.style.display = AUTH.required ? "" : "none";
  }
  $("acctBal").textContent = AUTH.balance == null ? "—" : AUTH.balance.toFixed(2) + " 点";
}

async function refreshMe() {
  if (!needsAccount()) return;
  try {
    const r = await getJSON("/api/auth/me");
    if (r.error) return;
    AUTH.ctx = r.context || null;
    AUTH.balance = r.balance;
    AUTH.scope = r.scope || AUTH.scope;
    applyAuthUI();
  } catch (e) { /* 拿不到就保持现状 */ }
}

async function doLogin() {
  const tenant = ($("lgTenant").value || "default").trim();
  const username = ($("lgUser").value || "").trim();
  const password = $("lgPass").value || "";
  const st = $("lgStatus");
  if (!username || !password) { st.textContent = "用户名和口令不能为空"; st.className = "err"; return; }
  busy($("lgGo"), true, "登录中");
  try {
    const r = await postJSON("/api/auth/login", {tenant, username, password});
    if (r.error) { st.textContent = r.error; st.className = "err"; return; }
    st.textContent = "登录成功"; st.className = "";
    $("lgPass").value = "";
    AUTH.ctx = r.context || null;
    await refreshMe();
    applyAuthUI();
    speak("已登录 " + tenant + " / " + username);
  } catch (e) {
    st.textContent = "登录失败：" + e.message; st.className = "err";
  } finally {
    busy($("lgGo"), false);
  }
}

async function doLogout() {
  busy($("btnLogout"), true, "登出中");
  try {
    await postJSON("/api/auth/logout", {});
    AUTH.ctx = null;
    AUTH.balance = null;
    applyAuthUI();
    speak("已登出");
  } catch (e) {
    speak("登出失败：" + e.message, true);
  } finally {
    busy($("btnLogout"), false);
  }
}

async function queryVendorBalance() {
  busy($("btnVendorBal"), true, "查询中");
  try {
    const r = await getJSON("/api/balance/vendor");
    if (r.ok) {
      const total = r.total == null ? "（接口没给总数）" : `${r.total} ${r.currency || ""}`;
      speak(`厂商余额（${r.provider}）：${total}`);
      $("acctBal").title = `平台内部额度。厂商余额：${total}`;
    } else {
      // 查不到就明确说查不了，不编数字
      speak(`${r.provider && r.provider !== "none" ? r.provider + "：" : ""}${r.reason || "查不了"}`, true);
    }
  } catch (e) {
    speak("查厂商余额失败：" + e.message, true);
  } finally {
    busy($("btnVendorBal"), false);
  }
}

function bindAuthUI() {
  const go = $("lgGo");
  if (go) go.onclick = doLogin;
  const pass = $("lgPass");
  if (pass) pass.addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });
  const out = $("btnLogout");
  if (out) out.onclick = doLogout;
  const vb = $("btnVendorBal");
  if (vb) vb.onclick = queryVendorBalance;
}

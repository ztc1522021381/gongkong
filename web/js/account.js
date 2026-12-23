/* ============================================================
   账户区（阶段 5-G）

   核心规则（用户需求）：
     只有配了自己的 API key 或反代时才显示登录、登出、余额。
     平台默认模型（自用）不显示任何账户 UI —— 单人自用，不需要这些。

   判据来自后端 /api/auth/status 的 scope.needs_identity，
   前端不自己判断（不要用「地址是不是本机」去猜）。
   ============================================================ */

const AUTH = {scope: null, ctx: null, balance: null, required: false, role: "user", canSwitchRole: false, vendorLoaded: false, vendorBusy: false};

function isAdmin() {
  return AUTH.role === "admin";
}

function applyRoleUI() {
  const admin = isAdmin();
  document.documentElement.dataset.role = admin ? "admin" : "user";
  const btn = $("roleBtn");
  if (btn) {
    btn.textContent = admin ? "管理员" : "普通用户";
    btn.classList.toggle("is-admin", admin);
    btn.classList.toggle("is-user", !admin);
    btn.classList.toggle("locked", !AUTH.canSwitchRole);
    btn.title = AUTH.canSwitchRole
      ? `当前：${admin ? "管理员" : "普通用户"}（点击切换两层权限）`
      : `当前：${admin ? "管理员" : "普通用户"}（由登录账号角色决定）`;
  }
  document.querySelectorAll('[data-admin="1"]').forEach((el) => {
    el.style.display = admin ? "" : "none";
  });
  // 普通用户不允许停留在仅管理员可见的调参页
  if (!admin && $("v-rsi") && $("v-rsi").classList.contains("active") && typeof showView === "function") {
    showView("summary");
  }
  if (typeof loadProjects === "function" && S && Array.isArray(S.projects) && S.projects.length) {
    document.querySelectorAll("#projList .del").forEach((el) => { el.style.display = admin ? "" : "none"; });
  }
  const hasSpec = !!(S && S.spec && Array.isArray(S.spec.points));
  if (typeof renderPoints === "function" && hasSpec) renderPoints();
  if (typeof renderCode === "function" && hasSpec) renderCode();
  if (typeof renderTests === "function" && hasSpec) renderTests();
}

async function toggleRole() {
  if (!AUTH.canSwitchRole) {
    speak("当前账号登录模式下，权限由账号角色决定", true);
    return;
  }
  const next = isAdmin() ? "user" : "admin";
  try {
    const r = await postJSON("/api/auth/role", {role: next});
    if (r.error) { speak(r.error, true); return; }
    AUTH.role = r.role || next;
    applyRoleUI();
    speak(`已切换为「${isAdmin() ? "管理员" : "普通用户"}」` + (isAdmin() ? "（全部功能可用）" : "（配置/保存/删除已锁定）"));
  } catch (e) {
    speak("切换角色失败：" + e.message, true);
  }
}

async function loadAuthStatus() {
  try {
    const r = await getJSON("/api/auth/status");
    AUTH.scope = r.scope || null;
    AUTH.required = !!r.required;
    AUTH.role = r.role === "admin" ? "admin" : "user";
    AUTH.canSwitchRole = r.can_switch_role === true;
  } catch (e) {
    AUTH.scope = null;
    AUTH.required = false;
    AUTH.role = "user";
    AUTH.canSwitchRole = false;
  }
  applyAuthUI();
  applyRoleUI();
}

function loginRequired() {
  return !!AUTH.required;
}

function showBilling() {
  return !!(AUTH.scope && AUTH.scope.needs_identity);
}

function needsAccount() {
  return loginRequired() || showBilling();
}

function applyAuthUI() {
  const box = $("acctBox");
  const vb = $("btnVendorBal");
  const mask = $("loginMask");
  const balEl = $("acctBal");
  if (!box) return;
  if (!needsAccount()) {
    // 非强制登录且平台默认模型：完全隐藏账户 UI 与厂商余额显示
    AUTH.vendorLoaded = false;
    box.style.display = "none";
    if (vb) { vb.style.display = "none"; vb.textContent = "厂商余额：—"; vb.className = "chip vendor-res"; }
    if (mask) mask.style.display = "none";
    return;
  }
  box.style.display = "";
  const billing = showBilling();
  const canQueryVendor = billing && !(AUTH.required && (!AUTH.ctx || AUTH.ctx.is_anonymous));
  if (vb) vb.style.display = canQueryVendor ? "" : "none";
  if (canQueryVendor && !AUTH.vendorLoaded && !AUTH.vendorBusy) {
    queryVendorBalance(true);
  }
  if (AUTH.ctx && !AUTH.ctx.is_anonymous) {
    $("acctUser").textContent = `${AUTH.ctx.tenant_id} / ${AUTH.ctx.user_id.slice(0, 8)}`;
    if (mask) mask.style.display = "none";
  } else {
    $("acctUser").textContent = "未登录";
    // 阶段 2.3：loginRequired() 仅看 AUTH.required，不依赖是否配外部模型
    if (mask) mask.style.display = loginRequired() ? "" : "none";
  }
  if (balEl) {
    balEl.style.display = billing ? "" : "none";
    balEl.textContent = AUTH.balance == null ? "—" : AUTH.balance.toFixed(2) + " 点";
  }
}

async function refreshMe() {
  if (!needsAccount()) return;
  try {
    const r = await getJSON("/api/auth/me");
    if (r.error) return;
    AUTH.ctx = r.context || null;
    AUTH.balance = r.balance;
    AUTH.scope = r.scope || AUTH.scope;
    if (AUTH.ctx && AUTH.ctx.role) {
      // 阶段 6.10：未知角色一律按普通用户显示，绝不默认映射为 admin
      AUTH.role = AUTH.ctx.role === "admin" ? "admin" : "user";
      AUTH.canSwitchRole = !AUTH.required;
    }
    applyAuthUI();
    applyRoleUI();
    if (showBilling() && !(AUTH.required && (!AUTH.ctx || AUTH.ctx.is_anonymous))) {
      queryVendorBalance(true);
    }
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
    if (AUTH.ctx && AUTH.ctx.role) AUTH.role = AUTH.ctx.role === "admin" ? "admin" : "user";
    await refreshMe();
    applyAuthUI();
    applyRoleUI();
    window.dispatchEvent(new CustomEvent("auth:login", {detail: AUTH.ctx}));
    if (typeof loadProjects === "function") { try { loadProjects(); } catch (e) {} }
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
    AUTH.role = "user";
    applyAuthUI();
    applyRoleUI();
    speak("已登出");
  } catch (e) {
    speak("登出失败：" + e.message, true);
  } finally {
    busy($("btnLogout"), false);
  }
}

async function queryVendorBalance(silent) {
  if (silent && AUTH.role !== "admin") return;
  const btn = $("btnVendorBal");
  if (AUTH.vendorBusy) return;
  AUTH.vendorBusy = true;
  if (btn) {
    if (!silent) {
      btn.textContent = "厂商余额：查询中…";
      btn.className = "chip vendor-res";
    }
    btn.disabled = true;
  }
  try {
    const r = await getJSON("/api/balance/vendor");
    AUTH.vendorLoaded = true;
    if (r.ok) {
      const total = r.total == null ? "接口未返回数额" : `${r.total} ${r.currency || ""}`.trim();
      if (btn) {
        btn.textContent = `厂商余额：${total}`;
        btn.className = "chip vendor-res ok";
        btn.title = `${r.provider || "厂商"} 真实余额：${total}（点击刷新）`;
      }
      if ($("acctBal")) $("acctBal").title = `平台内部额度。厂商余额：${total}`;
    } else {
      const msg = `${r.provider && r.provider !== "none" ? r.provider + "：" : ""}${r.reason || "查不了"}`;
      if (btn) {
        btn.textContent = `厂商余额：${msg}`;
        btn.className = "chip vendor-res bad";
        btn.title = `${msg}（点击重试）`;
      }
    }
  } catch (e) {
    const msg = e.message || "查询失败";
    if (btn) {
      btn.textContent = `厂商余额：${msg}`;
      btn.className = "chip vendor-res bad";
      btn.title = `${msg}（点击重试）`;
    }
  } finally {
    AUTH.vendorBusy = false;
    if (btn) btn.disabled = false;
  }
}

function bindAuthUI() {
  const rb = $("roleBtn");
  if (rb) rb.onclick = toggleRole;
  const go = $("lgGo");
  if (go) go.onclick = doLogin;
  const pass = $("lgPass");
  if (pass) pass.addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });
  const out = $("btnLogout");
  if (out) out.onclick = doLogout;
  const vb = $("btnVendorBal");
  if (vb) vb.onclick = () => queryVendorBalance(false);
  window.addEventListener("auth:expired", () => {
    if (!AUTH.required) return;
    AUTH.ctx = null;
    applyAuthUI();
    const st = $("lgStatus");
    if (st) { st.textContent = "登录已过期，请重新登录"; st.className = "err"; }
  });
}

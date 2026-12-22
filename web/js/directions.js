/* ============================================================
   方向切换：顶栏下拉 + 主题 + 欢迎区 + 模型下拉 + 视图过滤。
   展示字段全部来自后端 /api/directions（direction.yaml），前端不写死任何方向的样式。
   ============================================================ */
async function loadDirections() {
  try {
    const r = await getJSON("/api/directions");
    S.directions = r.directions || [];
    S.targetsByDir = r.targets || {};
    const def = r.default || "plc";
    const saved = sessionStorage.getItem("gk_direction");
    S.direction = (S.directions.find(d => d.id === saved) || S.directions.find(d => d.id === def)
      || S.directions[0] || {}).id || "plc";
  } catch (e) { S.directions = []; }
  applyDirection();
}

function applyDirection() {
  const cfg = S.directions.find(d => d.id === S.direction) || null;
  S.dirCfg = cfg;
  const sel = $("dirSel");
  if (sel) {
    sel.innerHTML = S.directions.map(d =>
      `<option value="${esc(d.id)}"${d.id === S.direction ? " selected" : ""}${d.available ? "" : " disabled"}>` +
      `${esc(d.name)}${d.available ? "" : "（建设中）"}</option>`).join("") || '<option value="">（没有方向）</option>';
  }
  if (!cfg) { $("dirBanner").style.display = "none"; return; }
  sessionStorage.setItem("gk_direction", cfg.id);
  // 主题色注入 CSS 变量 —— 组件只引用变量，不写死颜色
  const th = cfg.theme || {};
  document.documentElement.style.setProperty("--dir-primary", th.primary || "");
  document.documentElement.style.setProperty("--dir-accent", th.accent || "");
  $("dirLogo").textContent = cfg.icon || "PLC";
  $("dirLogo").title = cfg.name;
  const banner = $("dirBanner");
  banner.style.display = (cfg.welcome || cfg.disclaimer) ? "" : "none";
  $("dirWelcome").textContent = cfg.welcome || "";
  const sugs = cfg.suggestions || [];
  $("dirSugs").innerHTML = sugs.map(s => `<button data-sug="${esc(s)}">${esc(s)}</button>`).join("");
  $("dirSugs").querySelectorAll("button").forEach(b => {
    b.onclick = () => { const ta = $("heroPrompt"); if (ta) { ta.value = b.dataset.sug; ta.focus(); } };
  });
  $("dirNote").textContent = cfg.disclaimer || "";
  $("dirNote").style.display = cfg.disclaimer ? "" : "none";
  // 模型下拉：只列该方向认证清单里的模型
  const ms = $("modelSel");
  const cert = (cfg.models || {}).certified || [];
  const dflt = (cfg.models || {}).default || "";
  ms.innerHTML = cert.length
    ? cert.map(m => `<option value="${esc(m)}"${m === dflt ? " selected" : ""}>${esc(m)}</option>`).join("")
    : '<option value="">（按全局配置）</option>';
  S.model = ms.value || "";
  ms.onchange = () => { S.model = ms.value; };
  if (typeof syncEnhancedSelect === "function") { syncEnhancedSelect(sel); syncEnhancedSelect(ms); }
  // 目标平台/官方软件下拉：按方向动态切换，自动决定运行期挂载哪组 MCP
  const ts = $("targetSel");
  if (ts) {
    const tlist = (S.targetsByDir || {})[cfg.id] || [{ id: "offline", label: "仅离线仿真" }];
    const savedT = sessionStorage.getItem("gk_target_" + cfg.id) || "offline";
    const curT = tlist.find(t => t.id === savedT) ? savedT : tlist[0].id;
    ts.innerHTML = tlist.map(t => `<option value="${esc(t.id)}"${t.id === curT ? " selected" : ""}>${esc(t.label)}</option>`).join("");
    S.target = curT;
    ts.onchange = () => { S.target = ts.value; sessionStorage.setItem("gk_target_" + cfg.id, ts.value); };
    if (typeof syncEnhancedSelect === "function") syncEnhancedSelect(ts);
  }
  // 建设中方向：不能运行 Agent（若正在运行则保留停止按钮可点）
  if (!S.agentBusy) {
    $("btnAgent").disabled = !cfg.available;
    $("btnAgent").title = cfg.available ? "" : (cfg.unavailable_reason || "该方向建设中");
  }
  // 方向专有视图：不是本方向声明的视图不显示（兼容字符串数组与对象数组）
  const own = new Set((cfg.views || []).map(v => (typeof v === "string" ? v : v.id)));
  document.querySelectorAll(".navi").forEach(b => {
    const v = b.dataset.v;
    const plcOnly = ["points", "flow", "fault", "code", "dev"];
    b.style.display = (plcOnly.includes(v) && !own.has(v)) ? "none" : "";
  });
  if (typeof applyRoleUI === "function") applyRoleUI();
}

/* ============================================================
   工业智能体初级 · 前端逻辑
   数据来源：
     /api/points?task=    点表 + 步序 + 联锁规则 + 设备块 + 一键演示注入表
     /api/code?task=      当前 ST（agent 改过就是 agent 版）
     /api/replay  POST    注入表 → 完整 trace + 汇总（联锁事件 / 跳变 / 违约）
     /api/faults?task=    故障台账
     /api/stats /api/history   agent 运行统计
     /api/run?task=  SSE  agent 实时过程
   回放模型：trace 是确定性的，手动输入 = 往注入表追加 {周期: {变量: 值}}，
   从第 0 周期整体重算，指针不动。
   ============================================================ */
window.addEventListener("error", (e) => { const el = $("speak"); if (el) { el.textContent = "脚本错误：" + e.message + " @" + (e.filename || "").split("/").pop() + ":" + e.lineno; el.className = "err"; } });
window.addEventListener("unhandledrejection", (e) => { const el = $("speak"); if (el) { el.textContent = "异步错误：" + (e.reason && e.reason.message || e.reason); el.className = "err"; } });


/* ---------------- 方向：顶栏切换 + 主题 + 欢迎区 ---------------- */

/* ---------------- 小工具 ---------------- */
/* 按钮忙碌态：禁用 + 转圈，结束后恢复原文字 */
/* 写接口要带启动时生成的令牌（后端注入在 index.html 的 meta 里）；别的网页读不到它 */
/* 所有请求自动带上 session：后端状态按 (session, task) 隔离，两个人同时用不串 */

function stepName(n, fault) {
  const s = (S.spec?.steps || []).find(x => x.n === n && (!!x.branch === !!fault));
  if (s) return "S" + n + " " + s.name;
  return "S" + n;
}
function isFaultState(st) {
  const fv = S.spec?.fault_vars || {};
  return Object.keys(fv).some(k => bit(st[k]) === 1);
}
function stepIndex(n, fault) {
  return (S.spec?.steps || []).findIndex(x => x.n === n && (!!x.branch === !!fault));
}

/* ---------------- 项目列表（左栏顶部 + 顶栏下拉） ---------------- */
async function loadProjects(keep) {
  try {
    const r = await getJSON("/api/projects");
    S.projects = r.projects || [];
  } catch (e) { S.projects = []; }
  const cur = keep || S.task;
  const userProjects = S.projects.filter(p => !p.builtin);
  const demoProjects = S.projects.filter(p => p.builtin);
  const sel = $("projSel");
  const optHtml = (p) => `<option value="${esc(p.id)}"${p.id === cur ? " selected" : ""}>${esc(p.title)}${p.inferred ? " ◆" : ""}</option>`;
  const groups = [];
  if (userProjects.length) groups.push(`<optgroup label="我的项目">${userProjects.map(optHtml).join("")}</optgroup>`);
  if (demoProjects.length) groups.push(`<optgroup label="演示示例">${demoProjects.map(optHtml).join("")}</optgroup>`);
  sel.innerHTML = groups.join("") || '<option value="">（没有项目）</option>';
  const projBtnHtml = (p) => `
    <button class="proj${p.id === cur ? " on" : ""}" data-p="${esc(p.id)}" title="${esc(p.id)} · ${esc((p.files || []).join(" / "))}">
      <span class="nm">${esc(p.title)}</span>
      ${p.builtin ? '<span class="mk ex" title="内置演示示例，不可删除">演示</span>' : ""}
      ${p.inferred ? '<span class="mk inf">待确认</span>' : ""}
      ${p.builtin || !isAdmin() ? "" : `<span class="del" data-del="${esc(p.id)}" title="删除项目" role="button" tabindex="0" aria-label="删除项目 ${esc(p.title)}">×</span>`}
    </button>`;
  $("projList").innerHTML = userProjects.map(projBtnHtml).join("") || '<div class="empty" style="padding:6px 10px">还没有项目，拖一个 .st 进来，或展开下方「演示栏」</div>';
  const demoListEl = $("demoList");
  const nvDemoEl = $("nvDemo");
  if (nvDemoEl) nvDemoEl.textContent = String(demoProjects.length);
  if (demoListEl) {
    demoListEl.innerHTML = demoProjects.map(projBtnHtml).join("") || '<div class="empty" style="padding:6px 10px">暂无演示示例</div>';
  }
  const demoFoldEl = $("demoFold");
  if (demoFoldEl) demoFoldEl.hidden = demoProjects.length === 0;
  document.querySelectorAll("#projList .proj, #demoList .proj").forEach(b => { b.onclick = (e) => { if (e.target.dataset.del) return; loadTask(b.dataset.p); }; });
  document.querySelectorAll("#projList .del").forEach(b => {
    b.onclick = async (e) => {
      e.stopPropagation();
      const id = b.dataset.del;
      const p = S.projects.find(x => x.id === id);
      if (!p) { speak("删除失败：列表里已经找不到这个项目，请刷新页面", true); return; }
      if (!confirm("删除项目「" + p.title + "」？文件会从 projects/ 目录移除。")) return;
      const r = await postJSON("/api/project/delete", {id});
      if (r.error) { speak("删除失败：" + r.error, true); return; }
      speak("已删除 " + p.title);
      S.projects = r.projects || [];
      const next = S.task === p.id ? (S.projects[0] || {}).id : S.task;
      await loadProjects(next);
      if (S.task === p.id) { if (next) await loadTask(next); else location.reload(); }
    };
    b.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); b.click(); } };
  });
}
function projTitle(id) { const p = S.projects.find(x => x.id === id); return p ? p.title : id; }

/* ---------------- 导入 .st（按钮 / 文件选择 / 整窗拖拽） ---------------- */
async function importText(filename, text) {
  if (!text || !text.trim()) { speak("文件是空的", true); return; }
  speak("正在导入 " + filename + " …");
  const r = await postJSON("/api/import", {name: filename.replace(/\.[^.]+$/, ""), filename, content: text});
  if (r.error) { speak("导入被拒：" + String(r.error).split("\n")[0].slice(0, 160), true); alert("这个文件不像 ST 程序：\n" + (r.issues || [r.error]).join("\n")); return; }
  S.projects = r.projects || [];
  await loadProjects(r.id);
  speak("已导入「" + r.title + "」" + (r.inferred ? "· 点表由代码推断，待确认" : ""));
  await loadTask(r.id);
  showView("points");
}
function pickFile() { $("fileIn").value = ""; $("fileIn").click(); }
function readFiles(files) {
  const f = Array.from(files || []).find(x => /\.(st|txt|iec)$/i.test(x.name)) || (files || [])[0];
  if (!f) return;
  const rd = new FileReader();
  rd.onload = () => importText(f.name, String(rd.result || ""));
  rd.readAsText(f, "utf-8");
}

/* ---------------- 载入 ---------------- */
async function loadTask(task) {
  S.task = task;
  $("projSel").value = task;
  if (typeof syncEnhancedSelect === "function") syncEnhancedSelect($("projSel"));
  heroSync();
  document.querySelectorAll("#projList .proj").forEach(b => b.classList.toggle("on", b.dataset.p === task));
  S.spec = null; S.trace = []; S.summary = null; S.inj = {}; S.cycles = 0; S.cur = 0; S.playing = false; S.fromAgent = false;
  buildManual([]);
  renderTop();
  try {
    const [spec, code] = await Promise.all([getJSON("/api/points?task=" + encodeURIComponent(task)), getJSON("/api/code?task=" + encodeURIComponent(task))]);
    if (S.task !== task) return;   // 期间又切项目了
    S.spec = spec; S.code = code.source; S.codeSource = code.code_source; S.codeBase = code.base || ""; S.hasBackup = !!code.has_backup;
    $("infBar").style.display = "flex"; $("infTag").style.display = spec.inferred ? "" : "none";
    $("bSpecRestore").style.display = spec.has_spec_bak ? "" : "none";
    buildManual(spec.manual || []);
    renderTests();
    renderCode(); renderDev(); renderAll();
  } catch (e) { speak("加载点表失败：" + e.message, true); }
}

async function loadCode() {
  try {
    const code = await getJSON("/api/code?task=" + encodeURIComponent(S.task));
    S.code = code.source; S.codeSource = code.code_source; S.codeBase = code.base || ""; S.hasBackup = !!code.has_backup;
    renderCode();
  } catch (e) {}
}

/* ---------------- 回放（后端重算） ---------------- */
async function replay(keepCur) {
  if (!S.spec) return;
  if (S.busyReplay) return;
  S.busyReplay = true;
  renderTop();
  try {
    const r = await postJSON("/api/replay", {task: S.task, cycles: S.cycles, injections: S.inj});
    if (r.error) {
      speak("仿真失败：" + String(r.error).split("\n")[0].slice(0, 160), true);
      S.playing = false;
    } else {
      S.trace = r.trace; S.summary = r.summary; S.cycles = r.cycles; S.fromAgent = false;
      if (!keepCur) S.cur = Math.min(S.cur, S.trace.length);
      if (r.logged) loadFaultRows();
      if (S.spec) S.spec.consistency = r.summary.consistency;
    }
  } catch (e) { speak("后端没响应：" + e.message, true); S.playing = false; }
  S.busyReplay = false;
  renderAll();
}

function inject(cycle, obj) {
  S.inj[cycle] = Object.assign(S.inj[cycle] || {}, obj);
  const need = cycle + 60;
  if (need > S.cycles) S.cycles = Math.min(need, 5000);
}

/* ---------------- 控制 ---------------- */
function tick() {
  if (typeof document !== "undefined" && document.hidden) return;
  if (!S.playing || !S.trace.length) return;
  S.cur = Math.min(S.trace.length, S.cur + S.speed);
  if (S.cur >= S.trace.length) { S.playing = false; speak("回放到末尾（第 " + S.cycles + " 周期）。要看完整流程再点「⏹ 停止」后「▶ 启动」。"); }
  renderAll();
}

async function start() {
  if (!S.spec) return;
  if (S.agentBusy) { speak("Agent 正在运行，请先停止 Agent 再启动回放", true); return; }
  const seq = ++S.playSeq;
  if (!S.trace.length) {            // 第一次启动：装一键演示注入表
    const d = S.spec.demo;
    if (!d || !d.injections || !Object.keys(d.injections).length) {
      // 没有可用的演示表（导入项目且没按钮类输入）：不撒谎，直接按逐周期手动跑
      S.inj = {}; S.cycles = 200; S.cur = 0;
      speak("这个项目没有演示表：现在逐周期手动注入", true);
      await replay(true);
      if (seq !== S.playSeq || S.agentBusy) return;
      S.cur = 0; S.playing = true; renderAll(); return;
    }
    S.inj = JSON.parse(JSON.stringify(d.injections));
    S.cycles = d.cycles || 300;
    S.cur = 0;
    speak(d.auto
      ? "已装入按点表自动生成的演示注入表（启动脉冲 → 到位信号 → 结束信号），共 " + S.cycles + " 周期；它只是让流程动起来，不代表工艺正确，可随时用手动输入打断。"
      : "已装入演示流程注入表，从第 0 周期开始回放。" + S.spec.steps.length + " 步会依次走过；中途点手动输入可以打断它。");
    await replay(true);
    if (seq !== S.playSeq || S.agentBusy) return;
    S.cur = 0;
  }
  S.playing = true;
  renderAll();
}
function pause() { if (!S.trace.length || S.agentBusy) return; S.playSeq++; S.playing = !S.playing; renderAll(); }
function stop() {
  S.playSeq++;
  S.playing = false;
  if (S.agentBusy) {
    stopAgent();
    return;
  }
  S.cur = 0;
  speak("已停止 · 指针回到第 0 周期");
  renderAll();
}
function reset() {
  S.playSeq++;
  S.playing = false; S.trace = []; S.summary = null; S.inj = {}; S.cycles = 0; S.cur = 0; S.fromAgent = false;
  speak("已复位 · 点「启动」重新装入演示流程");
  renderAll();
}
function stepBy(d) {
  if (!S.trace.length || S.agentBusy) return;
  S.playSeq++;
  S.playing = false;
  S.cur = Math.max(0, Math.min(S.trace.length, S.cur + d));
  renderAll();
}

/* ---------------- 手动输入 ---------------- */
function buildManual(list) {
  const box = $("manualBox");
  box.innerHTML = "";
  if (!list.length) { box.innerHTML = '<span class="empty">载入点表后出现</span>'; return; }
  list.forEach(m => {
    const p = (S.spec?.points || []).find(x => x.tag === m.tag);
    const b = document.createElement("button");
    b.className = "plc"; b.dataset.tag = m.tag;
    b.innerHTML = esc(m.label) + ' <span style="opacity:.55">' + esc(p ? p.addr : "") + "</span>";
    b.onclick = () => manual(m);
    box.appendChild(b);
  });
}
async function manual(m) {
  if (S.agentBusy) { speak("Agent 正在运行，请先停止后再手动输入", true); return; }
  if (!S.trace.length) { speak("先点「▶ 启动」跑一遍，再在任意周期手动输入。", true); return; }
  if (S.fromAgent) { speak("这是 Agent 的仿真结果，先「复位」再「启动」才能手动输入", true); return; }
  const k = S.cur + 1;
  if (m.mode === "pulse") {
    inject(k, {[m.tag]: 1}); inject(k + (m.width || 3), {[m.tag]: 0});
    speak("第 " + k + " 周期按下「" + m.label + "」，" + (m.width || 3) + " 个周期后松开（锁存型输入，程序在下一周期看到它）。");
  } else if (m.mode === "toggle") {
    const v = bit(curState()[m.tag]) ? 0 : 1;
    inject(k, {[m.tag]: v});
    speak("第 " + k + " 周期把「" + m.label + "」置为 " + v + (v ? "（故障注入）" : "（复位）") + "。");
  } else if (m.mode === "analog") {
    const cur = curState()[m.tag];
    const v = prompt("输入 " + m.label + " 的新值（当前 " + (isNum(cur) ? cur.toFixed(2) : "—") + "）", isNum(cur) ? String(cur) : "");
    if (v == null || v === "") return;
    const f = parseFloat(v);
    if (!isFinite(f)) { speak("不是数字", true); return; }
    inject(k, {[m.tag]: f});
    speak("第 " + k + " 周期把「" + m.label + "」设为 " + f + "。");
  }
  await replay(true);
}

/* ---------------- 渲染 ---------------- */
function renderAll() {
  if (!S.spec) return;
  renderTop(); renderNav(); renderSummaryCards(); renderPoints(); renderFlow(); renderFaults(); renderWave(); renderManualHot(); renderFooter(); renderLog();
}

function renderTop() {
  const st = curState();
  const cur = S.cur > 0 ? st[S.spec.state_var] : null;
  const fault = S.cur > 0 && isFaultState(st);
  const label = cur == null ? "—" : stepName(cur, fault);
  $("pCyc").textContent = S.cur; $("pTot").textContent = S.cycles || "—"; $("pStepTxt").textContent = curStepLabel();
  const pct = S.cycles ? Math.min(100, S.cur / S.cycles * 100) : 0;
  $("pBar").style.width = pct.toFixed(1) + "%";
  $("pBar").className = fault ? "bad" : "";
  const badge = $("stBadge");
  if (S.agentBusy) { badge.className = "badge hold"; $("stText").textContent = "agent 运行中"; }
  else if (S.playing) { badge.className = fault ? "badge alarm" : "badge live"; $("stText").textContent = fault ? "故障态 · 回放中" : "仿真回放中"; }
  else if (S.cur > 0) { badge.className = fault ? "badge alarm" : "badge hold"; $("stText").textContent = fault ? "停在故障态" : "已暂停"; }
  else { badge.className = "badge"; $("stText").textContent = "待命"; }
  $("bStart").disabled = !!S.agentBusy;
  $("bReset").disabled = !!S.agentBusy;
  $("bPause").textContent = S.playing ? "⏸ 暂停" : "▶ 继续";
  $("bPause").disabled = !S.trace.length || !!S.agentBusy;
  $("bStop").disabled = !S.trace.length && !S.playing && !S.busyReplay && !S.agentBusy;
  $("bPrev").disabled = !S.trace.length || S.cur <= 0 || !!S.agentBusy;
  $("bNext").disabled = !S.trace.length || S.cur >= S.trace.length || !!S.agentBusy;
  const ab = $("btnAgent");
  if (ab) {
    if (S.agentBusy) {
      ab.textContent = "⏹ 停止 Agent";
      ab.className = "stop";
      ab.disabled = false;
    } else {
      ab.textContent = "运行 Agent";
      ab.className = "primary";
      ab.disabled = S.dirCfg ? !S.dirCfg.available : false;
    }
  }
}

function renderNav() {
  const st = curState();
  const cur = S.cur > 0 ? st[S.spec.state_var] : null;
  const fault = S.cur > 0 && isFaultState(st);
  $("nvPoints").textContent = S.spec.points.length;
  $("nvFlow").textContent = cur == null ? "—" : (fault ? "S" + cur : "S" + cur);
  $("nvFlow").style.color = fault ? "var(--warn)" : (S.cur > 0 ? "var(--accent)" : "");
  const live = liveFaults().length, kept = (S.spec.fault_rows || []).length;   // 导航角标 = 留档数，和台账页"本题共 N 条"同源
  $("nvFault").textContent = kept; $("nvFault").title = `留档 ${kept} 条 · 当前回放 ${live} 条`; $("nvFault").style.color = live ? "var(--bad)" : "";
  $("nvCode").textContent = S.codeSource === "agent" ? "agent 版" : "工程版";
  $("nvDev").textContent = (S.spec.devices || []).filter(d => d.role === "reserved").length + " 扩展位";
  $("railFoot").innerHTML = esc(S.spec.title) + "<br>" + S.spec.points.length + " 点 · " + S.spec.steps.length + " 步 · " + (S.spec.interlocks || []).length + " 条联锁";
}

function liveFaults() {
  if (!S.summary || S.cur === 0) return [];
  const out = [];
  (S.summary.interlocks || []).forEach(e => { if (e.cycle <= S.cur) out.push({cls: e.severity === "violation" ? "bad" : "warn", e}); });
  (S.summary.input_alarms || []).forEach(a => { if (a.cycle <= S.cur) out.push({cls: "warn", a}); });
  (S.summary.violations || []).forEach(v => { if ((v.cycle || 0) <= S.cur) out.push({cls: "bad", v}); });
  (S.summary.safety || []).forEach(s => { if (s.cycle <= S.cur) out.push({cls: "bad", s}); });
  return out;
}

function renderSummaryCards() {
  const c = S.spec.consistency || {ok: false, matched: 0, total: 0};
  setCard("qcConsist", c.ok ? "ok" : "bad", c.ok ? c.matched + " / " + c.total + " 与 ST 的 VAR 一致" : "缺 " + (c.missing || []).join(", "));
  const st = curState(); const cur = S.cur > 0 ? st[S.spec.state_var] : null;
  setCard("qcStep", S.cur === 0 ? "" : (isFaultState(st) ? "warn" : "ok"),
    S.cur === 0 ? "点「启动」开始" : "第 " + S.cur + " 周期 · " + stepName(cur, isFaultState(st)));
  const rows = S.spec.fault_rows || [];
  const live = liveFaults().length;
  setCard("qcFault", rows.length ? "warn" : "ok", rows.length + " 条留档" + (live ? " · 当前 " + live + " 条" : ""));
  const h = S.hist && S.hist[0];
  setCard("qcAgent", !h ? "" : (h.degraded ? "warn" : (h.ok ? "ok" : "bad")),
    !h ? "还没跑过" : (h.degraded ? "⏱ 录播（本次未验证）· " : (h.ok ? "✔ " : "✖ ")) + (h.label || "").replace(/^第 \d 题：/, "") + " · " + h.turns + " 轮 · " + h.seconds + "s");
}
function setCard(id, cls, text) {
  const el = $(id); el.className = "qcard" + (cls ? " " + cls : "");
  $(id + "S").textContent = text;
}

function renderPoints() {
  if (document.activeElement && document.activeElement.closest && document.activeElement.closest("#v-points input, #v-points select")) return;  // 正在编辑，别重绘
  const st = curState();
  const pts = S.spec.points;
  const editable = !!S.spec.inferred && isAdmin();
  const tagOf = Object.fromEntries(pts.map(p => [p.tag, p]));
  const render = (dir, box, tagEl) => {
    const list = pts.filter(p => p.dir === dir);
    if (tagEl) tagEl.textContent = list.length + " 点";
    if (!list.length) { box.innerHTML = '<div class="note">本题无' + (dir === "AI" ? "模拟量" : "") + '点位。</div>'; return; }
    box.innerHTML = list.map(p => {
      const v = st[p.tag];
      let val, led = "", hot = "";
      if (p.type === "REAL") { val = isNum(v) ? v.toFixed(p.unit === "" ? 2 : 1) : "—"; }
      else {
        const b = S.cur > 0 ? bit(v) : null; val = b == null ? "—" : b;
        if (p.alarm && b !== null && b !== bit(p.normal)) { led = "hot"; hot = "hot"; }   // 偏离正常态（含常闭点变 0）
        else if (b === 1) led = "on";
      }
      const inf = (p.inferred || editable) ? '<small style="color:var(--warn)" title="由代码推断，未人工确认">◆</small>' : "";
      const unused = p.unused ? '<span class="unusedTag" title="这个输入在代码里从未被读取，可能是死点或漏写逻辑">未使用</span>' : "";
      const rng = p.type === "REAL" && (p.inferred || editable) ? '<span class="unusedTag" style="color:var(--warn);border-color:var(--warn)" title="量程和单位是按变量名猜的，不是仪表真实量程；不参与报警判断，波形按实际轨迹刻度画">量程待核</span>' : "";
      const nm = editable ? `<input class="cn" value="${esc(p.cn)}" data-k="cn" data-tag="${esc(p.tag)}">` : esc(p.cn);
      const addr = editable ? `<input class="addr" value="${esc(p.addr)}" data-k="addr" data-tag="${esc(p.tag)}">` : esc(p.addr);
      const dirSel = editable ? `<select data-k="dir" data-tag="${esc(p.tag)}">${["DI", "DO", "AI"].map(d => `<option${d === p.dir ? " selected" : ""}>${d}</option>`).join("")}</select>` : "";
      return `<div class="pt${inf ? " inf" : ""}${p.unused ? " unused" : ""} ptedit"><span class="led ${led}"></span><span class="addr">${addr}</span>${dirSel}
        <span class="nm">${nm}<small>${esc(p.tag)}</small>${inf}${unused}${rng}</span><span class="val"><b class="${hot}">${val}${p.unit && p.type === "REAL" ? "<small>" : ""}</b></span></div>`;
    }).join("");
  };
  render("DI", $("diList"), $("diTag")); render("DO", $("doList"), $("doTag")); render("AI", $("aiList"), $("aiTag"));
  if (editable) bindPointEdit();
  const c = S.spec.consistency;
  $("consistBox").className = "consist" + (c.ok ? "" : " bad");
  $("consistBox").innerHTML = c.ok
    ? `<span>✔</span><span>${c.matched} 个点位与 ST 的 VAR 段完全对得上${c.extra_in_st.length ? "（另有 " + c.extra_in_st.length + " 个内部变量：state / 计时器等）" : ""}</span>`
    : `<span>✖</span><span>点表缺：${esc((c.missing || []).join(", "))}${c.type_mismatch.length ? " · 类型不符：" + esc(c.type_mismatch.map(m => m.tag).join(", ")) : ""}</span>`;
  const chg = (S.summary?.changes || []).filter(x => x.cycle <= S.cur);
  const body = $("chgBody");
  if (!chg.length) { body.innerHTML = '<tr><td colspan="5" class="act" style="color:var(--dim)">还没有跳变</td></tr>'; }
  else body.innerHTML = chg.slice(-40).reverse().map(x => {
    const p = tagOf[x.tag] || {cn: x.tag, dir: "—", addr: ""};
    const f = (v) => isNum(v) && !Number.isInteger(v) ? v.toFixed(2) : v;
    return `<tr><td class="mono">c${x.cycle}</td><td class="mono" style="color:var(--accent)">${esc(x.tag)}</td>
      <td class="act">${esc(p.cn)} <span style="color:var(--faint);font-size:10.5px">${esc(p.addr)}</span></td>
      <td class="mono l">${f(x.from)} → ${f(x.to)}</td><td class="act" style="color:var(--dim)">${esc(p.dir)}</td></tr>`;
  }).join("");
}

function renderFlow() {
  const st = curState(); const sv = S.spec.state_var;
  const cur = S.cur > 0 ? st[sv] : null;
  const fault = S.cur > 0 && isFaultState(st);
  const visited = new Set();
  for (let i = 0; i < S.cur; i++) { const v = S.trace[i].state[sv]; if (v != null) visited.add(Number(v)); }
  const steps = S.spec.steps;
  const main = steps.filter(s => !s.branch), ext = steps.filter(s => s.branch);
  const live = liveFaults();
  const liveBad = live.some(x => x.cls === "bad");
  const node = (s) => {
    const isCur = cur !== null && Number(cur) === s.n && (!!s.branch === fault);
    let cls = "";
    if (isCur) cls = (s.branch || liveBad) ? (liveBad ? "bad" : "alarm") : "cur";
    else if (s.branch) { if (S.cur > 0 && visited.has(s.n) && fault === false && false) cls = "done"; }
    else if (visited.has(s.n)) cls = "done";
    return `<div class="node ${cls}"><span class="sn">S${s.n}</span><span class="nn">${esc(s.name)}</span></div>`;
  };
  let html = main.map((s, i) => node(s) + (i < main.length - 1 ? '<span class="arw">›</span>' : "")).join("");
  ext.forEach(s => { html += `<span class="arw">⤵</span>` + node(s); });
  $("flow").innerHTML = html;
  $("flowTag").textContent = S.spec.title + " · " + main.length + " 步" + (ext.length ? " + " + ext.length + " 个故障态" : "");
  const label = cur === null ? "—" : stepName(cur, fault);
  $("mStep").textContent = label; $("mCyc").textContent = S.cur; $("mVisited").textContent = visited.size;
  $("mScan").textContent = S.spec.scan_ms + " ms";
  const w = $("mWarn");
  if (S.cur === 0) { w.textContent = "待启动"; w.style.color = "var(--dim)"; }
  else if (liveBad) { w.textContent = "联锁缺失：程序没按题意响应"; w.style.color = "var(--bad)"; }
  else if (fault) { w.textContent = "故障态 · 程序已按联锁停机"; w.style.color = "var(--warn)"; }
  else if (S.cur >= S.cycles) { w.textContent = "回放到末尾"; w.style.color = "var(--dim)"; }
  else if (!(S.spec.interlocks || []).length) { w.textContent = "未定义联锁 · 无规则可判"; w.style.color = "var(--dim)"; }
  else { w.textContent = "联锁正常"; w.style.color = "var(--ok)"; }

  $("stepBody").innerHTML = steps.map(s => {
    const isCur = cur !== null && Number(cur) === s.n && (!!s.branch === fault);
    const seen = visited.has(s.n);
    let stt = "待执行", color = "var(--faint)", bg = "";
    if (s.branch) { if (isCur) { stt = "当前"; color = "var(--warn)"; } else if (seen) { stt = "曾触发"; color = "var(--warn)"; } }
    else if (isCur) { stt = "当前"; color = liveBad ? "var(--bad)" : "var(--accent)"; bg = liveBad ? "var(--bad-soft)" : "var(--accent-soft)"; }
    else if (seen) { stt = "已走过"; color = "var(--ok)"; }
    else if (fault) { stt = "已中止"; color = "var(--faint)"; }
    return `<tr style="${bg ? "background:" + bg : ""}"><td class="mono" style="color:${s.branch ? "var(--warn)" : "var(--text)"}">S${s.n}</td>
      <td class="act" style="color:var(--text)">${esc(s.name)}</td><td class="act" style="color:var(--text)">${esc(s.act)}</td>
      <td class="act" style="color:var(--dim);line-height:1.5">${esc(s.cond)}</td><td class="act" style="color:${color}">${stt}</td></tr>`;
  }).join("");

  const outs = S.spec.points.filter(p => p.dir === "DO");
  $("outChips").innerHTML = outs.map(p => {
    const on = S.cur > 0 && bit(st[p.tag]) === 1;
    return `<span class="ochip ${on ? "" : "off"}">${on ? "●" : "○"} ${esc(p.addr)} ${esc(p.cn)}</span>`;
  }).join("");
  $("stepTag").textContent = label;
}

function renderFaults() {
  const box = $("faults");
  if (S.cur === 0) {
    box.innerHTML = `<div class="fcard ok"><div class="fh"><span class="chip">待启动</span></div><div class="fr">点「▶ 启动」装入演示流程；回放中用「手动输入」注入门开 / 过热 / 超温等故障，看程序怎么响应。</div>
      <div class="fa">两种结果：<i>橙色</i> = 联锁动作（程序正确停机，现场复位）；<i>红色</i> = 联锁缺失（程序没停，等 agent 改代码）。</div></div>`;
    $("faultTag").textContent = "—"; return;
  }
  const live = liveFaults();
  const last = live[live.length - 1];
  let html = "";
  if (!live.length) {
    const st = curState(); const nIl = (S.spec.interlocks || []).length;
    html = !nIl
      ? `<div class="fcard"><div class="fh"><span class="chip" style="color:var(--warn)">未定义联锁</span><span class="cyc">c${S.cur}</span></div>
      <div class="fr">这个项目还没有联锁规则，所以判不了"程序该不该停"。</div>
      <div class="fa">你要做的：到「I/O 点表」底部确认/补充「待确认联锁」（从代码抽出来的 IF 条件），或放一份 task.md 让 agent 补全。</div></div>`
      : `<div class="fcard ok"><div class="fh"><span class="chip">联锁正常</span><span class="cyc">c${S.cur}</span></div>
      <div class="fr">到第 ${S.cur} 周期为止，${nIl} 条联锁规则没有被触发，也没有断言违约。</div></div>`;
  } else if (last.s) {
    const s = last.s, act = Object.entries(s.actual || {}).map(([k, v]) => `<b>${esc(k)}</b>=${v}`).join(" 且 ");
    html = `<div class="fcard bad"><div class="fh"><span class="chip">安全违规 · 与程序响应无关</span><span class="cyc">c${s.cycle}</span></div>
      <div class="ft">c${s.cycle} 出现 ${act}</div>
      <div class="fr">「${esc(s.name)}」：${esc(s.rule)}</div>
      <div class="fa">安全规则是"整个过程里不允许出现"，出现一次就记红，不管程序之后有没有恢复。${esc(s.action || "")}</div></div>`;
  } else if (last.e && last.cls === "bad") {
    const e = last.e, f = e.fails[0] || {};
    html = `<div class="fcard bad"><div class="fh"><span class="chip">代码缺陷 · 联锁缺失</span><span class="cyc">c${e.cycle}</span></div>
      <div class="ft"><b>${esc(e.trigger.tag)}</b> = ${e.trigger.value} 后，<b>${esc(f.tag)}</b> 期望 <b>${f.expected}</b> · 实际 <b>${f.actual}</b></div>
      <div class="fr">「${esc(e.name)}」规则：${esc((S.spec.interlocks.find(r => r.name === e.name) || {}).rule)}</div>
      <div class="fa">你要做的：等 agent 在这一步补判断（或点「让 agent 做本题」）；演示急停就点「⏹ 停止」。</div></div>`;
  } else if (last.e) {
    const e = last.e;
    html = `<div class="fcard warn"><div class="fh"><span class="chip">联锁动作 · 程序正确响应</span><span class="cyc">c${e.cycle}</span></div>
      <div class="ft"><b>${esc(e.trigger.tag)}</b> ${e.trigger.op} ${e.trigger.value} → ${esc((e.points || []).filter(p => p !== e.trigger.tag).join(" / "))} 按预期动作</div>
      <div class="fr">「${esc(e.name)}」：${esc((S.spec.interlocks.find(r => r.name === e.name) || {}).rule)}</div>
      <div class="fa">你要做的：${esc(e.action)}。<i>这是设备故障演示，不是代码错。</i></div></div>`;
  } else if (last.a) {
    const a = last.a;
    html = `<div class="fcard warn"><div class="fh"><span class="chip">输入告警 · 联锁动作</span><span class="cyc">c${a.cycle}</span></div>
      <div class="ft"><b>${esc(a.tag)}</b> <span class="addr">${esc(a.addr)}</span> ${esc(a.cn)} = ${a.value}</div>
      <div class="fr">${esc(a.alarm)}</div><div class="fa">你要做的：${esc(a.action)}</div></div>`;
  } else if (last.v) {
    const v = last.v;
    html = `<div class="fcard bad"><div class="fh"><span class="chip">断言违约 · 代码缺陷</span><span class="cyc">c${v.cycle}</span></div>
      <div class="ft"><b>${esc(v.var)}</b> 期望 <b>${v.expected}</b> · 实际 <b>${v.actual}</b></div>
      <div class="fa">这是 agent 自己写的 expect 没过，它会接着改。</div></div>`;
  }
  const older = live.slice(0, -1).slice(-2).reverse();
  older.forEach(x => {
    if (x.s) html += `<div class="fcard bad old"><div class="fh"><span class="chip">安全违规</span><span class="cyc">c${x.s.cycle}</span></div><div class="fr">${esc(x.s.name)}</div></div>`;
    else if (x.e) html += `<div class="fcard ${x.cls} old"><div class="fh"><span class="chip">${x.cls === "bad" ? "联锁缺失" : "联锁动作"}</span><span class="cyc">c${x.e.cycle}</span></div><div class="fr">${esc(x.e.name)}</div></div>`;
    else if (x.a) html += `<div class="fcard warn old"><div class="fh"><span class="chip">输入告警</span><span class="cyc">c${x.a.cycle}</span></div><div class="fr"><b>${esc(x.a.tag)}</b> ${esc(x.a.cn)} = ${x.a.value}</div></div>`;
  });
  box.innerHTML = html;
  $("faultTag").textContent = `到 c${S.cur} 为止 ${live.length} 条 · 留档 ${(S.spec.fault_rows || []).length} 条`;
}

/* ---------- 波形 ---------- */
function waveSignals() {
  const pts = S.spec.points;
  const outs = pts.filter(p => p.dir === "DO");
  // DI 只画有看头的：告警类（过热/过载/安全门/急停）优先，再加启停按钮
  const ins = pts.filter(p => p.dir === "DI" && (p.alarm || p.tag === "StartBtn" || p.tag === "StopBtn")).slice(0, 4);
  const ais = pts.filter(p => p.dir === "AI");
  return [...ins, ...outs, ...ais].slice(0, 13);
}
function renderWave() {
  const box = $("wave");
  if (!S.trace.length || S.cur === 0) { box.innerHTML = '<div class="empty">点「启动」后画时序</div>'; $("waveTag").textContent = "—"; return; }
  const sigs = waveSignals();
  const n = S.cur, trace = S.trace;
  const rowH = sigs.length > 11 ? 21 : 26, padL = 96, padR = 16, padT = 22, W = 860, H0 = padT + sigs.length * rowH + 26;
  const c1 = Math.max(S.cycles, n);
  const x = (c) => padL + (c / c1) * (W - padL - padR);
  const out = [`<svg viewBox="0 0 ${W} ${H0}" xmlns="http://www.w3.org/2000/svg">`];
  for (let i = 0; i <= 5; i++) {
    const gx = padL + i * (W - padL - padR) / 5;
    out.push(`<line x1="${gx}" y1="${padT}" x2="${gx}" y2="${H0 - 22}" stroke="var(--line)"/>`);
    out.push(`<text x="${gx}" y="${H0 - 6}" fill="var(--faint)" font-size="10" text-anchor="middle">c${Math.round(c1 * i / 5)}</text>`);
  }
  // 步序带
  const sv = S.spec.state_var; let prevS = null;
  for (let i = 0; i < n; i++) {
    const s = trace[i].state[sv];
    if (s !== prevS) {
      if (prevS !== null) out.push(`<line x1="${x(i + 1)}" y1="${padT - 14}" x2="${x(i + 1)}" y2="${H0 - 22}" stroke="var(--line2)" stroke-dasharray="2 4"/>`);
      out.push(`<text x="${x(i + 1) + 3}" y="${padT - 8}" fill="var(--dim)" font-size="9.5">S${s}</text>`);
      prevS = s;
    }
  }
  sigs.forEach((p, i) => {
    const yT = padT + i * rowH + 6, yB = padT + i * rowH + rowH - 8, col = COLS[i % COLS.length];
    out.push(`<text x="${padL - 8}" y="${padT + i * rowH + rowH / 2 + 4}" fill="${col}" font-size="10.5" text-anchor="end">${esc(p.cn)}</text>`);
    if (p.type === "REAL") {
      // 量程是推断的（Temp 0–600 对 85°C 工况会把曲线压扁）：按实际轨迹自适应刻度，并把量程标出来提醒核对
      const vals = trace.slice(0, n).map(t => t.state[p.tag]).filter(isNum);
      let lo = p.min ?? 0, hi = p.max ?? 1, auto = false;
      if (vals.length) { const vmin = Math.min(...vals), vmax = Math.max(...vals); if (vmax < hi * 0.5 && vmax > vmin) { lo = Math.floor(vmin - (vmax - vmin) * 0.2); hi = Math.ceil(vmax + (vmax - vmin) * 0.2); auto = true; } }
      if (!(hi > lo)) hi = lo + 1;
      const yv = (v) => yB - Math.max(0, Math.min(1, (v - lo) / (hi - lo))) * (yB - yT);
      const pts = [];
      for (let c = 0; c < n; c++) { const v = trace[c].state[p.tag]; if (isNum(v)) pts.push(`${x(c + 1)},${yv(v).toFixed(1)}`); }
      out.push(`<line x1="${padL}" y1="${yB}" x2="${W - padR}" y2="${yB}" stroke="var(--line)"/>`);
      out.push(`<polyline points="${pts.join(" ")}" fill="none" stroke="${col}" stroke-width="1.6"/>`);
      const last = trace[n - 1].state[p.tag];
      out.push(`<text x="${padL + 2}" y="${yT + 2}" fill="var(--warn)" font-size="9">${auto ? `按轨迹刻度 ${lo}–${hi}（点表量程 ${p.min ?? 0}–${p.max ?? 0} 为推断，请按仪表量程核对）` : ""}</text>`);
      out.push(`<text x="${W - padR - 2}" y="${yT + 2}" fill="${col}" font-size="10" text-anchor="end">${isNum(last) ? last.toFixed(p.unit === "" ? 2 : 1) : ""}${esc(p.unit || "")}</text>`);
    } else {
      let prev = null; const pts = [];
      for (let c = 0; c < n; c++) {
        const b = bit(trace[c].state[p.tag]), px = x(c + 1), py = b ? yT : yB;
        if (prev === null) { pts.push(`${px},${py}`); prev = b; }
        else if (prev !== b) { pts.push(`${px},${prev ? yT : yB}`, `${px},${py}`); prev = b; }
      }
      pts.push(`${x(n)},${prev ? yT : yB}`);
      out.push(`<polyline points="${pts.join(" ")}" fill="none" stroke="${col}" stroke-width="1.7"/>`);
    }
  });
  (S.summary.interlocks || []).forEach(e => { if (e.cycle <= n) {
    const px = x(e.cycle);
    out.push(`<line x1="${px}" y1="${padT}" x2="${px}" y2="${H0 - 22}" stroke="${e.severity === "violation" ? "var(--bad)" : "var(--warn)"}" stroke-dasharray="3 3" opacity=".9"/>`);
    out.push(`<text x="${px + 4}" y="${H0 - 24}" fill="${e.severity === "violation" ? "var(--bad)" : "var(--warn)"}" font-size="9.5">${esc(e.name)}</text>`);
  }});
  out.push(`<line x1="${x(n)}" y1="${padT}" x2="${x(n)}" y2="${H0 - 22}" stroke="var(--accent)" stroke-dasharray="4 4" opacity=".7"/>`);
  out.push("</svg>");
  box.innerHTML = out.join("");
  $("waveTag").textContent = `c${n} / ${S.cycles} · ${sigs.length} 个信号 · 到当前周期为止`;
}

/* ---------- 代码 ---------- */
/* hl() 已搬进 js/renderers.js（code 渲染器也要用） */
function renderCode() {
  $("code").innerHTML = hl(S.code || "（没有代码）");
  const cand = S.codeSource === "agent";
  let diff = "";
  if (cand && S.codeBase) {
    const a = S.codeBase.split("\n").map(s => s.trim()).filter(Boolean), b = (S.code || "").split("\n").map(s => s.trim()).filter(Boolean);
    const sa = new Set(a), sb = new Set(b);
    const add = b.filter(x => !sa.has(x)).length, del = a.filter(x => !sb.has(x)).length;
    diff = ` · 较工程版 +${add} / −${del} 行`;
  }
  $("codeTag").textContent = (cand ? "agent 候选版（agent.st，未接受）· 回放用的就是它" : "projects/ 工程版 main.st") + diff + " · " + (S.code || "").length + " 字符";
  $("bUseProject").style.display = cand ? "" : "none";
  $("bAccept").style.display = (cand && isAdmin()) ? "" : "none";
  $("bRollback").style.display = (cand && isAdmin()) ? "" : "none";
  $("bRestore").style.display = (!cand && S.hasBackup && isAdmin()) ? "" : "none";
}
/* 接受 / 回滚候选版，恢复备份 */
async function codeAction(act, btn) {
  if (btn) busy(btn, true, "处理中");
  try {
    let body = {task: S.task};
    if (act === "accept") {
      // 闸门：只读服务端留档的验收包（请求体里传的不算，可伪造）
      const pkg = S.acceptance || (await getJSON("/api/acceptance?task=" + encodeURIComponent(S.task))).package;
      const v = pkg ? pkg.verdict : null;
      if (v !== "pass") {
        const why = v ? (VCN[v] || v) : "无验收记录";
        if (!confirm("候选版未验收（最近一次验收结论：" + why + "）。\n\n"
          + "接受只会把 agent.st 写入 main.st，不会把未判定改成通过。\n"
          + "建议先看 Agent 页的验收包。\n\n仍要强制接受并写入审计吗？")) { return; }
        body.force = true;
      }
    }
    const r = await postJSON("/api/code/" + act, body);
    if (r.error) { speak(r.error, true); return; }
    speak(act === "accept" ? "已接受：agent.st → main.st（旧版在 main.st.bak）" + (r.forced ? " · 已记录强制接受审计" : "") : act === "rollback" ? "已回滚：删掉候选版，main.st 未动" : "已用 main.st.bak 恢复上一版");
    await loadCode(); if (S.trace.length) await replay(true);
  } finally { if (btn) busy(btn, false); }
}

/* ---------- 设备块图 ---------- */
function renderDev() {
  const devs = S.spec.devices || [];
  const addr = Object.fromEntries(S.spec.points.map(p => [p.addr, p.tag]));
  const ctl = devs.find(d => d.role === "controller") || {name: "PLC", sub: ""};
  const ins = devs.filter(d => d.role === "input"), outs = devs.filter(d => d.role === "output"), ext = devs.filter(d => d.role === "reserved");
  const blk = (d, cls, ports) => `<div class="blk ${cls}">${esc(d.name)}${ports ? "<br>" + ports : ""}<em>${esc(d.sub || "")}</em></div>`;
  const cur = curState();
  const portHtml = (d) => Object.entries(d.ports || {}).map(([k, a]) => {
    const tag = addr[a]; const p = S.spec.points.find(x => x.tag === tag);
    const v = p && S.cur > 0 ? (p.type === "REAL" ? Number(cur[p.tag]).toFixed(1) : bit(cur[p.tag])) : "—";
    return `<span style="color:var(--accent);font-family:var(--mono);font-size:10.5px">${esc(k)} ${esc(a)}${tag ? " " + esc(tag) : ""}</span><span style="color:var(--faint)">=${v}</span>`;
  }).join("<br>");
  $("devMain").innerHTML = blk(ins[0] || {name: "输入", sub: ""}, "", portHtml(ins[0] || {}))
    + `<span class="wire">${ins.map(d => d.sub).join(" / ").includes("AI") ? "DI / AI →" : "DI →"}</span>`
    + blk(ctl, "plc", "") + `<span class="wire">DO →</span>` + blk(outs[0] || {name: "输出", sub: ""}, "", portHtml(outs[0] || {}));
  $("devExt").innerHTML = ext.map(d => blk(d, "ghost", Object.entries(d.ports || {}).map(([k, a]) => `${esc(k)}→${esc(a)}`).join(" · "))).join("");
  const TYPE = {vfd: "Modbus RTU / 硬接线", softstarter: "硬接线 + 状态字", mcu: "串口 / 以太网 / Modbus TCP", instrument: "4–20 mA"};
  $("devBody").innerHTML = ext.map(d => {
    const ports = Object.entries(d.ports || {}).map(([k, a]) => `${k}→${a}${addr[a] ? " " + addr[a] : ""}`).join("，");
    const step = {vfd: "块图已占位，通信未接；点位已在点表", softstarter: "块图已占位，旁路反馈点已留", mcu: "块图已占位，采样通道已留"}[d.type] || "占位";
    return `<tr><td style="text-align:left;color:var(--text)">${esc(d.name)}</td><td class="act">${esc(TYPE[d.type] || "—")}</td><td class="mono" style="text-align:left">${esc(ports)}</td><td class="act">${esc(step)}</td><td><span class="res bad">预留</span></td></tr>`;
  }).join("") || '<tr><td colspan="5" class="empty">没有扩展位</td></tr>';
  const first = ext[0];
  $("devSchema").textContent = first ? `// projects/${S.task}/spec.json → devices[]  一个块一条，端口映射到点表的地址
{
  "id": "${esc(first.id)}", "type": "${esc(first.type)}", "name": "${esc(first.name)}",
  "sub": "${esc(first.sub)}", "role": "reserved",
  "ports": ${JSON.stringify(first.ports || {})}
}
// role: controller / input / output / reserved  — 改成 "output" 就进仿真` : "";
  $("devTag").textContent = S.spec.title + " · " + (devs.length - ext.length) + " 实 + " + ext.length + " 预留";
}

/* ---------- 故障台账 ---------- */
const KIND = {interlock_violation: ["联锁缺失", "bad"], sim_violation: ["断言违约", "bad"], safety_violation: ["安全违规", "bad"], input_alarm: ["联锁动作", "warn"], validate_fail: ["语法/类型", "bad"]};
/* ---------- 阶段 C：用例执行 / 覆盖率 / 安全规则 ---------- */
const TRES = {pass: ["通过 · 有效", "pass"], fail: ["失败", "fail"], weak: ["通过 · 无判别力", "weak"], noscn: ["场景未建立", "invalid"], invalid: ["不可执行", "invalid"], error: ["跑不起来", "error"]};
function renderTests() {
  if (!S.spec) return;
  const rec = S.spec.test_results, tests = S.spec.tests || [];
  const body = $("testBody");
  const byKey = {}; (rec?.results || []).forEach((r, i) => { byKey[r.key || "add:" + i] = r; });
  if (!tests.length && !rec) { body.innerHTML = '<tr><td colspan="3" class="empty">还没有用例</td></tr>'; }
  else body.innerHTML = tests.map((t, i) => {
    const r = byKey["add:" + i] || (rec?.results || [])[i];
    const res = !r ? '<span style="color:var(--faint)">未跑</span>' : `<span class="tres ${TRES[r.verdict]?.[1] || ""}">${TRES[r.verdict]?.[0] || r.verdict}</span>`;
    return `<tr><td style="text-align:left;color:var(--text)">${esc(t.name || "用例" + (i + 1))}</td><td>${res}</td><td style="text-align:left;font-size:11.5px">${esc(r?.detail || "")}</td></tr>`;
  }).join("");
  const c = rec?.coverage;
  const stale = rec && (rec.spec_hash && S.spec.spec_hash && rec.spec_hash !== S.spec.spec_hash ? "spec" : (rec.code_hash && S.spec.code_hash && rec.code_hash !== S.spec.code_hash ? "code" : ""));
  $("covTag").textContent = !rec ? "还没跑" : `${rec.at.slice(5)} · 有效 ${c.pass} · 失败 ${c.fail}${c.weak ? " · 无判别力 " + c.weak : ""}${c.noscn ? " · 场景未建立 " + c.noscn : ""}${c.invalid ? " · 不可执行 " + c.invalid : ""} / 共 ${c.total}${rec.code_source === "agent" ? " · agent 版" : ""}${stale ? " · 结果可能过期" : ""}`;
  $("covTag").title = stale === "spec" ? "点表/联锁/安全规则/用例在跑完后改过，请重新执行" : stale === "code" ? "代码在跑完后改过，请重新执行" : "";
  $("covTag").style.color = rec && (c.fail || c.safety.violated) ? "var(--bad)" : (stale ? "var(--warn)" : "");
  const bar = (label, hit, total, missed) => `<div style="display:flex;gap:8px;align-items:center"><span style="width:78px;color:var(--dim)">${label}</span><span style="flex:1;height:8px;background:var(--s2);border-radius:4px;overflow:hidden"><i style="display:block;height:100%;width:${total ? Math.round(hit / total * 100) : 0}%;background:${hit === total ? "var(--ok)" : "var(--warn)"}"></i></span><span class="mono">${hit}/${total}</span></div>` +
    (missed?.length ? `<div style="color:var(--warn);font-size:11px;margin:2px 0 6px 86px">没覆盖：${esc(missed.map(x => typeof x === "number" ? "S" + x : x).join("、"))}</div>` : "<div style='height:6px'></div>");
  $("covBox").innerHTML = !rec ? '<div class="empty">还没有执行</div>' :
    bar("联锁覆盖", c.interlocks.hit, c.interlocks.total, c.interlocks.missed) +
    (c.interlocks.invalid?.length ? `<div style="color:var(--dim);font-size:11px;margin:-4px 0 6px 86px">无效规则不计入：${esc(c.interlocks.invalid.join("、"))}（没有期望值）</div>` : "") +
    bar("步序覆盖", c.steps.hit, c.steps.total, c.steps.missed) +
    `<div style="display:flex;gap:8px;align-items:center"><span style="width:78px;color:var(--dim)">安全规则</span><span style="color:${c.safety.violated ? "var(--bad)" : "var(--ok)"}">${c.safety.total ? (c.safety.violated ? c.safety.violated + " 条用例撞出违规" : c.safety.total + " 条，无用例撞出违规") : "未定义"}</span></div>` +
    `<div style="display:flex;gap:8px;align-items:center"><span style="width:78px;color:var(--dim)">变异得分</span><span style="color:${c.mutants && c.killed / c.mutants < 0.5 ? "var(--warn)" : "var(--ok)"}">${c.mutants ? c.killed + "/" + c.mutants + " 个变异被用例抓住" : "—"}</span></div>` +
    `<div style="color:var(--dim);font-size:11px;margin-top:8px">跑的代码：${rec.code_source === "agent" ? "agent 候选版 agent.st" : "工程版 main.st"} · 版本号 ${esc(rec.code_hash || "")}${stale ? ' <span style="color:var(--warn)">（' + (stale === "spec" ? "点表/规则/用例" : "代码") + '已改，结果可能过期）</span>' : ""}</div>`;
  // 安全规则列表 + 添加（仅管理员可增删改）
  const sf = S.spec.safety || [];
  const admin = isAdmin();
  $("safetyBox").innerHTML = (sf.length ? sf.map((r, i) => `<div class="ilrow"><input class="ru" value="${esc(r.name || "")}" data-sf="name" data-i="${i}" style="flex:1" placeholder="规则名" ${admin ? "" : "disabled"}><input class="ru" value="${esc(r.rule || "")}" data-sf="rule" data-i="${i}" style="flex:2.2" placeholder="FillValve=1 AND DrainValve=1 或 DrainValve=1 when state=0" ${admin ? "" : "disabled"}>${admin ? `<button class="ghost" data-sfdel="${i}" style="padding:2px 8px;font-size:11px">删</button>` : ""}</div>`).join("") : '<div class="empty" style="padding:4px 0">还没有安全规则。和联锁不同：联锁看"程序有没有响应"，安全规则是"整个过程里绝不允许出现"——例如进水阀与排水阀同时开、待机时仍有输出。</div>') +
    (admin ? `<div class="ilrow"><input id="sfNewName" class="ru" style="flex:1" placeholder="规则名"><input id="sfNewRule" class="ru" style="flex:2.2" placeholder="FillValve=1 AND DrainValve=1"><button class="ghost" id="sfAdd" style="padding:2px 8px;font-size:11px">＋ 添加</button></div>` : "");
  if (admin) {
    $("safetyBox").querySelectorAll("[data-sf]").forEach(inp => { inp.onchange = () => { sf[+inp.dataset.i][inp.dataset.sf] = inp.value.trim(); S.spec.safety = sf; }; });
    $("safetyBox").querySelectorAll("[data-sfdel]").forEach(b => { b.onclick = () => { sf.splice(+b.dataset.sfdel, 1); S.spec.safety = sf; renderTests(); }; });
    $("sfAdd").onclick = () => { const n = $("sfNewName").value.trim(), r = $("sfNewRule").value.trim(); if (!r) { speak("规则不能为空", true); return; } (S.spec.safety = S.spec.safety || []).push({name: n || r, rule: r, action: "立即排查"}); renderTests(); speak("已加规则，点「保存安全规则」才写入 spec.json"); };
  }
}
$("bRunTests").onclick = async () => {
  if (!S.spec) return;
  const btn = $("bRunTests"); busy(btn, true, "执行中"); $("covTag").textContent = "执行中…";
  try {
    const r = await postJSON("/api/tests/run", {id: S.task});
    if (r.error) { $("covTag").textContent = "失败：" + r.error; return; }
    S.spec.test_results = (await getJSON("/api/points?task=" + encodeURIComponent(S.task))).test_results;   // 以服务端留档为准（含 code_hash）
    renderTests();
    const c = r.coverage;
    speak(`用例执行完：共 ${c.total} 条 · ${c.pass} 条有效 · ${c.fail} 条失败${c.weak ? " · " + c.weak + " 条无判别力" : ""}${c.noscn ? " · " + c.noscn + " 条场景未建立（用例要改，不算程序错）" : ""}${c.invalid ? " · " + c.invalid + " 条不可执行" : ""}；联锁覆盖 ${c.interlocks.hit}/${c.interlocks.total}${c.mutants ? "；变异抓住 " + c.killed + "/" + c.mutants : ""}` + (c.safety.violated ? `，${c.safety.violated} 条用例撞出安全违规` : ""), c.fail || c.safety.violated);
  } catch (e) { $("covTag").textContent = "失败：" + e.message; }
  finally { busy(btn, false); }
};
async function loadFaultRows() {
  try {
    const r = await getJSON("/api/faults?task=" + S.task + "&limit=100");
    if (S.spec) { S.spec.fault_rows = r.rows; renderLog(); renderNav(); renderSummaryCards(); }
  } catch (e) {}
}
function renderLog() {
  const rows = S.spec.fault_rows || [];
  const body = $("logBody");
  if (!rows.length) { body.innerHTML = '<tr><td colspan="6" class="empty">台账为空</td></tr>'; }
  else body.innerHTML = rows.map(r => {
    const k = KIND[r.kind] || [r.kind, "warn"];
    return `<tr><td class="mono">${esc((r.at || "").slice(5, 16))}</td>
      <td><span class="res ${k[1]}">${esc(k[0])}</span></td>
      <td class="mono" style="text-align:left;color:var(--text)">${esc(r.name)}${r.source ? ' <span style="color:var(--faint)">' + (r.source === "agent" ? "agent" : "回放") + "</span>" : ""}</td>
      <td class="mono" style="text-align:right">c${esc(r.cycle)}</td>
      <td class="act" style="color:var(--text)">${esc(r.detail)}</td><td class="act">${esc(r.action)}</td></tr>`;
  }).join("");
  const cnt = {};
  rows.forEach(r => { const k = (KIND[r.kind] || [r.kind])[0]; cnt[k] = (cnt[k] || 0) + 1; });
  const entries = Object.entries(cnt);
  const max = Math.max(1, ...entries.map(e => e[1]));
  $("kindBox").innerHTML = entries.length ? entries.map(([k, v]) => `<div class="lat"><span class="nm">${esc(k)}</span><span class="bx"><i style="width:${Math.round(v / max * 100)}%;${/缺失|违约|语法/.test(k) ? "background:var(--bad)" : /动作/.test(k) ? "background:var(--warn)" : ""}"></i></span><span class="ms">${v} 条</span></div>`).join("") : '<div class="empty">暂无</div>';
  $("kindTag").textContent = "本题共 " + rows.length + " 条";
}

/* ---------- Agent 过程 ---------- */
const VCLS = {pass: "ok", fail: "bad", undetermined: "warn"};
function renderAcceptance(pkg) {
  const tag = $("accTag"), body = $("accBody"), banner = $("accBanner");
  if (!pkg) {
    tag.textContent = "无验收记录"; tag.style.color = "var(--dim)";
    $("accRun").textContent = "";
    banner.innerHTML = "";
    body.innerHTML = '<div class="empty">跑一次 Agent 后这里会出现验收包。接受候选版前必须看它。</div>';
    return;
  }
  const v = pkg.verdict;
  tag.textContent = VCN[v] || v;
  tag.style.color = v === "pass" ? "var(--ok)" : v === "fail" ? "var(--bad)" : "var(--warn)";
  $("accRun").textContent = pkg.run_id || "";
  const a = pkg.artifacts || {};
  const reasons = (pkg.verdict_reason || []).slice(0, 8);
  let h = "";
  if (a.compiler_lfs_pointer) {
    h += `<div class="rd-verdict bad" style="font-size:12.5px">
      <b>编译器缺失，本次不得验收</b>：bin/plc.exe 是 Git LFS 指针（oid=${esc(a.compiler_pointer_oid || "")}，声明大小 ${esc(a.compiler_declared_size || "")}），不是真实文件。</div>`;
  }
  h += `<div class="rd-verdict ${v === "pass" ? "ok" : (v === "fail" ? "bad" : "warn")}" style="font-size:12.5px">
    <b>结论：${esc(VCN[v] || v)}</b>` + (reasons.length ? `<div style="margin-top:4px;color:var(--dim)">原因：${reasons.map(esc).join("；")}</div>` : "") + `</div>`;
  const rs = pkg.rules_summary || {};
  h += `<div style="display:flex;gap:14px;flex-wrap:wrap;font-size:12px;margin-bottom:8px">
    <span>规则共 <b class="mono">${rs.rules_total ?? 0}</b></span>
    <span style="color:var(--ok)">已执行且通过 <b class="mono">${rs.rules_passed ?? 0}</b></span>
    <span style="color:var(--bad)">已执行但失败 <b class="mono">${rs.rules_failed ?? 0}</b></span>
    <span style="color:var(--bad)">无法解析 <b class="mono">${rs.rules_unparseable ?? 0}</b></span>
    <span style="color:var(--warn)">未覆盖 <b class="mono">${rs.rules_uncovered ?? 0}</b></span>
    ${rs.rules_legacy ? `<span style="color:var(--dim)">旧散文口径 <b class="mono">${rs.rules_legacy}</b></span>` : ""}
  </div>`;
  h += `<table class="dt" style="margin-bottom:8px"><thead><tr><th style="text-align:left">规则</th><th style="width:150px">规则态</th><th style="width:110px">触发周期</th><th style="text-align:left">说明</th></tr></thead><tbody>` +
    (pkg.rules || []).map(r => {
      const k = RCN[r.state] || [r.state, "warn"];
      return `<tr><td style="text-align:left;color:var(--text)">${esc(r.name)}<span style="color:var(--faint)"> · ${esc(r.kind)}</span></td>
        <td><span class="res ${k[1]}">${esc(k[0])}</span></td>
        <td class="mono">${esc((r.trigger_seen_cycles || []).slice(0, 4).join(",")) || "—"}</td>
        <td style="text-align:left;font-size:11.5px;color:var(--dim)">${esc(r.parse_error || r.note || (r.fails || []).map(f => `${f.tag} 期望 ${f.expected} 实际 ${f.actual}`).join("；") || "—")}</td></tr>`;
    }).join("") + `</tbody></table>`;
  const sc = pkg.scenes || {}, mu = pkg.mutants || {};
  h += `<div style="display:flex;gap:16px;flex-wrap:wrap;font-size:12px;margin-bottom:8px">
    <span>场景用例：<b style="color:${sc.ran ? "var(--ok)" : "var(--warn)"}">${sc.ran ? "已执行" : "未执行（" + esc(sc.reason || "无") + "）"}</b></span>
    <span>变异：<b class="mono">${mu.killed ?? 0}/${mu.tried ?? 0}</b> 被抓住</span>
    <span>校验：<b>${(pkg.validate || {}).ok === true ? "通过" : (pkg.validate || {}).ok === false ? "失败" : "未跑"}</b></span>
    <span>点表一致：<b>${(pkg.consistency || {}).ok ? "一致" : "不一致"}</b></span>
  </div>`;
  h += `<div style="font-size:11.5px;color:var(--dim);line-height:1.7">
    规格 sha256：<span class="mono">${esc((a.spec_sha256 || "").slice(0, 16))}</span> ·
    代码（${esc(a.code_role || "")}）sha256：<span class="mono">${esc((a.code_sha256 || "").slice(0, 16))}</span> ·
    编译器：${a.compiler_sha256 ? `<span class="mono">${esc(a.compiler_sha256.slice(0, 16))}</span>` : `<b style="color:var(--bad)">${esc(a.compiler_reason || "缺失")}</b>`} ·
    时间基：<span class="mono">${esc(a.time_base || "")} @ ${esc(a.scan_ms ?? "")}ms</span>（${esc(a.wall_clock_note || "")}）
  </div>`;
  h += `<div style="margin-top:8px;font-size:12px;color:var(--warn)">接受只会把 agent.st 写入 main.st，<b>不会把未判定改成通过</b>。</div>`;
  banner.innerHTML = h;
  body.innerHTML = "";
}
async function loadAcceptance() {
  try {
    const r = await getJSON("/api/acceptance?task=" + encodeURIComponent(S.task));
    S.acceptance = r.package || null;
    renderAcceptance(S.acceptance);
  } catch (e) { S.acceptance = null; }
}
function addStep(cls, ico, name, meta, onLoad) {
  const div = document.createElement("div");
  div.className = "step " + cls;
  div.innerHTML = `<span class="ico">${ico}</span><span class="name"></span><span class="meta"></span>`;
  div.querySelector(".name").textContent = name;
  div.querySelector(".meta").textContent = meta || "";
  if (onLoad) { const a = document.createElement("span"); a.className = "lnk"; a.textContent = "▸ 载入回放看波形"; a.onclick = onLoad; div.appendChild(a); }
  $("timeline").appendChild(div);
  const box = $("timeline"); box.scrollTop = box.scrollHeight;
}
function renderAgentFaults(f) {
  const set = (cell, num, val) => { $(num).textContent = val; $(cell).className = "fcell " + (val === 0 ? "cool" : val >= 3 ? "hot" : "warm"); };
  set("fcSyntax", "nSyntax", f.validate_fail || 0); set("fcSim", "nSim", f.sim_violations || 0);
  set("fcBlock", "nBlock", f.blocked || 0); set("fcTool", "nTool", f.tool_errors || 0);
  const list = f.detail || [];
  $("faultList").innerHTML = list.length ? list.slice(-6).map(d => `<div class="step bad" style="padding:3px 0"><span class="ico">!</span><span class="name" style="color:var(--warn)">${esc(d.kind)}</span><span class="meta" title="${esc(d.detail)}">${esc(d.detail)}</span></div>`).join("") : '<div class="empty">本次运行无故障</div>';
  if (f.tool_avg_ms) {
    const entries = Object.entries(f.tool_avg_ms).sort((a, b) => b[1] - a[1]).slice(0, 6);
    const max = Math.max(...entries.map(e => e[1]), 1);
    $("agentLat").innerHTML = entries.map(([k, v]) => `<div class="lat"><span class="nm">${esc(k)}</span><span class="bx"><i style="width:${Math.round(v / max * 100)}%"></i></span><span class="ms">${v >= 1000 ? (v / 1000).toFixed(1) + "s" : v + "ms"}</span></div>`).join("");
  }
}
function expandTrace(trace) {
  const out = []; let st = null, c = 0;
  for (const t of trace) {
    while (c < t.cycle - 1) { c++; out.push({cycle: c, state: st || t.state}); }
    c = t.cycle; st = t.state; out.push({cycle: c, state: st});
  }
  return out;
}
function loadAgentTrace(trace, violations) {
  S.trace = expandTrace(trace); S.cycles = S.trace.length; S.cur = S.cycles; S.fromAgent = true; S.playing = false; S.inj = {};
  S.summary = {interlocks: [], input_alarms: [], violations: violations || [], changes: [], states: []};
  S.spec.consistency = S.spec.consistency || {ok: true, matched: S.spec.points.length, total: S.spec.points.length, extra_in_st: [], missing: [], type_mismatch: []};
  showView("flow"); renderAll();
  speak("已载入 agent 的仿真结果（" + S.cycles + " 周期）。联锁检查只在回放里做；点「复位」→「启动」可用当前代码重跑。");
}
async function stopAgent() {
  if (!S.agentBusy && !S.agentEs) return;
  if (S.agentEs) {
    try { S.agentEs.close(); } catch (e) {}
    S.agentEs = null;
  }
  S.agentBusy = false;
  $("btnSelf").disabled = false;
  $("verdict").textContent = "已停止";
  $("verdict").style.color = "var(--warn)";
  $("nvAgent").textContent = "已停止";
  $("nvAgent").style.color = "var(--warn)";
  addStep("warn", "⏹", "已手动停止 Agent");
  renderTop();
  speak("已停止 Agent 运行");
  try { await postJSON("/api/run/cancel", {}); } catch (e) {}
}

async function runAgent(task, prompt) {
  if (S.agentBusy) return;
  // 运行 Agent 前立刻停掉左下角仿真回放，并锁定 agentBusy 避免切换项目期间双击冲突
  S.playSeq++;
  S.playing = false;
  S.agentBusy = true;
  renderTop();
  $("btnSelf").disabled = true;
  if (task !== "selftest" && task !== S.task) await loadTask(task);
  if (!S.agentBusy) return;
  showView("agent");
  setDockOpen(true);
  $("timeline").innerHTML = "";
  $("nvAgent").textContent = "运行中"; $("nvAgent").style.color = "var(--warn)";
  renderAgentFaults({validate_fail: 0, sim_violations: 0, blocked: 0, tool_errors: 0, detail: [], total_faults: 0});
  $("agentLat").innerHTML = '<div class="empty">运行中…</div>';
  $("tlTag").textContent = (task === "selftest" ? "离线自检" : S.spec?.title || task);
  $("mTurns").textContent = "–"; $("mTools").textContent = "–"; $("mSecs").textContent = "–";
  $("verdict").textContent = task === "selftest" ? "自检中…" : "agent 运行中…"; $("verdict").style.color = "var(--accent)";

  // /api/run 现在要一次性 ticket（EventSource 不能带自定义头，走 query）
  const tk = await postJSON("/api/run/ticket", {});
  if (!S.agentBusy) return;
  if (tk.error || !tk.ticket) {
    // 未登录（401）要弹登录框，不是报「ticket 失败」
    if (/未登录|会话已过期|401/.test(String(tk.error || ""))) {
      $("verdict").textContent = "需要登录"; $("verdict").style.color = "var(--warn)";
      if ($("loginMask")) $("loginMask").style.display = "";
      doneAgent(false, "需要登录后才能调用其他模型");
      return;
    }
    $("verdict").textContent = "出错"; $("verdict").style.color = "var(--bad)";
    doneAgent(false, "申请运行 ticket 失败：" + (tk.error || "未知错误"));
    return;
  }
  const es = new EventSource("/api/run?task=" + encodeURIComponent(task) + "&ticket=" + encodeURIComponent(tk.ticket)
    + "&direction=" + encodeURIComponent(S.direction)
    + "&target=" + encodeURIComponent(S.target || "offline")
    + "&session=" + encodeURIComponent(S.session)
    + (prompt ? "&prompt=" + encodeURIComponent(prompt) : ""));
  S.agentEs = es;
  let toolCount = 0;
  es.onmessage = (e) => {
    const m = JSON.parse(e.data);
    switch (m.kind) {
      case "start": addStep("think", "▶", "开始：" + m.label + (m.prompt ? " · " + m.prompt.slice(0, 80) : "")); break;
      case "turn_start": addStep("think", "◇", "第 " + m.turn + " 轮（模型决策）"); break;
      case "message_end": if (m.text) addStep("think", "💬", "模型说：" + m.text.replace(/\s+/g, " ").slice(0, 140)); break;
      case "tool_call":
        toolCount++; addStep("tool", "→", "调用 " + m.name, JSON.stringify(m.args || {}).length + " 字符");
        if (m.source) { $("code").innerHTML = hl(m.source); $("codeTag").textContent = "agent 刚提交的版本（仿真用这版）"; }
        break;
      case "tool_result": {
        const tr = m.data && m.data.trace;
        // simulate_st 现在带三态：有 unparseable/uncovered 时是「未判定」，不能显示成无违约绿灯
        let tag = "";
        if (m.name === "simulate_st" && m.verdict) {
          tag = m.verdict === "pass" ? " · ✔ 通过" : m.verdict === "fail" ? " · ✖ 有违约" : " · ? 未判定（规则没被完整执行）";
        }
        addStep("tool " + (m.ok ? "ok" : (m.verdict === "undetermined" ? "warn" : "bad")), m.ok ? "✓" : (m.verdict === "undetermined" ? "?" : "✗"),
          m.name + (m.ok ? " 成功" : " 失败") + (tr ? " · " + (m.data.violations || []).length + " 条违约" : "") + tag, (m.ms || 0) + "ms",
          tr && tr.length ? () => loadAgentTrace(tr, m.data.violations) : null);
        if (m.rules_summary && m.name === "simulate_st") {
          const rs = m.rules_summary;
          addStep("warn", "≡", "规则四态", `共 ${rs.rules_total} · 通过 ${rs.rules_passed} · 失败 ${rs.rules_failed} · 无法解析 ${rs.rules_unparseable} · 未覆盖 ${rs.rules_uncovered}`);
        }
        if (m.faults) renderAgentFaults(m.faults);
        break;
      }
      case "check": addStep("tool " + (m.ok ? "ok" : "bad"), m.ok ? "✓" : "✗", m.name, (m.detail || "").slice(0, 60)); break;
      case "degrade": addStep("bad", "⏱", "超时降级", m.message); speak(m.message, true); break;
      case "finish": {
        es.close();
        const tok = m.tokens && m.tokens.total_tokens;
        $("mTurns").textContent = m.turns ?? "–"; $("mTools").textContent = m.tool_calls ?? toolCount; $("mSecs").textContent = m.seconds != null ? m.seconds + "s" : "–";
        $("mTok").textContent = tok != null ? (tok >= 1000 ? (tok / 1000).toFixed(1) + "k" : tok) : "–";
        // 三态结论：未判定不得显示绿色「通过」
        const v = m.verdict || (m.degraded ? "undetermined" : (m.ok ? "pass" : "fail"));
        if (m.degraded) {
          $("verdict").textContent = "录播 · 本次未验证"; $("verdict").style.color = "var(--warn)";
        } else {
          $("verdict").textContent = VCN[v] || v;
          $("verdict").style.color = v === "pass" ? "var(--ok)" : v === "fail" ? "var(--bad)" : "var(--warn)";
        }
        if (m.verdict_reason && m.verdict_reason.length) {
          addStep(v === "pass" ? "ok" : (v === "fail" ? "bad" : "warn"), "≡", "结论原因", m.verdict_reason.slice(0, 6).join("；"));
        }
        if (m.acceptance) { S.acceptance = m.acceptance; renderAcceptance(m.acceptance); }
        // 产物：跑完自动载入并展开右侧结果区（阶段 2）
        if (m.run_id) onRunFinished(m.run_id);
        speak((m.text || "") + (m.candidate ? " · 候选版已存为 agent.st，到「代码与波形」接受或回滚" : ""));
        if (m.faults) renderAgentFaults(m.faults);
        if (m.source) { $("code").innerHTML = hl(m.source); }
        addStep(m.degraded ? "warn" : (v === "pass" ? "ok" : (v === "fail" ? "bad" : "warn")), m.degraded ? "⏱" : (v === "pass" ? "✔" : (v === "fail" ? "✖" : "?")), m.degraded ? "结束（录播 · 本次未验证）" : "结束 · " + (VCN[v] || v), (m.seconds != null ? m.seconds + "s" : "") + (tok != null ? " · " + tok + " tokens" : ""));
        doneAgent(v === "pass", "", m.degraded, v);
        break;
      }
      case "fatal": {
        es.close();
        // 额度不足是「没跑成」，不是「程序错」——不能显示成红色出错
        const credit = /额度/.test(m.message || "");
        if (credit) {
          addStep("warn", "⏱", "额度不足，运行未开始：" + m.message);
          $("verdict").textContent = "未判定（额度用尽）"; $("verdict").style.color = "var(--warn)";
          doneAgent(false, "额度不足，本次没有结论（未判定，不是未通过）");
        } else {
          addStep("bad", "✖", "错误：" + m.message);
          $("verdict").textContent = "出错"; $("verdict").style.color = "var(--bad)";
          doneAgent(false, m.message);
        }
        break;
      }
    }
  };
  es.onerror = () => {
    es.close();
    if (S.agentBusy) { $("verdict").textContent = "已中断"; $("verdict").style.color = "var(--bad)"; doneAgent(false, "连接中断（后端没开或模型代理 18080 没响应）"); }
  };
}
async function doneAgent(ok, msg, degraded, verdict) {
  S.agentBusy = false; S.agentEs = null; $("btnSelf").disabled = false; renderTop();
  const v = verdict || (degraded ? "undetermined" : (ok ? "pass" : "fail"));
  $("nvAgent").textContent = degraded ? "⏱ 录播" : (VCN[v] || v);
  $("nvAgent").style.color = v === "pass" ? "var(--ok)" : v === "fail" ? "var(--bad)" : "var(--warn)";
  if ($("agentLat").textContent.trim() === "运行中…") $("agentLat").innerHTML = '<div class="empty">本次没有工具耗时数据</div>';
  if (S.agentTraces === 0 && !ok && !msg && !degraded) speak("Agent 没跑完：确认模型代理（18080）已启动", true);
  await loadCode(); await loadStatsHistory(); await loadAcceptance(); loadFaultRows();
  await loadRuns();   // 会话历史刷新
  await refreshMe();  // 余额可能变了（这次运行扣了额度）
  if (msg) speak(msg, true);
  renderTop();
}

/* ---------- 统计 / 历史 ---------- */
function renderRecent(names) {
  const grid = $("recentGrid"); if (!grid) return;
  const rows = S.hist.filter(r => r.task !== "selftest").slice(0, 12);
  $("recentCount").textContent = rows.length;
  grid.innerHTML = rows.map(r => {
    const v = r.degraded ? "undetermined" : (r.verdict || "legacy");
    const cls = r.degraded ? "warn" : (v === "pass" ? "ok" : v === "fail" ? "bad" : "warn");
    const label = r.degraded ? "录播" : (v === "pass" ? "通过" : v === "fail" ? "未通过" : v === "undetermined" ? "未判定" : "旧口径");
    const lat = Object.values((r.faults || {}).tool_avg_ms || {}).map(Number).filter(v => v > 0);
    const max = Math.max(...lat, 1);
    const spark = lat.length
      ? `<div class="spark">${lat.slice(0, 14).map(v => `<i style="height:${Math.max(12, Math.round(v / max * 100))}%"></i>`).join("")}</div>`
      : '<div class="spark"><i style="height:28%"></i><i style="height:52%"></i><i style="height:36%"></i></div>';
    return `<button class="rcard" data-task="${esc(r.task)}" title="${esc((r.at || "") + " · " + (r.label || r.task))}">
      <div class="top"><span class="badge2 ${cls}">${label}</span><span class="ms">${r.seconds != null ? r.seconds + "s" : "—"}</span></div>
      ${spark}
      <div class="rname">${esc(names[r.task] || r.label || r.task)}</div>
      <div class="rmeta">${r.turns ?? 0} 轮 · ${r.tool_calls ?? 0} 工具 · ${esc((r.at || "").slice(5, 16))}</div>
    </button>`;
  }).join("") || '<div class="empty">还没有运行记录</div>';
  grid.querySelectorAll(".rcard").forEach(b => { b.onclick = () => { loadTask(b.dataset.task); showView("agent"); }; });
}

async function loadStatsHistory() {
  try {
    const [s, h] = await Promise.all([getJSON("/api/stats"), getJSON("/api/history")]);
    S.hist = h.rows || [];
    const total = s.total || 0, passed = s.passed || 0, deg = s.degraded || 0;
    const und = s.undetermined || 0, leg = s.legacy || 0;
    $("kPass").textContent = s.pass_rate != null ? s.pass_rate + "%" : "—";
    $("kPassH").textContent = total
      ? passed + " / " + total + " 次完整运行"
        + (und ? " · 未判定 " + und + " 次（不得计入通过）" : "")
        + (leg ? " · 旧口径 " + leg + " 次（不可用于验收）" : "")
        + (deg ? " · 另有 " + deg + " 次录播不计" : "")
      : (deg ? "只有 " + deg + " 次录播，没有完整运行" : "还没有记录");
    $("kRuns").textContent = total;
    const tasks = Object.values(s.by_task || {});
    const avg = (k) => tasks.length ? tasks.reduce((a, t) => a + (t[k] || 0), 0) / tasks.length : 0;
    $("kTurns").textContent = total ? avg("avg_turns").toFixed(1) : "—";
    $("kSecs").textContent = total ? avg("avg_secs").toFixed(0) + "s" : "—";
    const faults = tasks.reduce((a, t) => a + (t.faults || 0), 0);
    $("kFaults").textContent = faults;
    $("kFaultsH").textContent = "";
    const names = {selftest: "自检"};
    Object.assign(names, Object.fromEntries(S.projects.map(p => [p.id, p.title])));
    renderRecent(names);
    $("histBody").innerHTML = S.hist.slice(0, 10).map(r => {
      const f = r.faults || {};
      const tok = r.tokens && r.tokens.total_tokens;
      const v = r.degraded ? "undetermined" : (r.verdict || "legacy");
      let res;
      if (r.degraded) res = `<span class="res" style="color:var(--warn)">⏱ 录播</span>`;
      else if (v === "pass") res = `<span class="res ok">✔ 通过</span>`;
      else if (v === "fail") res = `<span class="res bad">✖ 未通过</span>`;
      else if (v === "undetermined") res = `<span class="res" style="color:var(--warn)" title="${esc((r.verdict_reason || []).join("；"))}">? 未判定</span>`;
      else res = `<span class="res" style="color:var(--dim)" title="没有 acceptance_version 的旧记录：当时用 bool(ran) 驱动通过，不可用于验收">旧口径 · 不可用于验收</span>`;
      return `<tr><td class="mono">${esc((r.at || "").slice(5, 16))}</td><td style="text-align:left">${esc(names[r.task] || r.label || r.task)}</td>
        <td style="text-align:left">${res}</td>
        <td>${r.turns}</td><td>${r.tool_calls}</td><td>${r.seconds}s${tok ? `<div style="font-size:10px;color:var(--dim)">${tok >= 1000 ? (tok / 1000).toFixed(1) + "k" : tok} tok</div>` : ""}</td><td>${f.total_faults ?? 0}</td></tr>`;
    }).join("") || '<tr><td colspan="7" class="empty">还没有运行记录</td></tr>';
    drawTrend(S.hist.filter(r => r.task !== "selftest").map(r => r.seconds).slice(0, 8).reverse());
    const lat = {}; let latN = 0;
    S.hist.forEach(r => { if (r.task === "selftest") return; const m = r.faults?.tool_avg_ms || {}; Object.entries(m).forEach(([k, v]) => { lat[k] = lat[k] || []; lat[k].push(v); }); latN++; });
    const entries = Object.entries(lat).map(([k, v]) => [k, Math.round(v.reduce((a, b) => a + b, 0) / v.length)]).sort((a, b) => b[1] - a[1]);
    if (entries.length) {
      const max = Math.max(...entries.map(e => e[1]), 1);
      $("latBox").innerHTML = entries.map(([k, v]) => `<div class="lat"><span class="nm">${esc(k)}</span><span class="bx"><i style="width:${Math.round(v / max * 100)}%"></i></span><span class="ms">${v >= 1000 ? (v / 1000).toFixed(1) + "s" : v + "ms"}</span></div>`).join("");
      $("latTag").textContent = "最近 " + latN + " 次";
    } else { $("latBox").innerHTML = '<div class="empty">跑一次 agent 后有数据</div>'; $("latTag").textContent = ""; }
    renderSummaryCards();
  } catch (e) { speak("统计/历史加载失败：" + e.message, true); }
}
function drawTrend(vals) {
  const box = $("trend");
  if (!vals.length) { box.innerHTML = '<div class="empty">跑一次 agent 后有数据</div>'; return; }
  const W = 340, H = 150, padL = 8, padR = 8, padB = 18, padT = 16, max = Math.max(...vals, 10) * 1.1;
  const bw = (W - padL - padR) / vals.length;
  let s = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
  s += vals.map((v, i) => { const h = Math.max(3, v / max * (H - padT - padB)); const x = padL + i * bw + bw * 0.22, y = H - padB - h, w = bw * 0.56;
    return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="2" fill="var(--accent)" opacity="0.88"/><text x="${x + w / 2}" y="${H - 5}" fill="var(--faint)" font-size="9" text-anchor="middle">${v}s</text>`; }).join("");
  const avg = Math.round(vals.reduce((a, b) => a + b, 0) / vals.length), ay = H - padB - avg / max * (H - padT - padB);
  s += `<line x1="${padL}" y1="${ay}" x2="${W - padR}" y2="${ay}" stroke="var(--warn)" stroke-dasharray="3 3" opacity=".8"/><text x="${padL + 2}" y="10" fill="var(--warn)" font-size="9">均值 ${avg}s</text></svg>`;
  box.innerHTML = s;
}

/* ---------- 页脚 / 导航 ---------- */
function renderFooter() {
  const v = $("verdict");
  if (S.agentBusy) return;
  if (S.cur === 0) { v.textContent = "待命"; v.style.color = "var(--dim)"; }
  else { const st = curState(); const fault = isFaultState(st); const bad = liveFaults().some(x => x.cls === "bad");
    v.textContent = bad ? "联锁缺失 · 程序没按题意停" : fault ? "故障态 · 联锁已动作" : (S.playing ? "回放中 · " + curStepLabel() : "已暂停 · " + curStepLabel());
    v.style.color = bad || fault ? "var(--bad)" : (S.playing ? "var(--accent)" : "var(--warn)"); }
}
function renderManualHot() {
  document.querySelectorAll("#manualBox button").forEach(b => {
    const tag = b.dataset.tag; const st = curState();
    const p = S.spec.points.find(x => x.tag === tag);
    const v = S.cur > 0 ? bit(st[tag]) : null;
    // 告警点（过热 / 过载 / 安全门 / 急停）：值偏离 normal 就红；其它开关量为 1 亮绿；模拟量不亮
    const alarmOn = !!(v !== null && p && p.alarm && p.type !== "REAL" && v !== bit(p.normal));
    const on = !!(v === 1 && !alarmOn && p && p.type !== "REAL");
    b.classList.toggle("hot", alarmOn);
    b.classList.toggle("on", on);
  });
}
function setDockOpen(open) {
  const dock = $("simDock"), btn = $("bDockToggle");
  if (!dock) return;
  const on = !!open;
  dock.classList.toggle("open", on);
  if (btn) {
    btn.textContent = on ? "▴" : "▾";
    btn.setAttribute("aria-expanded", on ? "true" : "false");
    btn.title = on ? "收起控制面板" : "展开控制面板";
  }
  if (on && typeof hideSpeakToast === "function") hideSpeakToast();
}
function placeDockForView(v) {
  const dock = $("simDock"), heroSlot = $("heroDockSlot"), viewsSlot = $("viewsDockSlot");
  if (!dock || !heroSlot || !viewsSlot) return;
  const simViews = ["points", "flow", "fault", "code", "agent"];
  if (simViews.includes(v)) {
    if (dock.parentNode !== viewsSlot) viewsSlot.appendChild(dock);
    viewsSlot.style.display = "flex";
  } else {
    if (dock.parentNode !== heroSlot) heroSlot.appendChild(dock);
    viewsSlot.style.display = "none";
  }
}
function showView(v) {
  if (!$("v-" + v)) return;
  document.querySelectorAll(".navi").forEach(x => x.classList.toggle("on", x.dataset.v === v));
  document.querySelectorAll(".view").forEach(x => x.classList.remove("active"));
  $("v-" + v).classList.add("active");
  placeDockForView(v);
  if (location.hash !== "#" + v) history.replaceState(null, "", "#" + v);
}

/* ---------------- 绑定 ---------------- */
document.querySelectorAll(".navi").forEach(b => { b.onclick = () => showView(b.dataset.v); });
$("projSel").onchange = (e) => loadTask(e.target.value);
$("dirSel").onchange = (e) => { S.direction = e.target.value; applyDirection(); };
$("panelToggle").onclick = () => togglePanel();
if ($("panelClose")) $("panelClose").onclick = () => togglePanel(false);
function closeModalById(id) {
  const el = $(id);
  if (!el) return;
  if (id === "loginMask" && typeof AUTH !== "undefined" && AUTH.required) return;
  el.style.display = "none";
  if (id === "taskMask" && typeof TD !== "undefined" && TD.timer) { clearInterval(TD.timer); TD.timer = null; }
}
document.querySelectorAll("[data-close]").forEach(btn => {
  btn.onclick = () => closeModalById(btn.dataset.close);
});
document.querySelectorAll(".modal-mask").forEach(mask => {
  mask.addEventListener("click", (e) => { if (e.target === mask) closeModalById(mask.id); });
});
window.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  for (const id of ["taskMask", "mcpMask", "llmMask"]) {
    const m = $(id);
    if (m && m.style.display !== "none") { closeModalById(id); return; }
  }
  if (S.panelOpen) togglePanel(false);
});
$("btnImport").onclick = pickFile; $("railImport").onclick = pickFile;
$("fileIn").onchange = (e) => { readFiles(e.target.files); e.target.value = ""; };
/* 整窗拖拽：拖进来显示遮罩，松手就导入 */
let dragDepth = 0;
window.addEventListener("dragenter", (e) => { if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) { dragDepth++; $("dropMask").classList.add("on"); } });
window.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("dropMask").classList.remove("on"); } });
window.addEventListener("dragover", (e) => { if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) e.preventDefault(); });
window.addEventListener("drop", (e) => { dragDepth = 0; $("dropMask").classList.remove("on"); if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) { e.preventDefault(); readFiles(e.dataTransfer.files); } });
$("bSaveSpec").onclick = () => saveSpecNow("已把点表/步序保存到 projects/" + S.task + "/spec.json，不再标“待确认”");
$("bSafetySave").onclick = () => saveSpecNow("安全规则已写入 spec.json（" + ((S.spec.safety || []).length) + " 条），下次回放/跑用例就按它判");
async function saveSpecNow(okMsg) {
  if (!S.spec) return;
  const {consistency, demo, fault_rows, has_spec_bak, has_tests, test_results, spec_hash, ...spec} = S.spec;
  const r = await postJSON("/api/spec/save", {id: S.task, spec});
  if (r.error) { speak("保存失败：" + r.error, true); return; }
  speak(okMsg);
  S.spec.inferred = false; $("infTag").style.display = "none"; $("bSpecRestore").style.display = "";
  await loadProjects(S.task); renderAll(); loadFaultRows();
}
$("bStart").onclick = () => { setDockOpen(true); start(); }; $("bPause").onclick = pause; $("bStop").onclick = stop; $("bReset").onclick = reset;
if ($("bDockToggle")) $("bDockToggle").onclick = () => setDockOpen(!$("simDock").classList.contains("open"));
$("bPrev").onclick = () => stepBy(-1); $("bNext").onclick = () => stepBy(1);

/* 键盘快捷键：空格 播放/暂停，← → 单步，Home 回到第 0 周期。输入框和按钮上不抢键。 */
window.addEventListener("keydown", (e) => {
  const t = e.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.tagName === "BUTTON" || t.isContentEditable)) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === " ") { e.preventDefault(); pause(); }
  else if (e.key === "ArrowRight") { e.preventDefault(); stepBy(1); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); stepBy(-1); }
  else if (e.key === "Home") { e.preventDefault(); stop(); }
});
$("bSpeed").onclick = () => { const sp = [1, 2, 4, 8]; S.speed = sp[(sp.indexOf(S.speed) + 1) % sp.length]; $("bSpeed").textContent = S.speed + "×"; speak("回放速度 " + S.speed + " 周期/帧"); };
$("btnAgent").onclick = () => (S.agentBusy ? stopAgent() : runAgent(S.task));

/* ---------------- 首页：模式切换 + 输入卡片 + 快捷 ---------------- */
const HERO_SUB = {
  agent: "一句话描述控制需求，Agent 写 ST、校验、逐周期仿真，改到通过为止",
  spec: "粘贴题面，AI 生成点表 / 步序 / 联锁草案，逐项确认后写入项目",
  tests: "用 spec 里的用例跑当前代码，并做变异自检看用例能不能抓住错",
  trend: "看趋势预警的演示数据，或让模型搜索判定阈值",
};
let HERO_MODE = "agent";
function heroSync() {
  const p = S.projects.find(x => x.id === S.task);
  const m = (LLM && LLM.current && LLM.current.model) || "未配置";
  $("heroProj").textContent = "项目：" + (p ? p.title : S.task);
  $("heroModel").textContent = "模型：" + m;
}
function heroRun() {
  const text = $("heroPrompt").value.trim();
  if (HERO_MODE === "agent") {
    if (S.agentBusy) { speak("Agent 正在运行，可点击「⏹ 停止 Agent」中止", true); showView("agent"); return; }
    if (!text) { speak("先写一句控制需求", true); $("heroPrompt").focus(); return; }
    runAgent(S.task, text);
  } else if (HERO_MODE === "spec") {
    if (!text) { speak("先粘贴题面", true); $("heroPrompt").focus(); return; }
    taskOpen(text);
  } else if (HERO_MODE === "tests") {
    showView("fault"); $("bRunTests").click();
  } else {
    showView("signal");
  }
}
$("heroModes").querySelectorAll("button").forEach(b => { b.onclick = () => {
  HERO_MODE = b.dataset.mode;
  $("heroModes").querySelectorAll("button").forEach(x => x.classList.toggle("on", x === b));
  $("heroSub").textContent = HERO_SUB[HERO_MODE] || "";
}; });
$("heroQuick").querySelectorAll("button").forEach(b => { b.onclick = () => { $("heroPrompt").value = b.dataset.q || ""; $("heroPrompt").focus(); }; });
$("heroUp").onclick = pickFile;
$("heroRun").onclick = heroRun;
$("heroPrompt").addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); heroRun(); } });
$("recentAll").onclick = () => showView("log");
$("btnSelf").onclick = () => runAgent("selftest");
$("bExport").onclick = () => {
  const rows = S.spec?.fault_rows || [];
  const head = ["时间", "类型", "来源", "联锁/点位", "周期", "发生了什么", "你要做什么"];
  const csv = [head.join(",")].concat(rows.map(r => [r.at, (KIND[r.kind] || [r.kind])[0], r.source === "agent" ? "agent" : "回放", r.name, "c" + r.cycle, r.detail, r.action].map(x => '"' + String(x ?? "").replace(/"/g, '""') + '"').join(","))).join("\n");
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob(["\ufeff" + csv], {type: "text/csv"})); a.download = "faults-" + S.task + ".csv"; a.click();
  speak("已导出 " + rows.length + " 条故障记录");
};
$("bClear").onclick = async () => { const r = await postJSON("/api/faults/clear", {task: S.task}); speak("已清掉本题 " + r.removed + " 条记录"); loadFaultRows(); };
$("bUseProject").onclick = async () => { await postJSON("/api/code/reset", {task: S.task, view: "base"}); await loadCode(); if (S.trace.length) await replay(true); speak("正在看工程版（候选版仍保留）"); };
$("bAccept").onclick = () => codeAction("accept", $("bAccept"));
$("bRollback").onclick = () => codeAction("rollback", $("bRollback"));
$("bRestore").onclick = () => codeAction("restore", $("bRestore"));
/* ---------- 待确认点表：行内编辑 + 联锁编辑 ---------- */
function bindPointEdit() {
  document.querySelectorAll("#v-points .ptedit [data-tag]").forEach(el => {
    el.onchange = () => {
      const p = S.spec.points.find(x => x.tag === el.dataset.tag); if (!p) return;
      const k = el.dataset.k;
      if (k === "dir") { p.dir = el.value; p.type = el.value === "AI" ? "REAL" : "BOOL"; }
      else p[k] = el.value.trim();
      p.inferred = false;  // 人改过的点不再标待确认
      renderPoints();
    };
  });
  renderIlEdit();
}
function renderIlEdit() {
  const box = $("ilEdit"); if (!box) return;
  const ils = S.spec.interlocks || [];
  const admin = isAdmin();
  box.innerHTML = `<div style="font-size:11px;color:var(--dim);margin-top:4px">联锁规则（从代码 IF 条件抽出，${ils.length} 条${ils.some(r => r.inferred) ? " · ◆ 待确认" : ""}）</div>` +
    ils.map((r, i) => `<div class="ilrow"><input class="nm" data-il="${i}" data-k="name" value="${esc(r.name)}" title="联锁名"${r.inferred ? ' style="border-color:rgba(245,165,36,.5)"' : ""} ${admin ? "" : "disabled"}>
      <span style="color:var(--faint)">→</span><input class="ru" data-il="${i}" data-k="rule" value="${esc(r.rule)}" placeholder="如：DoorLocked=0 → 下一周期 DrumFwd=0、DrumRev=0" ${admin ? "" : "disabled"}>
      ${admin ? `<button class="ghost" data-ildel="${i}" style="padding:1px 7px;font-size:11px">×</button>` : ""}</div>`).join("") +
    (admin ? `<div class="ilrow"><input id="ilNew" class="ru" style="flex:1" placeholder="DoorLocked=0 → 下一周期 DrumFwd=0"><button class="ghost" id="ilAdd" style="padding:2px 8px;font-size:11px;white-space:nowrap">＋ 添加</button></div>` : "");
  if (!admin) return;
  box.querySelectorAll("[data-il]").forEach(el => { el.onchange = () => {
    const r = (S.spec.interlocks || [])[+el.dataset.il]; if (!r) return;
    r[el.dataset.k] = el.value.trim(); r.inferred = false;
    if (el.dataset.k === "rule") parseRuleInto(r);
  }; });
  box.querySelectorAll("[data-ildel]").forEach(b => { b.onclick = () => { S.spec.interlocks.splice(+b.dataset.ildel, 1); renderIlEdit(); }; });
  $("ilAdd").onclick = () => { const t = $("ilNew").value.trim(); if (!t) return; const r = {name: t.split("→")[0].trim().slice(0, 20), rule: t, action: "现场排查后复位", when: "any"}; parseRuleInto(r); (S.spec.interlocks = S.spec.interlocks || []).push(r); renderIlEdit(); };
}
/* 把 "A=0 → B=0、C=1" 这种文本拆成 points/cond/effect（与后端 mini-DSL 一致） */
function parseRuleInto(r) {
  const m = (r.rule || "").split("→");
  if (m.length < 2) return;
  r.cond = m[0].trim(); r.effect = m.slice(1).join("→").trim();
  r.points = [...new Set((r.cond.match(/[A-Za-z_]\w*/g) || []).filter(t => S.spec.points.some(p => p.tag === t)))];
}

/* ---------- 大模型接口设置 ---------- */
let LLM = null;
function llmFill(cfg) {
  $("llmName").value = cfg.name || ""; $("llmUrl").value = cfg.base_url || ""; $("llmModel").value = cfg.model || "";
  $("llmTemp").value = cfg.temperature ?? 0; $("llmMax").value = cfg.max_tokens ?? 4096;
  $("llmKey").value = ""; $("llmKey").placeholder = cfg.has_key ? "已保存：" + cfg.api_key_masked + "（留空沿用）" : "填 API Key";
}
async function llmOpen() {
  const r = await getJSON("/api/llm/config"); LLM = r;
  $("llmPreset").innerHTML = '<option value="">— 选预设填入 —</option>' + r.presets.map((p, i) => `<option value="${i}">${esc(p.name)}</option>`).join("");
  llmFill(r.current);
  $("llmStatus").className = "frow"; $("llmStatus").textContent = (r.source === "llm.json" ? "当前：config/llm.json" : "当前：.env（DSH 代理 18080）") + " · " + (r.current.model || "未配置");
  $("llmMask").style.display = "flex";
}
$("btnLlm").onclick = llmOpen;
$("llmClose").onclick = () => { $("llmMask").style.display = "none"; };
$("llmPreset").onchange = (e) => { const p = LLM.presets[+e.target.value]; if (!p) return; $("llmName").value = p.name; $("llmUrl").value = p.base_url; $("llmModel").value = p.model; if (p.key) $("llmKey").value = p.key; };
$("llmSave").onclick = async () => {
  const btn = $("llmSave"); busy(btn, true, "保存中");
  try {
    const body = {name: $("llmName").value, base_url: $("llmUrl").value.trim(), model: $("llmModel").value.trim(), api_key: $("llmKey").value, temperature: parseFloat($("llmTemp").value || "0"), max_tokens: parseInt($("llmMax").value || "4096")};
    const r = await postJSON("/api/llm/config", body);
    if (r.error) { $("llmStatus").className = "frow bad"; $("llmStatus").textContent = "保存失败：" + r.error; return; }
    LLM = r; llmFill(r.current); heroSync();
    AUTH.vendorLoaded = false; await loadAuthStatus(); await refreshMe();
    $("llmStatus").className = "frow ok"; $("llmStatus").textContent = "已保存";
  } finally { busy(btn, false); }
};
$("llmReset").onclick = async () => { const r = await postJSON("/api/llm/config/reset", {}); LLM = r; llmFill(r.current); heroSync(); AUTH.vendorLoaded = false; await loadAuthStatus(); await refreshMe(); $("llmStatus").className = "frow"; $("llmStatus").textContent = "已删除 llm.json，回到 .env 配置"; };
$("llmTest").onclick = async () => {
  const btn = $("llmTest"); busy(btn, true, "测试中");
  $("llmStatus").className = "frow"; $("llmStatus").textContent = "正在测试已保存的配置…";
  try {
    const r = await postJSON("/api/llm/test", {});
    $("llmStatus").className = "frow " + (r.ok ? "ok" : "bad");
    $("llmStatus").textContent = r.ok ? `✔ 连通 · ${r.ms}ms · ${r.base_url} · ${r.model}\n回答：${r.reply}` : "✖ " + r.error;
  } finally { busy(btn, false); }
};
/* ---------- STM32 / COMSOL / MCP 外部工具链与开源 MCP 挂载 ---------- */
let MCP_STATE = { servers: [], presets: [], bridge: {}, toolchains: {}, comsol: {}, skills: [] };
function mcpRenderTcBadges(tc) {
  const avail = (tc && tc.available) || {};
  const paths = (tc && tc.paths) || {};
  const items = [
    ["keil_uv4", "Keil5 UV4"], ["cubemx", "CubeMX"], ["cubeide", "CubeIDE"],
    ["cubeprog", "CubeProg"], ["pyocd", "pyOCD"], ["openocd", "OpenOCD"],
    ["probe_rs", "probe-rs"], ["jlink", "J-Link"], ["uvx", "uvx"], ["npx", "npx"],
  ];
  $("mcpTcBadges").innerHTML = items.map(([k, lbl]) =>
    `<span class="tc-badge ${avail[k] ? "ok" : ""}" title="${esc(paths[k] || "未检测到")}">${avail[k] ? "✔" : "·"} ${lbl}</span>`
  ).join("");
}
function mcpRenderComsolBadges(cs) {
  const box = $("mcpComsolBadges");
  if (!box) return;
  const avail = (cs && cs.available) || {};
  const paths = (cs && cs.paths) || {};
  const items = [
    ["comsol", "COMSOL"], ["comsolbatch", "comsolbatch"],
    ["mph", "MPh (Python)"], ["jpype", "JPype"], ["java", "Java"], ["uvx", "uvx"],
  ];
  box.innerHTML = items.map(([k, lbl]) =>
    `<span class="tc-badge ${avail[k] ? "ok" : ""}" title="${esc(paths[k] || "未检测到")}">${avail[k] ? "✔" : "·"} ${lbl}</span>`
  ).join("");
}
function mcpRenderServers() {
  const box = $("mcpSrvList");
  if (!MCP_STATE.servers.length) {
    box.innerHTML = '<div class="empty">暂未挂载 MCP 服务；可从上方选一个开源预设（如 COMSOL stdio MCP / pyocd-debug-mcp）。</div>';
    return;
  }
  const dirOpts = [
    ["*", "全部方向 (*)"],
    ["plc", "PLC (plc)"],
    ["embedded", "嵌入式 (embedded)"],
  ];
  box.innerHTML = MCP_STATE.servers.map((s, i) => `
    <div class="mcp-card">
      <div class="mcp-card-top">
        <label style="display:flex;align-items:center;gap:4px;font-size:12px;cursor:pointer"><input type="checkbox" data-mcp-en="${i}" ${s.enabled ? "checked" : ""}> 启用</label>
        <span class="mcp-id">${esc(s.id)}</span>
        <select data-mcp-dir="${i}" title="生效方向" style="font-size:11px;padding:2px 6px;border-radius:6px;background:var(--s2);color:var(--text);border:1px solid var(--line)">
          ${dirOpts.map(([v, lbl]) => `<option value="${v}"${(s.direction || "embedded") === v ? " selected" : ""}>${lbl}</option>`).join("")}
        </select>
        <span style="font-size:11px;color:var(--dim)">${esc(s.repo || s.transport || "stdio")}</span>
        <span class="spacer"></span>
        <button class="ghost" data-mcp-test="${i}" style="padding:2px 8px;font-size:11px">测试连通</button>
        <button class="ghost" data-mcp-del="${i}" style="padding:2px 8px;font-size:11px">移除</button>
      </div>
      <div class="mcp-card-meta">${esc(s.transport === "http" ? (s.url || "") : ([s.command, ...(s.args || [])].join(" ")))}</div>
      <div class="frow" style="margin:4px 0 0;gap:6px"><label style="width:auto;font-size:11px;color:var(--dim)">目标平台</label><input data-mcp-targets="${i}" value="${esc((s.targets || []).join(","))}" placeholder="留空=* 通用，或填 siemens-tia,mitsubishi-gxw2" style="flex:1;font-size:11px;padding:2px 6px"></div>
      <div class="mcp-tools-preview" id="mcpTestRes${i}" style="${s._probe ? "" : "display:none"}">${esc(s._probe || "")}</div>
    </div>`).join("");
  box.querySelectorAll("[data-mcp-en]").forEach(el => {
    el.onchange = () => { MCP_STATE.servers[+el.dataset.mcpEn].enabled = !!el.checked; };
  });
  box.querySelectorAll("[data-mcp-dir]").forEach(el => {
    el.onchange = () => { MCP_STATE.servers[+el.dataset.mcpDir].direction = el.value; };
  });
  box.querySelectorAll("[data-mcp-targets]").forEach(el => {
    el.onchange = () => {
      MCP_STATE.servers[+el.dataset.mcpTargets].targets = el.value.split(",").map(x => x.trim().toLowerCase()).filter(Boolean);
    };
  });
  box.querySelectorAll("[data-mcp-del]").forEach(el => {
    el.onclick = () => { MCP_STATE.servers.splice(+el.dataset.mcpDel, 1); mcpRenderServers(); };
  });
  box.querySelectorAll("[data-mcp-test]").forEach(el => {
    el.onclick = async () => {
      const idx = +el.dataset.mcpTest, srv = MCP_STATE.servers[idx], outEl = $("mcpTestRes" + idx);
      busy(el, true, "连接中"); outEl.style.display = ""; outEl.textContent = "正在握手并拉取 tools/list…";
      try {
        const r = await postJSON("/api/mcp/test", { id: srv.id });
        if (r.ok) {
          const names = (r.tools || []).slice(0, 10).map(t => t.name).join("、");
          srv._probe = `✔ 已连接（${r.ms}ms）· 发现 ${r.total_tools} 个工具：${names}${r.total_tools > 10 ? " …" : ""}`;
          outEl.style.color = "var(--ok)";
        } else {
          const rawErr = r.error || "连接失败";
          srv._probe = "✖ " + (rawErr.includes("未保存") ? "请先点「保存配置」后再测试连通" : rawErr);
          outEl.style.color = "var(--bad)";
        }
        outEl.textContent = srv._probe;
      } finally { busy(el, false); }
    };
  });
}
function mcpFill(r) {
  MCP_STATE = {
    servers: (r.servers || []).map(x => ({ ...x })),
    presets: r.presets || [],
    bridge: r.bridge || {},
    toolchains: r.toolchains || {},
    comsol: r.comsol || {},
    skills: r.skills || [],
  };
  $("mcpPreset").innerHTML = '<option value="">— 选择开源 STM32 / COMSOL MCP —</option>' +
    MCP_STATE.presets.map((p, i) => `<option value="${i}">${esc(p.name)}</option>`).join("");
  if (typeof syncEnhancedSelect === "function") syncEnhancedSelect($("mcpPreset"));
  const b = MCP_STATE.bridge;
  $("mcpBridgeEn").checked = !!b.enabled;
  $("mcpAllowFlash").checked = !!b.allow_flash;
  $("mcpRoots").value = (b.allowed_roots || []).join("\n");
  $("mcpUv4").value = b.keil_uv4 || "";
  $("mcpCubeprog").value = b.cubeprog || "";
  $("mcpCubemx").value = b.cubemx || "";
  $("mcpCubeide").value = b.cubeide || "";
  if ($("mcpComsolBin")) $("mcpComsolBin").value = b.comsol_bin || "";
  if ($("mcpComsolRoots")) $("mcpComsolRoots").value = (b.comsol_allowed_roots || []).join("\n");
  mcpRenderTcBadges(MCP_STATE.toolchains);
  mcpRenderComsolBadges(MCP_STATE.comsol);
  mcpRenderServers();
  flashLoadApprovals();
  $("mcpSkillsList").innerHTML = MCP_STATE.skills.length
    ? MCP_STATE.skills.map(s => `<div>• <b>${esc(s.name)}</b>：${esc(s.description)}</div>`).join("")
    : '<div class="empty">暂无已装载 Skill</div>';
}
async function flashLoadApprovals() {
  const box = $("flashApprList");
  if (!box) return;
  try {
    const r = await getJSON("/api/flash/approvals");
    const items = r.approvals || [];
    if (!items.length) {
      box.innerHTML = '<div class="empty">暂无待处理或已批准的烧录审批单</div>';
      return;
    }
    box.innerHTML = items.map(a => {
      const isMcp = String(a.action || "").startsWith("mcp:");
      const exp = a.expires_at ? new Date(a.expires_at * 1000).toLocaleTimeString() : "—";
      const btns = a.status === "pending"
        ? `<button type="button" class="primary" data-fa-ok="${esc(a.id)}" style="padding:2px 8px;font-size:11px">批准一次</button> <button type="button" class="ghost" data-fa-no="${esc(a.id)}" style="padding:2px 8px;font-size:11px">拒绝</button>`
        : `<button type="button" class="ghost" data-fa-no="${esc(a.id)}" style="padding:2px 8px;font-size:11px">撤销</button>`;
      const metaLine = isMcp
        ? `动作目标：${esc(a.source_path || a.action)} · 申请人：${esc(a.requested_by || "agent")}`
        : `固件：${esc((a.source_path || a.snapshot_path || "").split(/[\\/]/).pop() || "(未知固件)")} · 探针：${esc(a.probe_serial || "默认")} · 地址：${esc(a.load_addr || "默认")} · 申请人：${esc(a.requested_by || "agent")}`;
      const shaLabel = isMcp ? "参数摘要 SHA-256" : "固件快照 SHA-256";
      const kindTag = isMcp ? "MCP 高危动作" : (a.action || "flash");
      return `<div class="mcp-card">
        <div class="mcp-card-top">
          <span class="mcp-id">${esc(a.id)}</span>
          <span style="font-size:11px;color:${a.status === "approved" ? "var(--ok)" : "var(--warn, #d97706)"}">${esc(a.status)}</span>
          <span style="font-size:11px;color:var(--dim)">${esc(kindTag)} · 过期 ${esc(exp)}</span>
          <span class="spacer"></span>${btns}
        </div>
        <div class="mcp-card-meta">${metaLine}</div>
        <div class="mcp-card-meta" style="font-family:monospace;word-break:break-all">${shaLabel}: ${esc(a.file_sha256 || "—")}</div>
      </div>`;
    }).join("");
    box.querySelectorAll("[data-fa-ok]").forEach(el => {
      el.onclick = async () => {
        const res = await postJSON("/api/flash/approve", { id: el.dataset.faOk });
        if (res.error) { $("mcpStatus").className = "frow bad"; $("mcpStatus").textContent = "批准失败：" + res.error; }
        else { $("mcpStatus").className = "frow ok"; $("mcpStatus").textContent = "已批准烧录审批单 " + el.dataset.faOk; }
        flashLoadApprovals();
      };
    });
    box.querySelectorAll("[data-fa-no]").forEach(el => {
      el.onclick = async () => {
        const res = await postJSON("/api/flash/deny", { id: el.dataset.faNo });
        if (res.error) { $("mcpStatus").className = "frow bad"; $("mcpStatus").textContent = "拒绝失败：" + res.error; }
        else { $("mcpStatus").className = "frow ok"; $("mcpStatus").textContent = "已拒绝/撤销烧录审批单 " + el.dataset.faNo; }
        flashLoadApprovals();
      };
    });
  } catch (e) {
    box.innerHTML = `<div class="empty">读取烧录审批单失败：${esc(e.message || e)}</div>`;
  }
}
if ($("flashRefresh")) $("flashRefresh").onclick = flashLoadApprovals;
async function mcpOpen() {
  const dir = S.direction || "embedded";
  const r = await getJSON("/api/mcp/config?direction=" + encodeURIComponent(dir));
  if (r.error) { speak("读取工具链/MCP 配置失败：" + r.error, true); return; }
  mcpFill(r);
  $("mcpStatus").className = "frow";
  $("mcpStatus").textContent = "提示：启用服务并点「保存配置」；COMSOL 本机 stdio MCP 无需新开端口，全部方向 (*) 下即可由 Agent 调用。";
  $("mcpMask").style.display = "flex";
}
$("btnMcp").onclick = mcpOpen;
$("mcpClose").onclick = () => { $("mcpMask").style.display = "none"; };
$("mcpAddPreset").onclick = () => {
  const idx = $("mcpPreset").value; if (idx === "") return;
  const p = MCP_STATE.presets[+idx]; if (!p) return;
  if (MCP_STATE.servers.some(s => s.id === p.id)) { $("mcpStatus").textContent = `已存在 ${p.id}`; return; }
  MCP_STATE.servers.push({ ...p, enabled: true });
  mcpRenderServers();
  $("mcpStatus").className = "frow"; $("mcpStatus").textContent = `已加入预设 ${p.id}（请点保存配置）`;
};
$("mcpAddCustom").onclick = () => {
  const cmd = prompt("输入 MCP 启动命令（如 uvx openocd-mcp，或 HTTP URL 如 http://127.0.0.1:8765/mcp）：");
  if (!cmd || !cmd.trim()) return;
  const txt = cmd.trim(), isHttp = /^https?:\/\//i.test(txt);
  const parts = txt.split(/\s+/);
  const id = "custom_" + (MCP_STATE.servers.length + 1);
  const dir = S.direction || "*";
  MCP_STATE.servers.push(isHttp
    ? { id, name: id, transport: "http", url: txt, enabled: true, direction: dir, timeout_s: 60 }
    : { id, name: id, transport: "stdio", command: parts[0], args: parts.slice(1), enabled: true, direction: dir, timeout_s: 60 });
  mcpRenderServers();
};
$("mcpSave").onclick = async () => {
  const btn = $("mcpSave");
  const prevFlash = !!(MCP_STATE.bridge && MCP_STATE.bridge.allow_flash);
  const nextFlash = $("mcpAllowFlash").checked;
  if (nextFlash && !prevFlash) {
    if (!confirm("确认开启真机烧录授权（allow_flash）？开启后 Agent 仅能创建绑定只读固件快照 SHA-256 的烧录审批单，必须在本面板人工批准后方可执行。")) {
      $("mcpAllowFlash").checked = false;
      return;
    }
  }
  busy(btn, true, "保存中");
  try {
    const cleanServers = MCP_STATE.servers.map(({ _probe, ...rest }) => rest);
    const bridge = {
      enabled: $("mcpBridgeEn").checked,
      allow_flash: $("mcpAllowFlash").checked,
      allowed_roots: $("mcpRoots").value.split(/\r?\n/).map(x => x.trim()).filter(Boolean),
      keil_uv4: $("mcpUv4").value.trim(),
      cubeprog: $("mcpCubeprog").value.trim(),
      cubemx: $("mcpCubemx").value.trim(),
      cubeide: $("mcpCubeide").value.trim(),
      comsol_bin: $("mcpComsolBin") ? $("mcpComsolBin").value.trim() : "",
      comsol_allowed_roots: $("mcpComsolRoots") ? $("mcpComsolRoots").value.split(/\r?\n/).map(x => x.trim()).filter(Boolean) : [],
    };
    const r = await postJSON("/api/mcp/config", { servers: cleanServers, bridge, direction: S.direction || "embedded" });
    if (r.error) { $("mcpStatus").className = "frow bad"; $("mcpStatus").textContent = "保存失败：" + r.error; return; }
    mcpFill(r);
    $("mcpStatus").className = "frow ok"; $("mcpStatus").textContent = "已保存到 config/mcp.json 与 config/stm32_bridge.json";
  } finally { busy(btn, false); }
};
/* ---------- 阶段 B：题面 → AI 草案 → 逐项确认 ---------- */
let TD = { draft: null, diff: null, sel: {}, results: {}, timer: null };
const CHG = {add: "新增", mod: "修改", del: "移除", same: "相同"};
function taskStatus(msg, cls) { const el = $("taskStatus"); el.textContent = msg; el.style.color = cls === "ok" ? "var(--ok)" : cls === "bad" ? "var(--bad)" : "var(--dim)"; }
function normIssues(list) {  // 兼容旧草案：字符串 → note
  return (list || []).map(x => typeof x === "string" ? {level: "note", text: x} : x);
}
function renderIssues(list) {
  const L = {error: "err", warn: "warn", note: "note"};
  const order = {error: 0, warn: 1, note: 2};
  const is = normIssues(list).sort((a, b) => (order[a.level] ?? 3) - (order[b.level] ?? 3));
  $("taskIssues").style.display = is.length ? "" : "none";
  $("taskIssues").innerHTML = is.map(x => `<div class="iss ${L[x.level] || "note"}">${x.level === "error" ? "✖ " : x.level === "warn" ? "⚠ " : "· "}${esc(x.text)}</div>`).join("");
}
function defaultSel(d) {
  const sel = {};
  ["points", "steps", "interlocks", "safety", "tests"].forEach(sec => {
    sel[sec] = new Set((d[sec] || []).filter(x => x.change !== "del" && !x.invalid).map(x => x.key));
  });
  return sel;
}
function taskOpen(prefill) {
  $("taskProj").textContent = "项目：" + (S.spec?.title || S.task);
  getJSON("/api/spec/draft?id=" + encodeURIComponent(S.task)).then(r => {
    $("taskText").value = prefill || r.task_text || "";
    TD.draft = r.draft; TD.diff = r.diff; TD.results = {};
    if (r.draft) { TD.sel = defaultSel(r.diff); renderTaskDiff(r.diff); renderIssues(r.draft._issues); }
    else { $("taskDiff").innerHTML = ""; $("taskIssues").style.display = "none"; $("taskApplyBar").style.display = "none"; }
    $("bSpecRestore").style.display = r.has_spec_bak ? "" : "none";
  }).catch(() => {});
  $("taskMask").style.display = "flex";
  taskPoll();  // 万一上次生成还在跑，接上进度
}
function secHead(sec, title, small, rows) {
  const sel = TD.sel[sec] || new Set();
  const all = rows.filter(x => !x.invalid);
  const n = all.filter(x => sel.has(x.key)).length;
  const chk = all.length ? (n === all.length ? "checked" : (n ? 'checked style="opacity:.55"' : "")) : "checked";
  return `<div class="dh"><input type="checkbox" data-sec="${sec}" ${chk}> ${title} <small>${small}${all.length && n < all.length ? ` · 已勾 ${n}/${all.length}` : ""}</small></div>`;
}
function rowBox(sec, x, disabled) {
  const on = (TD.sel[sec] || new Set()).has(x.key) && !disabled;
  return `<input type="checkbox" data-row="${sec}" data-key="${esc(x.key)}" ${on ? "checked" : ""} ${disabled ? "disabled" : ""}>`;
}
function renderTaskDiff(d) {
  if (!d) return;
  const row = (c, cells, cls) => `<tr class="${c}${cls ? " " + cls : ""}">${cells}</tr>`;
  const nw = (s) => `<span class="nw">${esc(s)}</span>`;
  const pk = (p) => p ? `<span class="nw">${esc(p.dir)} ${esc(p.addr)}</span> · ${nw(p.cn)}${p.unit ? " [" + esc(p.unit) + "]" : ""}${p.alarm ? " ⚠" + nw(p.alarm) : ""}` : '<span style="color:var(--faint)">—</span>';
  let html = "";
  const pts = d.points, pDel = pts.filter(x => x.change === "del").length;
  html += `<div class="dsec">${secHead("points", "点表", `${pts.filter(x => x.change !== "same").length} 处变化 / 共 ${pts.length}${pDel ? `（含 ${pDel} 个"移除"，勾了才删）` : ""}`, pts)}
    <table class="dtb"><tr><th style="width:30px"></th><th style="width:110px">Tag</th><th>当前</th><th>草案</th></tr>` +
    pts.map(x => row(x.change, `<td>${rowBox("points", x)}</td><td class="mono">${esc(x.tag)}</td><td class="${x.change === "del" && !(TD.sel.points || new Set()).has(x.key) ? "unsel" : ""}">${pk(x.old)}</td><td>${pk(x.new)}</td>`)).join("") + `</table></div>`;
  const sk = (s) => s ? `<b>${nw(s.name)}</b><br><span style="color:var(--dim)">动作：${esc(s.act || "—")}</span><br><span style="color:var(--dim)">跳转：${esc(s.cond || "—")}</span>` : '<span style="color:var(--faint)">—</span>';
  const st = d.steps;
  html += `<div class="dsec">${secHead("steps", "步序", `${st.filter(x => x.change !== "same").length} 处变化`, st)}
    <table class="dtb"><tr><th style="width:30px"></th><th style="width:50px">步</th><th>当前</th><th>草案</th></tr>` +
    st.map(x => row(x.change, `<td>${rowBox("steps", x)}</td><td class="mono">S${x.n}</td><td class="${x.change === "del" && !(TD.sel.steps || new Set()).has(x.key) ? "unsel" : ""}">${sk(x.old)}</td><td>${sk(x.new)}</td>`)).join("") + `</table></div>`;
  const rk = (r) => r ? `<b>${nw(r.name)}</b>：${esc(r.rule)}${r.when && r.when !== "any" ? ` <span class="chg mod">${esc(r.when)}</span>` : ""}${r._unreachable ? ' <span class="chg hold" title="演示表太短，回放里触发不到；应用时会自动拉长演示表">演示表内触发不到</span>' : ""}<br><span style="color:var(--dim)">${esc(r.action || "")}</span>` : '<span style="color:var(--faint)">—</span>';
  const il = d.interlocks, nBad = il.filter(x => x.invalid).length;
  html += `<div class="dsec">${secHead("interlocks", "联锁", `${il.filter(x => x.change !== "same").length} 处变化${nBad ? ` · <span style="color:var(--bad)">${nBad} 条不可用，已默认不勾</span>` : ""}`, il)}
    <table class="dtb"><tr><th style="width:30px"></th><th>当前</th><th>草案</th></tr>` +
    il.map(x => row(x.change, `<td>${rowBox("interlocks", x, !!x.invalid)}</td><td class="${x.change === "del" && !(TD.sel.interlocks || new Set()).has(x.key) ? "unsel" : ""}">${rk(x.old)}</td><td>${x.invalid ? `<span class="chg err">不可用：${esc(x.invalid)}</span> ` : ""}${rk(x.new)}</td>`, x.invalid ? "invalid" : "")).join("") + `</table></div>`;
  if (d.safety && d.safety.length) {
    const sk2 = (r) => r ? `<b>${nw(r.name)}</b>：${esc(r.rule)}` : '<span style="color:var(--faint)">—</span>';
    html += `<div class="dsec">${secHead("safety", "安全规则", `${d.safety.length} 条 · 扫全程，出现即红`, d.safety)}
      <table class="dtb"><tr><th style="width:30px"></th><th>当前</th><th>草案</th></tr>` +
      d.safety.map(x => row(x.change, `<td>${rowBox("safety", x, !!x.invalid)}</td><td>${sk2(x.old)}</td><td>${x.invalid ? `<span class="chg err">不可用：${esc(x.invalid)}</span> ` : ""}${sk2(x.new)}</td>`, x.invalid ? "invalid" : "")).join("") + `</table></div>`;
  }
  const dj = (demo) => demo ? `${demo.cycles} 周期 · ${Object.keys(demo.injections || {}).length} 个注入点<br><span class="mono" style="color:var(--dim);font-size:11px">${esc(JSON.stringify(demo.injections || {}).slice(0, 160))}…</span>` : '<span style="color:var(--faint)">—</span>';
  html += `<div class="dsec"><div class="dh"><input type="checkbox" data-sec="demo" checked> 演示注入表</div><table class="dtb"><tr><th style="width:30px"></th><th>当前</th><th>草案</th></tr>` +
    row(d.demo ? "mod" : "same", `<td></td><td>${dj(S.spec.demo)}</td><td>${dj(d.demo)}</td>`) + `</table></div>`;
  if (d.tests && d.tests.length) {
    const nInv = d.tests.filter(t => t.invalid).length;
    html += `<div class="dsec">${secHead("tests", "用例", `${d.tests.length} 条${nInv ? ` · <span style="color:var(--bad)">${nInv} 条不可执行</span>` : ""}`, d.tests)}
      <button class="ghost" id="taskTestRun" style="margin-left:auto;padding:2px 9px;font-size:11px">▶ 试跑用例（含变异自检）</button></div>
      <table class="dtb"><tr><th style="width:30px"></th><th style="width:34%">名称</th><th>期望</th><th style="width:28%">试跑结果</th></tr>` +
      d.tests.map(t => {
        const r = TD.results[t.key];
        const res = !r ? '<span style="color:var(--faint)">—</span>'
          : `<span class="tres ${esc(TRES[r.verdict]?.[1] || "")}">${esc(TRES[r.verdict]?.[0] || r.verdict)}</span><br><span style="color:var(--dim);font-size:11px">${esc(r.detail || "")}</span>`;
        return row("add", `<td>${rowBox("tests", {key: t.key}, !!t.invalid)}</td><td>${esc(t.name)}${t.invalid ? `<br><span class="chg err">不可执行：${esc(t.invalid)}</span>` : ""}</td><td class="mono" style="font-size:11px">${esc(JSON.stringify(t.expect || {}))}</td><td>${res}</td>`, t.invalid ? "invalid" : "");
      }).join("") + `</table></div>`;
  }
  if (d.title && d.title !== S.spec.title) html += `<div class="dsec"><div class="dh"><input type="checkbox" data-sec="title" checked> 标题 <small>「${esc(S.spec.title)}」→「${esc(d.title)}」</small></div></div>`;
  $("taskDiff").innerHTML = html;
  $("taskApplyBar").style.display = "flex";
  $("taskDiff").querySelectorAll("[data-sec]").forEach(cb => { if (cb.dataset.sec in TD.sel) cb.onchange = () => { const sec = cb.dataset.sec, rows = TD.diff[sec] || []; TD.sel[sec] = cb.checked ? new Set(rows.filter(x => !x.invalid).map(x => x.key)) : new Set(); renderTaskDiff(TD.diff); }; });
  $("taskDiff").querySelectorAll("[data-row]").forEach(cb => { cb.onchange = () => { const s = TD.sel[cb.dataset.row]; cb.checked ? s.add(cb.dataset.key) : s.delete(cb.dataset.key); renderTaskDiff(TD.diff); }; });
  const tr = $("taskTestRun"); if (tr) tr.onclick = taskTestRun;
}
async function taskTestRun() {
  const tests = (TD.diff?.tests || []).filter(t => !t.invalid).map(t => ({name: t.name, injections: t.injections, cycles: t.cycles, expect: t.expect, _key: t.key}));
  if (!tests.length) { taskStatus("没有可执行的用例", "bad"); return; }
  taskStatus("正在试跑 " + tests.length + " 条用例（每条跑原程序 + 变异版）…"); const tr = $("taskTestRun"); if (tr) tr.disabled = true;
  try {
    const r = await postJSON("/api/tests/run", {id: S.task, tests});
    if (r.error) { taskStatus("试跑失败：" + r.error, "bad"); return; }
    r.results.forEach(x => { TD.results[x.key] = x; });
    renderTaskDiff(TD.diff);
    const c = {pass: 0, fail: 0, weak: 0, noscn: 0}; r.results.forEach(x => { c[x.verdict] = (c[x.verdict] || 0) + 1; });
    taskStatus(`试跑完成：${c.pass || 0} 条通过且有效 · ${c.fail || 0} 条失败 · ${c.weak || 0} 条无判别力${c.noscn ? " · " + c.noscn + " 条场景未建立（用例要改）" : ""}`, c.fail ? "bad" : "ok");
  } catch (e) { taskStatus("试跑失败：" + e.message, "bad"); }
  finally { if (tr) tr.disabled = false; }
}
function taskPoll() {
  clearInterval(TD.timer);
  const step = async () => {
    let r; try { r = await getJSON("/api/spec/draft/status?id=" + encodeURIComponent(S.task)); } catch (e) { return; }
    if (r.running) {
      $("taskGen").disabled = true; $("taskCancel").style.display = "";
      taskStatus(`模型正在整理题面… 已等 ${Math.floor(r.elapsed)} s（可以点「取消」，关掉弹窗也会继续生成）`);
      return;
    }
    clearInterval(TD.timer); TD.timer = null;
    $("taskGen").disabled = false; $("taskCancel").style.display = "none";
    if (r.cancelled && !r.done) { taskStatus("已取消，本次生成结果不会被采用"); return; }
    if (r.error) { taskStatus("生成失败：" + r.error, "bad"); return; }
    if (r.draft && r.draft !== TD.draft) {
      TD.draft = r.draft; TD.diff = r.diff; TD.results = {}; TD.sel = defaultSel(r.diff);
      renderTaskDiff(r.diff); renderIssues(r.draft._issues);
      const nE = normIssues(r.draft._issues).filter(x => x.level === "error").length, nW = normIssues(r.draft._issues).filter(x => x.level === "warn").length;
      taskStatus(`已生成：${r.draft.points.length} 点 · ${r.draft.steps.length} 步 · ${r.draft.interlocks.length} 条联锁 · ${(r.draft.tests || []).length} 条用例（${r.draft._secs}s）· ${nE} 个错误 ${nW} 个疑问`, nE ? "bad" : nW ? "" : "ok");
    }
  };
  step(); TD.timer = setInterval(step, 1000);
}
$("btnTask").onclick = () => taskOpen();
$("taskClose").onclick = () => { $("taskMask").style.display = "none"; clearInterval(TD.timer); TD.timer = null; };
$("taskSave").onclick = async () => {
  const r = await postJSON("/api/task/save", {id: S.task, text: $("taskText").value});
  taskStatus(r.error ? "保存失败：" + r.error : "已保存为 projects/" + S.task + "/task.md", r.error ? "bad" : "ok");
};
$("taskDraftGet").onclick = async () => {
  const r = await getJSON("/api/spec/draft?id=" + encodeURIComponent(S.task));
  if (!r.draft) { taskStatus("没有已生成的草案", "bad"); return; }
  TD.draft = r.draft; TD.diff = r.diff; TD.results = {}; TD.sel = defaultSel(r.diff); $("taskText").value = r.task_text || $("taskText").value;
  renderIssues(r.draft._issues); renderTaskDiff(r.diff);
  taskStatus("已载入上次草案（" + (r.draft._model || "") + "，" + (r.draft._secs || "?") + "s）");
};
$("taskGen").onclick = async () => {
  const btn = $("taskGen"); busy(btn, true, "生成中");
  taskStatus("已提交，模型开始整理题面…");
  try {
    const r = await postJSON("/api/spec/draft/start", {id: S.task, text: $("taskText").value});
    if (r.error) { taskStatus("生成失败：" + r.error, "bad"); return; }
    taskPoll();
  } finally { busy(btn, false); }
};
$("taskCancel").onclick = async () => { await postJSON("/api/spec/draft/cancel", {id: S.task}); taskPoll(); };
$("taskApply").onclick = async () => {
  const accept = {title: true, demo: true};
  document.querySelectorAll("#taskDiff [data-sec]").forEach(cb => { accept[cb.dataset.sec] = (cb.dataset.sec in TD.sel) ? [...TD.sel[cb.dataset.sec]] : cb.checked; });
  const nIl = (accept.interlocks || []).length;
  $("taskApply").disabled = true;
  const r = await postJSON("/api/spec/apply", {id: S.task, accept});
  $("taskApply").disabled = false;
  if (r.error) { taskStatus("应用失败：" + r.error, "bad"); return; }
  const c = r.spec.consistency || {};
  taskStatus("已写入 spec.json" + (c.ok ? " · 与 ST 核对一致" : " · 核对有问题：" + ((c.missing || []).join(","))), c.ok ? "ok" : "bad");
  $("taskMask").style.display = "none"; clearInterval(TD.timer); TD.timer = null;
  await loadProjects(S.task); await loadTask(S.task);
  speak("AI 草案已按勾选应用（" + nIl + " 条联锁）；旧点表在 spec.json.bak，点表页可恢复" + (c.ok ? "" : "，但与 ST 核对未通过，请看红色项"));
};
$("bSpecRestore").onclick = async () => {
  if (!confirm("用 spec.json.bak 覆盖当前点表？（当前版会存进 .bak，可以再切回来）")) return;
  const r = await postJSON("/api/spec/restore", {id: S.task});
  if (r.error) { speak("恢复失败：" + r.error, true); return; }
  await loadProjects(S.task); await loadTask(S.task); speak("已恢复上一版点表");
};
setInterval(tick, 260);

$("ver").textContent = "v17.5+ · 工控 ST 仿真验收工作台";

/* ================= 趋势预警 =================
   前端只负责播放与画图；RSI / 斜率 / R² / 判定全部来自后端纯计算接口（同一游标结果恒定）。 */
const SIG = { ds: null, kind: "failure", cur: 0, timer: null, frames: [], inject: false, rows: [
  {tag: "t_stator", lo: 20, hi: 125, trip: 125},
  {tag: "t_bearing", lo: 20, hi: 125, trip: 110},
  {tag: "v_rms", lo: 1, hi: 5, trip: null},
] };
const SIG_CLS = {early: "early", startup: "green", rising: "yellow", slow: "green", normal: "green", noise: "grey", warmup: "grey"};
function sigSpark(row, vals) {
  const W = 320, H = 56, pad = 3;
  const n = Math.max(40, vals.length);
  const lo = row.lo, hi = row.hi;
  const x = (i) => pad + i / (n - 1) * (W - pad * 2);
  const y = (v) => H - pad - (Math.min(Math.max(v, lo), hi) - lo) / (hi - lo) * (H - pad * 2);
  let d = "";
  vals.forEach((v, i) => { d += (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1); });
  let s = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="width:100%;height:56px;display:block">`;
  if (row.trip) s += `<line x1="0" x2="${W}" y1="${y(row.trip)}" y2="${y(row.trip)}" stroke="var(--bad)" stroke-width="1" stroke-dasharray="4 3" vector-effect="non-scaling-stroke"/>`;
  s += `<path d="${d}" fill="none" stroke="var(--accent)" stroke-width="1.6" vector-effect="non-scaling-stroke"/>`;
  if (vals.length) { const i = vals.length - 1; s += `<circle cx="${x(i)}" cy="${y(vals[i])}" r="3.2" fill="var(--text)"/>`; }
  if (vals.length >= 2) s += `<rect x="0" y="0" width="${x(vals.length - 1)}" height="${H}" fill="none"/>`;
  return s + "</svg>";
}
function sigRender(a) {
  SIG.lastAnalysis = a;
  SIG.rows.forEach((r, k) => {
    const p = a.points.find((q) => q.tag === r.tag);
    const el = $("sigRow" + k);
    const cls = SIG_CLS[p.verdict] || "grey";
    el.className = "sigrow " + (cls === "early" ? "early" : cls);
    $("sigNm" + k).innerHTML = `${esc(p.cn)}<small>${esc(p.tag)}${r.trip ? " · 跳闸线 " + esc(r.trip) : ""}</small>`;
    $("sigV" + k).innerHTML = (p.value == null ? "—" : p.value.toFixed(1)) + `<small>${p.unit || ""}</small>`;
    $("sigSpark" + k).innerHTML = sigSpark(r, p.series || []);
    $("sigM" + k).innerHTML = `RSI <b>${p.rsi == null ? "—" : p.rsi.toFixed(0)}</b> · 温升 <b>${p.slope == null ? "—" : p.slope.toFixed(2)}</b> ℃/min<br>R² <b>${p.r2 == null ? "—" : p.r2.toFixed(2)}</b> · 连升 <b>${p.rise}</b> 帧`;
    $("sigChip" + k).textContent = p.verdict_cn; $("sigChip" + k).className = "chip " + cls;
  });
  const st = a.points[0], cool = a.points.find((q) => q.tag === "cooling_ok");
  $("sigCur").textContent = `第 ${a.cursor} / ${a.total} 帧 · t = ${(a.cursor * a.sample_s / 60).toFixed(1)} min`;
  $("sigDotT").style.left = (st.value == null ? 0 : Math.min(100, Math.max(0, (st.value - 20) / 105 * 100))) + "%";
  $("sigDotT").className = "dot" + (st.value != null && st.value >= 125 ? " red" : "");
  $("sigDotR").style.left = (st.rsi == null ? 0 : st.rsi) + "%";
  $("sigDotR").className = "dot" + (st.rsi != null && st.rsi >= 70 ? " red" : "");
  $("sigThr").textContent = "阈值判定：" + a.threshold_verdict;
  $("sigThrV").textContent = st.value == null ? "—" : st.value.toFixed(1) + " ℃"; $("sigThrV").style.color = st.value >= 125 ? "var(--bad)" : "";
  $("sigRsi").textContent = "RSI 判定：" + a.rsi_verdict;
  $("sigRsiV").textContent = st.rsi == null ? "—" : "RSI " + st.rsi.toFixed(0); $("sigRsiV").style.color = st.verdict === "early" ? "var(--bad)" : "";
  const sv = (t) => `<span style="color:var(--text);font-weight:600">${t}</span>`;
  $("sigS1").innerHTML = `定子 ${sv((st.value ?? 0).toFixed(1) + " ℃")}（RSI ${st.rsi == null ? "—" : st.rsi.toFixed(0)}，温升 ${st.slope == null ? "—" : st.slope.toFixed(2)} ℃/min，R² ${st.r2 == null ? "—" : st.r2.toFixed(2)}）；冷却系统 <span style="font-weight:600;color:${cool.value === 0 ? "var(--bad)" : "var(--ok)"}">${cool.verdict_cn}</span>`;
  $("sigS2").textContent = a.summary.replace(/^\[[A-Z_]+\]\s*/, "");
  $("sigS3").innerHTML = st.verdict === "early" ? `<b style="color:var(--bad)">${st.action}</b>（预计 ${a.eta_min} 分钟到 125 ℃，跳闸线之前还有时间处置）`
    : st.verdict === "noise" ? "检查信号质量与接线，不报警" : st.verdict === "slow" ? "记录，继续观察" : "无";
  $("sigSum").className = "sigsum" + (st.verdict === "early" ? " red" : "");
  $("nvSignal").textContent = st.verdict === "early" ? "⚠ 早期热故障" : (st.verdict === "slow" ? "缓慢升温" : (st.verdict === "noise" ? "抖动" : "正常"));
  $("nvSignal").style.color = st.verdict === "early" ? "var(--bad)" : "";
}
async function sigSet(c) {
  SIG.cur = Math.max(0, Math.min(c, 40));
  const a = await postJSON("/api/signal/analyze", {dataset: SIG.kind, cursor: SIG.cur});
  if (!a.error) sigRender(a);
}
function sigStop() { if (SIG.timer) clearInterval(SIG.timer); SIG.timer = null; $("sigPlay").textContent = "▶ 播放"; $("sigPlay").classList.remove("on"); }
function sigPlayToggle() {
  if (SIG.timer) { sigStop(); return; }
  if (SIG.cur >= 40) SIG.cur = 0;
  $("sigPlay").textContent = "⏸ 暂停"; $("sigPlay").classList.add("on");
  SIG.timer = setInterval(async () => {
    if (SIG.cur >= 40) { sigStop(); return; }
    await sigSet(SIG.cur + 1);
  }, 500);   // 每 0.5 s 一帧（一帧 = 现场采样 30 s）
}
async function sigLoadDatasets() {
  const r = await getJSON("/api/signal/datasets");
  if (r.error) return;
  SIG.ds = r.datasets; SIG.inject = !!r.inject;
  $("sigDs").innerHTML = r.datasets.filter((d) => !d.blind).map((d) => `<option value="${esc(d.kind)}">${esc(d.name)}${d.demo ? "" : "（验收用）"}</option>`).join("");
  $("sigDesc").textContent = ((r.datasets.find((d) => d.kind === SIG.kind) || {}).desc || "") + (r.kept_rounds.length ? `　·　当前阈值已由自搜索改动（保留 ${r.kept_rounds.length} 轮）` : "");
  $("sigDs").onchange = () => { sigStop(); SIG.kind = $("sigDs").value; $("sigDesc").textContent = (SIG.ds.find((d) => d.kind === SIG.kind) || {}).desc || ""; sigSet(SIG.cur); };
  $("sigDesc").textContent = (SIG.ds.find((d) => d.kind === SIG.kind) || {}).desc || "";
  sigInjectPaint();
  await sigSet(SIG.cur);
}
function sigInjectPaint() { $("sigInject").textContent = "⇢ 特征喂给 agent：" + (SIG.inject ? "开" : "关"); $("sigInject").classList.toggle("on", SIG.inject); }
$("sigInject").onclick = async () => { const r = await postJSON("/api/signal/inject", {on: !SIG.inject}); SIG.inject = !!r.inject; sigInjectPaint(); speak(SIG.inject ? "特征注入已开：下次跑 agent 会把最近一次趋势摘要追加进输入（纯计算结果，模型只引用）" : "特征注入已关：agent 输入恢复原样"); };
$("sigPlay").onclick = sigPlayToggle;
$("sigStep").onclick = () => { sigStop(); sigSet(SIG.cur + 1); };
$("sigPrev").onclick = () => { sigStop(); sigSet(SIG.cur - 1); };
$("sigReset").onclick = () => { sigStop(); sigSet(0); };
let sigScanLoaded = false;
$("sigScanBtn").onclick = async () => {
  const el = $("sigScan"); const show = el.style.display === "none";
  el.style.display = show ? "" : "none";
  if (show && !sigScanLoaded) {
    const r = await getJSON("/api/signal/scan"); sigScanLoaded = true;
    $("sigScanT").innerHTML = "<tr><th>RSI≥</th><th>斜率≥</th><th>失效段首次转红</th><th>正常段红色帧</th><th>结论</th></tr>" +
      r.rows.map((x) => `<tr class="${x.ok ? "ok" : ""}"><td>${x.rsi_hi}</td><td>${x.slope_hi}</td><td>${x.first_red ? "第 " + x.first_red + " 帧" : "不转红"}</td><td>${x.normal_red}</td><td>${x.ok ? "✔ 可用" : "✘"}</td></tr>`).join("");
    $("sigScanC").innerHTML = "<tr><th>确认窗</th><th>失效段首次转红</th><th>当时 eta</th><th>结论</th></tr>" +
      r.confirm_rows.map((x) => `<tr class="${x.ok ? "ok" : ""}"><td>${x.confirm} 帧</td><td>${x.first_red ? "第 " + x.first_red + " 帧" : "不转红"}</td><td>${x.eta == null ? "—" : x.eta + " min"}</td><td>${x.ok ? "✔ 可用" : "✘"}</td></tr>`).join("");
  }
};
$("sigRows").innerHTML = SIG.rows.map((r, k) => `<div class="sigrow grey" id="sigRow${k}">
  <div class="nm" id="sigNm${k}"></div>
  <div id="sigSpark${k}" style="min-width:0"></div>
  <div class="val" id="sigV${k}">—</div>
  <div class="m" id="sigM${k}">—</div>
  <div class="chip grey" id="sigChip${k}">—</div>
</div>`).join("");
SIG.ready = (async () => { try { await sigLoadDatasets(); } catch (e) { console.error(e); } })();

/* ================= 阈值自搜索 =================
   页面只负责画：得分曲线、harness 参数对照、改进记忆。循环在后端线程里跑。 */
let RSI_TIMER = null;
function rsiChart(hist) {
  const W = 600, H = 220, L = 36, R = 12, T = 14, B = 26;
  const pts = [{round: 0, train: hist.length ? hist[0].train_before : null, ood: null}, ...hist.map(h => ({round: h.round, train: h.train_after, ood: h.blind_after ?? null}))];
  const n = Math.max(6, pts.length - 1);
  const x = (r) => L + r / n * (W - L - R), y = (v) => T + (1 - (v ?? 0) / 100) * (H - T - B);
  let s = "";
  for (let g = 0; g <= 100; g += 25) s += `<line x1="${L}" x2="${W - R}" y1="${y(g)}" y2="${y(g)}" stroke="var(--line)" stroke-width="1"/><text x="${L - 6}" y="${y(g) + 4}" fill="var(--dim)" font-size="10" text-anchor="end">${g}</text>`;
  for (let r = 0; r <= n; r++) s += `<text x="${x(r)}" y="${H - 8}" fill="var(--dim)" font-size="10" text-anchor="middle">${r ? "第" + r + "轮" : "起点"}</text>`;
  const line = (key, color) => {
    const segs = []; let cur = [];
    pts.forEach(p => { if (p[key] == null) { if (cur.length > 1) segs.push(cur); cur = []; } else cur.push(p); });
    if (cur.length) segs.push(cur);
    return segs.map(seg => `<polyline fill="none" stroke="${color}" stroke-width="2" points="${seg.map(p => x(p.round) + "," + y(p[key])).join(" ")}"/>` +
      seg.map(p => `<circle cx="${x(p.round)}" cy="${y(p[key])}" r="3.5" fill="${color}"/><text x="${x(p.round)}" y="${y(p[key]) - 7}" fill="${color}" font-size="10" text-anchor="middle">${p[key]}</text>`).join("")).join("");
  };
  $("rsiChart").innerHTML = s + line("train", "var(--accent)") + line("ood", "var(--warn)");
  const last = hist[hist.length - 1];
  $("rsiChartTag").textContent = hist.length ? `训练 ${hist[0].train_before} → ${last.train_after}　盲测 ${last.blind_before ?? "—"} → ${last.blind_after ?? "—"}` : "";
}
function rsiRender(st) {
  $("rsiMsg").textContent = st.running ? `运行中 第 ${st.done}/${st.rounds} 轮 · ${st.message}` : (st.message || "—");
  $("nvRsi").textContent = st.running ? `搜索中 ${st.done}/${st.rounds}` : (st.history.length ? `${st.kept_rounds.length} 轮保留` : "未运行");
  $("rsiParams").innerHTML = st.params.map(p => `<tr class="${p.changed ? "chg" : ""}"><td>${p.key}</td><td>基线 ${p.base}</td><td>当前 ${p.cur}</td></tr>`).join("");
  $("rsiTpl").innerHTML = st.templates_changed.length ? `结论句模板已改写：${st.templates_changed.join("、")}` : "结论句模板：基线（未改）";
  const hist = st.history;
  $("rsiMem").innerHTML = hist.length ? hist.map(h => `<tr>
      <td class="l">${h.round}</td>
      <td class="l" style="font-family:Consolas,monospace;font-size:11px">${(h.edits || []).map(e => esc(String(e).replace(/^模板\[/, "模板 "))).join("<br>")}</td>
      <td class="l" style="color:var(--dim)">${esc((h.rationale || "—").replace(/^['"\s]+|['"\s]+$/g, "").replace(/\\n/g, " "))}</td>
      <td class="l" style="color:var(--dim)">${esc((h.expect || "—").replace(/^['"\s]+|['"\s]+$/g, "").replace(/\\n/g, " "))}</td>
      <td class="l">${h.train_before} → <b>${h.train_after}</b></td>
      <td class="l">${h.blind_before ?? "—"} → <b>${h.blind_after ?? "—"}</b></td>
      <td class="l">${h.kept ? `<span class="k y">保留</span>` : `<span class="k n">撤回</span>`} <span style="color:var(--dim)">${esc(h.pruned || "")}</span></td>
    </tr>`).join("") : `<tr><td colspan="7" class="empty">还没跑</td></tr>`;
  window._lastRsiHist = hist;
  rsiChart(hist);
}
function refreshThemeCharts() {
  if (S.trace && S.trace.length) renderWave();
  if (S.hist) drawTrend(S.hist.filter(r => r.task !== "selftest").map(r => r.seconds).slice(0, 8).reverse());
  if (window._lastRsiHist) rsiChart(window._lastRsiHist);
  if (SIG.lastAnalysis) sigRender(SIG.lastAnalysis);
}
async function rsiLoad() { const st = await getJSON("/api/tune/state"); if (!st.error) rsiRender(st); return st; }
function rsiWatch() {
  if (RSI_TIMER) clearInterval(RSI_TIMER);
  RSI_TIMER = setInterval(async () => { const st = await rsiLoad(); if (!st.running) { clearInterval(RSI_TIMER); RSI_TIMER = null; sigSet(SIG.cur); } }, 2500);
}
$("rsiStart").onclick = async () => { await postJSON("/api/tune/start", {rounds: 6, from: "naive"}); rsiWatch(); };
$("rsiStart2").onclick = async () => { await postJSON("/api/tune/start", {rounds: 3, from: "current"}); rsiWatch(); };
$("rsiBase").onclick = async () => { const r = await postJSON("/api/tune/reset", {}); if (r.error) speak(r.error, true); else { speak("已装回人工验证的基线阈值，搜索记忆已清空"); rsiLoad(); sigSet(SIG.cur); } };
rsiLoad();
getJSON("/api/llm/config").then(r => { LLM = r; heroSync(); }).catch(() => {});
(async () => {
  const q = new URLSearchParams(location.search);
  const hv = (location.hash || "").replace("#", "") || q.get("view");
  if (hv && $("v-" + hv)) showView(hv);
  // 先问后端要不要登录：只有配了自己的 key/反代时才有账户 UI
  await loadAuthStatus();
  bindAuthUI();
  await refreshMe();
  await loadDirections();                 // 先加载方向：主题、欢迎区、可用视图都跟着它
  await loadProjects(q.get("task") || "");
  const _firstUser = S.projects.find(p => !p.builtin);
  const _initTask = q.get("task") || (_firstUser ? _firstUser.id : (S.projects[0] || {}).id || "q1");
  await loadTask(_initTask);
  await loadStatsHistory();
  // 演示/截图辅助：?auto=1&seek=88&view=flow  装入演示流程并直接跳到第 88 周期
  //   inj=150:DoorLocked=0,90:MotorOverheat=1   在演示注入表上再叠加注入（直接打开故障态）
  //   agent=selftest|q1                          页面打开后直接跑 agent / 自检
  if (q.get("auto") === "1") {
    await start(); S.playing = false;
    if (q.get("inj")) {
      q.get("inj").split(",").forEach(part => {
        const m = part.match(/^\s*(\d+)\s*:\s*(\w+)\s*=\s*([-\d.]+)\s*$/); if (!m) return;
        inject(parseInt(m[1], 10), {[m[2]]: parseFloat(m[3])});
      });
      await replay(true);
    }
    const seek = parseInt(q.get("seek") || "0", 10);
    if (seek > 0) S.cur = Math.min(seek, S.trace.length);
    if (q.get("view") && $("v-" + q.get("view"))) showView(q.get("view"));
    renderAll();
  }
  if (q.get("agent")) runAgent(q.get("agent"));
  if (q.get("modal") === "task") taskOpen();   // 截图/排练用
  // 趋势预警直达：?view=signal&ds=failure&seek=28  （ds = normal|failure|slow|noise）
  if (q.get("view") === "signal") {
    await SIG.ready;
    if (q.get("ds") && SIG.ds.some((d) => d.kind === q.get("ds"))) { SIG.kind = q.get("ds"); $("sigDs").value = SIG.kind; if (typeof syncEnhancedSelect === "function") syncEnhancedSelect($("sigDs")); $("sigDesc").textContent = (SIG.ds.find((d) => d.kind === SIG.kind) || {}).desc || ""; }
    await sigSet(parseInt(q.get("seek") || "0", 10));
  }
})();

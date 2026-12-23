/* ---------- 阶段 B：题面 → AI 草案 → 逐项确认（H2 模块化拆分）---------- */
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

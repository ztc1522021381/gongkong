/* ---------- 故障台账、用例执行、覆盖率与安全规则（H2 模块化拆分）---------- */
const KIND = {interlock_violation: ["联锁缺失", "bad"], sim_violation: ["断言违约", "bad"], safety_violation: ["安全违规", "bad"], input_alarm: ["联锁动作", "warn"], validate_fail: ["语法/类型", "bad"]};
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

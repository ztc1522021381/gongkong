/* ---------- Agent 过程与验收包视图（H2 模块化拆分）---------- */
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

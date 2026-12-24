/* ---------- 统计 / 历史 / 趋势图（H2 模块化拆分）---------- */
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

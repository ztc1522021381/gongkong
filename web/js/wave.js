/* ---------- 波形渲染（H2 模块化拆分）---------- */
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

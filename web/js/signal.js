/* ================= 趋势预警 & 阈值自搜索（H2 模块化拆分）=================
   从 web/app.js 拆出：前端只负责播放、画图与调用后端纯计算/搜索接口。 */

/* ---------------- 趋势预警 ---------------- */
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

/* ---------------- 阈值自搜索 ---------------- */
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

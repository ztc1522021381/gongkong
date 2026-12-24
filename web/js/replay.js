/* ---------------- 回放、播放控制与手动输入（H2 模块化拆分）---------------- */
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

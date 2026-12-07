/* ============================================================
   右侧结果预览区（阶段 2）

   按产物类型渲染，默认收起，Agent 产出结果时自动展开（类似 artifact 面板）。
   渲染器由平台提供（renderers.js），方向包不能带前端代码。
   ============================================================ */

async function loadArtifacts(runId) {
  if (!runId) { S.artifacts = []; renderPanel(); return; }
  try {
    const r = await getJSON("/api/artifacts?run_id=" + encodeURIComponent(runId));
    S.artifacts = r.artifacts || [];
  } catch (e) { S.artifacts = []; }
  S.runId = runId;
  renderPanel();
}

async function openArtifact(objectKey) {
  try {
    const r = await getJSON("/api/artifact?object_key=" + encodeURIComponent(objectKey));
    if (r.error) { speak("产物读取失败：" + r.error, true); return; }
    const body = $("panelBody");
    body.innerHTML = `<div class="rd-title">${esc(r.artifact.title || r.artifact.type)}</div>` +
      renderArtifact(r.artifact);
    document.querySelectorAll("#panelTabs .rd-tab").forEach(b => {
      b.classList.toggle("on", b.dataset.art === objectKey);
    });
  } catch (e) { speak("产物读取失败：" + e.message, true); }
}

function renderPanel() {
  const tabs = $("panelTabs");
  const body = $("panelBody");
  if (!tabs || !body) return;
  if (!S.artifacts.length) {
    tabs.innerHTML = "";
    body.innerHTML = '<div class="empty">跑一次 Agent 后，这里会出现产物：代码、点表、轨迹、结论、验收包。</div>';
    $("panelTag").textContent = "无产物";
    return;
  }
  $("panelTag").textContent = S.artifacts.length + " 项";
  tabs.innerHTML = S.artifacts.map((a, i) => artifactTab(a, i === 0)).join("");
  tabs.querySelectorAll(".rd-tab").forEach(b => { b.onclick = () => openArtifact(b.dataset.art); });
  openArtifact(S.artifacts[0].object_key);
}

function togglePanel(force) {
  const el = $("resultPanel");
  if (!el) return;
  S.panelOpen = force === undefined ? !S.panelOpen : !!force;
  el.classList.toggle("open", S.panelOpen);
  $("panelToggle").textContent = S.panelOpen ? "▸ 收起结果" : "◂ 展开结果";
}

/* 一次运行结束后：载入产物并自动展开 */
async function onRunFinished(runId) {
  await loadArtifacts(runId);
  if (S.artifacts.length) togglePanel(true);
}

/* 会话历史：列出本会话的运行记录，点一条就载入它的产物 */
async function loadRuns() {
  try {
    const r = await getJSON("/api/runs");
    S.runs = r.runs || [];
  } catch (e) { S.runs = []; }
  renderRuns();
}

function renderRuns() {
  const box = $("runList");
  if (!box) return;
  if (!S.runs.length) { box.innerHTML = '<div class="empty">还没有运行记录</div>'; return; }
  // finished_at 可能是 epoch 秒（SQLite 存的数字）或 ISO 字符串（老数据）——
  // 直接 .slice() 会在数字上抛 TypeError，整列历史渲染不出来。
  const fmtTime = (v) => {
    if (v == null || v === "") return "";
    if (typeof v === "number") {
      const d = new Date(v * 1000);
      if (Number.isNaN(d.getTime())) return "";
      const p = (n) => String(n).padStart(2, "0");
      return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
    }
    return String(v).slice(5, 16);
  };
  box.innerHTML = S.runs.map(r => {
    const cls = r.verdict === "pass" ? "ok" : r.verdict === "fail" ? "bad" : "warn";
    return `<button class="runrow" data-run="${esc(r.run_id)}" title="${esc((r.verdict_reason || []).join("；"))}">
      <span class="res ${cls}">${esc(r.verdict_cn || r.verdict || "—")}</span>
      <span class="nm">${esc(r.project_id || "?")}</span>
      <span class="ms">${esc(fmtTime(r.finished_at))} · ${esc(r.artifacts ?? 0)} 产物</span>
    </button>`;
  }).join("");
  box.querySelectorAll(".runrow").forEach(b => { b.onclick = () => onRunFinished(b.dataset.run); });
}

/* ---------- STM32 / COMSOL / MCP 外部工具链与开源 MCP 挂载（H2 模块化拆分）---------- */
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

/* ---------- 设备块图（H2 模块化拆分）---------- */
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

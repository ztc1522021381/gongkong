/* ---------- 待确认点表：行内编辑 + 联锁编辑（H2 模块化拆分）---------- */
function bindPointEdit() {
  document.querySelectorAll("#v-points .ptedit [data-tag]").forEach(el => {
    el.onchange = () => {
      const p = S.spec.points.find(x => x.tag === el.dataset.tag); if (!p) return;
      const k = el.dataset.k;
      if (k === "dir") { p.dir = el.value; p.type = el.value === "AI" ? "REAL" : "BOOL"; }
      else p[k] = el.value.trim();
      p.inferred = false;  // 人改过的点不再标待确认
      renderPoints();
    };
  });
  renderIlEdit();
}
function renderIlEdit() {
  const box = $("ilEdit"); if (!box) return;
  const ils = S.spec.interlocks || [];
  const admin = isAdmin();
  box.innerHTML = `<div style="font-size:11px;color:var(--dim);margin-top:4px">联锁规则（从代码 IF 条件抽出，${ils.length} 条${ils.some(r => r.inferred) ? " · ◆ 待确认" : ""}）</div>` +
    ils.map((r, i) => `<div class="ilrow"><input class="nm" data-il="${i}" data-k="name" value="${esc(r.name)}" title="联锁名"${r.inferred ? ' style="border-color:rgba(245,165,36,.5)"' : ""} ${admin ? "" : "disabled"}>
      <span style="color:var(--faint)">→</span><input class="ru" data-il="${i}" data-k="rule" value="${esc(r.rule)}" placeholder="如：DoorLocked=0 → 下一周期 DrumFwd=0、DrumRev=0" ${admin ? "" : "disabled"}>
      ${admin ? `<button class="ghost" data-ildel="${i}" style="padding:1px 7px;font-size:11px">×</button>` : ""}</div>`).join("") +
    (admin ? `<div class="ilrow"><input id="ilNew" class="ru" style="flex:1" placeholder="DoorLocked=0 → 下一周期 DrumFwd=0"><button class="ghost" id="ilAdd" style="padding:2px 8px;font-size:11px;white-space:nowrap">＋ 添加</button></div>` : "");
  if (!admin) return;
  box.querySelectorAll("[data-il]").forEach(el => { el.onchange = () => {
    const r = (S.spec.interlocks || [])[+el.dataset.il]; if (!r) return;
    r[el.dataset.k] = el.value.trim(); r.inferred = false;
    if (el.dataset.k === "rule") parseRuleInto(r);
  }; });
  box.querySelectorAll("[data-ildel]").forEach(b => { b.onclick = () => { S.spec.interlocks.splice(+b.dataset.ildel, 1); renderIlEdit(); }; });
  $("ilAdd").onclick = () => { const t = $("ilNew").value.trim(); if (!t) return; const r = {name: t.split("→")[0].trim().slice(0, 20), rule: t, action: "现场排查后复位", when: "any"}; parseRuleInto(r); (S.spec.interlocks = S.spec.interlocks || []).push(r); renderIlEdit(); };
}
/* 把 "A=0 → B=0、C=1" 这种文本拆成 points/cond/effect（与后端 mini-DSL 一致） */
function parseRuleInto(r) {
  const m = (r.rule || "").split("→");
  if (m.length < 2) return;
  r.cond = m[0].trim(); r.effect = m.slice(1).join("→").trim();
  r.points = [...new Set((r.cond.match(/[A-Za-z_]\w*/g) || []).filter(t => S.spec.points.some(p => p.tag === t)))];
}

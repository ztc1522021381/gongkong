/* ============================================================
   结果渲染器注册表（阶段 2）

   平台统一定义结果类型，方向包只能产出这些类型（服务端 results.py 强制）。
   方向不能自带前端代码 —— 第三方前端进页面就是跨站脚本风险。

   新增类型必须同时改三处：
     1. results.py 的 TYPES / REQUIRED
     2. 本文件的 RENDERERS
     3. tests/test_results.py 的 samples
   只改一处会让前端显示成原始 JSON。
   ============================================================ */
const RENDERERS = {};

/* ---------- markdown ---------- */
RENDERERS.markdown = (a) => {
  const t = a.data.text || "";
  // 极简渲染：标题、列表、代码块、行内代码、粗体。不用第三方库，避免引入 XSS 面。
  const esc1 = esc;
  const lines = t.split("\n");
  let html = "", inCode = false, codeBuf = [];
  const flushCode = () => {
    if (codeBuf.length) { html += `<pre class="rd-pre">${esc1(codeBuf.join("\n"))}</pre>`; codeBuf = []; }
  };
  for (const ln of lines) {
    if (ln.trim().startsWith("```")) { inCode = !inCode; if (!inCode) flushCode(); continue; }
    if (inCode) { codeBuf.push(ln); continue; }
    if (/^###\s+/.test(ln)) html += `<h4 class="rd-h">${esc1(ln.replace(/^###\s+/, ""))}</h4>`;
    else if (/^##\s+/.test(ln)) html += `<h3 class="rd-h">${esc1(ln.replace(/^##\s+/, ""))}</h3>`;
    else if (/^#\s+/.test(ln)) html += `<h2 class="rd-h">${esc1(ln.replace(/^#\s+/, ""))}</h2>`;
    else if (/^\s*[-*]\s+/.test(ln)) html += `<div class="rd-li">· ${inline(ln.replace(/^\s*[-*]\s+/, ""))}</div>`;
    else if (ln.trim()) html += `<div class="rd-p">${inline(ln)}</div>`;
  }
  flushCode();
  return html || '<div class="empty">（空）</div>';
  function inline(s) {
    return esc1(s)
      .replace(/`([^`]+)`/g, '<code class="rd-code">$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  }
};

/* ---------- code ---------- */
RENDERERS.code = (a) => {
  const d = a.data;
  return `<div class="rd-meta">${esc(d.language)} · ${esc(d.path || "")}` +
    (d.sha256 ? ` · <span class="mono" title="${esc(d.sha256)}">${esc(d.sha256.slice(0, 12))}</span>` : "") +
    `</div><pre class="rd-pre">${hl(d.content || "")}</pre>`;
};

/* ---------- diff ---------- */
RENDERERS.diff = (a) => {
  const d = a.data;
  const rows = String(d.patch || "").split("\n").map(ln => {
    const cls = ln.startsWith("+") && !ln.startsWith("+++") ? "add"
      : ln.startsWith("-") && !ln.startsWith("---") ? "del" : "";
    return `<div class="rd-dl ${cls}">${esc(ln)}</div>`;
  }).join("");
  return `<div class="rd-meta">base <span class="mono">${esc((d.base_sha256 || "").slice(0, 12))}</span></div>` +
    `<div class="rd-diff">${rows}</div>`;
};

/* ---------- table ---------- */
RENDERERS.table = (a) => {
  const d = a.data;
  const cols = d.columns || [];
  const head = cols.map(c => `<th>${esc(c)}</th>`).join("");
  const body = (d.rows || []).map(r => `<tr>${cols.map((_, i) => `<td>${esc(r[i])}</td>`).join("")}</tr>`).join("");
  return (d.caption ? `<div class="rd-meta">${esc(d.caption)}</div>` : "") +
    `<table class="dt rd-table"><thead><tr>${head}</tr></thead><tbody>${body || `<tr><td colspan="${cols.length}" class="empty">（空）</td></tr>`}</tbody></table>`;
};

/* ---------- timeseries ---------- */
RENDERERS.timeseries = (a) => {
  const d = a.data;
  const tb = d.time_base || {};
  const x = d.x || [];
  const series = d.series || [];
  if (!x.length || !series.length) return '<div class="empty">（没有轨迹）</div>';
  const W = 560, H = 190, padL = 46, padR = 8, padT = 10, padB = 22;
  // 模拟量与开关量分两张图：量纲不同不能叠
  const numeric = series.filter(s => s.values.some(v => typeof v === "number" && !Number.isInteger(v)));
  const digital = series.filter(s => !numeric.includes(s));
  let svg = "";
  const draw = (list, title) => {
    if (!list.length) return "";
    const rows = list.length;
    const rh = (H - padT - padB) / rows;
    let s = `<div class="rd-meta">${esc(title)}</div><svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    list.forEach((ser, i) => {
      const y0 = padT + i * rh;
      s += `<text x="4" y="${y0 + rh / 2 + 3}" fill="var(--dim)" font-size="9.5">${esc(ser.name)}</text>`;
      const vals = ser.values.map(v => (typeof v === "number" ? v : (v ? 1 : 0)));
      const mn = Math.min(...vals), mx = Math.max(...vals);
      const span = (mx - mn) || 1;
      const pts = vals.map((v, k) => {
        const px = padL + (x.length > 1 ? k / (x.length - 1) : 0) * (W - padL - padR);
        const py = y0 + rh - 6 - ((v - mn) / span) * (rh - 12);
        return `${px.toFixed(1)},${py.toFixed(1)}`;
      });
      s += `<polyline fill="none" stroke="${COLS[i % COLS.length]}" stroke-width="1.4" points="${pts.join(" ")}"/>`;
    });
    s += `<text x="${padL}" y="${H - 6}" fill="var(--faint)" font-size="9">周期 ${esc(x[0])} – ${esc(x[x.length - 1])}</text>`;
    s += `</svg>`;
    return s;
  };
  svg += draw(numeric, "模拟量");
  svg += draw(digital, "开关量");
  const note = tb.note ? `<div class="rd-note">时间基：${esc(tb.kind || "")} @ ${esc(tb.scan_ms ?? "")}ms —— ${esc(tb.note)}</div>` : "";
  return svg + note;
};

/* ---------- verdict ---------- */
RENDERERS.verdict = (a) => {
  const d = a.data;
  const v = d.verdict;
  const cls = v === "pass" ? "ok" : v === "fail" ? "bad" : "warn";
  const label = {pass: "通过", fail: "未通过", undetermined: "未判定"}[v] || v;
  const reasons = (d.reasons || []).slice(0, 8).map(r => `<div class="rd-li">· ${esc(r)}</div>`).join("");
  const rules = (d.rules || []).map(r => {
    const k = RCN[r.state] || [r.state, "warn"];
    return `<tr><td style="text-align:left">${esc(r.name)}</td><td><span class="res ${k[1]}">${esc(k[0])}</span></td>` +
      `<td class="mono">${esc((r.trigger_seen_cycles || []).slice(0, 3).join(",")) || "—"}</td></tr>`;
  }).join("");
  return `<div class="rd-verdict ${cls}"><b>${esc(label)}</b>` +
    (reasons ? `<div class="rd-reasons">${reasons}</div>` : "") + `</div>` +
    (rules ? `<table class="dt rd-table"><thead><tr><th style="text-align:left">规则</th><th>状态</th><th>触发周期</th></tr></thead><tbody>${rules}</tbody></table>` : "");
};

/* ---------- acceptance ---------- */
RENDERERS.acceptance = (a) => {
  const d = a.data, s = d.summary || {};
  return `<div class="rd-meta">验收包 <span class="mono">${esc(d.acceptance_id)}</span>` +
    (s.acceptance_version ? ` · v${esc(s.acceptance_version)}` : "") + `</div>` +
    `<div class="rd-kv"><span>结论</span><b>${esc(s.verdict_cn || s.verdict || "—")}</b></div>` +
    `<div class="rd-kv"><span>规则</span><b class="mono">${esc(JSON.stringify(s.rules_summary || {}))}</b></div>` +
    (s.rules_declared != null ? `<div class="rd-kv"><span>规格声明条数</span><b class="mono">${esc(s.rules_declared)}</b></div>` : "") +
    (s.content_sha256 ? `<div class="rd-kv"><span>整包哈希</span><b class="mono" title="${esc(s.content_sha256)}">${esc(s.content_sha256.slice(0, 16))}…</b></div>` : "") +
    (d.path ? `<div class="rd-meta">${esc(d.path)}</div>` : "");
};

/* ---------- file ---------- */
RENDERERS.file = (a) => {
  const d = a.data;
  return `<div class="rd-kv"><span>文件名</span><b>${esc(d.name)}</b></div>` +
    `<div class="rd-kv"><span>类型</span><b>${esc(d.mime)}</b></div>` +
    `<div class="rd-kv"><span>大小</span><b class="mono">${esc(d.size)} B</b></div>` +
    (d.object_key ? `<div class="rd-meta mono">${esc(d.object_key)}</div>` : "");
};

/* ---------- log ---------- */
RENDERERS.log = (a) => {
  const lines = a.data.lines || [];
  return `<pre class="rd-pre rd-log">${lines.map(esc).join("\n") || "（空）"}</pre>`;
};

/* ---------- diagram ---------- */
RENDERERS.diagram = (a) => {
  const d = a.data;
  if (d.format === "svg") {
    // 使用 <img src="data:image/svg+xml,..."> 隔离 SVG：浏览器不会执行其中的脚本、事件或 animate/set
    const uri = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(String(d.content || ""));
    return `<div class="rd-svg"><img class="rd-svg-img" src="${esc(uri)}" alt="${esc(a.title || "diagram")}" style="max-width:100%;height:auto"/></div>`;
  }
  return `<pre class="rd-pre rd-mermaid">${esc(d.content)}</pre>` +
    `<div class="rd-note">mermaid 源码（未渲染）：平台不引入第三方渲染库，避免 XSS 面。</div>`;
};

/* 规则四态中文名（verdict 渲染器与验收包面板共用） */
const RCN = {
  executed_pass: ["已执行且通过", "ok"], executed_fail: ["已执行但失败", "bad"],
  unparseable: ["无法解析", "bad"], uncovered: ["未覆盖（触发条件从未成立）", "warn"],
};
const VCN = {pass: "通过", fail: "未通过", undetermined: "未判定"};

/* ST 语法高亮：renderers.js 的 code 渲染器与 app.js 的代码面板共用。
   放在这里是因为脚本加载顺序是 renderers → app，code 渲染器必须在 render 时就能拿到。 */
function hl(src) {
  const KW = /\b(PROGRAM|END_PROGRAM|FUNCTION_BLOCK|END_FUNCTION_BLOCK|VAR|VAR_INPUT|VAR_OUTPUT|END_VAR|IF|THEN|ELSE|ELSIF|END_IF|FOR|TO|DO|END_FOR|WHILE|CASE|OF|END_CASE|TRUE|FALSE|AND|OR|NOT|XOR|MOD|REAL|BOOL|INT|TIME|T#[0-9a-zms]+)\b/g;
  const parts = String(src).split(/(\(\*[\s\S]*?\*\)|\/\/[^\n]*)/g);
  return parts.map((seg, i) => {
    if (i % 2 === 1) return '<span class="cm">' + esc(seg) + "</span>";
    let h = esc(seg);
    h = h.replace(KW, '<span class="kw">$&</span>');
    h = h.replace(/(?<![\w#])(\d+(?:\.\d+)?)(?![\w])/g, '<span class="num2">$1</span>');
    return h;
  }).join("");
}

/* 未知类型兜底：不猜结构，直接显示原始 JSON，让缺渲染器这件事看得见 */
function renderArtifact(a) {
  const fn = RENDERERS[a.type];
  if (!fn) {
    return `<div class="rd-note">没有渲染器：类型 ${esc(a.type)}（平台未定义或前端未注册）</div>` +
      `<pre class="rd-pre">${esc(JSON.stringify(a.data || a, null, 2))}</pre>`;
  }
  try { return fn(a); }
  catch (e) { return `<div class="rd-note">渲染失败：${esc(e.message)}</div>`; }
}

/* 产物面板里的一个页签 */
function artifactTab(a, active) {
  const label = {code: "代码", table: "表格", timeseries: "轨迹", verdict: "结论",
                 acceptance: "验收包", log: "日志", file: "文件", diff: "对比",
                 diagram: "图", markdown: "说明"}[a.type] || a.type;
  return `<button class="rd-tab${active ? " on" : ""}" data-art="${esc(a.object_key)}" data-type="${esc(a.type)}">${esc(label)}</button>`;
}

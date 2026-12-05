// 阶段 2 浏览器实测：用 Node 24 自带的 WebSocket 连 CDP，验证前端真能跑。
// HTTP 层通过不代表浏览器里能跑 —— 重复声明、未定义引用只在页面加载时才报错。
//
// 用法：node tools/check_browser.mjs
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const PY = process.env.GK_PYTHON || "python";
const fails = [];

function check(name, ok, detail = "") {
  const line = `[${ok ? "PASS" : "FAIL"}] ${name}` + (detail ? `  ${detail}` : "");
  console.log(line);
  if (!ok) fails.push(name);
  return ok;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function freePort() {
  return new Promise((res) => {
    const s = net.createServer();
    s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); });
  });
}
function findBrowser() {
  const cands = [
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  ];
  return cands.find((c) => existsSync(c)) || null;
}

class CDP {
  constructor(ws) { this.ws = ws; this.i = 0; this.events = []; this.pending = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error("ws error")); });
    const c = new CDP(ws);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && c.pending.has(msg.id)) {
        const { res, rej } = c.pending.get(msg.id);
        c.pending.delete(msg.id);
        if (msg.error) rej(new Error(`${msg.error.message}`)); else res(msg.result || {});
      } else c.events.push(msg);
    };
    return c;
  }
  send(method, params = {}) {
    const id = ++this.i;
    return new Promise((res, rej) => {
      this.pending.set(id, { res, rej });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expr, awaitPromise = false) {
    const r = await this.send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise });
    if (r.exceptionDetails) {
      throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text || "eval failed");
    }
    return r.result?.value;
  }
  close() { try { this.ws.close(); } catch {} }
}

async function main() {
  const browser = findBrowser();
  if (!browser) { console.log("没找到 Edge/Chrome，跳过浏览器实测"); return 0; }

  const appPort = await freePort();
  const cdpPort = await freePort();
  const base = `http://127.0.0.1:${appPort}`;
  const outDir = path.join(ROOT, "out");
  mkdirSync(outDir, { recursive: true });
  const logPath = path.join(outDir, "browser-srv.log");
  const srv = spawn(PY, ["-u", path.join(ROOT, "web.py"), `--port=${appPort}`],
    { cwd: ROOT, stdio: ["ignore", "pipe", "pipe"] });
  let srvLog = "";
  srv.stdout.on("data", (d) => { srvLog += d.toString(); });
  srv.stderr.on("data", (d) => { srvLog += d.toString(); });

  const profile = path.join(outDir, "_cdp_profile");
  rmSync(profile, { recursive: true, force: true });
  let br = null, c = null;
  try {
    // 等服务
    for (let i = 0; i < 100; i++) {
      try { const r = await fetch(`${base}/api/directions`); if (r.ok) break; } catch {}
      await sleep(300);
    }
    br = spawn(browser, [
      `--remote-debugging-port=${cdpPort}`, "--headless=new",
      `--user-data-dir=${profile}`, "--no-first-run", "--disable-gpu",
      "--window-size=1440,900", "about:blank",
    ], { stdio: "ignore" });

    let wsUrl = null;
    for (let i = 0; i < 100; i++) {
      try {
        const tabs = await (await fetch(`http://127.0.0.1:${cdpPort}/json`)).json();
        const page = tabs.find((t) => t.type === "page");
        if (page) { wsUrl = page.webSocketDebuggerUrl; break; }
      } catch {}
      await sleep(300);
    }
    if (!wsUrl) throw new Error("CDP 没起来");
    c = await CDP.connect(wsUrl);
    await c.send("Runtime.enable");
    await c.send("Page.enable");
    await c.send("Log.enable");
    await c.send("Page.navigate", { url: `${base}/` });
    await sleep(3500);

    // 1. 脚本错误
    const msgs = [];
    for (const e of c.events) {
      if (e.method === "Runtime.exceptionThrown") {
        const d = e.params.exceptionDetails;
        msgs.push((d.exception?.description || d.text || "").slice(0, 220));
      } else if (e.method === "Log.entryAdded" && e.params.entry?.level === "error") {
        const en = e.params.entry;
        msgs.push(`${(en.text || "").slice(0, 160)} @${(en.url || "").slice(-40)}`);
      }
    }
    check("页面加载无脚本错误", msgs.length === 0, msgs.slice(0, 3).join("；"));

    // 2. 模块函数全局可用
    for (const fn of ["getJSON", "postJSON", "renderArtifact", "togglePanel", "loadArtifacts",
                      "openArtifact", "loadRuns", "applyDirection", "hl", "RENDERERS"]) {
      check(`全局有 ${fn}`, (await c.eval(`typeof ${fn} !== 'undefined'`)) === true);
    }
    check("SESSION 已生成", (await c.eval("typeof SESSION === 'string' && SESSION.length > 8")) === true);
    check("S 对象存在", (await c.eval("typeof S === 'object' && !!S")) === true);

    // 3. 渲染器覆盖全部类型
    const types = await c.eval("Object.keys(RENDERERS).sort().join(',')");
    check("渲染器覆盖 10 种类型",
      types === "acceptance,code,diagram,diff,file,log,markdown,table,timeseries,verdict", types);

    // 4. 方向与模型下拉
    const nDir = await c.eval("document.querySelectorAll('#dirSel option').length");
    check("方向下拉 3 项", nDir === 3, String(nDir));
    const nModel = await c.eval("document.querySelectorAll('#modelSel option').length");
    check("模型下拉有认证清单", nModel >= 1, String(nModel));
    const dis = await c.eval("Array.from(document.querySelectorAll('#dirSel option')).filter(o=>o.disabled).length");
    check("建设中方向被禁用", dis === 2, String(dis));

    // 5. 面板折叠
    check("结果面板默认收起", (await c.eval("!document.getElementById('resultPanel').classList.contains('open')")) === true);
    await c.eval("togglePanel(true)");
    check("togglePanel(true) 展开", (await c.eval("document.getElementById('resultPanel').classList.contains('open')")) === true);
    await c.eval("togglePanel(false)");

    // 6. 每个渲染器真能出 HTML
    const samples = [
      ["code", { language: "iecst", content: "PROGRAM Main\nEND_PROGRAM", sha256: "a".repeat(64) }],
      ["verdict", { verdict: "undetermined", reasons: ["rule_uncovered:安全门"],
                    rules: [{ name: "安全门", state: "uncovered", trigger_seen_cycles: [] }] }],
      ["table", { columns: ["tag"], rows: [["Start"]] }],
      ["timeseries", { x: [1, 2, 3], series: [{ name: "Motor", values: [0, 1, 1] }],
                       time_base: { kind: "scan_cycle", scan_ms: 10, note: "墙钟" } }],
      ["acceptance", { acceptance_id: "r1", summary: { verdict: "pass" } }],
      ["log", { lines: ["ok"] }],
      ["file", { name: "a.st", mime: "text/plain", size: 10 }],
      ["diff", { base_sha256: "b".repeat(64), patch: "--- a\n+++ b\n+x" }],
      ["markdown", { text: "# 标题\n- 列表\n```\ncode\n```" }],
      ["diagram", { format: "mermaid", content: "graph TD;A-->B;" }],
    ];
    for (const [t, data] of samples) {
      const html = await c.eval(`renderArtifact(${JSON.stringify({ type: t, data })})`);
      check(`渲染器 ${t} 出 HTML`, typeof html === "string" && html.length > 10, `${(html || "").length} 字符`);
    }

    // 7. 未知类型兜底
    const fb = await c.eval("renderArtifact({type:'my-widget',data:{}})");
    check("未知类型兜底显示原始 JSON", typeof fb === "string" && fb.includes("没有渲染器"));

    // 8. 恶意 SVG 不执行（服务端净化 + 前端不再二次处理）
    const dirty = '<svg><script>window.__xss=1</script><rect width="10"/></svg>';
    await c.eval(`document.getElementById('panelBody').innerHTML = renderArtifact(${JSON.stringify({ type: "diagram", data: { format: "svg", content: dirty } })})`);
    await sleep(600);
    check("恶意 SVG 不执行脚本", (await c.eval("window.__xss === undefined")) === true);

    // 9. 载入后端造的真实产物
    const sid = "browser-probe", runId = "browser-run";
    writeFileSync(path.join(outDir, "_probe_artifacts.json"), JSON.stringify({ sid, runId }), "utf-8");
    const mk = spawn(PY, ["-c", `
import sys; sys.path.insert(0, r'${ROOT}')
import results as R
from pathlib import Path
root = Path(r'${ROOT}')
for a in [
    R.make('code', 'ST 源码', language='iecst', content='PROGRAM Main\\nEND_PROGRAM'),
    R.make('verdict', '结论', verdict='undetermined', reasons=['rule_uncovered:安全门'],
           rules=[{'name':'安全门','state':'uncovered','trigger_seen_cycles':[]}]),
    R.make('table', '点表', columns=['tag','addr'], rows=[['Start','I0.0']]),
]:
    R.write_artifact(root, '${sid}', '${runId}', a)
print('ok')
`], { cwd: ROOT, stdio: ["ignore", "pipe", "pipe"] });
    let mkOut = "";
    mk.stdout.on("data", (d) => { mkOut += d.toString(); });
    mk.stderr.on("data", (d) => { mkOut += d.toString(); });
    await new Promise((res) => mk.on("close", res));
    check("后端造产物成功", mkOut.includes("ok"), mkOut.trim().slice(-120));

    await c.eval(`window.SESSION_OVERRIDE = ${JSON.stringify(sid)}; 0`);
    await c.eval(`(async () => {
      const r = await fetch('/api/artifacts?run_id=${runId}&session=${sid}');
      const d = await r.json();
      window.__arts = d.artifacts || [];
    })()`, true);
    const nArts = await c.eval("window.__arts.length");
    check("产物接口返回 3 项", nArts === 3, String(nArts));

    // 直接用面板渲染函数：把产物塞进 S.artifacts 并渲染
    await c.eval(`(async () => {
      const list = window.__arts;
      S.artifacts = list;
      renderPanel();
    })()`, true);
    await sleep(800);
    const nTabs = await c.eval("document.querySelectorAll('#panelTabs .rd-tab').length");
    check("面板出现 3 个页签", nTabs === 3, String(nTabs));
    const bodyLen = await c.eval("document.getElementById('panelBody').innerHTML.length");
    check("面板渲染出内容", bodyLen > 100, `${bodyLen} 字符`);
    const tag = await c.eval("document.getElementById('panelTag').textContent");
    check("面板标题显示产物数", String(tag || "").includes("3"), String(tag));

    // 10. 切方向：建设中方向禁用运行按钮
    await c.eval("S.direction='embedded'; applyDirection(); 0");
    check("切到建设中方向后 Agent 按钮禁用",
      (await c.eval("document.getElementById('btnAgent').disabled === true")) === true);
    await c.eval("S.direction='plc'; applyDirection(); 0");
    check("切回 PLC 后 Agent 按钮可用",
      (await c.eval("document.getElementById('btnAgent').disabled === false")) === true);

    // 11. 会话历史不报错
    await c.eval("loadRuns().then(()=>{window.__runs=1}).catch(()=>{window.__runs=2})", true);
    check("loadRuns 不抛异常", (await c.eval("window.__runs === 1")) === true);

    // 12. 收尾再查异常
    const late = c.events.filter((e) => e.method === "Runtime.exceptionThrown");
    check("交互过程无异常", late.length === 0,
      late.slice(0, 2).map((e) => (e.params.exceptionDetails.exception?.description || "").slice(0, 140)).join("；"));

    // 13. 服务日志无 500
    check("服务日志无 500", !srvLog.includes(" 500 "), srvLog.slice(-200) || "");
  } finally {
    if (c) c.close();
    if (br) { br.kill(); }
    srv.kill();
    await sleep(500);
    rmSync(profile, { recursive: true, force: true });
    rmSync(path.join(outDir, "sessions", "browser-probe"), { recursive: true, force: true });
    try { rmSync(path.join(outDir, "_probe_artifacts.json"), { force: true }); } catch {}
  }

  console.log("=".repeat(68));
  if (fails.length) {
    console.log(`浏览器实测 FAILED: ${fails.length} 项 -> ` + fails.join("、"));
    return 1;
  }
  console.log("浏览器实测 OK");
  return 0;
}

main().then((code) => process.exit(code)).catch((e) => {
  console.error("脚本异常：", e.message);
  process.exit(1);
});

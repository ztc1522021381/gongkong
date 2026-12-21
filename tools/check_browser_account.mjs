// 阶段 5-O：账户 UI 浏览器实测。
//
// 验证「只有配了自己的 key/反代时才显示登录与余额」这条规则在真实浏览器里成立：
//   A. 没配 config/llm.json → 账户区隐藏、无登录遮罩、Agent 按钮直接可用
//   B. 配了 key + DSH_AUTH=required → 账户区显示、未登录弹登录框、
//      登录后遮罩消失、余额显示、登出后重新弹登录框
//
// 用法：node tools/check_browser_account.mjs
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, rmdirSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const VENV_PYS = [
  path.join(ROOT, ".venv", "Scripts", "python.exe"),
  path.join(ROOT, ".venv", "bin", "python3"),
  path.join(ROOT, ".venv", "bin", "python"),
];
const PY = process.env.GK_PYTHON
  || VENV_PYS.find((p) => existsSync(p))
  || (process.platform === "win32" ? "python" : "python3");
const fails = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function check(name, ok, detail = "") {
  console.log(`[${ok ? "PASS" : "FAIL"}] ${name}${detail ? "  " + detail : ""}`);
  if (!ok) fails.push(name);
}

function freePort() {
  return new Promise((res, rej) => {
    const s = net.createServer();
    s.on("error", rej);
    s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); });
  });
}

const BROWSERS = [
  process.env.CHROME_BIN,
  "/usr/bin/google-chrome",
  "/usr/bin/google-chrome-stable",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
  "/snap/bin/chromium",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
].filter(Boolean);
const browser = BROWSERS.find((b) => existsSync(b));
if (!browser) {
  if (process.env.CI || process.env.REQUIRE_BROWSER) {
    console.error("没找到 Chrome/Edge，CI 不允许静默跳过");
    process.exit(1);
  }
  console.log("没找到浏览器，跳过账户 UI 浏览器实测");
  process.exit(0);
}

class CDP {
  static async connect(wsUrl) {
    const c = new CDP();
    c.ws = new WebSocket(wsUrl);
    c.id = 0; c.pending = new Map(); c.events = [];
    await new Promise((res, rej) => {
      c.ws.addEventListener("open", res);
      c.ws.addEventListener("error", rej);
    });
    c.ws.addEventListener("message", (e) => {
      const m = JSON.parse(e.data);
      if (m.id && c.pending.has(m.id)) { c.pending.get(m.id)(m); c.pending.delete(m.id); }
      else if (m.method) c.events.push(m);
    });
    return c;
  }
  send(method, params = {}) {
    return new Promise((res) => {
      const i = ++this.id;
      this.pending.set(i, res);
      this.ws.send(JSON.stringify({ id: i, method, params }));
    });
  }
  async eval(expr, awaitPromise = false) {
    const r = await this.send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise });
    if (r.result?.exceptionDetails) {
      throw new Error("eval 异常: " + (r.result.exceptionDetails.exception?.description || r.result.exceptionDetails.text));
    }
    return r.result?.result?.value;
  }
  close() { try { this.ws.close(); } catch {} }
}

async function withServer(port, envExtra, fn) {
  const srv = spawn(PY, ["-u", path.join(ROOT, "web.py"), `--port=${port}`],
    { cwd: ROOT, stdio: ["ignore", "pipe", "pipe"], env: { ...process.env, ...envExtra } });
  let log = "";
  srv.stdout.on("data", (d) => { log += d.toString(); });
  srv.stderr.on("data", (d) => { log += d.toString(); });
  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i++) {
    try { const r = await fetch(`${base}/api/auth/status`); if (r.ok) break; } catch {}
    await sleep(300);
  }
  try {
    return await fn(base, () => log);
  } finally {
    srv.kill();
    await sleep(400);
  }
}

async function withPage(url, fn) {
  const cdpPort = await freePort();
  const profile = mkdtempSync(path.join(tmpdir(), "gk-acct-"));
  const br = spawn(browser, [
    `--remote-debugging-port=${cdpPort}`, "--headless=new",
    `--user-data-dir=${profile}`, "--no-first-run", "--disable-gpu",
    "--no-sandbox", "--disable-dev-shm-usage",
    "--window-size=1440,900",
    // 本机地址必须直连 —— 系统代理开着时 Edge 会把 127.0.0.1 发给代理
    "--no-proxy-server",
    "about:blank",
  ], { stdio: "ignore" });
  let c = null;
  try {
    let wsUrl = null;
    for (let i = 0; i < 100; i++) {
      try {
        const tabs = await (await fetch(`http://127.0.0.1:${cdpPort}/json`)).json();
        // 只认 about:blank —— Edge 可能弹内部页（sync-confirmation 等），选错就测空壳
        const p = tabs.find((t) => t.type === "page" && t.url === "about:blank")
          || tabs.find((t) => t.type === "page" && t.url.startsWith("http://127.0.0.1"));
        if (p) { wsUrl = p.webSocketDebuggerUrl; break; }
      } catch {}
      await sleep(300);
    }
    if (!wsUrl) throw new Error("CDP 没起来");
    c = await CDP.connect(wsUrl);
    await c.send("Runtime.enable");
    await c.send("Page.enable");
    await c.send("Page.navigate", { url });
    await sleep(3500);
    const cur = await c.eval("location.href");
    if (!String(cur).startsWith("http://127.0.0.1")) {
      throw new Error(`导航没到位：${cur}`);
    }
    return await fn(c);
  } finally {
    if (c) c.close();
    br.kill();
    await sleep(600);
  }
}

// ---------------------------------------------------------------- 主体 ----
const cfg = path.join(ROOT, "config", "llm.json");
const cfgDir = path.dirname(cfg);
const cfgBak = path.join(ROOT, "config", "llm.json.acctbak");
const hadCfgDir = existsSync(cfgDir);
const hadCfg = existsSync(cfg);
if (hadCfg) { writeFileSync(cfgBak, readFileSync(cfg)); }

try {
  // 清掉前一个检查留下的状态 —— 否则 A 阶段（自用）会读到别的测试造的产物/会话，
  // 连续跑时结果不稳定。
  for (const d of ["tenants", "sandbox", "sessions"]) {
    try { rmSync(path.join(ROOT, "out", d), { recursive: true, force: true }); } catch {}
  }
  try { rmSync(path.join(ROOT, "out", "platform.db"), { force: true }); } catch {}
  try { rmSync(path.join(ROOT, "out", "platform.db-wal"), { force: true }); } catch {}

  // ============ A. 没配 key + DSH_AUTH=off：自用，账户 UI 必须完全隐藏 ============
  if (existsSync(cfg)) rmSync(cfg, { force: true });
  const portA = await freePort();
  await withServer(portA, { DSH_AUTH: "off" }, async (base) => {
    await withPage(`${base}/`, async (c) => {
      const scope = await c.eval("JSON.stringify(AUTH.scope)");
      check("A. 浏览器里 AUTH.scope.scope === self", String(scope).includes('"scope":"self"'), String(scope).slice(0, 80));
      check("A. needs_login_ui === false", String(scope).includes('"needs_login_ui":false'));
      check("A. 账户区隐藏", (await c.eval("getComputedStyle(document.getElementById('acctBox')).display")) === "none");
      check("A. 登录遮罩隐藏", (await c.eval("getComputedStyle(document.getElementById('loginMask')).display")) === "none");
      check("A. Agent 按钮可用（自用不拦运行）",
        (await c.eval("document.getElementById('btnAgent').disabled")) === false);
      const bal = await c.eval("document.getElementById('acctBal').textContent");
      check("A. 余额不显示（自用没有余额概念）", bal === "—" || bal === "", String(bal));
      // 自用模式下业务接口不需要登录
      const st = await c.eval(`fetch('/api/projects').then(r=>r.status)`, true);
      check("A. 业务接口不需要登录（200）", st === 200, String(st));
    });
  });

  // ============ A2. 没配 key 但 DSH_AUTH=required：仍必须 401（不得因缺 llm.json 关闭认证） ============
  const portA2 = await freePort();
  await withServer(portA2, { DSH_AUTH: "required" }, async (base) => {
    const r = await fetch(`${base}/api/projects`);
    check("A2. DSH_AUTH=required 且无 llm.json 时仍返回 401", r.status === 401, String(r.status));
  });

  // ============ B. 配了 key：账户 UI 出现，未登录弹登录框 ============
  mkdirSync(cfgDir, { recursive: true });
  writeFileSync(cfg, JSON.stringify({
    base_url: "http://127.0.0.1:18080", api_key: "sk-through-proxy",
    model: "deepseek-chat", name: "验收用反代",
  }, null, 2), "utf-8");
  const portB = await freePort();
  await withServer(portB, { DSH_AUTH: "required" }, async (base) => {
    // 先建账户 + 充值（服务端）
    const mk = spawn(PY, ["-c", `
import sys; sys.path.insert(0, r'${ROOT}')
from webapp import identity as I, credits as C
I.init_db()
with I._LOCK, I._conn() as c:
    c.execute("DELETE FROM users WHERE tenant_id='acct-test'")
    c.execute("DELETE FROM tenants WHERE tenant_id='acct-test'")
uid = I.create_user('acct-test', 'me', 'pw-me')
C.grant(I.Context('acct-test', uid, 's'), 77.0, '验收充值')
print('ok')
`], { cwd: ROOT, stdio: ["ignore", "pipe", "pipe"] });
    let mkOut = "";
    mk.stdout.on("data", (d) => { mkOut += d.toString(); });
    mk.stderr.on("data", (d) => { mkOut += d.toString(); });
    await new Promise((res) => mk.on("close", res));
    check("B. 建账户成功", mkOut.includes("ok"), mkOut.trim().slice(-100));

    await withPage(`${base}/`, async (c) => {
      const scope = await c.eval("JSON.stringify(AUTH.scope)");
      check("B. 浏览器里 AUTH.scope.scope === external", String(scope).includes('"scope":"external"'), String(scope).slice(0, 80));
      check("B. 账户区显示", (await c.eval("getComputedStyle(document.getElementById('acctBox')).display")) !== "none");
      check("B. 未登录弹登录框",
        (await c.eval("getComputedStyle(document.getElementById('loginMask')).display")) !== "none");
      check("B. 未登录时业务接口 401",
        (await c.eval(`fetch('/api/projects').then(r=>r.status)`, true)) === 401);

      // 填表登录
      await c.eval(`document.getElementById('lgTenant').value='acct-test'`);
      await c.eval(`document.getElementById('lgUser').value='me'`);
      await c.eval(`document.getElementById('lgPass').value='pw-me'`);
      await c.eval(`document.getElementById('lgGo').click()`);
      await sleep(2500);

      const status = await c.eval("document.getElementById('lgStatus').textContent");
      check("B. 登录成功提示", String(status).includes("成功"), String(status));
      check("B. 登录后遮罩消失",
        (await c.eval("getComputedStyle(document.getElementById('loginMask')).display")) === "none");
      const bal = await c.eval("document.getElementById('acctBal').textContent");
      check("B. 余额显示 77.00 点", String(bal).includes("77.00"), String(bal));
      const user = await c.eval("document.getElementById('acctUser').textContent");
      check("B. 用户名显示", String(user).includes("acct-test"), String(user));
      check("B. 登录后业务接口 200",
        (await c.eval(`fetch('/api/projects').then(r=>r.status)`, true)) === 200);

      // 查厂商余额：反代不支持 → 必须明确说查不了，不编数字
      await c.eval(`document.getElementById('btnVendorBal').click()`);
      await sleep(2500);
      const title = await c.eval("document.getElementById('acctBal').title");
      check("B. 查厂商余额不编数字（反代不支持）",
        !/\d+\.\d+\s*(CNY|USD)/.test(String(title)), String(title).slice(0, 90));

      // 登出
      await c.eval(`document.getElementById('btnLogout').click()`);
      await sleep(2000);
      check("B. 登出后重新弹登录框",
        (await c.eval("getComputedStyle(document.getElementById('loginMask')).display")) !== "none");
      check("B. 登出后业务接口又 401",
        (await c.eval(`fetch('/api/projects').then(r=>r.status)`, true)) === 401);
    });
  });
} finally {
  // 还原配置
  if (hadCfg) {
    mkdirSync(cfgDir, { recursive: true });
    writeFileSync(cfg, readFileSync(cfgBak));
    rmSync(cfgBak, { force: true });
  } else if (existsSync(cfg)) {
    rmSync(cfg, { force: true });
  }
  if (!hadCfgDir && existsSync(cfgDir)) {
    try { rmdirSync(cfgDir); } catch {}
  }
  // 清验收造的账户
  try {
    const cl = spawn(PY, ["-c", `
import sys; sys.path.insert(0, r'${ROOT}')
from webapp import identity as I
I.init_db()
with I._LOCK, I._conn() as c:
    for t in ("sessions","credit_ledger","credits","users","tenants"):
        c.execute(f"DELETE FROM {t} WHERE tenant_id='acct-test'")
print('cleaned')
`], { cwd: ROOT, stdio: "ignore" });
    await new Promise((res) => cl.on("close", res));
  } catch {}
}

console.log("=".repeat(68));
if (fails.length) {
  console.log(`账户 UI 浏览器实测 FAILED: ${fails.length} 项 -> ` + fails.join("、"));
  process.exit(1);
}
console.log("账户 UI 浏览器实测 OK：自用隐藏账户区，配了 key 才显示登录与余额");
process.exit(0);

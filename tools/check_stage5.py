"""阶段 5 接线验收：真起服务，用 HTTP 验证身份、隔离与额度。

检查：
  1. DSH_AUTH=off：匿名可访问（单机兼容）
  2. DSH_AUTH=required：无 Cookie → 401；登录后 → 200
  3. 伪造 session id → 401（前端自报的身份不算数）
  4. 跨租户：A 的 Cookie 读不到 B 的 run / 验收包 / 产物
  5. 额度：余额 0 → 运行被拒；充值后能过
  6. 公开接口不需要身份
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(base: str, path: str, *, method: str = "GET", body: dict | None = None, cookie: str = "", token: str = ""):
    """发请求，返回 (status, payload_or_text, set_cookie)。"""
    url = base + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["X-CSRF-Token"] = token
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw), resp.headers.get("Set-Cookie", "")
            except json.JSONDecodeError:
                return resp.status, raw, resp.headers.get("Set-Cookie", "")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw), e.headers.get("Set-Cookie", "")
        except json.JSONDecodeError:
            return e.code, raw, ""
    except Exception as e:  # noqa: BLE001
        return 0, str(e), ""


def start_server(port: int, env_extra: dict) -> tuple[subprocess.Popen, Path]:
    log = ROOT / "out" / f"stage5-{port}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    lf = log.open("w", encoding="utf-8", buffering=1)
    env = dict(os.environ)
    env.update(env_extra)
    p = subprocess.Popen(
        [PY, "-u", str(ROOT / "web.py"), f"--port={port}"], cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT, env=env
    )
    return p, log


def wait_up(base: str, timeout: float = 30) -> str:
    """等服务起来，返回 CSRF token。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, body, _ = req(base, "/api/auth/status")
        if st == 200:
            break
        time.sleep(0.3)
    # 拿页面里的 CSRF token
    st, html, _ = req(base, "/")
    token = ""
    if isinstance(html, str):
        import re

        m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
        if m:
            token = m.group(1)
    return token


def main() -> int:
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    db = out / "platform.db"
    backup = None
    if db.exists():
        backup = out / "platform.db.bak"
        shutil.copy2(db, backup)

    procs: list[subprocess.Popen] = []
    try:
        # ---------- 1. 匿名模式 ----------
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        p, log = start_server(port, {"DSH_AUTH": "off"})
        procs.append(p)
        token = wait_up(base)
        st, body, _ = req(base, "/api/auth/status")
        check("匿名模式 /api/auth/status 200", st == 200 and body.get("required") is False, f"{st}")
        st, body, _ = req(base, "/api/projects")
        check("匿名模式 /api/projects 200", st == 200, f"{st}")
        st, body, _ = req(base, "/api/auth/me")
        check(
            "匿名模式 /api/auth/me 200（匿名上下文）",
            st == 200 and body.get("context", {}).get("is_anonymous") is True,
            f"{st} {body}",
        )
        p.terminate()
        p.wait(timeout=10)
        procs.remove(p)

        # ---------- 2. required 模式 ----------
        # 鉴权开关只看 DSH_AUTH（与 config/llm.json 是否存在解耦）。
        cfg = ROOT / "config" / "llm.json"
        cfg_backup = None
        if cfg.exists():
            cfg_backup = ROOT / "config" / "llm.json.stage5bak"
            shutil.copy2(cfg, cfg_backup)
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(
            json.dumps(
                {
                    "base_url": "http://127.0.0.1:18080",
                    "api_key": "sk-through-proxy",
                    "model": "deepseek-chat",
                    "name": "验收用反代",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        port = free_port()
        base = f"http://127.0.0.1:{port}"
        p, log = start_server(port, {"DSH_AUTH": "required"})
        procs.append(p)
        token = wait_up(base)

        st, body, _ = req(base, "/api/auth/status")
        check(
            "配了 key 时 /api/auth/status 200 且 required=true",
            st == 200 and body.get("required") is True,
            f"{st} required={body.get('required')}",
        )

        st, body, _ = req(base, "/api/directions")
        check("公开接口 /api/directions 不需要身份", st == 200, f"{st}")

        st, body, _ = req(base, "/api/projects")
        check("配了 key 且无 Cookie 访问业务接口 → 401", st == 401, f"{st} {body}")

        st, body, _ = req(base, "/api/projects", cookie="dsh_session=forged-by-client")
        check("伪造 session id → 401", st == 401, f"{st} {body}")

        # 建两个租户的账户
        sys.path.insert(0, str(ROOT))
        from webapp import identity as I
        from webapp import store as S

        I.DB_PATH = db
        I.init_db()
        for t in ("iso-a", "iso-b"):
            with I._LOCK, I._conn() as c:
                c.execute("DELETE FROM users WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM tenants WHERE tenant_id=?", (t,))
        ua = I.create_user("iso-a", "alice", "pw-a")
        ub = I.create_user("iso-b", "bob", "pw-b")
        # 造数据：A 有 run-a，B 有 run-b
        ca = I.Context("iso-a", ua, "sa")
        cb = I.Context("iso-b", ub, "sb")
        S.ROOT = ROOT
        S.record_run(ca, "run-a", "q1", "plc", "pass")
        S.record_run(cb, "run-b", "q2", "plc", "fail")
        S.write_acceptance(ca, "run-a", {"verdict": "pass", "secret": "A 的验收包"})
        S.write_acceptance(cb, "run-b", {"verdict": "fail", "secret": "B 的验收包"})
        S.write_artifact(ca, "run-a", {"type": "code", "title": "A", "data": {"content": "A 的代码"}})
        S.write_artifact(cb, "run-b", {"type": "code", "title": "B", "data": {"content": "B 的代码"}})

        # ---------- 3. 登录 ----------
        st, body, setc = req(
            base,
            "/api/auth/login",
            method="POST",
            body={"tenant": "iso-a", "username": "alice", "password": "pw-a"},
            token=token,
        )
        check("登录成功 200 + Set-Cookie", st == 200 and "dsh_session=" in setc, f"{st} {setc[:60]}")
        cookie_a = setc.split(";")[0] if setc else ""

        st, body, _ = req(
            base,
            "/api/auth/login",
            method="POST",
            body={"tenant": "iso-a", "username": "alice", "password": "WRONG"},
            token=token,
        )
        check("错误口令 → 403", st == 403, f"{st} {body}")

        st, body, _ = req(
            base,
            "/api/auth/login",
            method="POST",
            body={"tenant": "iso-a", "username": "ghost", "password": "x"},
            token=token,
        )
        check("未知用户 → 403（不泄露用户是否存在）", st == 403, f"{st} {body}")

        st, body, _ = req(base, "/api/auth/me", cookie=cookie_a)
        check(
            "带 Cookie 访问 /api/auth/me → 200 且是 iso-a",
            st == 200 and body.get("context", {}).get("tenant_id") == "iso-a",
            f"{st} {body}",
        )

        st, body, _ = req(base, "/api/projects", cookie=cookie_a)
        check("带 Cookie 访问业务接口 → 200", st == 200, f"{st}")

        # ---------- 4. 跨租户越权 ----------
        st, body, _ = req(base, "/api/runs", cookie=cookie_a)
        runs = body.get("runs", []) if isinstance(body, dict) else []
        check(
            "A 只看到自己的 run",
            st == 200 and all(r.get("run_id") != "run-b" for r in runs),
            f"{st} runs={[r.get('run_id') for r in runs]}",
        )

        st, body, _ = req(base, "/api/artifacts?run_id=run-b", cookie=cookie_a)
        arts = body.get("artifacts", []) if isinstance(body, dict) else []
        check("A 读 B 的产物 → 空（不是 B 的内容）", st == 200 and arts == [], f"{st} {arts}")

        st, body, _ = req(base, "/api/artifact?object_key=run-b/artifacts/001-code.json", cookie=cookie_a)
        check("A 读 B 的产物内容 → 404/403（不是 200）", st in (403, 404), f"{st} {body}")

        # B 登录后能读自己的
        st, body, setc_b = req(
            base,
            "/api/auth/login",
            method="POST",
            body={"tenant": "iso-b", "username": "bob", "password": "pw-b"},
            token=token,
        )
        cookie_b = setc_b.split(";")[0] if setc_b else ""
        st, body, _ = req(base, "/api/artifact?object_key=run-b/artifacts/001-code.json", cookie=cookie_b)
        ok_b = (
            st == 200
            and isinstance(body, dict)
            and body.get("artifact", {}).get("data", {}).get("content") == "B 的代码"
        )
        check("B 能读自己的产物", ok_b, f"{st} {str(body)[:80]}")

        # ---------- 5. 额度 ----------
        st, body, _ = req(base, "/api/auth/me", cookie=cookie_a)
        bal = body.get("balance")
        check("余额可见（初始 0）", st == 200 and bal is not None, f"{st} balance={bal}")

        # 运行被额度拦住（余额 0）
        st, body, _ = req(base, "/api/run/ticket", method="POST", body={"task": "q1"}, cookie=cookie_a, token=token)
        if st == 200 and isinstance(body, dict) and body.get("ticket"):
            tk = body["ticket"]
            st2, body2, _ = req(base, f"/api/run?task=q1&ticket={tk}&session=sa", cookie=cookie_a)
            txt = body2 if isinstance(body2, str) else json.dumps(body2, ensure_ascii=False)
            check("余额 0 时运行被额度拦住", "额度" in txt, txt[:160])
        else:
            check("余额 0 时运行被额度拦住", st in (401, 403), f"ticket st={st} {str(body)[:100]}")

        # 充值后能拿 ticket
        from webapp import credits as CR

        CR.grant(ca, 500.0, "验收充值")
        st, body, _ = req(base, "/api/run/ticket", method="POST", body={"task": "q1"}, cookie=cookie_a, token=token)
        check(
            "充值后能拿运行 ticket",
            st == 200 and isinstance(body, dict) and body.get("ticket"),
            f"{st} {str(body)[:80]}",
        )

        # ---------- 6. 登出 ----------
        # 必须带 Cookie：服务端要从请求头读出 session id 才能删掉它。
        # 不带 Cookie 的登出只能清浏览器侧 Cookie，服务端会话还在 —— 那是漏洞。
        st, body, setc = req(base, "/api/auth/logout", method="POST", body={}, cookie=cookie_a, token=token)
        check("登出 200 + 清 Cookie", st == 200 and "Max-Age=0" in setc, f"{st} {setc[:60]}")
        st, body, _ = req(base, "/api/projects", cookie=cookie_a)
        check("登出后旧 Cookie 失效 → 401", st == 401, f"{st} {body}")

        # 不带 Cookie 的登出不能删掉别人的会话
        st, body, setc_b2 = req(
            base,
            "/api/auth/login",
            method="POST",
            body={"tenant": "iso-b", "username": "bob", "password": "pw-b"},
            token=token,
        )
        cookie_b2 = setc_b2.split(";")[0] if setc_b2 else ""
        req(base, "/api/auth/logout", method="POST", body={}, token=token)  # 不带 Cookie
        st, body, _ = req(base, "/api/projects", cookie=cookie_b2)
        check("不带 Cookie 的登出不影响别人的会话", st == 200, f"{st}")

        p.terminate()
        p.wait(timeout=10)
        procs.remove(p)
    finally:
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
        # 保险：子进程可能派生了自己的子进程（web.py 里的线程池/事件循环），
        # terminate 只杀直接子进程。残留进程会占住端口让下一个检查卡住。
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", ",".join(str(p.pid) for p in procs)], capture_output=True, timeout=15
            )
        except Exception:  # noqa: BLE001
            pass
        # 还原 config/llm.json（验收临时配的）
        try:
            if cfg_backup and cfg_backup.exists():
                shutil.copy2(cfg_backup, cfg)
                cfg_backup.unlink()
            elif not cfg_backup and cfg.exists():
                cfg.unlink()
        except Exception as e:  # noqa: BLE001
            print(f"还原 llm.json 失败：{e}")
        # 清理验收造的数据
        try:
            sys.path.insert(0, str(ROOT))
            from webapp import identity as I

            I.DB_PATH = db
            with I._LOCK, I._conn() as c:
                for t in ("iso-a", "iso-b"):
                    for tbl in ("sessions", "runs", "audit", "credit_ledger", "credits", "users", "tenants"):
                        c.execute(f"DELETE FROM {tbl} WHERE tenant_id=?", (t,))
            for t in ("iso-a", "iso-b"):
                shutil.rmtree(ROOT / "out" / "tenants" / t, ignore_errors=True)
            if backup and backup.exists():
                shutil.copy2(backup, db)
                backup.unlink()
            for f in out.glob("stage5-*.log"):
                f.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            print(f"清理失败：{e}")

    print("=" * 68)
    if fails:
        print(f"阶段 5 接线验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("阶段 5 接线验收 OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

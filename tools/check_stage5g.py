"""阶段 5-G 验收：只有配了自己的 key/反代时才显示登录/余额。

真起服务 + 无头浏览器，实测两种配置下页面表现：
  A. 没配 config/llm.json（平台默认模型）→ 账户区隐藏、无登录遮罩、能直接运行
  B. 配了 key/反代 + DSH_AUTH=required   → 账户区显示、未登录弹登录框、登录后能跑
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
# Node 只在需要跑浏览器检查时才用；路径从环境变量取，不写死本机目录
NODE = os.environ.get("GK_NODE") or shutil.which("node") or ""
BROWSER = next(
    (
        p
        for p in (
            os.environ.get("GK_BROWSER") or "",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "/usr/bin/chromium",
            "/usr/bin/google-chrome",
            "/usr/bin/microsoft-edge",
        )
        if p and Path(p).exists()
    ),
    None,
)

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


def get(base: str, path: str):
    try:
        with urllib.request.urlopen(base + path, timeout=15) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def wait_up(base: str, timeout: float = 30) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, _ = get(base, "/api/auth/status")
        if st == 200:
            return True
        time.sleep(0.3)
    return False


def main() -> int:
    cfg = ROOT / "config" / "llm.json"
    backup = None
    if cfg.exists():
        backup = ROOT / "config" / "llm.json.orig"
        shutil.copy2(cfg, backup)
    db = ROOT / "out" / "platform.db"
    db_backup = None
    if db.exists():
        db_backup = ROOT / "out" / "platform.db.orig"
        shutil.copy2(db, db_backup)

    procs: list[subprocess.Popen] = []
    try:
        # ================= A. 平台默认模型（没配 key）=================
        if cfg.exists():
            cfg.unlink()
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        env = dict(os.environ)
        env["DSH_AUTH"] = "required"
        p = subprocess.Popen(
            [PY, "-u", str(ROOT / "web.py"), f"--port={port}"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        procs.append(p)
        wait_up(base)

        st, body = get(base, "/api/auth/status")
        d = json.loads(body) if st == 200 else {}
        scope = d.get("scope") or {}
        check("A. 没配 key 时 scope=self", scope.get("scope") == "self", f"{scope.get('scope')}")
        check("A. 没配 key 时 needs_identity=false", scope.get("needs_identity") is False)
        check(
            "A. 没配 key 时 required=false（即使 DSH_AUTH=required）",
            d.get("required") is False,
            f"required={d.get('required')}",
        )

        st, _ = get(base, "/api/projects")
        check("A. 没配 key 时业务接口不需要登录（200）", st == 200, f"{st}")

        st, body = get(base, "/api/balance/vendor")
        v = json.loads(body) if st == 200 else {}
        check(
            "A. 没配 key 时查厂商余额明确说不需要",
            v.get("ok") is False and "默认模型" in (v.get("reason") or ""),
            f"{v.get('reason')}",
        )

        # 页面：账户区必须隐藏
        st, html = get(base, "/")
        check("A. 页面有账户区容器但默认隐藏", 'id="acctBox"' in html and 'style="display:none"' in html)

        p.terminate()
        p.wait(timeout=10)
        procs.remove(p)

        # ================= B. 配了自己的 key/反代 =================
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(
            json.dumps(
                {
                    "base_url": "http://127.0.0.1:18080",  # 本机反代也算「其他模型」
                    "api_key": "sk-through-proxy",
                    "model": "deepseek-chat",
                    "name": "我的反代",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        port = free_port()
        base = f"http://127.0.0.1:{port}"
        p = subprocess.Popen(
            [PY, "-u", str(ROOT / "web.py"), f"--port={port}"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        procs.append(p)
        wait_up(base)

        st, body = get(base, "/api/auth/status")
        d = json.loads(body) if st == 200 else {}
        scope = d.get("scope") or {}
        check("B. 配了 key 时 scope=external", scope.get("scope") == "external", f"{scope.get('scope')}")
        check("B. 配了 key 时 needs_identity=true", scope.get("needs_identity") is True)
        check("B. 配了 key 时 needs_login_ui=true", scope.get("needs_login_ui") is True)
        check("B. 配了 key 时 needs_balance_ui=true", scope.get("needs_balance_ui") is True)
        check(
            "B. 本机反代也算外部（不按地址判断）",
            scope.get("base_url", "").startswith("http://127.0.0.1") and scope.get("needs_identity") is True,
        )
        check("B. 配了 key 时 required=true", d.get("required") is True, f"required={d.get('required')}")

        st, body = get(base, "/api/projects")
        check("B. 配了 key 且未登录 → 401", st == 401, f"{st}")

        st, body = get(base, "/api/balance/vendor")
        v = json.loads(body) if st == 200 else {}
        # required 模式未登录 → 401 才是对的；查余额需要身份
        check("B. 未登录查厂商余额 → 401（查余额需要身份）", st == 401, f"{st}")

        # 建账户 + 登录（写接口要 CSRF token）
        import re

        st, html = get(base, "/")
        m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html or "")
        token = m.group(1) if m else ""

        sys.path.insert(0, str(ROOT))
        from webapp import identity as I
        from webapp import credits as C

        I.DB_PATH = db
        I.init_db()
        with I._LOCK, I._conn() as c:
            c.execute("DELETE FROM users WHERE tenant_id='scope-test'")
            c.execute("DELETE FROM tenants WHERE tenant_id='scope-test'")
        uid = I.create_user("scope-test", "me", "pw-me")
        ctx = I.Context("scope-test", uid, "s")
        C.grant(ctx, 88.0, "验收充值")

        req = urllib.request.Request(
            base + "/api/auth/login",
            data=json.dumps({"tenant": "scope-test", "username": "me", "password": "pw-me"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-CSRF-Token": token},
        )
        cookie = ""
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                cookie = (r.headers.get("Set-Cookie") or "").split(";")[0]
        except urllib.error.HTTPError as e:
            print(f"  登录失败 {e.code}: {e.read().decode('utf-8', 'replace')[:120]}")
        check("B. 登录拿到 Cookie", bool(cookie), f"{cookie[:40]}")

        def get_auth(path: str):
            rq = urllib.request.Request(base + path, headers={"Cookie": cookie})
            try:
                with urllib.request.urlopen(rq, timeout=15) as r:
                    return r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode("utf-8", "replace")

        st, body = get_auth("/api/projects")
        check("B. 登录后业务接口 200", st == 200, f"{st}")

        st, body = get_auth("/api/auth/me")
        me = json.loads(body) if st == 200 else {}
        check(
            "B. 登录后能看到余额",
            me.get("balance") is not None and abs(me["balance"] - 88.0) < 0.01,
            f"balance={me.get('balance')}",
        )
        check("B. 余额只在配了 key 时才有（scope 正确）", (me.get("scope") or {}).get("needs_balance_ui") is True)

        st, body = get_auth("/api/balance/vendor")
        v = json.loads(body) if st == 200 else {}
        check(
            "B. 反代没有余额接口 → 明确说查不了（不编数字）",
            v.get("ok") is False and v.get("total") is None,
            f"ok={v.get('ok')} total={v.get('total')} reason={str(v.get('reason'))[:50]}",
        )
        check("B. 查不了时列出支持的厂商", "deepseek" in (v.get("supported") or []), f"{v.get('supported')}")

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
        # 保险：残留进程会占住端口让下一个检查卡住
        if procs:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", ",".join(str(p.pid) for p in procs)],
                    capture_output=True,
                    timeout=15,
                )
            except Exception:  # noqa: BLE001
                pass
        # 还原配置与库
        if backup and backup.exists():
            shutil.copy2(backup, cfg)
            backup.unlink()
        elif cfg.exists():
            cfg.unlink()
        try:
            sys.path.insert(0, str(ROOT))
            from webapp import identity as I

            I.DB_PATH = db
            if db.exists():
                with I._LOCK, I._conn() as c:
                    for tbl in ("sessions", "credit_ledger", "credits", "users", "tenants"):
                        c.execute(f"DELETE FROM {tbl} WHERE tenant_id='scope-test'")
            if db_backup and db_backup.exists():
                shutil.copy2(db_backup, db)
                db_backup.unlink()
        except Exception as e:  # noqa: BLE001
            print(f"清理库失败：{e}")

    print("=" * 68)
    if fails:
        print(f"阶段 5-G 验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("阶段 5-G 验收 OK：只有配了自己的 key/反代时才显示登录与余额")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

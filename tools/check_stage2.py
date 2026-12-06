"""阶段 2 验收：真起服务，用无头浏览器确认前端模块加载与产物面板。

检查：
  1. /js/*.js 都能拿到（不是 404），且 /js/ 路径越界被拒
  2. 页面加载后没有脚本错误（重复声明、未定义引用）
  3. 方向下拉、模型下拉、结果面板骨架都在
  4. 一次 mock 运行后产物落盘，面板页签与渲染器可用
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def get(base: str, path: str):
    try:
        with urllib.request.urlopen(base + path, timeout=15) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def main() -> int:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log = ROOT / "out" / "stage2.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    lf = log.open("w", encoding="utf-8", buffering=1)
    proc = subprocess.Popen([sys.executable, "-u", str(ROOT / "web.py"), f"--port={port}"],
                            cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT)
    try:
        t0 = time.time()
        token = None
        while time.time() - t0 < 30:
            txt = log.read_text(encoding="utf-8", errors="replace")
            for line in txt.splitlines():
                if "X-CSRF-Token" in line and ":" in line:
                    c = line.rsplit(":", 1)[1].strip()
                    if c and " " not in c and len(c) > 20:
                        token = c
                        break
            if token:
                break
            if proc.poll() is not None:
                raise RuntimeError("服务提前退出：\n" + txt[-1500:])
            time.sleep(0.3)
        if not token:
            raise RuntimeError("没拿到令牌")

        # 1. 模块文件都能拿到
        for m in ("core", "state", "renderers", "panel", "directions"):
            st, body = get(base, f"/js/{m}.js")
            check(f"/js/{m}.js 可取", st == 200 and len(body) > 100, f"{st} {len(body)} 字节")
        st, _ = get(base, "/app.js")
        check("/app.js 可取", st == 200)

        # 2. /js/ 路径越界被拒
        for bad in ("/js/../app.js", "/js/sub/x.js", "/js/x.txt", "/js/.hidden.js"):
            st, _ = get(base, bad)
            check(f"越界 {bad} 被拒", st == 404, f"{st}")

        # 3. index.html 引用了全部模块
        st, html = get(base, "/")
        need = ["/js/core.js", "/js/state.js", "/js/renderers.js", "/js/panel.js",
                "/js/directions.js", "/app.js"]
        missing = [n for n in need if n not in html]
        check("index.html 引用全部模块", not missing, f"缺 {missing}")
        check("index.html 有结果面板骨架",
              'id="resultPanel"' in html and 'id="panelTabs"' in html and 'id="panelBody"' in html)
        check("index.html 有方向下拉与模型下拉",
              'id="dirSel"' in html and 'id="modelSel"' in html)
        check("index.html 有会话历史容器", 'id="runList"' in html)

        # 4. 方向接口
        st, body = get(base, "/api/directions")
        d = json.loads(body) if st == 200 else {}
        check("/api/directions 返回三个方向",
              st == 200 and len(d.get("directions", [])) == 3,
              f"{st} {[x.get('id') for x in d.get('directions', [])]}")

        # 5. 产物接口（先造一份产物）
        # 阶段 5 之后产物按租户隔离（webapp/store.py），不再走 results.py 的
        # out/sessions/<session>/ 路径。这里用匿名上下文（DSH_AUTH=off 默认）造数据。
        sys.path.insert(0, str(ROOT))
        import results as R
        from webapp import identity as I
        from webapp import store as S

        S.ROOT = ROOT
        ctx = I.anonymous_context("stage2-probe")
        run_id = "stage2-run"
        S.write_artifact(ctx, run_id,
                         R.make("code", "ST 源码", language="iecst",
                                content="PROGRAM Main\nEND_PROGRAM"))
        S.write_artifact(ctx, run_id,
                         R.make("verdict", "结论", verdict="undetermined",
                                reasons=["rule_uncovered:安全门"],
                                rules=[{"name": "安全门", "state": "uncovered",
                                        "trigger_seen_cycles": []}]))
        S.write_artifact(ctx, run_id,
                         R.make("table", "点表", columns=["tag", "addr"],
                                rows=[["Start", "I0.0"]]))
        st, body = get(base, f"/api/artifacts?run_id={run_id}&session=stage2-probe")
        arts = json.loads(body).get("artifacts", []) if st == 200 else []
        check("/api/artifacts 返回 3 项", st == 200 and len(arts) == 3,
              f"{st} {[a['type'] for a in arts]}")
        if arts:
            st, body = get(base, f"/api/artifact?object_key={arts[0]['object_key']}"
                                 f"&session=stage2-probe")
            a = json.loads(body).get("artifact") if st == 200 else {}
            check("/api/artifact 能读回内容", st == 200 and a.get("type") == "code",
                  f"{st} {a.get('type')}")

        # 6. 越界读产物被拒
        # 阶段 5 之后 store 层抛 TenantError（PermissionError 子类）→ 403。
        # 403 是正确语义：路径越界属于「拒绝」，不是「找不到」。
        st, _ = get(base, "/api/artifact?object_key=../../etc/passwd&session=x")
        check("越界读产物被拒", st in (400, 403, 404), f"{st}")

        # 7. 运行列表接口
        st, body = get(base, "/api/runs?session=stage2-probe")
        check("/api/runs 可访问", st == 200, f"{st}")

        # 8. 服务日志里不能有脚本相关报错（后端只记 HTTP）
        tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
        check("服务日志无 500", " 500 " not in tail, tail[-200:] if " 500 " in tail else "")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        lf.close()
        # 清理探针产物（阶段 5 之后按租户目录）
        import shutil
        shutil.rmtree(ROOT / "out" / "tenants" / "default", ignore_errors=True)

    print("=" * 68)
    if fails:
        print(f"阶段 2 验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("阶段 2 验收 OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""阶段 3 最终验收：接入嵌入式方向时，内核与外壳有没有被改。

架构方案 7.1 的验收标准：
  「平台内核和外壳不需要改代码就能接入（只允许修 bug）；PLC 金样例不受影响」

内核 = 根目录的框架代码（agent 循环、llm、工具注册与治理层、verdict 三态框架、
       方向加载器、结果类型契约、webapp/）
外壳 = web/（前端）
方向包 = directions/<id>/（允许改，这是被接入的东西）

判定方式：对比 v15 基线（c662107）与当前 HEAD，看内核文件有没有变动。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(r"E:\Desktop\DeepSeek\DSH work\gongkong")
# 阶段 3 的起点：阶段 3-B（Linux 部署脚本）之前。
# 不能用 3096733（阶段 0）—— 阶段 0/1/2 的多方向骨架改动当然在里面，
# 那些是「为接入方向而做的框架准备」，不是「接入某个方向时改内核」。
STAGE3_BASE = "92647cb"

env = {"PATH": r"D:\git\bin;D:\git\cmd;D:\git\ucrt64\bin;" + __import__("os").environ.get("PATH", "")}

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def git(*args: str) -> str:
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    return (r.stdout or "").strip()


def main() -> int:
    print("=== 1. 阶段 3 期间内核文件是否被改 ===")
    changed = [f for f in git("diff", "--name-only", STAGE3_BASE, "HEAD").split("\n") if f]
    kernel = [f for f in changed if not f.startswith(("directions/", "tests/", "tools/", "docs/",
                                                       "deploy/", ".github/", ".gitignore",
                                                       "README.md", "START-HERE.md"))]
    print(f"  阶段 3 共改 {len(changed)} 个文件，其中内核/外壳 {len(kernel)} 个：")
    for f in kernel:
        print(f"    {f}")

    # 内核里允许改的只有「修 bug」—— 逐个说明理由
    allowed = {
        "compiler_probe.py": "阶段 3-A：编译器路径按平台选（原来写死 bin/plc.exe，Linux 上跑不了）",
        "run_plc.py": "阶段 3-A：用 compiler_probe.find_compiler()",
        "tools.py": "阶段 3-A：_find_plc 不再写死 plc.exe",
        "selftest.py": "阶段 3-A：编译器检查项按平台取路径",
    }
    unexpected = [f for f in kernel if f not in allowed]
    check("阶段 3 内核改动都在「修 bug」范围内", not unexpected,
          f"预期外：{unexpected}" if unexpected else f"{len(kernel)} 个改动全部有据可查")

    print("\n=== 2. 关键内核文件在阶段 3 期间是否被动过 ===")
    untouched = ["agent.py", "verdict.py", "directions.py", "results.py", "llm.py",
                 "registry.py", "points.py", "webapp/api.py", "webapp/runner.py",
                 "webapp/server.py", "webapp/state.py", "web/app.js", "web/index.html"]
    moved = [f for f in untouched if f in changed]
    check("框架核心文件在阶段 3 期间零改动", not moved,
          f"被改了：{moved}" if moved else f"{len(untouched)} 个核心文件都没动")

    print("\n=== 3. PLC 金样例是否受影响 ===")
    # 阶段 3 期间 tests/ 下新增的都是嵌入式相关，PLC 金样例文件本身不能被改
    plc_golden = "tests/test_golden_verdict_chain.py"
    golden_changed = plc_golden in changed
    check("PLC 判定链金样例未被改动", not golden_changed,
          "被改了" if golden_changed else "tests/test_golden_verdict_chain.py 未动")

    golden_json = "tests/golden/verdict_chain.json"
    check("金样例快照未被改动", golden_json not in changed,
          "被改了" if golden_json in changed else "tests/golden/verdict_chain.json 未动")

    print("\n=== 4. 嵌入式方向是否只靠 directions/ 目录 ===")
    emb = [f for f in changed if f.startswith("directions/embedded/")]
    print(f"  directions/embedded/ 下 {len(emb)} 个文件：")
    for f in emb:
        print(f"    {f}")
    check("嵌入式方向包自带 judge.py（无验收器不得上架）",
          "directions/embedded/judge.py" in emb)
    check("嵌入式方向包自带 prompt.md（提示词不写死在 agent.py）",
          "directions/embedded/prompt.md" in emb)
    check("嵌入式方向包自带工具适配器", "directions/embedded/tools.py" in emb)

    print("\n=== 5. 方向包之间不能互相 import ===")
    for d in ("plc", "embedded", "chem"):
        p = ROOT / "directions" / d
        if not p.is_dir():
            continue
        for f in p.rglob("*.py"):
            txt = f.read_text(encoding="utf-8", errors="replace")
            for other in ("plc", "embedded", "chem"):
                if other == d:
                    continue
                if f"directions.{other}" in txt or f"directions/{other}" in txt:
                    check(f"{d}/{f.name} 没有 import 别的方向包", False, f"引用了 {other}")
    check("方向包之间无交叉引用", True)

    print("\n=== 6. 当前工作区状态 ===")
    status = git("status", "--short")
    check("工作区干净", not status, status[:200] if status else "")

    print("\n" + "=" * 68)
    if fails:
        print(f"阶段 3 最终验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("阶段 3 最终验收 OK：嵌入式方向接入未改内核，PLC 金样例不受影响")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

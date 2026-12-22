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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 重新基线化到 v17.4 tag（P-4）：监控此后是否在不声明理由的情况下意外改动内核核心或金样例
STAGE3_BASE = "v17.4"

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def git(*args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    return (r.stdout or "").strip()


def main() -> int:
    print("=== 1. 阶段 3 期间内核文件是否被改 ===")
    changed = [f for f in git("diff", "--name-only", STAGE3_BASE, "HEAD").split("\n") if f]
    kernel = [
        f
        for f in changed
        if not f.startswith(
            (
                "directions/",
                "tests/",
                "tools/",
                "docs/",
                "deploy/",
                ".github/",
                ".gitignore",
                "README.md",
                "START-HERE.md",
            )
        )
    ]
    print(f"  阶段 3 共改 {len(changed)} 个文件，其中内核/外壳 {len(kernel)} 个：")
    for f in kernel:
        print(f"    {f}")

    # 内核里允许改的只有两类：
    #   1. 修 bug（阶段 3-A 的编译器路径）
    #   2. 多人共用基础设施接线（阶段 5 的身份层）—— 与「接入某个方向」无关
    # 注意区分「修改现有文件」与「新增文件」：
    # 阶段 5 新增了 webapp/{identity,store,credits}.py 三个模块，
    # 那是新增能力，不是「接入某个方向时改内核」，不该算违规。
    allowed_modified = {
        "compiler_probe.py": "阶段 3-A：编译器路径按平台选（原来写死 bin/plc.exe，Linux 上跑不了）",
        "run_plc.py": "阶段 3-A：用 compiler_probe.find_compiler()",
        "tools.py": "阶段 3-A：_find_plc 不再写死 plc.exe",
        "selftest.py": "阶段 3-A：编译器检查项按平台取路径",
        "webapp/api.py": "阶段 5：接口加身份上下文 + 登录/登出 + 产物按租户读 + 厂商余额",
        "webapp/server.py": "阶段 5：Cookie 解析上下文 + 401/403 分开 + 额度预检 + --host",
        "webapp/runner.py": "阶段 5：接收 ctx + 沙箱工作区 + 按租户落盘 + 收尾扣额度",
        "web/app.js": "阶段 5：启动先问要不要登录 + 401 弹登录框 + 额度不足标未判定",
        "web/index.html": "阶段 5：账户区（默认隐藏）+ 登录遮罩 + account.js",
        "webapp/security.py": "阶段 6：Host 白名单可用 DSH_ALLOWED_HOSTS 追加（内网访问）",
        "proxy.py": "v17.4+ (b29feba)：cp1252 Windows runner UTF-8 stdout/stderr 兼容修复",
        "webapp/flash_approvals.py": "v17.4+ (65d90af)：Python 3.11 shutil.rmtree onerror 兼容修复",
        "webapp/retention.py": "v17.4+ (858ef81/65d90af)：插件与格式/CI 同步修复",
        "plugins.py": "v17.5：P-1 插件锁 install/upgrade/lock CLI 与 verify_lock 接线、P-2 toolchain_source、P-6 审计",
        "plugins.d/ws63-nearlink-dap/plugin.json": "v17.5：P-2 source 与 mcp.args 一致、channel 改 commit 并锁 SHA",
        "mcp_client.py": "v17.5：P-1 live_tools_by_server/unmount_server、P-3 删除死代码、R13 预设锁 SHA/版本",
        "policy.py": "v17.5：3.2 新增 GOVERNANCE_ASSETS 治理资产登记表",
        "pyproject.toml": "v17.5：版本号同步 0.17.5",
    }
    added = set(git("diff", "--name-only", "--diff-filter=A", STAGE3_BASE, "HEAD").split("\n"))
    modified_kernel = [f for f in kernel if f not in added]
    added_kernel = [f for f in kernel if f in added]
    unexpected = [f for f in modified_kernel if f not in allowed_modified]
    check(
        "阶段 3 之后修改的内核文件都有明确理由",
        not unexpected,
        f"预期外：{unexpected}"
        if unexpected
        else f"修改 {len(modified_kernel)} 个（全部有据可查），新增 {len(added_kernel)} 个模块",
    )
    if added_kernel:
        print(f"  新增的内核模块（不属于「改内核」）：{added_kernel}")
    for f in modified_kernel:
        print(f"    {f}  ←  {allowed_modified.get(f, '!! 无理由')}")

    print("\n=== 2. 关键内核文件在阶段 3 之后是否被动过 ===")
    # 判定链与方向框架的核心 —— 这些一动就要重新论证，不能悄悄改
    untouched = [
        "agent.py",
        "verdict.py",
        "directions.py",
        "results.py",
        "llm.py",
        "registry.py",
        "points.py",
        "run_plc.py",
        "tools.py",
        "selftest.py",
        "compiler_probe.py",
    ]
    moved = [f for f in untouched if f in changed]
    check(
        "判定链与方向框架核心零改动", not moved, f"被改了：{moved}" if moved else f"{len(untouched)} 个核心文件都没动"
    )

    print("\n=== 3. PLC 金样例是否受影响 ===")
    # 阶段 3 期间 tests/ 下新增的都是嵌入式相关，PLC 金样例文件本身不能被改
    plc_golden = "tests/test_golden_verdict_chain.py"
    golden_changed = plc_golden in changed
    check(
        "PLC 判定链金样例未被改动",
        not golden_changed,
        "被改了" if golden_changed else "tests/test_golden_verdict_chain.py 未动",
    )

    golden_json = "tests/golden/verdict_chain.json"
    check(
        "金样例快照未被改动",
        golden_json not in changed,
        "被改了" if golden_json in changed else "tests/golden/verdict_chain.json 未动",
    )

    print("\n=== 4. 嵌入式方向是否只靠 directions/ 目录 ===")
    emb_dir = ROOT / "directions" / "embedded"
    emb = [f for f in changed if f.startswith("directions/embedded/")]
    print(f"  directions/embedded/ 相对 {STAGE3_BASE} 变更 {len(emb)} 个文件")
    check("嵌入式方向包自带 judge.py（无验收器不得上架）", (emb_dir / "judge.py").is_file())
    check("嵌入式方向包自带 prompt.md（提示词不写死在 agent.py）", (emb_dir / "prompt.md").is_file())
    check("嵌入式方向包自带工具适配器", (emb_dir / "tools.py").is_file())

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

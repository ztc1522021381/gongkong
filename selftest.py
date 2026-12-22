"""离线自检：直接调工具，不经过模型。命令行和 Web 控制台共用这一份。

每一项返回 {"name", "ok", "detail"}；调用方负责渲染和退出码 ——
只要有一项失败，自检就必须算失败（以前是"打印失败但返回 0"）。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import registry
import run_plc
from tools import build_toolbox

HERE = Path(__file__).resolve().parent

GOOD = "PROGRAM Main\nVAR\n Start : BOOL;\n Motor : BOOL;\nEND_VAR\n Motor := Start;\nEND_PROGRAM"
BAD = "PROGRAM Main\nVAR\n Start : BOOL;\nEND_VAR\n Start :=\nEND_PROGRAM"


def run_checks() -> list[dict]:
    """跑全部检查项，返回结果列表。"""
    import compiler_probe

    out: list[dict] = []

    def step(name: str, ok, detail: str = "") -> None:
        out.append({"name": name, "ok": bool(ok), "detail": detail})

    plc = compiler_probe.find_compiler(HERE)
    cst = compiler_probe.compiler_status(plc)
    step(
        f"编译器 {plc.name}",
        cst["ok"],
        f"sha256={cst.get('sha256')}"
        if cst["ok"]
        else f"不可用：{cst['reason']}"
        + (
            f"（LFS 指针 oid={cst.get('pointer_oid')}，声明大小 {cst.get('pointer_declared_size')}）"
            if cst.get("pointer")
            else ""
        ),
    )
    if not cst["ok"]:
        # 编译器不可用时后面的项跑不了：明确说「跳过」，不要假装通过
        step("llvmlite", False, "编译器不可用，未检查")
        return out
    try:
        import llvmlite

        step("llvmlite", True, llvmlite.__version__)
    except ImportError as e:  # 没有 JIT，后面的项跑不了
        step("llvmlite", False, str(e))
        return out

    # 临时目录当"没有绑定点表的项目"用：独立判定应当明说"未执行"，而不是假装通过
    tmp = Path(tempfile.mkdtemp(prefix="plc-selftest-"))
    try:
        box = build_toolbox(tmp, run_plc)
        names = [s["function"]["name"] for s in box.schemas()]
        step("工具集", len(names) == 6, ", ".join(names))

        r1 = box.call("validate_st", {"source": GOOD})
        step("正确代码校验", r1.ok, "PASS" if r1.ok else (r1.content or "")[:120])

        r2 = box.call("validate_st", {"source": BAD})
        step("错误代码应失败", (not r2.ok) and bool(r2.data.get("errors")), (r2.content or "")[:120])

        sim = box.call(
            "simulate_st",
            {
                "source": GOOD,
                "cycles": 6,
                "inputs": {"2": {"Start": 1}, "3": {"Start": 0}, "5": {"Start": 0}},
                "expect": {"2": {"Motor": 1}},
            },
        )
        step("布尔联锁仿真", sim.ok, (sim.content or "").split("\n")[0])
        ind = (sim.data or {}).get("independent") or {}
        step("未绑定点表时明说未判定", ind.get("ran") is False and bool(ind.get("note")), str(ind)[:160])

        esc = box.call("read_file", {"name": "../../evil.st"})
        step("越界读取被拦", (not esc.ok) and "拒绝" in (esc.content or ""), (esc.content or "")[:80])

        sv = box.call("save_file", {"name": "../../evil.st", "source": GOOD})
        written = Path(sv.data.get("path", "")) if sv.ok else None
        inside = bool(written) and written.resolve().parent == box.project_dir.resolve() and written.name == "agent.st"
        step("候选版只落在项目内", sv.ok and inside, str(written))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 独立判定接线：拿一个真实项目跑一次，independent.ran 必须是 True
    projs = registry.list_projects()
    if not projs:
        step("独立判定接线", False, "projects/ 下没有项目")
        return out
    pid = projs[0]["id"]
    pbox = build_toolbox(registry.project_dir(pid), run_plc)
    ps = pbox.call("simulate_st", {"source": registry.load_source(pid), "cycles": 5})
    pind = (ps.data or {}).get("independent") or {}
    step("独立判定接线", bool(pind.get("ran")), f"{pid}: {str(pind)[:160]}")

    # 规则四态：不给联锁激励时必须判未判定，工具文案不得出现「仿真通过」
    step(
        "无激励时必须未判定",
        (ps.data or {}).get("verdict") == "undetermined" and "仿真通过" not in (ps.content or ""),
        f"verdict={(ps.data or {}).get('verdict')} · {(ps.content or '').splitlines()[0][:70]}",
    )

    # 验收闸门：没有 pass 验收包时，接受候选版必须被拒
    import registry as _reg

    d = _reg.project_dir(pid)
    cand = d / "agent.st"
    existed = cand.exists()
    if not existed:
        cand.write_text(registry.load_source(pid), encoding="utf-8")
    try:
        _reg.accept_agent_code(pid, gate={"verdict": "undetermined", "run_id": "selftest"})
        step("未判定时拒绝接受候选版", False, "闸门没拦住")
    except PermissionError:
        step("未判定时拒绝接受候选版", cand.exists(), "PermissionError，符合预期")
    finally:
        if not existed:
            cand.unlink(missing_ok=True)
    return out


def failed(results: list[dict]) -> list[dict]:
    return [r for r in results if not r["ok"]]


def main() -> int:
    """命令行入口：打印每一项，任何一项失败就返回非零。

    Windows 控制台默认 GBK，中文会抛 UnicodeEncodeError 让脚本崩掉而不是返回非零。
    这里把 stdout 重配成 UTF-8（errors=replace），保证在任何代码页下都能跑完并给出结论。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    results = run_checks()
    for r in results:
        print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['name']}" + (f"  {r['detail']}" if r["detail"] else ""))
    bad = failed(results)
    print("=" * 68)
    if bad:
        print(f"SELFTEST FAILED: {len(bad)}/{len(results)} 项不通过 -> " + "、".join(r["name"] for r in bad))
        return 1
    print(f"SELFTEST OK: {len(results)}/{len(results)} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

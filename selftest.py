"""离线自检：直接调工具，不经过模型。命令行和 Web 控制台共用这一份。

每一项返回 {"name", "ok", "detail"}；调用方负责渲染和退出码 ——
只要有一项失败，自检就必须算失败（以前是"打印失败但返回 0"）。
"""
from __future__ import annotations

import shutil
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
    out: list[dict] = []

    def step(name: str, ok, detail: str = "") -> None:
        out.append({"name": name, "ok": bool(ok), "detail": detail})

    plc = HERE / "bin" / "plc.exe"
    step("编译器 plc.exe", plc.exists(), plc.name if plc.exists() else f"缺失：{plc}")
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
    return out


def failed(results: list[dict]) -> list[dict]:
    return [r for r in results if not r["ok"]]

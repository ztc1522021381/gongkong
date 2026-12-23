"""阶段 5-I/J 验收：沙箱真接线 —— 并发运行不互相覆盖，跑完工作区销毁。

用 stub LLM 并发跑两个同项目运行，验证：
  1. 两个沙箱目录不同
  2. 各自写的 agent.st 互不干扰
  3. 跑完两个沙箱都被销毁
  4. 候选版归档到 out/runs/
  5. 项目目录的 main.st 不被改动
  6. 孤儿清理只删老的
"""

from __future__ import annotations

import queue
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from webapp import runner  # noqa: E402
from webapp import sandbox as SB  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


class _Stub:
    """桩 LLM：只跑一次 simulate_st 就结束。

    stream_fn 的真实签名是 (messages, tools=None) —— 见 llm.make_stream_fn。
    """

    def __init__(self, tag: str):
        self.tag = tag
        self.turns_used = 1
        self.tool_calls_total = 1
        self.usage_total = {"total_tokens": 10}

    def __call__(self, messages, tools=None):
        from llm import StreamDone, ToolCallRequest

        async def gen():
            src = f"PROGRAM Main\nVAR\n  x : INT;\nEND_VAR\n  x := {self.tag};\nEND_PROGRAM\n"
            # 候选版要靠 save_file 落盘（simulate_st 不写文件）
            yield StreamDone(
                text="写好了",
                tool_calls=[ToolCallRequest(id="c1", name="save_file", arguments={"name": "agent.st", "source": src})],
                usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            )

        return gen()


def _install_stub(monkey_tag: str) -> None:
    runner.llm.LlmConfig = type("C", (), {"load": staticmethod(lambda _r: None)})
    runner.llm.make_stream_fn = lambda _cfg: _Stub(monkey_tag)


def _drain(q: "queue.Queue[dict]") -> list[dict]:
    events = []
    while True:
        try:
            it = q.get(timeout=60)
        except queue.Empty:
            break
        if it is None:
            break
        events.append(it)
    return events


def main() -> int:
    task = "q1"
    main_st_before = (ROOT / "projects" / task / "main.st").read_text(encoding="utf-8")
    # 清掉历史候选版与历史归档（否则上一次运行留下的会干扰断言）
    for f in ("agent.st", "agent.prev.st.bak"):
        p = ROOT / "projects" / task / f
        if p.exists():
            p.unlink()
    runs = ROOT / "out" / "runs"
    if runs.exists():
        shutil.rmtree(runs, ignore_errors=True)
    if SB.SANDBOX_ROOT.exists():
        shutil.rmtree(SB.SANDBOX_ROOT, ignore_errors=True)

    try:
        # ---------- 1. 单次运行：沙箱创建与销毁 ----------
        _install_stub("1")
        q: "queue.Queue[dict]" = queue.Queue()
        runner.run_task_blocking(task, q, None, "plc", "sb-single", None)
        events = _drain(q)
        start = next((e for e in events if e.get("kind") == "start"), {})
        fin = next((e for e in events if e.get("kind") == "finish"), None)
        check("单次运行完成", fin is not None, f"events={[e.get('kind') for e in events][:6]}")
        check("start 事件报告用了沙箱", start.get("sandbox") is True, f"{start.get('sandbox')}")
        check(
            "跑完沙箱已销毁",
            not SB.SANDBOX_ROOT.exists() or not any(SB.SANDBOX_ROOT.iterdir()),
            f"残留={[d.name for d in SB.SANDBOX_ROOT.iterdir()] if SB.SANDBOX_ROOT.exists() else []}",
        )
        check(
            "项目 main.st 未被改动",
            (ROOT / "projects" / task / "main.st").read_text(encoding="utf-8") == main_st_before,
        )

        # ---------- 2. 并发两次运行：互不覆盖 ----------
        results: dict[str, list[dict]] = {}
        errors: dict[str, str] = {}

        def run(tag: str) -> None:
            try:
                _install_stub(tag)
                qq: "queue.Queue[dict]" = queue.Queue()
                runner.run_task_blocking(task, qq, None, "plc", f"sb-{tag}", None)
                results[tag] = _drain(qq)
            except Exception as e:  # noqa: BLE001
                errors[tag] = f"{type(e).__name__}: {e}"

        t1 = threading.Thread(target=run, args=("A",))
        t2 = threading.Thread(target=run, args=("B",))
        t1.start()
        time.sleep(0.4)
        t2.start()
        t1.join(timeout=120)
        t2.join(timeout=120)

        check("并发两次都跑完", set(results) == {"A", "B"} and not errors, f"results={sorted(results)} errors={errors}")

        # 并发时两个沙箱必须同时存在过（各自独立）
        # 用归档目录验证：两次运行的候选版各自归档。
        # 归档目录名是 run_id_hint（含启动时间戳），两次运行时间戳不同。
        runs_dir = ROOT / "out" / "runs"
        arch = sorted(p for p in runs_dir.glob("*/agent.st")) if runs_dir.exists() else []
        check("两次运行都归档了候选版", len(arch) >= 2, f"归档 {len(arch)} 份")
        contents = [p.read_text(encoding="utf-8") for p in arch]
        has_a = any("x := A;" in c for c in contents)
        has_b = any("x := B;" in c for c in contents)
        check("两份候选版内容不同（没互相覆盖）", has_a and has_b, f"A={has_a} B={has_b} 共 {len(contents)} 份")

        check(
            "并发后沙箱全部销毁",
            not SB.SANDBOX_ROOT.exists() or not any(SB.SANDBOX_ROOT.iterdir()),
            f"残留={[d.name for d in SB.SANDBOX_ROOT.iterdir()] if SB.SANDBOX_ROOT.exists() else []}",
        )

        # ---------- 2b. 候选版必须能被「接受」流程读到 ----------
        # 沙箱销毁后，接受读的是 projects/<id>/agent.st（registry.agent_source）。
        # 只归档到 out/runs/ 会让接受流程找不到候选版 —— 这条守护那个回归。
        cand_path = ROOT / "projects" / task / "agent.st"
        check(
            "候选版回写到 projects/<id>/agent.st（接受流程的入口）",
            cand_path.is_file() and "PROGRAM Main" in cand_path.read_text(encoding="utf-8"),
            f"exists={cand_path.is_file()}",
        )
        import registry

        check(
            "registry.agent_source 能读到候选版",
            bool(registry.agent_source(task)),
            f"{str(registry.agent_source(task))[:40]}",
        )

        # ---------- 2c. 验收包写读路径必须一致 ----------
        # runner 用 store.write_acceptance 写 out/tenants/<tenant>/runs/；
        # 读方必须也走 store（verdict.latest_acceptance 找 out/runs/ 读不到）。
        # 读不到的后果：界面拿不到验收包 + code_action 的 code_sha256 比对被静默跳过。
        from webapp import identity as I
        from webapp import store as ST

        ST.ROOT = ROOT
        ctx = I.anonymous_context("sb-check")
        # 用未来的时间戳，确保它比其他真实运行的包「更新」
        ST.write_acceptance(
            ctx,
            "sb-run",
            {
                "run_id": "sb-run",
                "project_id": task,
                "verdict": "pass",
                "finished_at": "2030-01-01T00:00:00+0800",
                "artifacts": {"code_sha256": "ab" * 32},
            },
        )
        pkg = ST.latest_acceptance(ctx, task)
        check(
            "验收包写读路径一致（store 写 → store 读）",
            pkg is not None and pkg.get("run_id") == "sb-run",
            f"读到 {pkg.get('run_id') if pkg else None}",
        )
        # ISO 字符串时间必须能排序（早期用 float() 硬转会失败）
        check(
            "ISO 时间戳能正确排序",
            pkg is not None and pkg.get("run_id") == "sb-run",
            f"{pkg.get('finished_at') if pkg else None}",
        )
        other = I.Context("other-tenant", "u", "s")
        check("验收包跨租户读不到", ST.latest_acceptance(other, task) is None, f"{ST.latest_acceptance(other, task)}")
        shutil.rmtree(ROOT / "out" / "tenants" / "default", ignore_errors=True)
        shutil.rmtree(ROOT / "out" / "tenants" / "other-tenant", ignore_errors=True)

        # ---------- 2d. acceptance_get 必须走 store（不是 verdict.load_acceptance）----------
        # 同一类问题：runner 写 out/tenants/，读方找 out/runs/ 读不到。
        from webapp import api as API
        import inspect

        src_get = inspect.getsource(API.acceptance_get)
        check(
            "acceptance_get 走 store 读验收包（不是只读 out/runs/）",
            "store.read_acceptance" in src_get,
            "用 verdict.load_acceptance 会读不到 runner 写的租户路径",
        )
        src_acc = inspect.getsource(API.acceptance_latest)
        check("acceptance_latest 走 store 读验收包", "store.latest_acceptance" in src_acc)
        src_act = inspect.getsource(API.code_action)
        check(
            "code_action 的闸门走 store 读验收包（否则 code_sha256 比对被跳过）", "store.latest_acceptance" in src_act
        )

        # ---------- 2e. 沙箱清单含 spec.draft.json，且不把旧 agent.st 伪装成本次保存（阶段 1.1） ----------
        check(
            "沙箱隔离旧候选版（agent.st 不在 SOURCE_FILES，spec.draft.json 保留）",
            "spec.draft.json" in SB.SOURCE_FILES and "agent.st" not in SB.SOURCE_FILES,
            f"SOURCE_FILES={SB.SOURCE_FILES}",
        )

        # ---------- 2f. code_source 来自冻结的 Subject（不退回尚未回写的 agent_source，阶段 1.1） ----------
        import inspect as _i

        target_fn = getattr(runner, "_run_task_blocking_inner", runner.run_task_blocking)
        runner_src = _i.getsource(target_fn)
        check(
            "code_source 判定来自冻结的 Subject（阶段 1.1）",
            "subject = _evidence.freeze_plc" in runner_src and "cand = subject.source" in runner_src,
            "收尾应只认沙箱冻结的 Subject",
        )

        # ---------- 3. 孤儿清理 ----------
        src = ROOT / "projects" / task
        fresh = SB.Sandbox("orphan-fresh", src).create()
        stale = SB.Sandbox("orphan-stale", src).create()
        import os

        old = time.time() - 10 * 3600
        os.utime(stale.path, (old, old))
        r = SB.cleanup_orphans(max_age_s=6 * 3600)
        check(
            "孤儿清理只删老的",
            fresh.path.exists() and not stale.path.exists(),
            f"removed={r['removed']} kept={r['kept']}",
        )
        fresh.destroy()

        # ---------- 4. 沙箱自检 ----------
        sc = SB.self_check()
        check("沙箱自检全过", sc.get("ok") is True, f"{sc.get('error') or ''}")
    finally:
        # 清理验收产物
        for f in ("agent.st", "agent.prev.st.bak"):
            p = ROOT / "projects" / task / f
            if p.exists():
                p.unlink()
        shutil.rmtree(SB.SANDBOX_ROOT, ignore_errors=True)
        runs = ROOT / "out" / "runs"
        if runs.exists():
            for d in runs.iterdir():
                if d.is_dir() and d.name.startswith(("q1-", "orphan-")):
                    shutil.rmtree(d, ignore_errors=True)

    print("=" * 68)
    if fails:
        print(f"沙箱验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("沙箱验收 OK：并发不串、跑完销毁、候选版归档、孤儿清理")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""阶段 1.4 & 1.5 回归测试：
- 1.4：specgen._check 使用 verdict.compare_value 做数值比较（50 vs 50.9 必须失败）
- 1.5：replay.run 和 specgen._run 使用独立临时目录，并发不抢文件
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import replay  # noqa: E402
import specgen  # noqa: E402


def test_14_analog_expect_uses_numeric_compare_not_int_truncation():
    trace_50_9 = [{"cycle": 1, "state": {"Temp": 50.9, "Valve": True}}]
    ok_bad, msg_bad = specgen._check(trace_50_9, {1: {"Temp": 50}})
    assert ok_bad is False, f"50.9 不应被 int() 截断成 50 判通过：{msg_bad}"

    trace_50_0 = [{"cycle": 1, "state": {"Temp": 50.0, "Valve": True}}]
    ok_good, msg_good = specgen._check(trace_50_0, {1: {"Temp": 50, "Valve": 1}})
    assert ok_good is True, msg_good


def test_14_analog_expect_supports_op_and_tol_dict():
    trace = [{"cycle": 1, "state": {"Temp": 50.3}}]
    ok_tol, _ = specgen._check(trace, {1: {"Temp": {"op": "=", "value": 50.0, "tol": 0.5}}})
    assert ok_tol is True
    ok_strict, _ = specgen._check(trace, {1: {"Temp": {"op": ">=", "value": 51.0}}})
    assert ok_strict is False


def test_15_specgen_run_uses_isolated_temp_dir(tmp_path, monkeypatch):
    seen_paths: list[str] = []
    lock = threading.Lock()
    monkeypatch.setattr(specgen, "TEST_DIR", tmp_path)

    def _fake_sim(st_path, cycles, inj, plc_exe):
        content = Path(st_path).read_text(encoding="utf-8")
        with lock:
            seen_paths.append(str(st_path))
        assert Path(st_path).is_file()
        return {"trace": [{"cycle": 1, "state": {"tag": content}}]}

    import run_plc

    monkeypatch.setattr(run_plc, "simulate_in_subprocess", _fake_sim)
    results: list[tuple[str, str]] = []

    def _worker(tag: str) -> None:
        tr = specgen._run(f"PROGRAM {tag}\nEND_PROGRAM\n", 1, {})
        results.append((tag, tr[0]["state"]["tag"]))

    t1 = threading.Thread(target=_worker, args=("A",))
    t2 = threading.Thread(target=_worker, args=("B",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(set(seen_paths)) == 2, f"并发两次 _run 不应共用同一个文件：{seen_paths}"
    assert all(not Path(p).exists() for p in seen_paths), "临时目录用完应立即删除"
    for tag, got in results:
        assert f"PROGRAM {tag}" in got


def test_15_replay_run_uses_isolated_temp_dir(tmp_path, monkeypatch):
    seen_paths: list[str] = []
    monkeypatch.setattr(replay, "REPLAY_DIR", tmp_path)
    monkeypatch.setattr(replay.registry, "load_spec", lambda _task: {"points": [], "interlocks": [], "safety": []})
    monkeypatch.setattr(replay.points, "parse_st_vars", lambda _src: set())
    monkeypatch.setattr(replay.points, "summarize", lambda _tr, _sp: {})
    monkeypatch.setattr(replay.points, "check_consistency", lambda _sp, _src: {"ok": True})

    def _fake_sim(st_path, cycles, inj, plc_exe):
        seen_paths.append(str(st_path))
        assert Path(st_path).is_file()
        return {"pou": "Main", "fields": [], "trace": []}

    monkeypatch.setattr(replay.run_plc, "simulate_in_subprocess", _fake_sim)
    replay.run("q1", "PROGRAM A\nEND_PROGRAM\n", 1, {})
    replay.run("q1", "PROGRAM B\nEND_PROGRAM\n", 1, {})

    assert len(set(seen_paths)) == 2, f"replay.run 不应再用固定路径 {{task}}.st：{seen_paths}"
    assert all(not Path(p).exists() for p in seen_paths), "replay 临时目录用完应立即删除"

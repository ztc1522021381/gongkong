"""重放仿真 + 故障台账。

重放模型（确定性）
------------------
PLC 仿真每个扫描周期把「注入表」里该周期的值写进输入区，然后跑一次 POU；
没注入的周期，输入保持上一周期的值（锁存）。
所以手操台的每次操作只是往注入表追加一条 {周期: {变量: 值}}，再从第 0 周期
整体重放，评委看到的每一步都可以复现、可以回退。

故障台账 out/faults.jsonl，一行一条：
    {"at","task","source","kind","name","cycle","detail","action"}
    source : replay(手操台回放) | agent(模型跑 simulate_st 的违约)
    kind   : interlock_violation(联锁缺失=红) | input_alarm(联锁动作=橙)
             | sim_violation(agent 断言违约) | validate_fail
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import points
import registry
import run_plc
from gk.kernel import paths as gk_paths

HERE = gk_paths.repo_root()
OUT = gk_paths.out_dir()
FAULTS = OUT / "faults.jsonl"
REPLAY_DIR = OUT / "_replay"

# 例题的一键演示注入表放在这里；导入项目的演示表从 spec.demo 取
DEMO_PROJECTS = ("q1", "q2", "q3")

# 每题「一键演示」注入表：评委点启动就能看完整流程跑通
DEMO: dict[str, dict] = {
    "q1": {
        "cycles": 300,
        "injections": {
            "1": {"DoorLocked": 1, "LevelLow": 1},
            "3": {"StartBtn": 1},
            "6": {"StartBtn": 0},
            "20": {"LevelHigh": 1},
            "110": {"LevelLow": 0, "LevelHigh": 0},
            "240": {"StopBtn": 1},
            "243": {"StopBtn": 0},
        },
    },
    "q2": {
        "cycles": 420,
        "injections": {
            "1": {"SafetyDoor": 1, "EStop": 1, "CylDown": 1, "VfdReady": 1},
            "3": {"StartBtn": 1},
            "6": {"StartBtn": 0},
            "10": {"PartAtEntry": 1},
            "212": {"CylUp": 1},
            "265": {"PartAtEntry": 0, "CylUp": 0, "CylDown": 1},
            "400": {"StopBtn": 1},
            "403": {"StopBtn": 0},
        },
    },
    "q3": {
        "cycles": 130,
        "injections": {
            "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0},
            "3": {"StartBtn": 1},
            "6": {"StartBtn": 0},
            "10": {"PurgeDone": 1},
            "20": {"SysPress": 8.0},
            "30": {"BedTemp": 420.0},
            "50": {"BedTemp": 460.0},
            "70": {"BedTemp": 440.0},
            "80": {"StopBtn": 1},
            "83": {"StopBtn": 0},
        },
    },
}


def project_source(task: str) -> str:
    return registry.load_source(task)


def normalize_injections(inj: dict | None) -> dict[str, dict]:
    """{"3": {"StartBtn": 1}} → 键全部规范成十进制字符串，值转 float/int。"""
    out: dict[str, dict] = {}
    for k, v in (inj or {}).items():
        try:
            key = str(int(k))
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict):
            continue
        vals = {}
        for name, val in v.items():
            if isinstance(val, bool):
                vals[name] = int(val)
            elif isinstance(val, (int, float, str)):
                try:
                    vals[name] = int(val) if str(val).lstrip("-").isdigit() else float(val)
                except ValueError:
                    continue
        if vals:
            out[key] = vals
    return out


def run(task: str, source: str, cycles: int, injections: dict | None, plc_exe: Path | None = None) -> dict:
    """跑一次重放，返回 trace + 汇总。编译失败抛 RuntimeError(原文)。"""
    import tempfile

    spec = registry.load_spec(task)
    inj = normalize_injections(injections)
    # 注入的变量必须在当前程序里（agent 改过变量名时点表可能对不上），否则子进程会炸出不友好的堆栈
    stvars = points.parse_st_vars(source)
    unknown = sorted({name for vals in inj.values() for name in vals if name not in stvars})
    if unknown:
        raise RuntimeError(f"注入的变量 {', '.join(unknown)} 不在当前程序里：点表与代码不一致，请检查 ST 变量名")
    REPLAY_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="replay-", dir=str(REPLAY_DIR)) as tmp:
            st_path = Path(tmp) / "main.st"
            st_path.write_text(source, encoding="utf-8")
            r = run_plc.simulate_in_subprocess(st_path, int(cycles), inj, plc_exe)
    except RuntimeError as e:
        # 只保留子进程输出的第一行有效信息，去掉 traceback 噪音
        lines = [ln for ln in str(e).splitlines() if ln.strip() and not ln.strip().startswith(("File ", "    "))]
        raise RuntimeError(" | ".join(lines)[:1500] or "仿真失败") from e
    summary = points.summarize(r.get("trace") or [], spec)
    summary["consistency"] = points.check_consistency(spec, source)
    return {
        "task": task,
        "pou": r.get("pou"),
        "fields": r.get("fields") or [],
        "trace": r.get("trace") or [],
        "cycles": int(cycles),
        "injections": inj,
        "scan_ms": spec.get("scan_ms", 10),
        "summary": summary,
    }


# ------------------------------------------------------------------ 台账 ----
def _key(task: str, kind: str, name: str, detail: str) -> str:
    return hashlib.sha1(f"{task}|{kind}|{name}|{detail}".encode(), usedforsecurity=False).hexdigest()[:16]


def log_faults(rows: list[dict]) -> int:
    """写台账（加锁保护与 clear_faults 并发）；同一 (task,kind,name,detail) 10 分钟内只记一次。"""
    from io_util import path_lock

    if not rows:
        return 0
    with path_lock(FAULTS):
        FAULTS.parent.mkdir(parents=True, exist_ok=True)
        recent: dict[str, float] = {}
        if FAULTS.exists():
            for line in FAULTS.read_text(encoding="utf-8").splitlines()[-300:]:
                try:
                    r = json.loads(line)
                    recent[r["_k"]] = r["_t"]
                except Exception:  # noqa: BLE001
                    continue
        now = time.time()
        n = 0
        with FAULTS.open("a", encoding="utf-8") as fh:
            for r in rows:
                k = _key(r["task"], r["kind"], r.get("name", ""), r.get("detail", ""))
                if now - recent.get(k, 0) < 600:
                    continue
                row = dict(r)
                row["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                row["_k"] = k
                row["_t"] = now
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                n += 1
        return n


def read_faults(task: str | None = None, limit: int = 200) -> list[dict]:
    from io_util import path_lock

    if not FAULTS.exists():
        return []
    with path_lock(FAULTS):
        raw_lines = FAULTS.read_text(encoding="utf-8").splitlines()
    rows = []
    for line in raw_lines:
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if task and r.get("task") != task:
            continue
        r.pop("_k", None)
        r.pop("_t", None)
        rows.append(r)
    return rows[-limit:][::-1]


def clear_faults(task: str | None = None) -> int:
    """清台账（加锁 + 原子写）；给了 task 只清该题。返回删掉的行数。"""
    from io_util import atomic_write_text, path_lock

    with path_lock(FAULTS):
        if not FAULTS.exists():
            return 0
        lines = FAULTS.read_text(encoding="utf-8").splitlines()
        keep, n = [], 0
        for line in lines:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if task is None or r.get("task") == task:
                n += 1
                continue
            keep.append(line)
        atomic_write_text(FAULTS, "\n".join(keep) + ("\n" if keep else ""))
        return n


def rows_from_summary(task: str, summary: dict, source: str = "replay") -> list[dict]:
    """把 summarize() 的结果翻译成台账行。"""
    rows: list[dict] = []
    for e in summary.get("interlocks", []):
        if e["severity"] == "violation":
            f = e["fails"][0]
            rows.append(
                {
                    "task": task,
                    "source": source,
                    "kind": "interlock_violation",
                    "name": e["name"],
                    "cycle": e["cycle"],
                    "detail": f"周期 {e['cycle']} {e['trigger']['tag']}={e['trigger']['value']} 后，"
                    f"{f['tag']} 期望 {f['expected']} 实际 {f['actual']}",
                    "action": e["action"],
                }
            )
        else:
            rows.append(
                {
                    "task": task,
                    "source": source,
                    "kind": "input_alarm",
                    "name": e["name"],
                    "cycle": e["cycle"],
                    "detail": f"周期 {e['cycle']} 联锁条件成立（{e['trigger']['tag']}={e['trigger']['value']}），程序响应正确",
                    "action": e["action"],
                }
            )
    seen = {(r["name"], r["cycle"]) for r in rows}
    for a in summary.get("input_alarms", []):
        if (a["cn"], a["cycle"]) in seen:
            continue
        rows.append(
            {
                "task": task,
                "source": source,
                "kind": "input_alarm",
                "name": a["cn"],
                "cycle": a["cycle"],
                "detail": f"周期 {a['cycle']} {a['addr']} {a['tag']} 变为 {a['value']}：{a['alarm']}",
                "action": a["action"],
            }
        )
    for v in summary.get("violations", []):
        rows.append(
            {
                "task": task,
                "source": source,
                "kind": "sim_violation",
                "name": "断言违约",
                "cycle": v.get("cycle"),
                "detail": f"周期 {v.get('cycle')} {v.get('var')} 期望 {v.get('expected')} 实际 {v.get('actual')}",
                "action": "按题意修正 ST 后重新仿真",
            }
        )
    for s in summary.get("safety", []):
        act = "、".join(f"{k}={v}" for k, v in (s.get("actual") or {}).items())
        rows.append(
            {
                "task": task,
                "source": source,
                "kind": "safety_violation",
                "name": s.get("name") or "安全违规",
                "cycle": s.get("cycle"),
                "detail": f"周期 {s.get('cycle')} 出现 {act}；规则：{s.get('rule', '')}",
                "action": s.get("action") or "立即排查",
            }
        )
    return rows


def agent_violation_rows(task: str, viol: list[dict]) -> list[dict]:
    return [
        {
            "task": task,
            "source": "agent",
            "kind": "sim_violation",
            "name": "断言违约",
            "cycle": v.get("cycle"),
            "detail": f"周期 {v.get('cycle')} {v.get('var')} 期望 {v.get('expected')} 实际 {v.get('actual')}",
            "action": "按题意修正 ST 后重新仿真",
        }
        for v in viol
        if isinstance(v, dict)
    ]

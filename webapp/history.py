"""运行历史与通过率统计。

口径写死在这里，接口和界面共用同一份：
- 只有"完整跑完并判定过"的记录才算一次运行。
- 通过率分子 = verdict == pass 的次数；分母 = 非录播次数。
- undetermined（未判定）单独计数，**不得计入通过分子**，文案固定「未判定 N 次（不得计入通过）」。
- degraded（agent 超时后回放上一次历史）是录播，不是本次结论：既不算通过，
  也不进通过率分母，单独计数。
- 没有 acceptance_version 的旧行是旧口径（bool(ran) 驱动通过），显式标为
  「旧口径，不可用于验收」，也不计入新通过率。
"""

from __future__ import annotations

import json

from gk.kernel import paths as gk_paths

HERE = gk_paths.repo_root()
HISTORY = gk_paths.out_dir() / "history.jsonl"
AUDIT = gk_paths.out_dir() / "audit.jsonl"


def append_history(row: dict) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_history(limit: int = 40) -> list[dict]:
    if not HISTORY.exists():
        return []
    rows: list[dict] = []
    for line in HISTORY.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:][::-1]


def row_verdict(r: dict) -> str:
    """取一行记录的结论。旧行没有 verdict 字段 → legacy（不可用于验收）。"""
    v = r.get("verdict")
    if v in ("pass", "fail", "undetermined"):
        return v
    return "legacy"


def compute_stats(rows: list[dict]) -> dict:
    """按上面的口径算统计。纯函数，方便单测。"""
    verified = [r for r in rows if not r.get("degraded")]
    degraded = [r for r in rows if r.get("degraded")]
    by_task: dict[str, dict] = {}
    for r in verified:
        k = r.get("task", "?")
        s = by_task.setdefault(
            k,
            {
                "runs": 0,
                "pass": 0,
                "fail": 0,
                "undetermined": 0,
                "legacy": 0,
                "secs": [],
                "turns": [],
                "tools": [],
                "faults": 0,
            },
        )
        s["runs"] += 1
        s[row_verdict(r)] += 1
        s["secs"].append(r.get("seconds") or 0)
        s["turns"].append(r.get("turns") or 0)
        s["tools"].append(r.get("tool_calls") or 0)
        s["faults"] += (r.get("faults") or {}).get("total_faults", 0)
    for s in by_task.values():
        n = s["runs"] or 1
        s["avg_secs"] = round(sum(s["secs"]) / n, 1)
        s["avg_turns"] = round(sum(s["turns"]) / n, 1)
        s["avg_tools"] = round(sum(s["tools"]) / n, 1)
        s.pop("secs")
        s.pop("turns")
        s.pop("tools")
    passed = sum(1 for r in verified if row_verdict(r) == "pass")
    failed = sum(1 for r in verified if row_verdict(r) == "fail")
    undetermined = sum(1 for r in verified if row_verdict(r) == "undetermined")
    legacy = sum(1 for r in verified if row_verdict(r) == "legacy")
    return {
        "total": len(verified),
        "passed": passed,
        "failed": failed,
        "undetermined": undetermined,
        "legacy": legacy,
        "degraded": len(degraded),
        "pass_rate": round(passed / len(verified) * 100, 1) if verified else None,
        "by_task": by_task,
    }

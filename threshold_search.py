"""阈值自搜索（threshold search）：模型不动，只反复改"早期热故障识别"的判定阈值与结论句模板。

这不是"递归自我改进"：模型本身不变、每轮最多改 3 个数或几句措辞、打分由固定程序完成。
它就是一次带约束的阈值搜索，所以名字里不再用 RSI（RSI 在本项目里只指趋势预警用的相对强弱指标）。

每一轮：
  1. 提案（Propose）：模型看到 当前 harness + 训练段逐段评测结果 + 改进记忆（之前每轮改了什么、为什么、结果），
     提出最多 3 项修改（阈值 / 结论句模板）。
  2. 剪枝（Prune）：越界、无变化、超过 3 项、改到不允许的字段 → 直接拒绝，不进评测。
  3. 评测（Evaluate）：训练段（4 段）+ 盲测段（8 段，模型看不到参数）都打分。
  4. 保留条件：训练分不下降 且 盲测分不下降，且（训练分提高 或 这一轮只改了结论句模板）。
     —— 以前只看训练分严格提高：4 段训练数据分辨力不足（随机抽 120 组阈值有 41.7% 训练分能到 95），
     而且只改模板时训练分不变，一定被撤回，等于模板永远改不动。
  5. 记忆（Memory）：每轮的 修改 / 理由 / 预期 / 实际 都写进 out/tune_history.json；盲测分只记录，不反馈给模型。
"""

from __future__ import annotations

import json
import re
import threading
import time

import trend
from gk.kernel import paths as gk_paths

HERE = gk_paths.repo_root()
HIST_PATH = gk_paths.out_dir() / "tune_history.json"
MAX_EDITS = 3

_LOCK = threading.Lock()
STATE = {"running": False, "rounds": 0, "done": 0, "message": "", "started": 0.0}
HISTORY: list[dict] = []
# 演示起点：一份"拍脑袋"的初版 harness（阈值偏松），让搜索有东西可改；基线 = 已验证的那套。
NAIVE_HARNESS = {
    **trend.BASELINE_HARNESS,
    "rsi_n": 10,
    "rsi_hi": 60,
    "slope_hi": 0.3,
    "r2_hi": 0.7,
    "rise_confirm": 2,
    "ptp_noise": 2.0,
    "slope_flat": 0.3,
}


# ------------------------------------------------------------------ 评测 ---
def _eval_kind(kind: str) -> dict:
    exp = trend.DATASETS[kind]["expect"]
    seq = [trend.analyze(kind, c)["points"][0]["verdict"] for c in range(1, 41)]
    red = [i + 1 for i, v in enumerate(seq) if v == "early"]
    first = red[0] if red else None
    eta = trend.analyze(kind, first)["eta_min"] if first else None
    return {
        "kind": kind,
        "type": exp["type"],
        "fail_frame": exp["fail_frame"],
        "first_red": first,
        "red_frames": len(red),
        "final": seq[-1],
        "eta": eta,
    }


def _score_one(r: dict) -> tuple[float, str]:
    """单段得分 0–50 + 一句人话。失效段看转红时机；其它段看误报。"""
    if r["type"] == "failure":
        f = r["fail_frame"]
        early_false = sum(1 for c in range(1, f + 1) if trend.analyze(r["kind"], c)["points"][0]["verdict"] == "early")
        s, why = 0.0, []
        if r["first_red"] is None:
            why.append("全程未转红")
        else:
            off = r["first_red"] - (f + 5)  # 目标：冷却失效后约 5 帧确认
            if abs(off) <= 2:
                s += 40
                why.append(f"第 {r['first_red']} 帧转红（目标 {f + 5}±2）")
            elif abs(off) <= 4:
                s += 15
                why.append(f"第 {r['first_red']} 帧转红，偏早/偏晚 {abs(off)} 帧")
            else:
                why.append(f"第 {r['first_red']} 帧才转红，偏离 {abs(off)} 帧")
            if r["eta"] is not None and 6 <= r["eta"] <= 10:
                s += 10
                why.append(f"到限 {r['eta']} min")
            else:
                why.append(f"到限 {r['eta']} min 不在 6–10")
        s -= 15 * early_false
        if early_false:
            why.append(f"失效前误报 {early_false} 帧")
        return max(0.0, min(50.0, s)), "；".join(why)
    s = 40 - 15 * r["red_frames"]
    why = "无红色" if not r["red_frames"] else f"误报 {r['red_frames']} 帧"
    want = {"slow": "slow", "noise": "noise", "normal": "normal"}.get(r["type"])
    if want and r["final"] == want:
        s += 10
        why += f"，末帧判“{r['final']}”正确"
    elif want:
        why += f"，末帧判“{r['final']}”应为“{want}”"
    return max(0.0, min(50.0, s)), why


def evaluate(kinds: list[str]) -> dict:
    rows = []
    for k in kinds:
        r = _eval_kind(k)
        r["score"], r["why"] = _score_one(r)
        rows.append(r)
    total = round(sum(r["score"] for r in rows) / (len(rows) * 50) * 100, 1)
    return {"total": total, "rows": rows}


# ------------------------------------------------------------------ 提案与剪枝 ---
def _harness_diff(a: dict, b: dict) -> list[str]:
    out = []
    for k in trend.HARNESS_KEYS:
        if a.get(k) != b.get(k):
            out.append(f"{k}: {a.get(k)} → {b.get(k)}")
    for code, tpl in (b.get("templates") or {}).items():
        if (a.get("templates") or {}).get(code) != tpl:
            out.append(f"模板[{code}] 改写")
    return out


SYSTEM = (
    "你是工业信号分析 harness 的阈值搜索器。模型（你自己）不变，你每轮只能修改 harness：几个判定阈值和结论句模板。"
    "目标是让“早期热故障识别”在训练段上得分更高，同时不要对训练段过拟合（盲测段你看不到，但保留条件会看）。"
    '只输出一个 JSON 对象，不要解释：{"edits": {...}, "rationale": "...", "expect": "..."}'
)


def _propose(cfg, cur: dict, train_rows: list[dict], history: list[dict]) -> dict:
    import llm  # noqa: PLC0415

    # 盲测分故意不进 memory：模型不能对着盲测调参
    mem = [
        {
            k: h.get(k)
            for k in ("round", "edits", "rationale", "expect", "train_before", "train_after", "kept", "pruned")
        }
        for h in history[-8:]
    ]
    user = json.dumps(
        {
            "current_harness": {k: v for k, v in cur.items() if k != "templates"},
            "templates": cur.get("templates"),
            "editable_keys_and_ranges": trend.HARNESS_RANGE,
            "rules": [
                f'edits 最多 {MAX_EDITS} 项，key 只能是 editable_keys 之一或 "templates"',
                "templates 只能改已有档位的句子，保留 {phase}{value}{rsi}{slope}{r2}{ptp}{eta}{trip}{action}{rise}{confirm}{cursor} 占位符",
                "训练段目标：失效段在冷却失效后约 5 帧转红（±2）、到限 6–10 min、失效前不误报；正常/缓慢/噪声段全程不红，缓慢段末帧判 slow、噪声段末帧判 noise",
            ],
            "train_eval": [
                {
                    "kind": r["kind"],
                    "type": r["type"],
                    "fail_frame": r["fail_frame"],
                    "first_red": r["first_red"],
                    "red_frames": r["red_frames"],
                    "final": r["final"],
                    "eta": r["eta"],
                    "score": r["score"],
                    "why": r["why"],
                }
                for r in train_rows
            ],
            "memory": mem,
            "task": "提出下一轮修改。若训练分已接近满分，可以只改结论句模板让措辞更准确。",
        },
        ensure_ascii=False,
    )
    text = llm.complete(
        cfg, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}], max_tokens=1200, timeout=150
    )
    if not re.search(r"\{.*\}", text, re.S):  # 模型写成分析文字 → 追加一句"只输出 JSON"再要一次
        text = llm.complete(
            cfg,
            [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": user},
                {"role": "assistant", "content": text[:2000]},
                {"role": "user", "content": "不要分析，只输出那个 JSON 对象。"},
            ],
            max_tokens=800,
            timeout=150,
        )
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("模型没有返回 JSON：" + text[:120].replace("\n", " "))
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", m.group(0))  # 容忍尾逗号
        return json.loads(fixed)


def _norm_edits(edits) -> dict:
    """模型偶尔把 edits 写成数组：[{key,value}] 或 ["key: 1 → 2"] / ["key=2"]，统一成 {key: value}。"""
    if isinstance(edits, list):
        out = {}
        for e in edits:
            if isinstance(e, dict) and "key" in e:
                out[e["key"]] = e.get("value")
            elif isinstance(e, str):
                m = re.match(r"\s*([A-Za-z_]+)\s*(?::|＝|=)\s*(?:.*?→\s*)?([-+]?\d+(?:\.\d+)?)\s*$", e)
                if m:
                    out[m.group(1)] = m.group(2)
        return out
    return edits if isinstance(edits, dict) else {}


def _prune(prop: dict, cur: dict) -> tuple[dict | None, str]:
    edits = _norm_edits(prop.get("edits"))
    if not isinstance(edits, dict) or not edits:
        return None, "没有修改"
    keys = [k for k in edits if k != "templates"]
    if len(keys) + (1 if "templates" in edits else 0) > MAX_EDITS:
        return None, f"超过 {MAX_EDITS} 项"
    bad = [k for k in keys if k not in trend.HARNESS_KEYS]
    if bad:
        return None, f"不允许的字段 {bad}"
    new = {**cur}
    for k in keys:
        lo, hi = trend.HARNESS_RANGE[k]
        try:
            v = int(edits[k]) if k in ("rsi_n", "rise_confirm") else float(edits[k])
        except (TypeError, ValueError):
            return None, f"{k} 不是数字"
        if not (lo <= v <= hi):
            return None, f"{k}={v} 越界 [{lo}, {hi}]"
        new[k] = v
    if "templates" in edits:
        if not isinstance(edits["templates"], dict):
            return None, "templates 不是对象"
        new["templates"] = {
            **(cur.get("templates") or {}),
            **{c: t for c, t in edits["templates"].items() if c in trend.TEMPLATES},
        }
        for c, t in edits["templates"].items():
            if c in trend.TEMPLATES and (not isinstance(t, str) or not t.strip()):
                return None, f"模板[{c}] 为空"
    if not _harness_diff(cur, new):
        return None, "修改后与当前相同"
    return new, ""


# ------------------------------------------------------------------ 循环 ---
def _load() -> None:
    global HISTORY
    if HISTORY:
        return
    if HIST_PATH.exists():
        try:
            HISTORY = json.loads(HIST_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            HISTORY = []
    if HISTORY:
        trend.apply_harness(
            HISTORY[-1]["harness_after"]
            if HISTORY[-1].get("kept")
            else HISTORY[-1].get("harness_before", trend.BASELINE_HARNESS)
        )


def _save() -> None:
    HIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    HIST_PATH.write_text(json.dumps(HISTORY, ensure_ascii=False, indent=1), encoding="utf-8")


def _baseline_train() -> dict:
    trend.apply_harness(trend.BASELINE_HARNESS)
    return evaluate(trend.TRAIN_KINDS)


def reset() -> dict:
    with _LOCK:
        if STATE["running"]:
            return {"error": "正在运行"}
        HISTORY.clear()
        trend.apply_harness(trend.BASELINE_HARNESS)
        _save()
        return {"ok": True, "harness": trend.current_harness(), "train": _baseline_train()["total"]}


def decide_keep(
    train_before: float, train_after: float, blind_before: float, blind_after: float, tpl_only: bool
) -> tuple[bool, str]:
    """这一轮改不改保留。纯函数，方便单测。

    规则：训练分不下降 且 盲测分不下降，且（训练分提高 或 这一轮只改了结论句模板）。
    - 训练分下降 → 撤回
    - 盲测分下降 → 撤回（防止对着 4 段训练数据过拟合）
    - 训练分没变、又不是只改模板 → 撤回（没有实质改动）
    """
    if train_after < train_before:
        return False, f"训练分下降（{train_before} → {train_after}）"
    if blind_after < blind_before:
        return False, f"盲测分下降（{blind_before} → {blind_after}）"
    if train_after == train_before and not tpl_only:
        return False, f"训练分未提高（{train_after} ≤ {train_before}）且不是只改模板"
    return True, ""


def run(rounds: int = 6) -> None:
    """在独立线程里跑：每轮 提案 → 剪枝 → 训练+盲测评测 → 记忆。"""
    import llm  # noqa: PLC0415

    with _LOCK:
        STATE.update({"rounds": rounds, "done": 0, "message": "读取当前 harness…", "started": time.time()})
    try:
        _load()
        cfg = llm.LlmConfig.load(str(HERE))
        cur = trend.current_harness()
        train = evaluate(trend.TRAIN_KINDS)
        STATE["message"] = f"基线训练分 {train['total']}"
        for i in range(1, rounds + 1):
            if not STATE["running"]:
                break
            t0 = time.time()
            row = {
                "round": len(HISTORY) + 1,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "harness_before": cur,
                "train_before": train["total"],
            }
            try:
                prop = _propose(cfg, cur, train["rows"], HISTORY)
                new, why = _prune(prop, cur)
                row.update(
                    {
                        "raw": prop,
                        "edits": _harness_diff(cur, new)
                        if new
                        else [json.dumps(prop.get("edits"), ensure_ascii=False)[:200]],
                        "rationale": str(prop.get("rationale", ""))[:300],
                        "expect": str(prop.get("expect", ""))[:300],
                    }
                )
                if new is None:
                    row.update({"kept": False, "pruned": why, "train_after": train["total"], "harness_after": cur})
                    STATE["message"] = f"第 {row['round']} 轮被剪枝：{why}"
                else:
                    blind_before = evaluate(trend.BLIND_KINDS)["total"]  # 改之前的盲测分
                    trend.apply_harness(new)
                    t2 = evaluate(trend.TRAIN_KINDS)
                    ood = evaluate(trend.BLIND_KINDS)
                    row.update({"train_after": t2["total"], "blind_before": blind_before, "blind_after": ood["total"]})
                    tpl_only = all(e.startswith("模板[") for e in row["edits"])
                    keep, reason = decide_keep(train["total"], t2["total"], blind_before, ood["total"], tpl_only)
                    if keep:
                        row.update(
                            {
                                "kept": True,
                                "pruned": "",
                                "ood_rows": ood["rows"],
                                "train_rows": t2["rows"],
                                "harness_after": new,
                            }
                        )
                        cur, train = new, t2
                        STATE["message"] = (
                            f"第 {row['round']} 轮保留：训练分 {row['train_before']} → {t2['total']}，"
                            f"盲测 {blind_before} → {ood['total']}"
                            + ("（只改措辞）" if tpl_only and t2["total"] == row["train_before"] else "")
                        )
                    else:
                        trend.apply_harness(cur)
                        row.update({"kept": False, "pruned": reason, "harness_after": cur})
                        STATE["message"] = f"第 {row['round']} 轮撤回：{reason}"
            except Exception as exc:  # noqa: BLE001 - 模型输出坏了不能把循环带崩
                row.update(
                    {
                        "kept": False,
                        "pruned": f"异常 {type(exc).__name__}: {str(exc)[:160]}",
                        "train_after": train["total"],
                        "harness_after": cur,
                    }
                )
                STATE["message"] = row["pruned"]
            row["seconds"] = round(time.time() - t0, 1)
            HISTORY.append(row)
            _save()
            STATE["done"] = i
        STATE["message"] += "；完成"
    finally:
        STATE["running"] = False


def start(rounds: int = 6, start_from: str = "naive") -> dict:
    """start_from = naive（拍脑袋初版，默认）| baseline（已验证的那套）| current（接着上次）。"""
    with _LOCK:
        if STATE["running"]:
            return {"error": "已在运行"}
        _load()
        if start_from == "naive":
            HISTORY.clear()
            trend.apply_harness(NAIVE_HARNESS)
        elif start_from == "baseline":
            HISTORY.clear()
            trend.apply_harness(trend.BASELINE_HARNESS)
        _save()
        STATE["running"] = True
    threading.Thread(target=run, kwargs={"rounds": rounds}, daemon=True).start()
    return {"ok": True, "rounds": rounds, "from": start_from}


def public_state() -> dict:
    _load()
    cur = trend.current_harness()
    base_rows = []
    for k in trend.HARNESS_KEYS:
        base_rows.append(
            {"key": k, "base": trend.BASELINE_HARNESS[k], "cur": cur[k], "changed": cur[k] != trend.BASELINE_HARNESS[k]}
        )
    tpl_changed = [c for c in trend.TEMPLATES if cur["templates"].get(c) != trend.BASELINE_HARNESS["templates"].get(c)]
    hist = [
        {k: v for k, v in h.items() if k not in ("harness_before", "harness_after", "ood_rows", "train_rows", "raw")}
        for h in HISTORY
    ]
    last = HISTORY[-1] if HISTORY else {}
    return {
        "running": STATE["running"],
        "rounds": STATE["rounds"],
        "done": STATE["done"],
        "message": STATE["message"],
        "history": hist,
        "params": base_rows,
        "templates_changed": tpl_changed,
        "templates": cur["templates"],
        "kept_rounds": [h["round"] for h in HISTORY if h.get("kept")],
        "ood_rows": last.get("ood_rows") or [],
        "train_rows": last.get("train_rows") or [],
        "blind_now": evaluate(trend.BLIND_KINDS)["total"] if not STATE["running"] else None,
        "train_now": evaluate(trend.TRAIN_KINDS)["total"] if not STATE["running"] else None,
    }


if __name__ == "__main__":
    _load()
    e = evaluate(trend.TRAIN_KINDS)
    print("baseline train", e["total"], [(r["kind"], r["score"], r["why"]) for r in e["rows"]])
    print("baseline blind", evaluate(trend.BLIND_KINDS)["total"])

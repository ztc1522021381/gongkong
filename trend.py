"""趋势预警：用确定性算法从温度/振动测点提取趋势特征（RSI、斜率、R²），三档判定早期热故障。

设计原则（和主链路一致）：特征由这里算，阈值写死在这里，模型只做归因与选档。
同一数据段 + 同一游标 → 结果完全一致（纯计算、无随机、不联网）。

数据层：合成两段演示数据（正常段 / 失效段）+ 两段验收用数据（缓慢升温 / 噪声），
       真实数据接入时把 load_dataset 换成 OPC UA / Modbus / CSV 读取即可，接口不变。
"""

from __future__ import annotations

import json
import random

from gk.kernel import paths as gk_paths

HERE = gk_paths.repo_root()
CACHE_DIR = gk_paths.out_dir() / "signal_cache"

SAMPLE_S = 30  # 采样周期（秒）
RSI_N = 14  # RSI 窗口（帧）
SLOPE_N = 6  # 斜率拟合窗口（帧）
TRIP_C = 125.0  # 跳闸线
RSI_HI = 70.0  # RSI 上界
SLOPE_HI = 0.5  # ℃/min
R2_HI = 0.85  # 拟合优度阈值
PTP_NOISE = 3.0  # 峰峰值（℃）
SLOPE_FLAT = 0.2  # ℃/min

POINTS = [
    {"tag": "t_stator", "cn": "定子绕组温度", "unit": "℃", "lo": 25, "hi": 125},
    {"tag": "t_bearing", "cn": "轴承温度", "unit": "℃", "lo": 25, "hi": 110},
    {"tag": "v_rms", "cn": "轴振速度有效值", "unit": "mm/s", "lo": 1.5, "hi": 5.0},
    {"tag": "cooling_ok", "cn": "冷却系统状态", "unit": "", "lo": 0, "hi": 1},
]

DATASETS = {
    "normal": {
        "name": "正常段",
        "frames": 40,
        "demo": True,
        "desc": "前 20 帧由 25 ℃ 线性升至 82 ℃，后 20 帧在 82 ℃ 上下 0.4 ℃ 抖动",
    },
    "failure": {
        "name": "失效段",
        "frames": 40,
        "demo": True,
        "desc": "前 20 帧与正常段完全一致，第 21 帧冷却失效，此后每帧上升 1.7 ℃",
    },
    "slow": {
        "name": "缓慢升温段",
        "frames": 40,
        "demo": False,
        "desc": "验收用：RSI 高于 70 但温升约 0.2 ℃/min，应判“缓慢升温、不报警”",
    },
    "noise": {
        "name": "噪声段",
        "frames": 40,
        "demo": False,
        "desc": "验收用：均值 80 ℃、幅度 2 ℃ 抖动，应判“传感器抖动、不误报”",
    },
}

_LAST: dict = {}  # 最近一次分析结论，给 agent 的特征摘要用（可选）
INJECT_ENABLED = False  # 6.1 特征注入开关：默认关，界面上打开后才把摘要追加进模型输入


def agent_context() -> str:
    """注入开关打开且已分析过 → 返回要追加到模型输入的文本，否则空串。模型只引用，不计算。"""
    if not INJECT_ENABLED:
        return ""
    s = latest_summary()
    if not s:
        return ""
    return (
        "\n\n【趋势插件输出（确定性计算，直接引用，不要自己估算）】\n"
        + s
        + "\n若你的结论涉及温度/振动趋势，请引用上面的 RSI、温升斜率与判定，不要另给数字。"
    )


# ------------------------------------------------------------------ 数据层 ---
def _mk_dataset(
    kind: str,
    seed: int = 20261203,
    noise: float = 0.3,
    ramp_to: float = 82.0,
    fail_frame: int = 21,
    rise: float = 1.7,
    slow_rate: float = 0.1,
    noise_amp: float = 2.0,
) -> list[dict]:
    """合成一段 40 帧。前 4 段用固定种子；盲测段换种子/噪声/斜率，模型看不到它们的参数。"""
    rnd = random.Random(seed)
    frames = []
    stator = []
    for i in range(1, 41):
        if kind in ("normal", "failure"):
            if i <= 20:
                stator.append(25 + (ramp_to - 25) * i / 20 + rnd.uniform(-noise, noise))
            elif kind == "normal" or i == fail_frame:
                stator.append(ramp_to + rnd.uniform(-noise, noise))
            else:
                stator.append(ramp_to + (i - fail_frame + 1) * rise + rnd.uniform(-noise / 3, noise / 3))
        elif kind == "slow":
            stator.append(70 + slow_rate * i + rnd.uniform(-noise, noise))  # 0.1 ℃/帧 = 0.2 ℃/min
        else:
            stator.append(80 + rnd.uniform(-noise_amp, noise_amp))
    for i, t in enumerate(stator):
        prev = stator[i - 3] if i >= 3 else 25 + 0.6 * (stator[0] - 25)
        bearing = 25 + 0.6 * (prev - 25) + rnd.uniform(-0.15, 0.15)  # 一阶惯性滞后约 3 帧，幅值 0.6 倍
        if kind == "failure" and i + 1 > fail_frame:
            v = 2.0 + (t - ramp_to) / 34 * 2.5 + rnd.uniform(-0.1, 0.1)  # 热变形引起振动上升
        else:
            v = 2.0 + rnd.uniform(-0.2, 0.2)
        cooling = 0 if (kind == "failure" and i + 1 >= fail_frame) else 1
        frames.append(
            {
                "i": i + 1,
                "t": i * SAMPLE_S,
                "t_stator": round(t, 2),
                "t_bearing": round(bearing, 2),
                "v_rms": round(max(0.5, v), 2),
                "cooling_ok": cooling,
            }
        )
    return frames


# 8 段盲测数据：改进循环里模型只知道训练段的结果；这些只用于验收（对应 RRSI 的 out-of-distribution）。
_BLIND = [
    ("failure", 7301, dict(noise=0.2, ramp_to=78, fail_frame=19, rise=2.2)),
    ("failure", 7302, dict(noise=0.5, ramp_to=86, fail_frame=24, rise=1.3)),
    ("failure", 7303, dict(noise=0.4, ramp_to=75, fail_frame=22, rise=1.9)),
    ("normal", 7304, dict(noise=0.2, ramp_to=90)),
    ("normal", 7305, dict(noise=0.6, ramp_to=70)),
    ("slow", 7306, dict(noise=0.2, slow_rate=0.15)),
    ("slow", 7307, dict(noise=0.5, slow_rate=0.05)),
    ("noise", 7308, dict(noise_amp=1.2)),
]
for _i, (_k, _seed, _kw) in enumerate(_BLIND, 1):
    _exp = {"type": _k, "fail_frame": _kw.get("fail_frame")}
    DATASETS[f"blind{_i}"] = {
        "name": f"盲测段 {_i}",
        "frames": 40,
        "demo": False,
        "blind": True,
        "expect": _exp,
        "desc": f"验收用（模型不可见）：{_kw}",
        "_gen": (_seed, _kw),
    }
for _k in ("normal", "failure", "slow", "noise"):
    DATASETS[_k]["expect"] = {"type": _k, "fail_frame": 21 if _k == "failure" else None}
    DATASETS[_k]["_gen"] = (20261203, {})
TRAIN_KINDS = ["normal", "failure", "slow", "noise"]
BLIND_KINDS = [f"blind{i}" for i in range(1, 9)]


def load_dataset(kind: str) -> list[dict]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = CACHE_DIR / f"{kind}.json"
    if not p.exists():  # 预生成并缓存，播放阶段只读不算
        seed, kw = DATASETS[kind]["_gen"]
        p.write_text(
            json.dumps(_mk_dataset(DATASETS[kind]["expect"]["type"], seed, **kw), ensure_ascii=False), encoding="utf-8"
        )
    return json.loads(p.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 特征层 ---
def rsi_cutler(vals: list[float], n: int = RSI_N) -> float | None:
    """Cutler 简单平均版 RSI（窗口短、对早期变化更敏感；不用 Wilder 平滑以免多滞后 N 帧）。"""
    w = vals[-(n + 1) :]
    if len(w) < 2:
        return None
    gains, losses = [], []
    for a, b in zip(w, w[1:], strict=False):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains) / len(gains)
    al = sum(losses) / len(losses)
    if al == 0:
        return 100.0 if ag > 0 else 50.0
    return round(100 - 100 / (1 + ag / al), 1)


def linfit(vals: list[float], n: int = SLOPE_N) -> tuple[float | None, float | None]:
    """最近 n 帧最小二乘：斜率（每分钟）和决定系数 R²。"""
    w = vals[-n:]
    if len(w) < 3:
        return None, None
    xs = [(i + 1) * SAMPLE_S / 60 for i in range(len(w))]
    mx, my = sum(xs) / len(xs), sum(w) / len(w)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, w, strict=False))
    syy = sum((y - my) ** 2 for y in w)
    if sxx == 0:
        return None, None
    slope = sxy / sxx
    r2 = (sxy * sxy) / (sxx * syy) if syy > 0 else 0.0
    return round(slope, 3), round(r2, 3)


RISE_CONFIRM = 5  # 稳定之后连续上升多少帧才确认（把"稳定→再升"和"启动暖机"分开）

# ------------------------------------------------------------------ harness（被 RSI 改进的对象）---
# 模型不动；改进的是这份"harness"：判据阈值 + 结论句模板。threshold_search.py 每轮让模型提出修改，评测决定留还是撤。
HARNESS_KEYS = ["rsi_n", "rsi_hi", "slope_hi", "r2_hi", "rise_confirm", "ptp_noise", "slope_flat"]
HARNESS_RANGE = {
    "rsi_n": (6, 20),
    "rsi_hi": (50, 90),
    "slope_hi": (0.2, 2.0),
    "r2_hi": (0.6, 0.97),
    "rise_confirm": (1, 8),
    "ptp_noise": (1.0, 6.0),
    "slope_flat": (0.05, 0.5),
}
TEMPLATES = {
    "early": "[{phase}] 定子 {value:.1f} ℃、RSI {rsi:.0f}、温升 {slope:.1f} ℃/min，预计 {eta:.1f} 分钟到 {trip:.0f} ℃；建议{action}。",
    "rising": "[{phase}] 定子 {value:.1f} ℃，热平衡被打破后已连续上升 {rise} 帧（需 {confirm} 帧确认），暂不报警。",
    "startup": "[{phase}] 定子 {value:.1f} ℃、RSI {rsi:.0f}、温升 {slope:.1f} ℃/min，但冷却系统正常、热平衡没有被打破的迹象：属于启动暖机，不报警。",
    "slow": "[{phase}] 定子 {value:.1f} ℃、RSI {rsi:.0f}，但温升仅 {slope:.1f} ℃/min：缓慢升温，记录不报警。",
    "noise": "[{phase}] 定子 {value:.1f} ℃、峰峰值 {ptp:.1f} ℃、R² {r2:.2f}：像传感器抖动，先查信号质量，不报警。",
    "warmup": "[{phase}] 已播 {cursor} 帧，窗口未满，继续观察。",
    "normal": "[{phase}] 定子 {value:.1f} ℃、RSI {rsi:.0f}、温升 {slope:.1f} ℃/min：趋势平稳，无需动作。",
}
TEMPLATE_KEYS = list(TEMPLATES)
BASELINE_HARNESS = {k: globals()[k.upper()] if k != "rise_confirm" else RISE_CONFIRM for k in HARNESS_KEYS}
BASELINE_HARNESS["templates"] = dict(TEMPLATES)


def current_harness() -> dict:
    return {**{k: globals()[k.upper()] for k in HARNESS_KEYS}, "templates": dict(TEMPLATES)}


def apply_harness(h: dict) -> None:
    """把一份 harness 应用到当前判定（只允许改 HARNESS_KEYS 和模板，其它一律不碰）。"""
    global RSI_N, RSI_HI, SLOPE_HI, R2_HI, PTP_NOISE, SLOPE_FLAT, RISE_CONFIRM
    for k in HARNESS_KEYS:
        v = h.get(k, BASELINE_HARNESS[k])
        if k == "rise_confirm":
            RISE_CONFIRM = int(v)
        elif k == "rsi_n":
            RSI_N = int(v)
        else:
            globals()[k.upper()] = float(v)
    for code, tpl in (h.get("templates") or {}).items():
        if code in TEMPLATES and isinstance(tpl, str) and tpl.strip():
            TEMPLATES[code] = tpl


def rise_profile(vals: list[float]) -> tuple[bool, int]:
    """返回 (之前稳定过吗, 末尾连续上升了几帧)。
    稳定 = 此前某个 6 帧窗口斜率 < 0.2 ℃/min；上升 = 相邻帧差 > 0。"""
    plateau_seen = False
    for j in range(SLOPE_N, len(vals)):
        s, _ = linfit(vals[:j], SLOPE_N)
        if s is not None and abs(s) < SLOPE_FLAT:
            plateau_seen = True
    rise = 0
    for a, b in zip(vals, vals[1:], strict=False):
        rise = rise + 1 if b > a else 0
    return plateau_seen, rise


def verdict(rsi, slope, r2, ptp, context_broken: bool = True, rise: int = RISE_CONFIRM) -> tuple[str, str, str]:
    """三档判定，按表 4 顺序自上而下匹配：先命中者生效。返回 (code, 名称, 建议动作)。
    在表 4 之上加一个确认条件（RISE_CONFIRM）：早期热故障 = 热平衡被打破（冷却失效，或此前稳定过）
    + 之后连续上升 ≥5 帧。冷却正常时的升温是启动暖机；打破后头几帧先观察，满 5 帧才确认。"""
    if rsi is None or slope is None:
        return "warmup", "数据不足", "继续观察"
    if rsi >= RSI_HI and slope >= SLOPE_HI and r2 >= R2_HI:
        if not context_broken:
            return "startup", "启动暖机", "冷却正常，正常升温，无需动作"
        if rise < RISE_CONFIRM:
            return "rising", "升温中·观察", f"热平衡被打破后已升 {rise} 帧，满 {RISE_CONFIRM} 帧确认"
        return "early", "早期热故障", "启动备用风机，目标频率降至 270 Hz"
    if rsi >= RSI_HI and slope < SLOPE_HI:
        return "slow", "缓慢升温", "记录，不报警"
    if r2 < R2_HI or (ptp > PTP_NOISE and abs(slope) < SLOPE_FLAT):
        return "noise", "传感器抖动", "检查信号质量与接线"
    return "normal", "正常", "无"


def analyze(kind: str, cursor: int) -> dict:
    """纯计算：数据段 + 游标 → 特征、判定、结论句。同一游标任意时刻结果一致。"""
    frames = load_dataset(kind)
    cursor = max(0, min(int(cursor), len(frames)))
    upto = frames[:cursor]
    cool_cur = upto[-1]["cooling_ok"] if upto else 1
    since_fail = 0  # 冷却失效后过了几帧（失效前为 0）
    for f in reversed(upto):
        if f["cooling_ok"] == 0:
            since_fail += 1
        else:
            break
    pts = []
    for p in POINTS:
        vals = [f[p["tag"]] for f in upto]
        cur = vals[-1] if vals else None
        if p["tag"] == "cooling_ok":
            pts.append(
                {
                    "tag": p["tag"],
                    "cn": p["cn"],
                    "unit": "",
                    "value": cur,
                    "verdict": "ok" if cur == 1 else "cooling_fail",
                    "verdict_cn": "冷却正常" if cur == 1 else "冷却失效",
                }
            )
            continue
        rsi = rsi_cutler(vals, RSI_N)
        slope, r2 = linfit(vals)
        ptp = (max(vals[-RSI_N:]) - min(vals[-RSI_N:])) if len(vals) >= 2 else 0.0
        plateau_seen, rise = rise_profile(vals)
        context_broken = (cool_cur == 0) or plateau_seen
        if cool_cur == 0:
            rise = min(rise, since_fail)  # 冷却失效引起的上升只从失效那一帧起数，启动暖机的上升不算
        code, name, action = verdict(rsi, slope, r2, ptp, context_broken, rise)
        pts.append(
            {
                "tag": p["tag"],
                "cn": p["cn"],
                "unit": p["unit"],
                "value": cur,
                "rsi": rsi,
                "slope": slope,
                "r2": r2,
                "ptp": round(ptp, 2),
                "context_broken": context_broken,
                "rise": rise,
                "verdict": code,
                "verdict_cn": name,
                "action": action,
                "series": vals,
            }
        )
    st = next(x for x in pts if x["tag"] == "t_stator")
    cooling = next(x for x in pts if x["tag"] == "cooling_ok")
    # 阈值判定（传统做法：只看有没有碰到跳闸线）
    if st["value"] is None:
        thr = "尚无数据"
    elif st["value"] >= TRIP_C:
        thr = f"已到跳闸线 {TRIP_C:.0f} ℃"
    else:
        thr = f"正常，距跳闸线 {TRIP_C - st['value']:.1f} ℃"
    # RSI 判定（本方案：看趋势）
    eta = None
    if st.get("slope") and st["slope"] > 0 and st["value"] is not None:
        eta = round((TRIP_C - st["value"]) / st["slope"], 1)
    if st["verdict"] == "early":
        rsi_v = f"早期热故障，预计 {eta:.1f} 分钟到 {TRIP_C:.0f} ℃"
        phase = "HF_RISING"
    elif st["verdict"] == "slow":
        rsi_v = "缓慢升温，记录不报警"
        phase = "SLOW_RISE"
    elif st["verdict"] == "noise":
        rsi_v = "传感器抖动，先查信号质量"
        phase = "NOISE"
    elif st["verdict"] == "warmup":
        rsi_v = "数据不足，继续观察"
        phase = "WARMUP"
    else:
        rsi_v = "正常，趋势平稳"
        phase = "STEADY"
    if st["verdict"] == "startup":
        rsi_v = "启动暖机（此前未稳定），不报警"
        phase = "STARTUP"
    elif st["verdict"] == "rising":
        rsi_v = f"稳定后再升 {st['rise']} 帧，未满 {RISE_CONFIRM} 帧确认，暂不报警"
        phase = "RISING"
    # 结论句：模板拼接（模板属于 harness，可被 RSI 改进；数字全是算出来的，不由模型生成）
    ctx = {
        "phase": phase,
        "value": st["value"] or 0,
        "rsi": st["rsi"] or 0,
        "slope": st["slope"] or 0,
        "r2": st["r2"] or 0,
        "ptp": st["ptp"],
        "eta": eta or 0,
        "trip": TRIP_C,
        "action": st["action"],
        "rise": st["rise"],
        "confirm": RISE_CONFIRM,
        "cursor": cursor,
    }
    try:
        summary = TEMPLATES.get(st["verdict"], TEMPLATES["normal"]).format(**ctx)
    except (KeyError, IndexError, ValueError):  # 模型改坏了模板 → 退回基线模板，结论句不能崩
        summary = BASELINE_HARNESS["templates"].get(st["verdict"], TEMPLATES["normal"]).format(**ctx)
    if cooling["value"] == 0:
        summary += "（冷却系统状态=0，已失效）"
    out = {
        "dataset": kind,
        "dataset_name": DATASETS[kind]["name"],
        "demo_data": DATASETS[kind]["demo"],
        "cursor": cursor,
        "total": len(frames),
        "sample_s": SAMPLE_S,
        "phase": phase,
        "points": [{k: v for k, v in p.items()} for p in pts],
        "threshold_verdict": thr,
        "rsi_verdict": rsi_v,
        "eta_min": eta,
        "summary": summary,
        "params": {
            "rsi_n": RSI_N,
            "rsi_hi": RSI_HI,
            "slope_hi": SLOPE_HI,
            "r2_hi": R2_HI,
            "rise_confirm": RISE_CONFIRM,
            "trip_c": TRIP_C,
        },
        "frames": frames,
    }
    _LAST.clear()
    _LAST.update({k: out[k] for k in ("dataset", "cursor", "summary", "rsi_verdict", "threshold_verdict")})
    return out


def latest_summary() -> str | None:
    """给 agent 的特征摘要（可选）：模型只引用，不计算。"""
    s = _LAST.get("summary")
    return f"趋势插件（数据段 {_LAST.get('dataset')} 第 {_LAST.get('cursor')} 帧，演示数据）：{s}" if s else None


def scan_params(kind: str = "failure") -> list[dict]:
    """参数扫描表：RSI 上界 × 斜率阈值 → 首次转红帧 / 误报。答辩用来说明阈值不是拍脑袋。
    每行同时在正常段上跑一遍：normal_red 必须为 0，否则这组参数不能用。"""
    global RSI_HI, SLOPE_HI
    rows = []
    base_r, base_s = RSI_HI, SLOPE_HI
    try:
        for rsi_hi in (60, 65, 70, 75):
            for sl in (0.3, 0.5, 0.8):
                RSI_HI, SLOPE_HI = rsi_hi, sl
                first = next((c for c in range(1, 41) if analyze(kind, c)["points"][0]["verdict"] == "early"), None)
                nred = sum(1 for c in range(1, 41) if analyze("normal", c)["points"][0]["verdict"] == "early")
                rows.append(
                    {
                        "rsi_hi": rsi_hi,
                        "slope_hi": sl,
                        "first_red": first,
                        "normal_red": nred,
                        "ok": first is not None and 26 <= first <= 30 and nred == 0,
                    }
                )
    finally:
        RSI_HI, SLOPE_HI = base_r, base_s
    return rows


def scan_confirm(kind: str = "failure") -> list[dict]:
    """确认窗长度扫描：连续上升几帧才转红 → 首次转红帧 / 到限时 eta。"""
    global RISE_CONFIRM
    rows = []
    base = RISE_CONFIRM
    try:
        for n in (1, 3, 5, 7):
            RISE_CONFIRM = n
            first = next((c for c in range(1, 41) if analyze(kind, c)["points"][0]["verdict"] == "early"), None)
            eta = analyze(kind, first)["eta_min"] if first else None
            rows.append(
                {
                    "confirm": n,
                    "first_red": first,
                    "eta": eta,
                    "ok": first is not None and 26 <= first <= 30 and eta is not None and 8 <= eta <= 9,
                }
            )
    finally:
        RISE_CONFIRM = base
    return rows


if __name__ == "__main__":
    for k in DATASETS:
        fr = load_dataset(k)
        print(k, "frame20/28/40:", [fr[i]["t_stator"] for i in (19, 27, 39)])
    for c in (14, 20, 22, 24, 26, 28, 30, 34):
        a = analyze("failure", c)
        st = a["points"][0]
        print(
            f"failure c{c}: T={st['value']} rsi={st['rsi']} slope={st['slope']} r2={st['r2']} plateau={st['context_broken']} rise={st['rise']} -> {st['verdict']} eta={a['eta_min']}"
        )
    red = [c for c in range(1, 41) if analyze("normal", c)["points"][0]["verdict"] == "early"]
    print("normal 段出现红的帧:", red or "无 ✔")
    for k in ("slow", "noise"):
        bad = [c for c in range(1, 41) if analyze(k, c)["points"][0]["verdict"] == "early"]
        print(k, "出现红的帧:", bad or "无 ✔", "第40帧:", analyze(k, 40)["points"][0]["verdict"])
    for r in scan_params():
        print(r)

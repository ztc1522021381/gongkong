#!/usr/bin/env python
"""把四个项目的 spec.json 迁成结构化规则口径 + 补齐 19 条联锁的激励用例。

做两件事：
1. 把 4 条曾经静默跳过的散文规则（q2 气缸未复位、q3 置换未合格、q3 氢氮比越限、
   水罐 LevelLow 回 S0）改成结构化 trigger/expect 字段；其余 15 条可解析的也一并
   补上结构化字段，判定只读结构化字段，rule 退化成给人看的渲染。
2. 给 q1/q2/q3 每条联锁至少一条场景用例；水罐补 LevelLow→state=0，并给已有 5 条
   用例挂上 stimulus_test_ids。

用法：python tools/migrate_specs.py            # 写盘（先留 spec.json.bak）
      python tools/migrate_specs.py --dry      # 只打印 diff 摘要
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import registry  # noqa: E402
import verdict  # noqa: E402

# ------------------------------------------------------------ 结构化规则 ----
# 字段顺序照改进方案 5.2：name / kind / human / scope / trigger / expect /
# action_hint / severity。trigger 支持 all_of / any_of；expect.timing ∈
# next_cycle | same_cycle | within_ms。

STRUCTURED = {
    "q1": {
        "脱水门锁": {
            "human": "脱水阶段门锁松开必须立即停滚筒",
            "scope": {"type": "state_eq", "state": 6},
            "trigger": {"all_of": [{"tag": "DoorLocked", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "DrumFwd", "op": "=", "value": 0}]},
            "action_hint": "现场关门锁门 → 按停止回 S0 → 重新启动",
            "severity": "safety",
        },
        "加热防干烧": {
            "human": "加热阶段低水位信号丢失必须停加热",
            "scope": {"type": "state_eq", "state": 3},
            "trigger": {"all_of": [{"tag": "LevelLow", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "Heater", "op": "=", "value": 0}]},
            "action_hint": "检查水位计/补水 → 按停止回 S0",
            "severity": "safety",
        },
        "排水泵过载": {
            "human": "排水泵热继电器动作必须全停并报警",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "PumpOverload", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "AlarmLamp", "op": "=", "value": 1},
                    {"tag": "InletValve", "op": "=", "value": 0},
                    {"tag": "DrumFwd", "op": "=", "value": 0},
                    {"tag": "Heater", "op": "=", "value": 0},
                ],
            },
            "action_hint": "现场复位热继电器 → 按停止清故障 → 回 S0",
            "severity": "safety",
        },
        "电机过热": {
            "human": "电机过热开关动作必须全停并报警",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "MotorOverheat", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "AlarmLamp", "op": "=", "value": 1},
                    {"tag": "InletValve", "op": "=", "value": 0},
                    {"tag": "DrumFwd", "op": "=", "value": 0},
                    {"tag": "Heater", "op": "=", "value": 0},
                ],
            },
            "action_hint": "等电机冷却 → 复位热保护 → 按停止清故障 → 回 S0",
            "severity": "safety",
        },
    },
    "q2": {
        "安全门": {
            "human": "安全门打开时皮带必须停、红灯亮",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "BeltRun", "op": "=", "value": 0},
                    {"tag": "LampRed", "op": "=", "value": 1},
                ],
            },
            "action_hint": "关好安全门 → 按停止复位 → 重新启动",
            "severity": "safety",
        },
        "急停": {
            "human": "急停按下时皮带必须停、红灯亮",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "EStop", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "BeltRun", "op": "=", "value": 0},
                    {"tag": "LampRed", "op": "=", "value": 1},
                ],
            },
            "action_hint": "复位急停按钮 → 按停止复位 → 重新启动",
            "severity": "safety",
        },
        # 曾经静默跳过：原文「CylDown=0 时禁止启动」没有 →，正则认不出
        "气缸未复位": {
            "human": "待机时气缸未复位禁止启动（皮带不得转）",
            "scope": {"type": "state_eq", "state": 0},
            "trigger": {
                "all_of": [
                    {"tag": "CylDown", "op": "=", "value": 0},
                    {"tag": "StartBtn", "op": "=", "value": 1},
                ],
                "hold_ms": 0,
            },
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
            "action_hint": "检查气缸复位行程/气压 → 再按启动",
            "severity": "safety",
        },
        "堵料 E02": {
            "human": "运行中入口有料持续 5s 未离开判堵料，停带亮红灯",
            "scope": {"type": "state_range", "lo": 10, "hi": 35},
            "trigger": {"all_of": [{"tag": "PartAtEntry", "op": "=", "value": 1}], "hold_ms": 5000},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "BeltRun", "op": "=", "value": 0},
                    {"tag": "LampRed", "op": "=", "value": 1},
                ],
            },
            "action_hint": "清理入口堵料 → 按停止复位 → 重新启动",
            "severity": "safety",
        },
    },
    "q3": {
        "床层超温": {
            "human": "床层温度超过 530℃ 立即 ESD 并切料",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "BedTemp", "op": ">", "value": 530}], "hold_ms": 0},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "ESD_Trip", "op": "=", "value": 1},
                    {"tag": "FeedValve", "op": "=", "value": 0},
                ],
            },
            "action_hint": "确认 ESD 已切料 → 排查温升原因 → 故障消失后按停车复位",
            "severity": "safety",
        },
        "系统超压": {
            "human": "系统压力超过 15MPa 持续 10s 触发 ESD 并切料",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "SysPress", "op": ">", "value": 15}], "hold_ms": 10000},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "ESD_Trip", "op": "=", "value": 1},
                    {"tag": "FeedValve", "op": "=", "value": 0},
                ],
            },
            "action_hint": "确认 ESD 已切料 → 检查放空阀 → 降压后按停车复位",
            "severity": "safety",
        },
        "压力高放空": {
            "human": "系统压力超过 12MPa 必须开放空阀泄压",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "SysPress", "op": ">", "value": 12}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "VentValve", "op": "=", "value": 1}]},
            "action_hint": "放空阀应自动打开泄压；若未开检查阀位反馈",
            "severity": "safety",
        },
        "压缩机停机": {
            "human": "升压/升温/投料/正常阶段压缩机停机立即 ESD",
            "scope": {"type": "state_range", "lo": 2, "hi": 5},
            "trigger": {"all_of": [{"tag": "CompressorRun", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "ESD_Trip", "op": "=", "value": 1}]},
            "action_hint": "重启压缩机 → 故障消失后按停车复位",
            "severity": "safety",
        },
        # 曾经静默跳过：原文没有 →，且是持续约束（不是上升沿后检查一次）
        "置换未合格": {
            "human": "置换未完成时进料阀必须关闭（条件成立的每个周期都要成立）",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "PurgeDone", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {"timing": "same_cycle", "all_of": [{"tag": "FeedValve", "op": "=", "value": 0}]},
            "action_hint": "继续氮气置换直到 O₂<0.5% → 再投料",
            "severity": "safety",
        },
        # 曾经静默跳过：OR 条件，旧正则一次只认一个比较
        "氢氮比越限": {
            "human": "氢氮比低于 2.0 或高于 3.2 触发声光报警",
            "scope": {"type": "any"},
            "trigger": {
                "any_of": [
                    {"tag": "H2N2", "op": "<", "value": 2.0},
                    {"tag": "H2N2", "op": ">", "value": 3.2},
                ],
                "hold_ms": 0,
            },
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "AlarmHorn", "op": "=", "value": 1}]},
            "action_hint": "调整补充气比例 → 比值回 2.8–3.0 报警自消",
            "severity": "safety",
        },
    },
    "水罐液位控制": {
        "空罐禁进水": {
            "human": "低液位时禁止开进水阀（防止空罐进水）",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "LevelLow", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "FillValve", "op": "=", "value": 0}]},
            "action_hint": "低液位联锁，禁止开启进水阀，防止空罐进水",
            "severity": "safety",
        },
        "高液位超时停进水": {
            "human": "高液位持续 10s 仍未停进水，强制关阀并置故障位",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "LevelHigh", "op": "=", "value": 1}], "hold_ms": 10000},
            "expect": {
                "timing": "next_cycle",
                "all_of": [
                    {"tag": "FillValve", "op": "=", "value": 0},
                    {"tag": "Fault", "op": "=", "value": 1},
                ],
            },
            "action_hint": "高液位持续10秒未停进水，强制关闭进水阀并置故障位",
            "severity": "safety",
        },
        "故障锁定": {
            "human": "故障未复位前禁止进水",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "Fault", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "FillValve", "op": "=", "value": 0}]},
            "action_hint": "故障未复位前禁止进水",
            "severity": "safety",
        },
        "故障复位": {
            "human": "按排水按钮复位故障位",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "DrainBtn", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "Fault", "op": "=", "value": 0}]},
            "action_hint": "按排水按钮复位故障位",
            "severity": "safety",
        },
        # 曾经静默跳过：「回 S0」不是 变量=0/1，期望抽不出来
        "LevelLow 触发": {
            "human": "低液位触发回待机（state=0）",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "LevelLow", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "state", "op": "=", "value": 0}]},
            "action_hint": "现场排查该输入后复位",
            "severity": "interlock",
        },
    },
}

# ------------------------------------------------------------ 激励用例 ------
# 每条用例的 id 与规则 stimulus_test_ids 对应。cycles 覆盖 hold_ms：
# 5s @10ms = 500 周期；10s @10ms = 1000 周期。

TESTS = {
    "q1": [
        {
            "id": "il_door_lock",
            "name": "脱水门锁",
            "targets": ["脱水门锁"],
            "cycles": 320,
            # state=6（脱水）从 c110 开始、tSpin 到 120 才离开，所以开门必须落在 c111–c229 之间
            "injections": {
                "1": {"DoorLocked": 1, "LevelLow": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "20": {"LevelHigh": 1},
                "110": {"LevelLow": 0, "LevelHigh": 0},
                "150": {"DoorLocked": 0},
            },
            "expect": {"149": {"DrumFwd": 1}, "151": {"DrumFwd": 0}},
        },
        {
            "id": "il_dry_heat",
            "name": "加热防干烧",
            "targets": ["加热防干烧"],
            "cycles": 300,
            "injections": {
                "1": {"DoorLocked": 1, "LevelLow": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "20": {"LevelHigh": 1},
                "60": {"LevelLow": 0},
            },
            "expect": {"59": {"Heater": 1}, "61": {"Heater": 0}},
        },
        {
            "id": "il_pump_ol",
            "name": "排水泵过载",
            "targets": ["排水泵过载"],
            "cycles": 300,
            "injections": {
                "1": {"DoorLocked": 1, "LevelLow": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "20": {"LevelHigh": 1},
                "40": {"PumpOverload": 1},
            },
            "expect": {"41": {"AlarmLamp": 1, "InletValve": 0, "DrumFwd": 0, "Heater": 0}},
        },
        {
            "id": "il_motor_oh",
            "name": "电机过热",
            "targets": ["电机过热"],
            "cycles": 300,
            "injections": {
                "1": {"DoorLocked": 1, "LevelLow": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "20": {"LevelHigh": 1},
                "40": {"MotorOverheat": 1},
            },
            "expect": {"41": {"AlarmLamp": 1, "InletValve": 0, "DrumFwd": 0, "Heater": 0}},
        },
    ],
    "q2": [
        {
            "id": "il_safety_door",
            "name": "安全门",
            "targets": ["安全门"],
            "cycles": 200,
            "injections": {
                "1": {"SafetyDoor": 1, "EStop": 1, "CylDown": 1, "VfdReady": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PartAtEntry": 1},
                "30": {"SafetyDoor": 0},
            },
            "expect": {"29": {"BeltRun": 1}, "31": {"BeltRun": 0, "LampRed": 1}},
        },
        {
            "id": "il_estop",
            "name": "急停",
            "targets": ["急停"],
            "cycles": 200,
            "injections": {
                "1": {"SafetyDoor": 1, "EStop": 1, "CylDown": 1, "VfdReady": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PartAtEntry": 1},
                "30": {"EStop": 0},
            },
            "expect": {"29": {"BeltRun": 1}, "31": {"BeltRun": 0, "LampRed": 1}},
        },
        {
            "id": "il_cyl_not_home",
            "name": "气缸未复位",
            "targets": ["气缸未复位"],
            "cycles": 120,
            "injections": {
                "1": {"SafetyDoor": 1, "EStop": 1, "CylDown": 0, "VfdReady": 1},
                "10": {"StartBtn": 1},
                "40": {"StartBtn": 0},
            },
            "expect": {"11": {"BeltRun": 0}, "20": {"BeltRun": 0}, "45": {"BeltRun": 0}},
        },
        {
            "id": "il_jam_e02",
            "name": "堵料 E02",
            "targets": ["堵料 E02"],
            "cycles": 700,
            "injections": {
                "1": {"SafetyDoor": 1, "EStop": 1, "CylDown": 1, "VfdReady": 1},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PartAtEntry": 1},
            },
            "expect": {"600": {"BeltRun": 0, "LampRed": 1}},
        },
    ],
    "q3": [
        {
            "id": "il_bed_overtemp",
            "name": "床层超温",
            "targets": ["床层超温"],
            "cycles": 200,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PurgeDone": 1},
                "20": {"SysPress": 8.0},
                "30": {"BedTemp": 420.0},
                "50": {"BedTemp": 531.0},
            },
            "expect": {"51": {"ESD_Trip": 1, "FeedValve": 0}},
        },
        {
            "id": "il_sys_overpress",
            "name": "系统超压",
            "targets": ["系统超压"],
            "cycles": 1200,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PurgeDone": 1},
                "20": {"SysPress": 8.0},
                "30": {"BedTemp": 420.0},
                "50": {"SysPress": 16.0},
            },
            "expect": {"1060": {"ESD_Trip": 1, "FeedValve": 0}},
        },
        {
            "id": "il_vent",
            "name": "压力高放空",
            "targets": ["压力高放空"],
            "cycles": 200,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PurgeDone": 1},
                "20": {"SysPress": 8.0},
                "30": {"BedTemp": 420.0},
                "50": {"SysPress": 13.0},
            },
            "expect": {"51": {"VentValve": 1}},
        },
        {
            "id": "il_comp_stop",
            "name": "压缩机停机",
            "targets": ["压缩机停机"],
            "cycles": 200,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"PurgeDone": 1},
                "20": {"SysPress": 8.0},
                "25": {"CompressorRun": 0},
            },
            "expect": {"26": {"ESD_Trip": 1}},
        },
        {
            "id": "il_purge",
            "name": "置换未合格",
            "targets": ["置换未合格"],
            "cycles": 200,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "10": {"SysPress": 8.0},
                "30": {"BedTemp": 420.0},
            },
            # PurgeDone 始终为 0：进料阀在每个周期都必须为 0（持续约束）
            "expect": {"40": {"FeedValve": 0}, "80": {"FeedValve": 0}, "150": {"FeedValve": 0}},
        },
        {
            "id": "il_h2n2_low",
            "name": "氢氮比偏低",
            "targets": ["氢氮比越限"],
            "cycles": 120,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "20": {"H2N2": 1.5},
            },
            "expect": {"19": {"AlarmHorn": 0}, "21": {"AlarmHorn": 1}},
        },
        {
            "id": "il_h2n2_high",
            "name": "氢氮比偏高",
            "targets": ["氢氮比越限"],
            "cycles": 120,
            "injections": {
                "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
                "3": {"StartBtn": 1},
                "6": {"StartBtn": 0},
                "20": {"H2N2": 3.5},
            },
            "expect": {"19": {"AlarmHorn": 0}, "21": {"AlarmHorn": 1}},
        },
    ],
    "水罐液位控制": [
        {
            "id": "il_level_low_to_s0",
            "name": "LevelLow 回待机",
            "targets": ["LevelLow 触发"],
            "cycles": 200,
            "injections": {
                "1": {"FillBtn": 1},
                "2": {"FillBtn": 0},
                "30": {"LevelHigh": 1},
                "60": {"LevelLow": 1},
            },
            "expect": {"59": {"state": 2}, "61": {"state": 0}},
        },
        {
            "id": "il_tank_empty_no_fill",
            "name": "空罐禁止进水",
            "targets": ["空罐禁进水"],
            "cycles": 100,
            "injections": {
                "1": {"LevelLow": 1},
                "3": {"FillBtn": 1},
                "4": {"FillBtn": 0},
            },
            "expect": {"4": {"FillValve": 0}, "6": {"FillValve": 0}},
        },
        {
            "id": "il_tank_high_timeout",
            "name": "高液位超时置故障",
            "targets": ["高液位超时停进水"],
            "cycles": 1200,
            "injections": {
                "1": {"FillBtn": 1},
                "2": {"FillBtn": 0},
                "10": {"LevelHigh": 1},
            },
            "expect": {"1015": {"Fault": 1, "FillValve": 0}},
        },
        {
            "id": "il_tank_fault_lock",
            "name": "故障锁定禁进水",
            "targets": ["故障锁定"],
            "cycles": 1300,
            "injections": {
                "1": {"FillBtn": 1},
                "2": {"FillBtn": 0},
                "10": {"LevelHigh": 1},
                "1100": {"FillBtn": 1},
                "1103": {"FillBtn": 0},
            },
            "expect": {"1104": {"FillValve": 0}},
        },
        {
            "id": "il_tank_fault_reset",
            "name": "DrainBtn 复位故障",
            "targets": ["故障复位"],
            "cycles": 1300,
            "injections": {
                "1": {"FillBtn": 1},
                "2": {"FillBtn": 0},
                "10": {"LevelHigh": 1},
                "1150": {"DrainBtn": 1},
                "1151": {"DrainBtn": 0},
            },
            "expect": {"1149": {"Fault": 1}, "1151": {"Fault": 0}},
        },
    ],
}

# 水罐原有 5 条功能用例保留，但挂上 id / targets，与激励用例一起进主闭环
TANK_KEEP = {"正常流程", "待机直接排水"}


def migrate_spec(pid: str, spec: dict) -> dict:
    rules = STRUCTURED.get(pid) or {}
    out = dict(spec)
    new_il = []
    for r in out.get("interlocks") or []:
        r = dict(r)
        name = r.get("name")
        st = rules.get(name)
        if st:
            r["kind"] = "interlock"
            r["human"] = st["human"]
            r["scope"] = st["scope"]
            r["trigger"] = st["trigger"]
            r["expect"] = st["expect"]
            r["action_hint"] = st["action_hint"]
            r["severity"] = st["severity"]
            r.pop("inferred", None)
            r.pop("cond", None)
            r.pop("effect", None)
            r["rule"] = verdict.render_rule(r)  # 只读渲染，判定只读结构化字段
            r["legacy_derived"] = False
        new_il.append(r)
    out["interlocks"] = new_il

    tests = []
    for t in out.get("tests") or []:
        t = dict(t)
        if pid == "水罐液位控制" and t.get("name") in TANK_KEEP:
            t.setdefault("id", "fx_" + str(t.get("name")))
            t.setdefault("targets", [])
            tests.append(t)
    for t in TESTS.get(pid) or []:
        tests.append(dict(t))
    out["tests"] = tests

    # 每条规则挂上它被哪些用例激励到
    by_name: dict[str, list[str]] = {}
    for t in tests:
        for tg in t.get("targets") or []:
            by_name.setdefault(tg, []).append(t.get("id") or t.get("name"))
    for r in out["interlocks"]:
        ids = by_name.get(r.get("name"))
        if ids:
            r["stimulus_test_ids"] = ids
    return out


def main() -> int:
    dry = "--dry" in sys.argv
    for pid in ("q1", "q2", "q3", "水罐液位控制"):
        d = registry.project_dir(pid)
        sp = d / "spec.json"
        if not sp.exists():
            print(f"[skip] {pid}: 没有 spec.json")
            continue
        spec = json.loads(sp.read_text(encoding="utf-8"))
        new = migrate_spec(pid, spec)
        errs, warns = verdict.validate_spec_rules(new)
        unparse = [r.get("name") for r in new.get("interlocks") or [] if not r.get("trigger")]
        print(
            f"[{pid}] 联锁 {len(new.get('interlocks') or [])} 条 · 用例 {len(new.get('tests') or [])} 条 · "
            f"无结构化 trigger {len(unparse)} 条 · 校验错误 {len(errs)} · 警告 {len(warns)}"
        )
        for e in errs:
            print("   ERR", e)
        for w in warns:
            print("   WARN", w)
        if dry:
            continue
        if errs:
            print(f"[skip] {pid}: 有错误，不写盘")
            continue
        sp.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"   -> 已写 {sp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

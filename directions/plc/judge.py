"""PLC 方向验收器。

平台硬规则：结论只能由方向包声明的验证器给出。工具（compile / simulate）负责干活，
验收器负责判对错，任何入口（网页、API、MCP、评测、插件）都只能读验收包，
不能自己算「通过」。

本文件把 v15 的判定链原样接过来，不改语义 —— 金样例
（tests/test_golden_verdict_chain.py）守住这一点。

接口契约（所有方向必须实现）：
    decide(*, rules, scenes, validate_ok, consistency_ok, compiler, ...) -> dict
        返回 {"verdict": pass|fail|undetermined, "reasons": [...]}
    build_package(...) -> dict
        返回 acceptance-v2 结构的验收包
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import verdict as V  # noqa: E402

ID = "plc"


def decide(
    *,
    rules: list[dict],
    scenes: dict,
    validate_ok: bool | None,
    consistency_ok: bool | None,
    compiler: dict,
    consistency_error: str | None = None,
    agent_ok: bool = True,
    degraded: bool = False,
    spec_error: str | None = None,
    expected_rule_count: int | None = None,
    timeout: bool = False,
) -> dict:
    """PLC 方向的三态结论。

    与 v15 的唯一差别：超时不再回放旧记录（录播），而是如实标未判定。
    """
    if timeout:
        return {"verdict": V.UNDETERMINED, "reasons": ["run_timeout:运行超时，本次没有结论"]}
    return V.decide_verdict(
        rules=rules,
        scenes=scenes,
        validate_ok=validate_ok,
        consistency_ok=consistency_ok,
        consistency_error=consistency_error,
        compiler=compiler,
        agent_ok=agent_ok,
        degraded=degraded,
        spec_error=spec_error,
        expected_rule_count=expected_rule_count,
    )


def build_package(**kw) -> dict:
    """acceptance-v2 验收包。"""
    kw.setdefault("vertical", {"id": ID, "pack_version": "2.0.0"})
    return V.build_acceptance(**kw)

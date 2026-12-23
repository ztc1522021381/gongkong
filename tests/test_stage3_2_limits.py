"""阶段 3.2 回归测试：统一时限层级校验、Deadline 剩余预算、输入上限拒绝。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import policy  # noqa: E402


def test_32_limits_hierarchy_validated():
    for did in ("plc", "embedded"):
        lim = policy.limits_for_direction(did)
        assert lim.step_timeout_s < lim.tool_timeout_s < lim.run_timeout_s

    with pytest.raises(ValueError, match="时限层级非法"):
        policy.validate_limits(policy.ExecutionLimits(step_timeout_s=100, tool_timeout_s=50, run_timeout_s=200))


def test_32_input_caps_reject_excess():
    with pytest.raises(ValueError, match="超过上限"):
        policy.check_input_caps(cycles=999_999)
    with pytest.raises(ValueError, match="超过上限"):
        policy.check_input_caps(source_bytes=10 * 1024 * 1024)
    policy.check_input_caps(cycles=200, tests_count=10, points_count=20)


def test_32_deadline_counts_down():
    dl = policy.Deadline(0.2)
    assert not dl.expired()
    assert dl.remaining(cap=0.05) <= 0.05
    time.sleep(0.22)
    assert dl.expired()
    assert dl.remaining() == 0.0

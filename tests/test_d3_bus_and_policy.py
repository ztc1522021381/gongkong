"""Tests for D3: gk.bus.tools contracts and removal of _READONLY_PREFIXES auto-allow."""

from __future__ import annotations

import policy
from gk.bus.tools import FORBIDDEN, Tool, ToolResult


def test_tools_module_reexports_bus_contracts():
    import tools

    assert tools.Tool is Tool
    assert tools.ToolResult is ToolResult
    assert tools.FORBIDDEN is FORBIDDEN


def test_undeclared_get_or_read_prefix_is_unknown_not_auto_allowed():
    for name in ("get_secret", "read_registers", "list_devices", "query_status"):
        eff = policy.classify_tool_effects(name, "harmless description")
        assert eff == [policy.EFFECT_UNKNOWN], f"{name} must default to EFFECT_UNKNOWN, got {eff}"
        assert policy.is_effect_auto_allowed(eff) is False


def test_declared_readonly_tool_still_escalates_on_dangerous_description():
    eff = policy.classify_tool_effects(
        "get_status",
        "flash firmware image to target board",
        declared_effects=[policy.EFFECT_READ_HOST],
    )
    assert policy.EFFECT_WRITE_DEVICE in eff
    assert policy.EFFECT_READ_HOST not in eff
    assert policy.is_effect_auto_allowed(eff) is False

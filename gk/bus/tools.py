"""Generic tool contract definitions (Layer 2: bus).

Domain-specific tool implementations (PLC, embedded, etc.) live in their
respective packs; this module holds only the reusable ``Tool``, ``ToolResult``,
and ``FORBIDDEN`` list.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

# These operations must never appear in any tool registry.
FORBIDDEN = frozenset(
    {
        "write_plc",  # 直接写真实 PLC
        "force_device",  # 强制设备点位
        "mouse_click",  # 模拟鼠标
        "keyboard_input",  # 模拟键盘
        "delete_file",  # 删文件
        "shell",  # 任意命令
    }
)


@dataclass
class ToolResult:
    ok: bool
    content: str  # 给模型看的
    data: dict = field(default_factory=dict)  # 给 UI / 断言看的

    def as_message(self, call_id: str, name: str) -> dict:
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": self.content,
        }


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema
    fn: Callable[..., ToolResult]

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

"""Generic tool contract definitions (Layer 2: bus).

Domain-specific tool implementations (PLC, embedded, etc.) live in their
respective packs; this module holds only the reusable ``Tool``, ``ToolResult``,
and ``FORBIDDEN`` list.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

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


class BaseToolBox:
    """Domain-agnostic tool registry with workspace boundary and audit log."""

    def __init__(self, project_dir: Path, plc_exe: Path | None = None):
        self.project_dir = Path(project_dir).resolve()
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.plc_exe = Path(plc_exe) if plc_exe else None
        self.tools: dict[str, Tool] = {}
        self.audit: list[dict] = []
        self._audit_dumped = 0

    def _safe_path(self, rel: str) -> Path:
        """Restrict relative paths strictly inside ``self.project_dir``."""
        p = (self.project_dir / rel).resolve()
        if not p.is_relative_to(self.project_dir):
            raise PermissionError(f"路径越界，拒绝访问项目目录外: {rel}")
        return p

    def dump_audit(self, path: Path) -> int:
        """Append un-flushed audit entries as JSONL; return count written."""
        rows = self.audit[self._audit_dumped :]
        if not rows:
            return 0
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **row}, ensure_ascii=False) + "\n")
        self._audit_dumped = len(self.audit)
        return len(rows)

    def _log(self, tool: str, args: dict, ok: bool, note: str = "") -> None:
        self.audit.append({"tool": tool, "args": args, "ok": ok, "note": note})

    def register(self, tool: Tool) -> bool:
        import policy as _pol

        raw = (tool.name or "").strip().lower()
        tail = raw.split("__", 2)[-1] if raw.startswith("mcp__") else raw
        blocked = raw in FORBIDDEN or tail in FORBIDDEN or _pol.is_forbidden_tool(raw)
        if blocked:
            if raw.startswith("mcp__"):
                self._log(tool.name, {}, False, "skipped_forbidden_mcp_tool")
                return False
            raise ValueError(f"禁止注册危险工具: {tool.name}")
        self.tools[tool.name] = tool
        return True

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def call(self, name: str, args: dict) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult(False, f"未知工具 {name!r}，可用: {list(self.tools)}")
        try:
            result = tool.fn(**args)
        except TypeError as e:
            result = ToolResult(False, f"参数错误: {e}")
        except PermissionError as e:
            self._log(name, args, False, str(e))
            return ToolResult(False, f"被治理层拒绝: {e}")
        except Exception as e:  # noqa: BLE001
            result = ToolResult(False, f"{type(e).__name__}: {e}")
        self._log(name, args, result.ok)
        return result

"""方向（direction）注册表：控制台启动时扫描 directions/ 自动加载每个方向。

为什么需要
----------
提洵词和工具都写死在 PLC 上，加一个方向就得改主体代码（agent.py、tools.py、webapp/*）。
这里把「方向」变成一个目录 + 一份 direction.yaml，加方向不改内核。

每个方向目录：
    directions/<id>/
        direction.yaml   名称、图标、主题色、欢迎语、推荐指令、工具清单、可选模型、验收器入口
        prompt.md        方向系统提示词（agent.py 不再写死 PLC 提示词）
        judge.py         方向验收器：输出与 verdict.py 同一套三态 + 验收包
        tools/           方向工具适配器（可选）
        views/           方向专有视图声明（可选）
        samples/         金样例与回归用例（可选）

内核（根目录）不随方向变化：agent 循环、llm、工具注册与治理层、verdict 三态框架。

硬规则（平台化方案 3.5 / 4.6）：
  - 没有 judge.py 的方向不能上架 —— 结论只能由验证器给出
  - 方向包之间不能互相 import，只能依赖内核
  - 方向不能自带前端代码，只能声明要哪些平台渲染器
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIRECTIONS_DIR = HERE / "directions"

# direction.yaml 是 JSON 的子集（YAML 超集），零依赖：用 JSON 写，扩展名 .yaml 便于以后升级
MANIFEST_NAME = "direction.yaml"
REQUIRED_FIELDS = ("id", "name")
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# 平台保留的渲染器类型：方向只能声明要哪些，不能自带前端代码
PLATFORM_RENDERERS = frozenset(
    {
        "code",
        "table",
        "timeseries",
        "verdict",
        "acceptance",
        "log",
        "file",
        "diff",
        "diagram",
        "markdown",
    }
)


class DirectionError(RuntimeError):
    """方向包配置有问题，不能上架。"""


@dataclass
class Direction:
    """一个方向的完整声明。"""

    id: str
    name: str
    root: Path
    manifest: dict
    prompt_path: Path | None = None
    judge_path: Path | None = None
    available: bool = True
    unavailable_reason: str = ""
    tool_names: list[str] = field(default_factory=list)
    view_ids: list[str] = field(default_factory=list)
    models: dict = field(default_factory=dict)
    renderers: list[str] = field(default_factory=list)
    limits: dict = field(default_factory=dict)

    # ---- 展示字段（前端外壳按这些参数化页面）----
    @property
    def icon(self) -> str:
        return str(self.manifest.get("icon") or "")

    @property
    def theme(self) -> dict:
        return dict(self.manifest.get("theme") or {})

    @property
    def welcome(self) -> str:
        return str(self.manifest.get("welcome") or "")

    @property
    def suggestions(self) -> list[str]:
        return [str(x) for x in (self.manifest.get("suggestions") or [])]

    @property
    def disclaimer(self) -> str:
        return str(self.manifest.get("disclaimer") or "")

    @property
    def status(self) -> str:
        """available / building —— 建设中方向显示占位，不允许运行。"""
        return str(self.manifest.get("status") or ("available" if self.available else "building"))

    def prompt_text(self) -> str:
        if self.prompt_path and self.prompt_path.exists():
            return self.prompt_path.read_text(encoding="utf-8")
        return ""

    def public(self) -> dict:
        """给前端的展示配置（不含路径）。"""
        return {
            "id": self.id,
            "name": self.name,
            "icon": self.icon,
            "theme": self.theme,
            "welcome": self.welcome,
            "suggestions": self.suggestions,
            "disclaimer": self.disclaimer,
            "status": self.status,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "models": self.models,
            "renderers": self.renderers,
            "views": self.view_ids,
            "tools": self.tool_names,
            "limits": self.limits,
            "has_judge": bool(self.judge_path and self.judge_path.exists()),
        }


def _read_manifest(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise DirectionError(f"{path} 不是合法 JSON（direction.yaml 目前用 JSON 语法）：{e}") from e
    if not isinstance(data, dict):
        raise DirectionError(f"{path} 顶层必须是对象")
    return data


def _validate(did: str, m: dict, root: Path) -> Direction:
    for f in REQUIRED_FIELDS:
        if not m.get(f):
            raise DirectionError(f"directions/{did}/{MANIFEST_NAME} 缺少必填字段 {f!r}")
    if m["id"] != did:
        raise DirectionError(f"directions/{did}/ 的 id 字段是 {m['id']!r}，必须与目录名一致")
    if not ID_RE.match(did):
        raise DirectionError(f"方向 id {did!r} 不合法（只允许小写字母开头，字母/数字/下划线/连字符，≤32 字符）")

    for r in m.get("renderers") or []:
        if r not in PLATFORM_RENDERERS:
            raise DirectionError(
                f"方向 {did} 声明了平台没有的渲染器 {r!r}；方向不能自带前端代码，只能用 {sorted(PLATFORM_RENDERERS)}"
            )

    judge_rel = m.get("judge")
    judge_path = (root / judge_rel) if judge_rel else None
    prompt_rel = m.get("prompt")
    prompt_path = (root / prompt_rel) if prompt_rel else None

    available = str(m.get("status") or "available") == "available"
    reason = str(m.get("unavailable_reason") or "")

    if available:
        # 硬规则：没有验收器的方向不能上架 —— 结论只能由验证器给出
        if not judge_path or not judge_path.exists():
            raise DirectionError(
                f"方向 {did} 状态是 available 但没有 judge.py（manifest 里 judge 字段：{judge_rel!r}）。"
                "没有验收器就不能上架：结论只能由验证器给出。"
            )
        if not prompt_path or not prompt_path.exists():
            raise DirectionError(f"方向 {did} 状态是 available 但没有提示词文件（prompt 字段：{prompt_rel!r}）")

    tools = [str(t.get("name") if isinstance(t, dict) else t) for t in (m.get("tools") or [])]
    views = [str(v.get("id") if isinstance(v, dict) else v) for v in (m.get("views") or [])]
    return Direction(
        id=did,
        name=str(m["name"]),
        root=root,
        manifest=m,
        prompt_path=prompt_path,
        judge_path=judge_path,
        available=available,
        unavailable_reason=reason,
        tool_names=[t for t in tools if t],
        view_ids=[v for v in views if v],
        models=dict(m.get("models") or {}),
        renderers=[str(r) for r in (m.get("renderers") or [])],
        limits=dict(m.get("limits") or {}),
    )


_cache: dict[str, Direction] | None = None


def load_all(*, refresh: bool = False, strict: bool = True) -> dict[str, Direction]:
    """扫描 directions/ 加载全部方向。

    strict=True（默认）：保持严格校验语义，任一方向配置错误即抛 DirectionError。
    strict=False（阶段 6.2）：单个方向配置写错时隔离为 available=False（“配置有误”），不影响其他方向。
    """
    global _cache
    if _cache is not None and not refresh:
        return _cache
    out: dict[str, Direction] = {}
    if DIRECTIONS_DIR.is_dir():
        for d in sorted(DIRECTIONS_DIR.iterdir()):
            if not d.is_dir() or d.name.startswith((".", "_")):
                continue
            mf = d / MANIFEST_NAME
            if not mf.exists():
                continue
            try:
                out[d.name] = _validate(d.name, _read_manifest(mf), d)
            except Exception as exc:  # noqa: BLE001
                if strict:
                    raise
                out[d.name] = Direction(
                    id=d.name,
                    name=d.name,
                    root=d,
                    manifest={},
                    available=False,
                    unavailable_reason=f"配置有误：{type(exc).__name__}: {exc}",
                )
    _cache = out
    return out


def get(did: str) -> Direction:
    dirs = load_all()
    if did not in dirs:
        raise DirectionError(f"没有方向 {did!r}，已有：{sorted(dirs)}")
    return dirs[did]


def default_id() -> str:
    """默认方向：manifest 里标了 default 的，否则第一个 available 的，再否则 plc。"""
    dirs = load_all()
    for d in dirs.values():
        if d.manifest.get("default") and d.available:
            return d.id
    for d in dirs.values():
        if d.available:
            return d.id
    return "plc" if "plc" in dirs else (next(iter(dirs), "") or "plc")


def list_public() -> list[dict]:
    return [d.public() for d in load_all().values()]

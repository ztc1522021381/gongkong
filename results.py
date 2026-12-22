"""结果类型契约：平台统一定义，方向包只能产出这些类型。

为什么需要
----------
「前端只发消息、看流式输出、按类型展示结果」这条要成立，前提是结果类型由平台定义。
方向包不能自带前端代码（directions.py 已拦住），它只能产出平台认得的类型，
由平台自己的渲染器展示。第三方前端代码进页面就是跨站脚本风险。

类型清单（架构方案 4.8.2）
--------------------------
    markdown    text
    code        language, path, content, sha256
    diff        base_sha256, patch
    table       columns, rows, caption
    timeseries  x, series[], time_base
    verdict     verdict, reasons[], rules[]
    acceptance  acceptance_id, summary
    file        name, mime, size, object_key
    log         lines[]
    diagram     format, content（服务端净化后）

新增类型必须同时加到这里、web/js/renderers.js 和 tests/test_results.py 三处，
否则前端拿不到渲染器，会显示成原始 JSON。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

TYPES = (
    "markdown",
    "code",
    "diff",
    "table",
    "timeseries",
    "verdict",
    "acceptance",
    "file",
    "log",
    "diagram",
)

# 每种类型的必填字段。缺字段的结果不接收 —— 宁可报错，不要让前端猜。
REQUIRED = {
    "markdown": ("text",),
    "code": ("language", "content"),
    "diff": ("base_sha256", "patch"),
    "table": ("columns", "rows"),
    "timeseries": ("x", "series"),
    "verdict": ("verdict",),
    "acceptance": ("acceptance_id",),
    "file": ("name", "mime", "size"),
    "log": ("lines",),
    "diagram": ("format", "content"),
}

# diagram 的 format 白名单
DIAGRAM_FORMATS = ("mermaid", "svg")

# 服务端净化：SVG 里能执行脚本的标签与属性一律去掉
_SVG_DANGEROUS = re.compile(
    r"<\s*(script|foreignObject|iframe|object|embed|link|meta)\b[^>]*>.*?<\s*/\s*\1\s*>|"
    r"<\s*(script|foreignObject|iframe|object|embed|link|meta)\b[^>]*/?\s*>",
    re.I | re.S,
)
_SVG_ON_ATTR = re.compile(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_SVG_HREF = re.compile(r"\s(xlink:href|href)\s*=\s*(\"javascript:[^\"]*\"|'javascript:[^']*'|javascript:[^\s>]+)", re.I)


class ResultError(ValueError):
    """结果不合约：类型未知或必填字段缺失。"""


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def sanitize_svg(content: str) -> str:
    """SVG 净化：去掉 script/foreignObject/on* 事件属性/javascript: 链接。"""
    s = _SVG_DANGEROUS.sub("", content or "")
    s = _SVG_ON_ATTR.sub("", s)
    s = _SVG_HREF.sub("", s)
    return s


def make(kind: str, title: str = "", **fields) -> dict:
    """构造一个合规结果。缺必填字段直接抛 ResultError（不允许产出半成品给前端）。"""
    if kind not in TYPES:
        raise ResultError(f"未知结果类型 {kind!r}，允许：{list(TYPES)}")
    missing = [f for f in REQUIRED[kind] if fields.get(f) is None]
    if missing:
        raise ResultError(f"结果类型 {kind} 缺必填字段 {missing}")
    if kind == "diagram":
        fmt = fields.get("format")
        if fmt not in DIAGRAM_FORMATS:
            raise ResultError(f"diagram.format 必须是 {DIAGRAM_FORMATS}，收到 {fmt!r}")
        if fmt == "svg":
            fields["content"] = sanitize_svg(fields.get("content", ""))
    body = {k: v for k, v in fields.items()}
    if kind == "code" and "sha256" not in body:
        body["sha256"] = _sha(body.get("content", ""))
    return {
        "type": kind,
        "title": title or kind,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "data": body,
    }


def validate(result: dict) -> None:
    """校验一个结果是否符合契约（收尾时用，防止方向包产出野类型）。"""
    if not isinstance(result, dict):
        raise ResultError("结果必须是对象")
    kind = result.get("type")
    if kind not in TYPES:
        raise ResultError(f"未知结果类型 {kind!r}")
    data = result.get("data")
    if not isinstance(data, dict):
        raise ResultError(f"结果 {kind} 的 data 必须是对象")
    missing = [f for f in REQUIRED[kind] if data.get(f) is None]
    if missing:
        raise ResultError(f"结果 {kind} 缺必填字段 {missing}")


# ---------------------------------------------------------------- 产物 -----
def artifacts_dir(root: Path, session_id: str, run_id: str) -> Path:
    """产物落盘位置：out/sessions/<session>/runs/<run>/artifacts/。

    按 session 分目录，为阶段 5 的多人共用铺路（那时改成按 user/tenant 分）。
    """
    d = Path(root) / "out" / "sessions" / (session_id or "default") / "runs" / run_id / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_artifact(root: Path, session_id: str, run_id: str, result: dict) -> dict:
    """把一个结果落盘，返回带 object_key 的元信息。"""
    validate(result)
    d = artifacts_dir(root, session_id, run_id)
    n = len(list(d.glob("*.json"))) + 1
    name = f"{n:03d}-{result['type']}.json"
    p = d / name
    p.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "type": result["type"],
        "title": result.get("title", ""),
        "object_key": str(p.relative_to(Path(root))).replace("\\", "/"),
        "bytes": p.stat().st_size,
    }


def list_artifacts(root: Path, session_id: str, run_id: str) -> list[dict]:
    d = Path(root) / "out" / "sessions" / (session_id or "default") / "runs" / run_id / "artifacts"
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(r, dict) or r.get("type") not in TYPES:
            continue
        out.append(
            {
                "type": r["type"],
                "title": r.get("title", ""),
                "object_key": str(p.relative_to(Path(root))).replace("\\", "/"),
                "bytes": p.stat().st_size,
                "created_at": r.get("created_at", ""),
            }
        )
    return out


def read_artifact(root: Path, object_key: str) -> dict:
    """按 object_key 读回。路径越界一律拒绝（不信任调用方给的 key）。"""
    base = Path(root).resolve()
    p = (base / object_key).resolve()
    if not p.is_relative_to(base) or not p.is_file():
        raise FileNotFoundError(f"产物不存在或越界：{object_key}")
    if p.suffix != ".json":
        raise FileNotFoundError(f"只允许读 .json 产物：{object_key}")
    return json.loads(p.read_text(encoding="utf-8"))


# ------------------------------------------------------- PLC 产物构造 ------
def plc_artifacts(
    *,
    task_id: str,
    source: str,
    spec: dict,
    trace: list[dict] | None,
    acceptance: dict,
    verdict: str,
    reasons: list[str],
    rules: list[dict],
    code_path: str = "",
) -> list[dict]:
    """一次 PLC 运行产出的全部结果。方向包只产出这些类型，不碰前端。"""
    out: list[dict] = []
    if source:
        out.append(
            make("code", "ST 源码", language="iecst", path=code_path or f"projects/{task_id}/main.st", content=source)
        )
    pts = spec.get("points") or []
    if pts:
        out.append(
            make(
                "table",
                "点表",
                columns=["tag", "addr", "dir", "type", "cn"],
                rows=[[p.get("tag"), p.get("addr"), p.get("dir"), p.get("type"), p.get("cn")] for p in pts],
                caption=f"{len(pts)} 个点",
            )
        )
    if trace:
        sv = spec.get("state_var", "state")
        tags = [p.get("tag") for p in pts][:12]
        out.append(
            make(
                "timeseries",
                "扫描周期轨迹",
                x=[t.get("cycle") for t in trace],
                series=[
                    {"name": tg, "values": [t["state"].get(tg) for t in trace]}
                    for tg in tags
                    if tg and any(t["state"].get(tg) is not None for t in trace)
                ],
                time_base={
                    "kind": "scan_cycle",
                    "scan_ms": spec.get("scan_ms", 10),
                    "note": "持续时间按 scan_ms×周期数换算，不是操作系统墙钟",
                },
                state_series=[[t.get("cycle"), t["state"].get(sv)] for t in trace],
            )
        )
    out.append(make("verdict", "结论", verdict=verdict, reasons=list(reasons), rules=list(rules)))
    out.append(
        make(
            "acceptance",
            "验收包",
            acceptance_id=acceptance.get("run_id", ""),
            summary={
                k: acceptance.get(k)
                for k in (
                    "verdict",
                    "verdict_cn",
                    "verdict_reason",
                    "rules_summary",
                    "rules_declared",
                    "content_sha256",
                    "acceptance_version",
                )
            },
            path=acceptance.get("_path", ""),
        )
    )
    return out

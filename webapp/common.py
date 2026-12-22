"""接口层共用的小工具。"""

from __future__ import annotations

import json

import registry


def task_meta(task: str) -> dict:
    """题面与标签统一从 projects/<id>/spec.json 取（prompt 在 spec 里，I/O 行已由点表生成）。"""
    try:
        spec = registry.load_spec(task)
    except FileNotFoundError:
        return {"label": task, "prompt": "", "inferred": False}
    title = spec.get("title") or task
    label = f"{title}" + ("（例题）" if spec.get("builtin") else "")
    return {"label": label, "prompt": spec.get("prompt") or "", "inferred": bool(spec.get("inferred"))}


def is_project(task: str) -> bool:
    """task 是不是一个真实项目（非法名字、未知项目都返回 False）。"""
    try:
        registry.load_spec(task)
        return True
    except (FileNotFoundError, ValueError):
        return False


def jsonable(value):
    """事件里的 data 必须能进 JSON。"""
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)

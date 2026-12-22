"""模型服务分类：决定这次调用要不要身份与额度（阶段 5-G/H）。

用户需求（TC 2026-12-06 确认）
------------------------------
> 我自己独立用的，不需要充值什么的。
> 只有调用其他模型的时候，才会显示余额和登录登出啥的。
> 我不部署自己的模型 —— 是自己配 key 或反代来调用别人的模型。

判据（不是「地址是不是本机」）
------------------------------
    平台内置的默认模型服务（config/llm.json 不存在，落到 DSH 默认代理）
        → 自用。不需要登录、不扣额度、页面不显示登录与余额。

    用户在「模型」弹窗里配了 API key 或反代地址（config/llm.json 存在）
        → 其他模型。需要登录（知道是谁在用）、显示余额、扣额度、运行前预检。
        典型：DeepSeek 官方 key、通义、智谱、Kimi、OpenAI、自己的反代。

为什么不按「本机地址」判断
--------------------------
用户不部署自己的模型 —— 他配的反代可能跑在 127.0.0.1（本机），
也可能跑在另一台机器。按地址判断会把「本机反代」误当自用，
从而绕过登录与额度。真正有意义的问题是「这个 key 是谁的」，
而 config/llm.json 存在与否正是这个问题的答案。

环境变量覆盖
------------
    DSH_LLM_SCOPE=self     强制当自用（不登录、不扣额度）
    DSH_LLM_SCOPE=external 强制当其他模型（登录 + 额度）
    不设                   按 config/llm.json 是否存在自动判断
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SCOPE_SELF = "self"
SCOPE_EXTERNAL = "external"


def _config_path(root_dir: str) -> Path:
    return Path(root_dir) / "config" / "llm.json"


def has_custom_model(root_dir: str) -> bool:
    """用户有没有配自己的模型（API key 或反代地址）。

    config/llm.json 存在且有 base_url + api_key → 算配了。
    """
    p = _config_path(root_dir)
    if not p.exists():
        return False
    try:
        j = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # 配置文件坏了：保守当作配了（宁可多要身份）
        return True
    return bool(j.get("base_url")) and bool(j.get("api_key"))


def scope_for(root_dir: str) -> str:
    """这次模型调用属于哪一类。"""
    forced = (os.environ.get("DSH_LLM_SCOPE") or "").strip().lower()
    if forced in (SCOPE_SELF, SCOPE_EXTERNAL):
        return forced
    return SCOPE_EXTERNAL if has_custom_model(root_dir) else SCOPE_SELF


def needs_identity(root_dir: str) -> bool:
    """调用模型要不要登录与额度。"""
    return scope_for(root_dir) == SCOPE_EXTERNAL


def describe(root_dir: str) -> dict:
    """给前端展示用的说明。前端按这些字段决定显示什么。"""
    scope = scope_for(root_dir)
    cfg = _config_path(root_dir)
    base_url = ""
    model = ""
    name = ""
    if cfg.exists():
        try:
            j = json.loads(cfg.read_text(encoding="utf-8"))
            base_url = str(j.get("base_url") or "")
            model = str(j.get("model") or "")
            name = str(j.get("name") or "")
        except (json.JSONDecodeError, OSError):
            pass
    ext = scope == SCOPE_EXTERNAL
    return {
        "scope": scope,
        "needs_identity": ext,
        "needs_login_ui": ext,
        "needs_balance_ui": ext,
        "has_custom_model": has_custom_model(root_dir),
        "base_url": base_url,
        "model": model,
        "name": name,
        "label": "其他模型（需要登录与额度）" if ext else "平台默认模型（自用）",
    }


def current_scope(root_dir: str) -> dict:
    """读当前配置判断。永不抛异常。"""
    try:
        return describe(root_dir)
    except Exception:  # noqa: BLE001 - 分类失败不能让它崩，保守处理
        return {
            "scope": SCOPE_EXTERNAL,
            "needs_identity": True,
            "needs_login_ui": True,
            "needs_balance_ui": True,
            "has_custom_model": True,
            "base_url": "",
            "model": "",
            "name": "",
            "label": "其他模型（分类失败，保守处理）",
        }

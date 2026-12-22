"""模型服务分类（webapp/llm_scope.py）—— 不需要编译器。

用户需求：自用模型不需要登录/余额；只有调用其他模型（自己配 key 或反代）时才需要。
判据是「config/llm.json 存不存在」，不是「地址是不是本机」。
"""

from __future__ import annotations

import json

import pytest

from webapp import llm_scope as L


@pytest.fixture()
def root(tmp_path):
    """一个干净的仓库根（没有 config/llm.json）。"""
    return str(tmp_path)


def _write_cfg(root: str, **fields) -> None:
    from pathlib import Path

    d = Path(root) / "config"
    d.mkdir(parents=True, exist_ok=True)
    (d / "llm.json").write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")


# ------------------------------------------------------- 默认 = 自用 -------
def test_no_config_is_self(root):
    """没配模型 → 用平台默认的 → 自用，不登录不扣额度。"""
    assert L.has_custom_model(root) is False
    assert L.scope_for(root) == L.SCOPE_SELF
    assert L.needs_identity(root) is False


def test_describe_self_has_no_login_ui(root):
    d = L.describe(root)
    assert d["scope"] == L.SCOPE_SELF
    assert d["needs_login_ui"] is False
    assert d["needs_balance_ui"] is False
    assert d["needs_identity"] is False
    assert d["has_custom_model"] is False
    assert "自用" in d["label"]


# ---------------------------------------------- 配了 key/反代 = 其他模型 ----
def test_config_with_key_is_external(root):
    """配了 API key → 其他模型 → 要登录与余额。"""
    _write_cfg(root, base_url="https://api.deepseek.com", api_key="sk-xxx", model="deepseek-chat")
    assert L.has_custom_model(root) is True
    assert L.scope_for(root) == L.SCOPE_EXTERNAL
    assert L.needs_identity(root) is True


def test_local_reverse_proxy_is_still_external(root):
    """本机反代也算「其他模型」—— 用户不部署自己的模型，反代是调别人的服务。

    早期版本按 127.0.0.1 判断，会把本机反代误当自用从而绕过登录与额度。
    """
    _write_cfg(root, base_url="http://127.0.0.1:18080", api_key="sk-through-proxy", model="deepseek-chat")
    assert L.scope_for(root) == L.SCOPE_EXTERNAL
    assert L.needs_identity(root) is True


def test_remote_reverse_proxy_is_external(root):
    _write_cfg(root, base_url="https://my-proxy.example.com/v1", api_key="sk-xxx", model="gpt-4o-mini")
    assert L.needs_identity(root) is True


def test_describe_external_has_login_ui(root):
    _write_cfg(root, base_url="https://api.deepseek.com", api_key="sk-xxx", model="deepseek-chat", name="DeepSeek 官方")
    d = L.describe(root)
    assert d["scope"] == L.SCOPE_EXTERNAL
    assert d["needs_login_ui"] is True
    assert d["needs_balance_ui"] is True
    assert d["has_custom_model"] is True
    assert d["base_url"] == "https://api.deepseek.com"
    assert d["model"] == "deepseek-chat"
    assert d["name"] == "DeepSeek 官方"
    assert "登录" in d["label"] and "额度" in d["label"]


# ---------------------------------------------------- 配置不完整/损坏 -------
def test_config_without_key_is_not_custom(root):
    """只有 base_url 没有 key → 不算配了（没法调）。"""
    _write_cfg(root, base_url="https://api.deepseek.com", model="x")
    assert L.has_custom_model(root) is False
    assert L.scope_for(root) == L.SCOPE_SELF


def test_config_without_base_url_is_not_custom(root):
    _write_cfg(root, api_key="sk-xxx", model="x")
    assert L.has_custom_model(root) is False


def test_broken_config_is_conservative(root):
    """配置坏了 → 保守当作配了（宁可多要身份）。"""
    from pathlib import Path

    d = Path(root) / "config"
    d.mkdir(parents=True, exist_ok=True)
    (d / "llm.json").write_text("{not json", encoding="utf-8")
    assert L.has_custom_model(root) is True
    assert L.needs_identity(root) is True


def test_empty_config_object_is_not_custom(root):
    _write_cfg(root)
    assert L.has_custom_model(root) is False


# ---------------------------------------------------------- 环境覆盖 -------
def test_force_self(monkeypatch, root):
    _write_cfg(root, base_url="https://api.deepseek.com", api_key="sk-xxx")
    monkeypatch.setenv("DSH_LLM_SCOPE", "self")
    assert L.scope_for(root) == L.SCOPE_SELF
    assert L.needs_identity(root) is False


def test_force_external(monkeypatch, root):
    monkeypatch.setenv("DSH_LLM_SCOPE", "external")
    assert L.scope_for(root) == L.SCOPE_EXTERNAL
    assert L.needs_identity(root) is True


def test_invalid_override_falls_back_to_auto(monkeypatch, root):
    monkeypatch.setenv("DSH_LLM_SCOPE", "garbage")
    assert L.scope_for(root) == L.SCOPE_SELF  # 没配置 → 自用
    _write_cfg(root, base_url="https://x", api_key="k")
    assert L.scope_for(root) == L.SCOPE_EXTERNAL  # 配了 → 其他模型


# ------------------------------------------------------------ 兜底 ---------
def test_current_scope_never_raises(monkeypatch, root):
    monkeypatch.setattr(L, "describe", lambda _r: (_ for _ in ()).throw(RuntimeError("boom")))
    d = L.current_scope(root)
    assert d["scope"] == L.SCOPE_EXTERNAL
    assert d["needs_identity"] is True
    assert "保守" in d["label"]


def test_current_scope_normal(root):
    assert L.current_scope(root)["scope"] == L.SCOPE_SELF


def test_describe_fields_complete(root):
    """前端按这些字段决定显示什么，缺一个就不知道该不该显示登录入口。"""
    for setup in (lambda: None, lambda: _write_cfg(root, base_url="https://x", api_key="k")):
        setup()
        d = L.describe(root)
        for k in (
            "scope",
            "needs_identity",
            "needs_login_ui",
            "needs_balance_ui",
            "has_custom_model",
            "base_url",
            "model",
            "name",
            "label",
        ):
            assert k in d, f"缺 {k}"

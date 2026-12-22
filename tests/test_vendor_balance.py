"""厂商余额查询（webapp/vendor_balance.py）—— 不需要联网。

原则：查不到就明确说查不了，绝不编造数字。
"""

from __future__ import annotations

import urllib.error
import urllib.request


from webapp import vendor_balance as VB


# ----------------------------------------------------------- 厂商识别 ------
def test_provider_recognition():
    assert VB.provider_of("https://api.deepseek.com") == "deepseek"
    assert VB.provider_of("https://api.moonshot.cn/v1") == "moonshot"
    assert VB.provider_of("https://open.bigmodel.cn/api/paas/v4") == "zhipu"
    assert VB.provider_of("https://api.openai.com/v1") == "unknown"
    assert VB.provider_of("http://127.0.0.1:18080") == "unknown"
    assert VB.provider_of("") == "unknown"
    assert VB.provider_of("not a url") == "unknown"


# --------------------------------------------------------- 参数缺失 --------
def test_missing_config_is_honest():
    r = VB.query("", "")
    assert r["ok"] is False
    assert "没有配置" in r["reason"]


def test_missing_key_is_honest():
    r = VB.query("https://api.deepseek.com", "")
    assert r["ok"] is False


# ------------------------------------------------------- 不认识的服务 ------
def test_unknown_provider_says_so():
    """不认识的（或反代）必须明确说查不了，并列出支持的。"""
    r = VB.query("https://api.openai.com/v1", "sk-xxx")
    assert r["ok"] is False
    assert r["provider"] == "unknown"
    assert "没有公开的余额接口" in r["reason"] or "不认识" in r["reason"]
    assert "deepseek" in r["supported"]


def test_local_proxy_is_unknown():
    r = VB.query("http://127.0.0.1:18080", "sk-through-proxy")
    assert r["ok"] is False
    assert r["provider"] == "unknown"


# --------------------------------------------------- DeepSeek 响应解析 -----
def test_deepseek_parses_balance(monkeypatch):
    payload = {
        "is_available": True,
        "balance_infos": [
            {
                "currency": "CNY",
                "total_balance": "110.00",
                "granted_balance": "10.00",
                "topped_up_balance": "100.00",
            }
        ],
    }
    monkeypatch.setattr(VB, "_get", lambda url, key: payload)
    r = VB.query("https://api.deepseek.com", "sk-x")
    assert r["ok"] is True
    assert r["provider"] == "deepseek"
    assert r["total"] == 110.0
    assert r["currency"] == "CNY"
    assert r["available"] is True


def test_deepseek_unavailable_flag(monkeypatch):
    monkeypatch.setattr(
        VB, "_get", lambda u, k: {"is_available": False, "balance_infos": [{"total_balance": "0", "currency": "CNY"}]}
    )
    r = VB.query("https://api.deepseek.com", "sk-x")
    assert r["ok"] is True and r["available"] is False


def test_deepseek_empty_balance_infos(monkeypatch):
    """接口返回了但没有 balance_infos → total 是 None，不是 0。"""
    monkeypatch.setattr(VB, "_get", lambda u, k: {"is_available": True, "balance_infos": []})
    r = VB.query("https://api.deepseek.com", "sk-x")
    assert r["ok"] is True
    assert r["total"] is None
    assert "没有 balance_infos" in r["detail"]


def test_deepseek_url_is_correct(monkeypatch):
    seen = {}

    def fake(url, key):
        seen["url"] = url
        return {"balance_infos": [{"total_balance": "1"}]}

    monkeypatch.setattr(VB, "_get", fake)
    VB.query("https://api.deepseek.com", "sk-x")
    assert seen["url"] == "https://api.deepseek.com/user/balance"


def test_deepseek_url_strips_trailing_slash(monkeypatch):
    seen = {}
    monkeypatch.setattr(VB, "_get", lambda u, k: (seen.update(url=u), {"balance_infos": []})[1])
    VB.query("https://api.deepseek.com/", "sk-x")
    assert not seen["url"].endswith("//user/balance")


# ------------------------------------------------------- 错误处理 ---------
def test_http_error_is_reported(monkeypatch):
    def boom(url, key):
        raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(VB, "_get", boom)
    r = VB.query("https://api.deepseek.com", "sk-bad")
    assert r["ok"] is False
    assert "401" in r["reason"]


def test_network_error_is_reported(monkeypatch):
    def boom(url, key):
        raise urllib.error.URLError("dns fail")

    monkeypatch.setattr(VB, "_get", boom)
    r = VB.query("https://api.deepseek.com", "sk-x")
    assert r["ok"] is False
    assert "连不上" in r["reason"]


def test_non_json_is_reported(monkeypatch):
    def boom(url, key):
        raise VB.BalanceUnavailable("返回的不是 JSON：<html>")

    monkeypatch.setattr(VB, "_get", boom)
    r = VB.query("https://api.deepseek.com", "sk-x")
    assert r["ok"] is False
    assert "不是 JSON" in r["reason"]


def test_unexpected_error_never_raises(monkeypatch):
    """余额查询失败不能崩页面。"""

    def boom(url, key):
        raise ValueError("something weird")

    monkeypatch.setattr(VB, "_get", boom)
    r = VB.query("https://api.deepseek.com", "sk-x")
    assert r["ok"] is False
    assert "ValueError" in r["reason"]


# ------------------------------------------------------ 绝不编造数字 -------
def test_never_invents_numbers(monkeypatch):
    """任何失败路径的 total 都不能是数字 —— 只能是 None 或不出现。"""
    cases = [
        (lambda u, k: (_ for _ in ()).throw(urllib.error.HTTPError(u, 500, "x", {}, None)), "https://api.deepseek.com"),
        (lambda u, k: (_ for _ in ()).throw(urllib.error.URLError("x")), "https://api.deepseek.com"),
        (lambda u, k: {"balance_infos": []}, "https://api.deepseek.com"),
        (lambda u, k: {}, "https://api.deepseek.com"),
    ]
    for fn, url in cases:
        monkeypatch.setattr(VB, "_get", fn)
        r = VB.query(url, "sk-x")
        assert r.get("total") is None, f"{url} 编造了余额：{r}"


# --------------------------------------------------------- 当前配置 --------
def test_query_current_handles_bad_config(monkeypatch):
    import llm

    monkeypatch.setattr(llm.LlmConfig, "load", staticmethod(lambda _r: (_ for _ in ()).throw(RuntimeError("配置坏了"))))
    r = VB.query_current("/nope")
    assert r["ok"] is False
    assert "读不到模型配置" in r["reason"]


def test_query_current_uses_config(monkeypatch):
    import llm

    class FakeCfg:
        base_url = "https://api.deepseek.com"
        api_key = "sk-x"

    monkeypatch.setattr(llm.LlmConfig, "load", staticmethod(lambda _r: FakeCfg()))
    monkeypatch.setattr(VB, "_get", lambda u, k: {"balance_infos": [{"total_balance": "5.5"}]})
    r = VB.query_current("/whatever")
    assert r["ok"] is True and r["total"] == 5.5


# ------------------------------------------------------------ 超时 ---------
def test_timeout_is_short():
    """余额查询不能卡住页面。"""
    assert VB.TIMEOUT <= 15.0

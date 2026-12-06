"""查模型厂商的真实余额（阶段 5-G）。

用户需求（TC 2026-12-06）：余额要「两者都要」——
平台内部记账 + 可选查厂商真实余额。

各家接口不一样，这里做统一适配：

    DeepSeek   GET {base}/user/balance
               → {"is_available": true, "balance_infos": [{"total_balance": "110.00", ...}]}
    通义千问   没有公开余额接口 → 不支持
    智谱 GLM   GET {base}/api/paas/v4/finance/balance（各家 base 路径不同）→ 尽力而为
    OpenAI     GET https://api.openai.com/v1/dashboard/billing/subscription
               （2024 后已废弃）→ 不支持
    反代       取决于反代实现 → 探测一次，失败就明确说「查不了」

原则
----
- 查不到就明确说「查不了」，绝不编造数字。
- 只读接口，不消耗额度。
- 超时短（10s），不能卡住页面。
- API key 只在服务端用，不回前端。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

TIMEOUT = 10.0

# 已知支持余额查询的服务（按 base_url 主机匹配）
_KNOWN = {
    "api.deepseek.com": "deepseek",
    "api.moonshot.cn": "moonshot",
    "open.bigmodel.cn": "zhipu",
}


class BalanceUnavailable(RuntimeError):
    """这个服务查不了余额。"""


def provider_of(base_url: str) -> str:
    """按 base_url 判断厂商。认不出来返回 unknown。"""
    from urllib.parse import urlparse

    try:
        host = (urlparse(str(base_url or "")).hostname or "").lower()
    except ValueError:
        return "unknown"
    return _KNOWN.get(host, "unknown")


def _get(url: str, api_key: str) -> Any:
    req = urllib.request.Request(url, method="GET", headers={
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "gk-balance/1.0",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise BalanceUnavailable(f"返回的不是 JSON：{raw[:120]}") from e


def _deepseek(base_url: str, api_key: str) -> dict:
    """DeepSeek：GET {base}/user/balance"""
    url = base_url.rstrip("/") + "/user/balance"
    d = _get(url, api_key)
    infos = d.get("balance_infos") or []
    if not infos:
        return {"ok": True, "available": bool(d.get("is_available")),
                "total": None, "currency": None, "detail": "接口返回但没有 balance_infos"}
    i = infos[0]
    total = i.get("total_balance")
    return {
        "ok": True,
        "available": bool(d.get("is_available", True)),
        "total": float(total) if total is not None else None,
        "currency": i.get("currency") or "CNY",
        "granted": i.get("granted_balance"),
        "topped_up": i.get("topped_up_balance"),
        "raw": d,
    }


def _moonshot(base_url: str, api_key: str) -> dict:
    """Moonshot（Kimi）：GET {base}/v1/users/me/balance"""
    base = base_url.rstrip("/")
    url = base + ("/users/me/balance" if base.endswith("/v1") else "/v1/users/me/balance")
    d = _get(url, api_key)
    data = d.get("data") or {}
    return {
        "ok": True,
        "available": True,
        "total": data.get("available_balance"),
        "currency": "CNY",
        "raw": d,
    }


def query(base_url: str, api_key: str) -> dict:
    """查厂商余额。

    返回 {"ok": bool, "provider": str, ...}；查不了时 ok=False 并给 reason，
    绝不返回编造的数字。
    """
    if not base_url or not api_key:
        return {"ok": False, "provider": "unknown",
                "reason": "没有配置 base_url 或 api_key"}
    p = provider_of(base_url)
    if p == "unknown":
        return {"ok": False, "provider": "unknown",
                "reason": f"这个服务（{base_url}）没有公开的余额接口，"
                          "或平台还不认识它。平台内部额度仍然可用。",
                "supported": sorted(set(_KNOWN.values()))}
    try:
        if p == "deepseek":
            r = _deepseek(base_url, api_key)
        elif p == "moonshot":
            r = _moonshot(base_url, api_key)
        else:
            return {"ok": False, "provider": p,
                    "reason": f"{p} 的余额接口尚未适配"}
        r["provider"] = p
        return r
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "provider": p,
                "reason": f"厂商返回 {e.code}：{body or e.reason}"}
    except urllib.error.URLError as e:
        return {"ok": False, "provider": p, "reason": f"连不上厂商：{e.reason}"}
    except BalanceUnavailable as e:
        return {"ok": False, "provider": p, "reason": str(e)}
    except Exception as e:  # noqa: BLE001 - 余额查询失败不能崩页面
        return {"ok": False, "provider": p, "reason": f"{type(e).__name__}: {e}"[:200]}


def query_current(root_dir: str) -> dict:
    """按当前配置查。配置读不到就明确说查不了。"""
    try:
        import llm

        cfg = llm.LlmConfig.load(str(root_dir))
        return query(cfg.base_url, cfg.api_key)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "provider": "unknown",
                "reason": f"读不到模型配置：{type(e).__name__}: {e}"[:200]}

"""LLM 适配层：把 DeepSeek 的流式封装成 agent loop 需要的 streamFn。

设计要点：
- 只用 openai SDK（DeepSeek 兼容 OpenAI 协议），不引额外依赖。
- streamFn 签名（model, messages, tools, signal）-> 异步事件流，
  这样 agent loop 完全不关心厂商。
- 支持中断：AbortSignal 一路传到底。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

try:
    from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
except ImportError:  # pragma: no cover
    AsyncOpenAI = None  # type: ignore

    class APITimeoutError(Exception):  # type: ignore[no-redef]
        pass

    class APIConnectionError(Exception):  # type: ignore[no-redef]
        pass


# ------------------------------------------------------------------ config ---
@dataclass
class LlmConfig:
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    temperature: float = 0.0
    max_tokens: int = 4096
    name: str = ""  # 界面显示名，如「DSH 代理」「DeepSeek 官方」「本地 Qwen」

    @classmethod
    def from_env(cls, env_file: str | None = None) -> "LlmConfig":
        """读 .env（如果存在）再读环境变量。"""
        if env_file and os.path.exists(env_file):
            for line in open(env_file, encoding="utf-8"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

        key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise RuntimeError(
                "缺少 DEEPSEEK_API_KEY。请复制 .env.example 为 .env 并填入你的 key，或在环境变量中设置。"
            )
        return cls(
            api_key=key,
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
            temperature=float(os.environ.get("DEEPSEEK_TEMPERATURE", "0")),
            max_tokens=int(os.environ.get("DEEPSEEK_MAX_TOKENS", "4096")),
        )

    # ---- 开放式接口：任何 OpenAI 兼容服务（DeepSeek / 通义 / 智谱 / Kimi / OpenAI / Ollama / vLLM / 本地代理）----
    # 优先级：config/llm.json > .env / 环境变量。界面「⚙ 模型」写的就是 llm.json。
    @classmethod
    def load(cls, root_dir: str) -> "LlmConfig":
        import json
        from pathlib import Path

        cfg_file = Path(root_dir) / "config" / "llm.json"
        if cfg_file.exists():
            try:
                # 尽最大努力收紧已有密钥文件权限
                if os.name != "nt":
                    os.chmod(cfg_file, 0o600)
            except OSError:
                pass
            try:
                j = json.loads(cfg_file.read_text(encoding="utf-8"))
                bu = str(j.get("base_url") or "").strip().rstrip("/")
                if bu and j.get("api_key"):
                    host = cls._host(bu)
                    if bu.lower().startswith("http://") and host not in ("127.0.0.1", "localhost", "::1"):
                        raise ValueError(f"config/llm.json 非本机地址必须使用 https：{bu!r}")
                    return cls(
                        api_key=str(j["api_key"]),
                        base_url=bu,
                        model=str(j.get("model") or "deepseek-chat"),
                        temperature=float(j.get("temperature", 0.0)),
                        max_tokens=int(j.get("max_tokens", 4096)),
                        name=str(j.get("name") or ""),
                    )
            except ValueError:
                raise
            except (OSError, KeyError):
                pass
        return cls.from_env(str(Path(root_dir) / ".env"))

    @staticmethod
    def _host(url: str) -> str:
        from urllib.parse import urlparse

        try:
            return (urlparse(str(url)).hostname or "").lower()
        except ValueError:
            return ""

    @classmethod
    def save(cls, root_dir: str, new: dict) -> dict:
        """把界面提交的配置写进 config/llm.json，返回落盘的那份。

        两条安全规则：
        1. 改了 base_url 的主机，就必须同时给新 key —— 不允许把旧 key 沿用到新地址，
           否则下一次「测试连接」就把密钥发给了别人。
        2. 非本机地址必须 https，否则 key 会明文过网。
        """
        import json
        from pathlib import Path

        cfg_file = Path(root_dir) / "config" / "llm.json"
        cur: dict = {}
        if cfg_file.exists():
            try:
                cur = json.loads(cfg_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                cur = {}

        base_url = str(new.get("base_url") or "").strip()
        model = str(new.get("model") or "").strip()
        if not base_url or not model:
            raise ValueError("base_url 和 model 必填")
        host = cls._host(base_url)
        if not host:
            raise ValueError("base_url 不是合法地址")
        if base_url.lower().startswith("http://") and host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("非本机地址必须用 https，否则 API key 会明文传输")

        key = str(new.get("api_key") or "").strip()
        keep_old = (not key) or key.startswith("••••")
        if keep_old:
            if host != cls._host(cur.get("base_url") or ""):
                raise ValueError("改了接口地址就必须填新的 API key：不允许把旧 key 沿用到新地址")
            key = str(cur.get("api_key") or "")
            if not key:
                try:
                    key = cls.from_env(str(Path(root_dir) / ".env")).api_key
                except RuntimeError:
                    key = ""

        def _num(name: str, default, cast):
            v = new.get(name, cur.get(name, default))
            try:
                return cast(v)
            except (TypeError, ValueError):
                return cast(default)

        out = {
            "name": str(new.get("name") or cur.get("name") or ""),
            "base_url": base_url.rstrip("/"),
            "model": model,
            "temperature": _num("temperature", 0.0, float),
            "max_tokens": _num("max_tokens", 4096, int),
            "api_key": key,
        }
        from io_util import atomic_write_json

        atomic_write_json(cfg_file, out, mode=0o600)
        return out

    def public(self) -> dict:
        """给界面看：key 只露尾 4 位。"""
        k = self.api_key or ""
        return {
            "name": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "api_key_masked": ("••••" + k[-4:]) if len(k) > 4 else ("已设置" if k else ""),
            "has_key": bool(k),
        }


# ------------------------------------------------------------------ events ---
# agent loop 消费的事件类型（刻意保持极少，够 UI 用就行）
@dataclass
class TextDelta:
    text: str


@dataclass
class ThinkingDelta:
    text: str


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class StreamDone:
    text: str = ""
    thinking: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, int] = field(default_factory=dict)


StreamEvent = TextDelta | ThinkingDelta | ToolCallRequest | StreamDone


# ---------------------------------------------------------------- streamFn ---
def _proxy_headers(base_url: str) -> dict[str, str] | None:
    """仅为本机回环 proxy.py 附带 X-Proxy-Token，严禁泄露给外部第三方 API。"""
    host = LlmConfig._host(base_url)
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    tok = (os.environ.get("PROXY_TOKEN") or "").strip()
    if not tok:
        from pathlib import Path

        tok_file = Path(__file__).resolve().parent / "out" / "proxy.token"
        if tok_file.is_file():
            try:
                tok = tok_file.read_text(encoding="utf-8").strip()
            except OSError:
                tok = ""
    return {"X-Proxy-Token": tok} if tok else None


class DeepSeekStream:
    """一个 turn 的流式请求。可迭代，末端 yield StreamDone。"""

    def __init__(self, cfg: LlmConfig, messages: list[dict], tools: list[dict] | None = None):
        if AsyncOpenAI is None:
            raise RuntimeError("需要安装 openai: uv pip install openai")
        self.cfg = cfg
        self.messages = messages
        self.tools = tools or []
        self.client = AsyncOpenAI(
            api_key=cfg.api_key,
            base_url=cfg.base_url,
            timeout=500.0,  # 本地 proxy 上游是 dsh headless，单轮正常 40-90s
            max_retries=0,  # 重试交给 agent 层，避免 3×150s 吃掉一次演示
            default_headers=_proxy_headers(cfg.base_url),
        )

    async def __aiter__(self) -> AsyncIterator[StreamEvent]:
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": self.messages,
            "stream": True,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
        }
        if self.tools:
            kwargs["tools"] = self.tools
            kwargs["tool_choice"] = "auto"

        text_parts: list[str] = []
        think_parts: list[str] = []
        # index -> {id, name, args_buffer}
        pending: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        usage: dict[str, int] = {}

        # 上游是 dsh headless（单轮 40-300s，偶发卡死）；超时重试一次，
        # 免得一次抖动把整条演示打断。
        stream = None
        for attempt in range(3):
            try:
                stream = await self.client.chat.completions.create(**kwargs)
                break
            except (APITimeoutError, APIConnectionError) as exc:
                if attempt == 2:
                    raise
                delay = 2 * (2**attempt)
                sys.stderr.write(f"[llm] 上游超时，{delay}s 后重试（{attempt + 1}/2）：{type(exc).__name__}\n")
                await asyncio.sleep(delay)
        if stream is None:
            raise RuntimeError("上游不可用")
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                u = chunk.usage
                usage = {
                    "prompt_tokens": getattr(u, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(u, "completion_tokens", 0) or 0,
                    "total_tokens": getattr(u, "total_tokens", 0) or 0,
                }
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            if getattr(choice, "finish_reason", None):
                finish_reason = choice.finish_reason

            # DeepSeek reasoner 用 reasoning_content 字段
            rc = getattr(delta, "reasoning_content", None)
            if rc:
                think_parts.append(rc)
                yield ThinkingDelta(rc)

            if getattr(delta, "content", None):
                text_parts.append(delta.content)
                yield TextDelta(delta.content)

            for tc in getattr(delta, "tool_calls", None) or []:
                idx = tc.index if tc.index is not None else 0
                slot = pending.setdefault(idx, {"id": "", "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        slot["name"] = fn.name
                    if getattr(fn, "arguments", None):
                        slot["args"] += fn.arguments

        calls: list[ToolCallRequest] = []
        for idx in sorted(pending):
            slot = pending[idx]
            if not slot["name"]:
                continue
            raw = slot["args"].strip() or "{}"
            try:
                args = json.loads(raw)
            except json.JSONDecodeError as e:
                # 让模型自己看到解析失败，比静默丢弃有用
                args = {"__parse_error__": str(e), "__raw__": raw[:500]}
            calls.append(
                ToolCallRequest(
                    id=slot["id"] or f"call_{idx}",
                    name=slot["name"],
                    arguments=args if isinstance(args, dict) else {"value": args},
                )
            )

        for c in calls:
            yield c
        yield StreamDone(
            text="".join(text_parts),
            thinking="".join(think_parts),
            tool_calls=calls,
            finish_reason=finish_reason,
            usage=usage,
        )


def make_stream_fn(cfg: LlmConfig):
    """返回 agent loop 用的工厂：给定 messages+tools，产出事件流。"""

    def stream_fn(messages: list[dict], tools: list[dict] | None = None) -> DeepSeekStream:
        return DeepSeekStream(cfg, messages, tools)

    return stream_fn


def complete(cfg: LlmConfig, messages: list[dict], max_tokens: int | None = None, timeout: float = 180.0) -> str:
    """一次性非流式补全（给"题面→spec 草案"这类结构化任务用）。同步阻塞，请在工作线程里调。"""
    if AsyncOpenAI is None:
        raise RuntimeError("需要安装 openai: uv pip install openai")
    client = AsyncOpenAI(
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        timeout=timeout,
        max_retries=0,
        default_headers=_proxy_headers(cfg.base_url),
    )

    async def go() -> str:
        # 上游偶发返回空正文（内容落在 reasoning_content 或直接为空）：空了就等 2 秒再试一次
        for attempt in range(2):
            r = await client.chat.completions.create(
                model=cfg.model,
                messages=messages,
                temperature=cfg.temperature,
                max_tokens=max_tokens or cfg.max_tokens,
                stream=False,
            )
            if not r.choices:
                continue
            msg = r.choices[0].message
            text = (getattr(msg, "content", None) or "").strip()
            if not text:
                text = (getattr(msg, "reasoning_content", None) or "").strip()
            if text:
                return text
            if attempt == 0:
                await asyncio.sleep(2)
        return ""

    return asyncio.run(go())


def test_connection(cfg: LlmConfig, timeout: float = 20.0) -> dict:
    """连通性测试：发一句最短的话，回延迟和模型回答的前几十个字。失败给原因。"""
    import time

    if AsyncOpenAI is None:
        return {"ok": False, "error": "没装 openai：uv pip install openai"}
    client = AsyncOpenAI(
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        timeout=timeout,
        max_retries=0,
        default_headers=_proxy_headers(cfg.base_url),
    )
    t0 = time.perf_counter()

    async def go():
        r = await client.chat.completions.create(
            model=cfg.model, messages=[{"role": "user", "content": "只回复两个字：在线"}], max_tokens=8, temperature=0
        )
        return (r.choices[0].message.content or "").strip() if r.choices else ""

    try:
        reply = asyncio.run(go())
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"{type(e).__name__}: {str(e)[:160]}",
            "ms": round((time.perf_counter() - t0) * 1000),
        }
    return {
        "ok": True,
        "reply": reply[:40],
        "ms": round((time.perf_counter() - t0) * 1000),
        "model": cfg.model,
        "base_url": cfg.base_url,
    }

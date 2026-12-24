"""Structured JSON line logging & uniform secret/prompt redaction (Layer 0: kernel).

Design invariants:
  - Uses stdlib ``logging``, emitting one JSON object per line to stderr.
  - Fixed schema: ts, level, module, event, request_id, run_id, tenant, user, ms, error_type.
  - Passwords, secrets, tokens, API keys, cookies, prompts, tickets, and credentials
    are always redacted to length + SHA-256 prefix.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import time
from typing import Any

_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|cookie|authorization|prompt|ticket|credential)",
    re.I,
)

_LOGGER = logging.getLogger("gongkong")
if not _LOGGER.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _LOGGER.addHandler(_handler)
    _LOGGER.setLevel(logging.INFO)
    _LOGGER.propagate = False


def redact_value(value: Any) -> dict[str, Any]:
    raw = str(value if value is not None else "")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return {"redacted": True, "len": len(raw), "sha256_prefix": digest}


def redact_fields(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        if _SENSITIVE_KEY_RE.search(str(k)):
            out[k] = redact_value(v)
        elif isinstance(v, dict):
            out[k] = redact_fields(v)
        else:
            out[k] = v
    return out


def format_event(
    event: str,
    *,
    level: str = "INFO",
    module: str = "webapp",
    request_id: str = "",
    run_id: str = "",
    tenant: str = "",
    user: str = "",
    ms: float | None = None,
    error_type: str = "",
    **extra: Any,
) -> str:
    rec: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "level": level.upper(),
        "module": module,
        "event": event,
        "request_id": request_id,
        "run_id": run_id,
        "tenant": tenant,
        "user": user,
        "ms": round(ms, 2) if ms is not None else None,
        "error_type": error_type,
    }
    if extra:
        rec.update(redact_fields(extra))
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str)


def emit(event: str, *, level: str = "INFO", **kwargs: Any) -> None:
    lvl = getattr(logging, level.upper(), logging.INFO)
    _LOGGER.log(lvl, format_event(event, level=level, **kwargs))

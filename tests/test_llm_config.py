"""模型配置：改了接口地址就必须给新 key；非本机地址必须 https；对外只露掩码。"""

import json

import pytest

from llm import LlmConfig


def _write_cfg(root, **kw):
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / "llm.json").write_text(json.dumps(kw, ensure_ascii=False), encoding="utf-8")


def test_new_host_requires_new_key(tmp_path):
    _write_cfg(tmp_path, base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-old")
    with pytest.raises(ValueError):
        LlmConfig.save(str(tmp_path), {"base_url": "https://evil.example/v1", "model": "x"})
    with pytest.raises(ValueError):
        LlmConfig.save(str(tmp_path), {"base_url": "https://evil.example/v1", "model": "x", "api_key": "••••1234"})
    # 旧 key 没被写到新地址上
    assert json.loads((tmp_path / "config" / "llm.json").read_text(encoding="utf-8"))["api_key"] == "sk-old"


def test_same_host_keeps_key(tmp_path):
    _write_cfg(tmp_path, base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-old")
    out = LlmConfig.save(
        str(tmp_path), {"base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "••••1234"}
    )
    assert out["api_key"] == "sk-old"


def test_new_key_with_new_host_ok(tmp_path):
    _write_cfg(tmp_path, base_url="https://api.deepseek.com", model="deepseek-chat", api_key="sk-old")
    out = LlmConfig.save(
        str(tmp_path), {"base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k", "api_key": "sk-new"}
    )
    assert out["api_key"] == "sk-new"
    assert LlmConfig.load(str(tmp_path)).api_key == "sk-new"


def test_plain_http_remote_rejected(tmp_path):
    with pytest.raises(ValueError):
        LlmConfig.save(str(tmp_path), {"base_url": "http://api.example.com/v1", "model": "x", "api_key": "k"})


def test_local_http_allowed(tmp_path):
    out = LlmConfig.save(
        str(tmp_path), {"base_url": "http://127.0.0.1:18080", "model": "deepseek-chat", "api_key": "local"}
    )
    assert out["base_url"] == "http://127.0.0.1:18080"


def test_missing_fields_rejected(tmp_path):
    with pytest.raises(ValueError):
        LlmConfig.save(str(tmp_path), {"base_url": "", "model": "x", "api_key": "k"})


def test_public_never_leaks_key():
    cfg = LlmConfig(api_key="sk-abcdefgh1234", base_url="https://api.deepseek.com", model="deepseek-chat")
    pub = cfg.public()
    assert "sk-abcdefgh1234" not in json.dumps(pub, ensure_ascii=False)
    assert pub["api_key_masked"].endswith("1234")
    assert pub["has_key"] is True

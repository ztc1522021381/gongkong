"""阶段 5.2 & 6.4/6.6 回归测试：
- 5.2：board_of() 与 peripherals_of() 分离，不再把板子型号当成缺失外设
- 6.6：清掉 web/app.js 中写死的 v12 与“给评委看”残留
- 6.4：web/app.js 中信号名、数据集名、调参说明使用 esc() 转义
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_emb_tools():
    p = ROOT / "directions" / "embedded" / "tools.py"
    spec = importlib.util.spec_from_file_location("_test_emb_tools_52", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_test_emb_tools_52"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("_test_emb_tools_52", None)
    return mod


def test_52_board_is_separated_from_peripherals(tmp_path):
    emb_tools = _load_emb_tools()
    (tmp_path / "platformio.ini").write_text("[env:f4]\nplatform = ststm32\nboard = disco_f407vg\n", encoding="utf-8")
    (tmp_path / "requirements.json").write_text(
        '{"requirements":[{"id":"R1","text":"led","peripherals":["gpio","uart"],"test_ids":["t1"]}]}',
        encoding="utf-8",
    )
    assert emb_tools._board_of(tmp_path) == "disco_f407vg"
    periphs = emb_tools._peripherals_of(tmp_path)
    assert "disco_f407vg" not in periphs
    assert periphs == {"gpio", "uart"}


def test_66_and_64_webapp_js_cleanup_and_escaping():
    parts = [(ROOT / "web" / "app.js").read_text(encoding="utf-8")]
    parts.extend(p.read_text(encoding="utf-8") for p in sorted((ROOT / "web" / "js").glob("*.js")))
    txt = "\n".join(parts)
    assert "v12 · 路线B" not in txt
    assert "给评委看" not in txt
    assert "esc(p.cn)" in txt
    assert "esc(d.name)" in txt
    assert "esc((h.rationale" in txt

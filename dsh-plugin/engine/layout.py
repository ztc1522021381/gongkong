"""layout 的转发层：唯一实现在仓库根目录的 layout.py。

以前这里有一份和根目录逐字节相同的副本，改一处忘一处就会行为不一致。
现在 engine 里的 simulator.py 仍然 `import layout`，但拿到的是根目录那份。
插件必须放在仓库里（dsh-plugin/engine/）才能工作；单独拷走 engine 目录时请连根目录 layout.py 一起带上。

注意：不能用 `from layout import Field` 直接转 —— bridge.py 把 engine 目录插在
sys.path 最前面，`import layout` 命中的就是本文件自己，于是变成自己导入自己
（circular import，Field 取不到）。这里改成把根目录 layout.py 按文件路径加载成
独立模块对象，再把符号拷出来，绕开 sys.path 名字冲突。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_REAL = _ROOT / "layout.py"

_spec = importlib.util.spec_from_file_location("_plc_lab_root_layout", _REAL)
if _spec is None or _spec.loader is None:  # pragma: no cover - 根目录 layout.py 缺失
    raise ImportError(f"找不到根目录 layout.py：{_REAL}")
_mod = importlib.util.module_from_spec(_spec)
sys.modules["_plc_lab_root_layout"] = _mod
_spec.loader.exec_module(_mod)

Field = _mod.Field
PouLayout = _mod.PouLayout
bind_names = _mod.bind_names
bind_tree = _mod.bind_tree
parse_layouts = _mod.parse_layouts
st_var_decls = _mod.st_var_decls

__all__ = ["Field", "PouLayout", "bind_names", "bind_tree", "parse_layouts", "st_var_decls"]

"""layout 的转发层：唯一实现在仓库根目录的 layout.py。

以前这里有一份和根目录逐字节相同的副本，改一处忘一处就会行为不一致。
现在 engine 里的 simulator.py 仍然 `import layout`，但拿到的是根目录那份。
插件必须放在仓库里（dsh-plugin/engine/）才能工作；单独拷走 engine 目录时请连根目录 layout.py 一起带上。
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from layout import (  # noqa: E402,F401
    Field,
    PouLayout,
    bind_names,
    bind_tree,
    parse_layouts,
    st_var_decls,
)

__all__ = ["Field", "PouLayout", "bind_names", "bind_tree", "parse_layouts", "st_var_decls"]

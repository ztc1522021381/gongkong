"""pytest 公共配置：把仓库根目录放进 sys.path。

测试分成两类：
- 纯 Python（治理层、点表、统计、来源校验、阈值搜索的判定逻辑）—— 不需要 plc.exe，CI 里跑的就是这些
- 需要编译器的（selftest 全链路）—— 没有 bin/plc.exe 时自动跳过
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

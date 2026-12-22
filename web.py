"""工业智能体初级（Web 前端）入口。

    .venv\\Scripts\\python.exe web.py           # http://127.0.0.1:7860
    run.bat --web

服务端实现拆在 webapp/ 包里（路由、接口、agent 运行、来源校验、统计口径各自一个文件）。
零第三方依赖：标准库 http.server + SSE，前端 web/index.html + web/app.js。
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from webapp.server import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

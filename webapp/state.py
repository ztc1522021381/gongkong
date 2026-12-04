"""进程内共享状态：最近一次 agent 提交的代码、视图开关、后台任务、常驻事件循环。"""
from __future__ import annotations

import asyncio
import threading

# 每个项目最近一次 agent 提交的 ST 源码（界面代码面板显示用）
LAST_CODE: dict[str, str] = {}
# 「看工程版」：这些项目暂时不显示候选版
VIEW_BASE: set[str] = set()
# 题面 → 草案 的后台生成任务（每个项目最多一个）
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()

# 常驻事件循环：每个请求新建 loop 会让 httpx 的 AsyncClient 在 loop 关闭后才 GC，
# 触发大量 "Event loop is closed" 噪音。这里复用同一个 loop。
LOOP = asyncio.new_event_loop()
_LOOP_THREAD = threading.Thread(target=LOOP.run_forever, daemon=True)
_LOOP_THREAD.start()


def run_async(coro):
    """在常驻 loop 上跑协程并阻塞等待结果。"""
    return asyncio.run_coroutine_threadsafe(coro, LOOP).result()

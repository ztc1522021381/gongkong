"""Web 控制台的服务端实现。

web.py 只是入口；真正的代码按职责拆在这里：
    state.py     进程内共享状态（最近代码、后台任务、常驻事件循环）
    security.py  写接口的来源校验（Origin / 令牌 / Content-Type）
    history.py   运行历史与通过率统计（口径只写一份）
    common.py    题面元信息等小工具
    runner.py    agent 运行与离线自检（往队列里塞事件）
    api.py       各个 JSON 接口
    server.py    HTTP 路由 + SSE
"""

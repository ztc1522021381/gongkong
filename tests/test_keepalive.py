"""写请求被拒时也必须把请求体读完。

HTTP/1.1 会复用连接：如果 403 时不消费 body，残留字节会被当成下一条请求的开头，
浏览器里就表现为"点完这个按钮，后面那个按钮莫名失灵"。
"""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from webapp.server import Handler


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_rejected_post_does_not_poison_keepalive(server):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        body = json.dumps({"id": "q1"}).encode()
        conn.request("POST", "/api/project/delete", body=body, headers={"Content-Type": "application/json"})
        r1 = conn.getresponse()
        r1.read()
        assert r1.status == 403

        # 同一条连接上再发一条正常请求，必须成功
        conn.request("GET", "/api/stats")
        r2 = conn.getresponse()
        data = r2.read()
        assert r2.status == 200
        assert b"degraded" in data
    finally:
        conn.close()


def test_oversized_body_rejected(server):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        conn.request("POST", "/api/replay", body=b"x" * 16, headers={"Content-Type": "application/json",
                                                                    "Content-Length": str(5 * 1024 * 1024)})
        r = conn.getresponse()
        r.read()
        assert r.status in (413, 400)
    finally:
        conn.close()

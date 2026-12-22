"""本地写接口的来源校验：令牌、Content-Type、Origin / Sec-Fetch-Site、Host 白名单、/api/run ticket。"""

import pytest

from webapp import security


class Headers(dict):
    def get(self, key, default=None):  # noqa: D102 - 和 http.client 的 headers 行为一致
        return dict.get(self, key, default)


HOST = "127.0.0.1:7860"
SAME = "http://127.0.0.1:7860"


def test_write_requires_token():
    with pytest.raises(security.Forbidden):
        security.check_write(Headers({"Content-Type": "application/json", "Origin": SAME}), HOST)


def test_write_rejects_wrong_token():
    with pytest.raises(security.Forbidden):
        security.check_write(
            Headers({"Content-Type": "application/json", "Origin": SAME, "X-CSRF-Token": "nope"}), HOST
        )


def test_write_requires_json():
    with pytest.raises(security.Forbidden):
        security.check_write(
            Headers({"Content-Type": "text/plain", "Origin": SAME, "X-CSRF-Token": security.TOKEN}), HOST
        )


def test_write_rejects_cross_site_origin():
    with pytest.raises(security.Forbidden):
        security.check_write(
            Headers(
                {"Content-Type": "application/json", "Origin": "http://evil.example", "X-CSRF-Token": security.TOKEN}
            ),
            HOST,
        )


def test_write_rejects_null_origin():
    with pytest.raises(security.Forbidden):
        security.check_write(
            Headers({"Content-Type": "application/json", "Origin": "null", "X-CSRF-Token": security.TOKEN}), HOST
        )


def test_write_rejects_cross_site_fetch_header():
    with pytest.raises(security.Forbidden):
        security.check_write(
            Headers(
                {"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site", "X-CSRF-Token": security.TOKEN}
            ),
            HOST,
        )


def test_write_ok():
    security.check_write(
        Headers({"Content-Type": "application/json; charset=utf-8", "Origin": SAME, "X-CSRF-Token": security.TOKEN}),
        HOST,
    )


# ------------------------------------------------------------ Host 白名单 ---
def test_host_whitelist_blocks_dns_rebinding():
    """DNS rebinding：攻击者域名解析到 127.0.0.1，Host 是攻击者域名，Origin 与 Host 还相等。"""
    with pytest.raises(security.Forbidden):
        security.check_write(
            Headers(
                {
                    "Content-Type": "application/json",
                    "Origin": "http://evil.example:7860",
                    "X-CSRF-Token": security.TOKEN,
                }
            ),
            "evil.example:7860",
        )


@pytest.mark.parametrize("host", ["127.0.0.1:7860", "localhost:7860", "[::1]:7860", "127.0.0.1"])
def test_host_whitelist_accepts_loopback(host):
    security.check_host(host)


@pytest.mark.parametrize("host", ["evil.example", "192.168.1.5:7860", "attacker.local:7860", ""])
def test_host_whitelist_rejects_others(host):
    with pytest.raises(security.Forbidden):
        security.check_host(host)


# ------------------------------------------------------ /api/run ticket ---
def test_read_rejects_cross_site():
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Origin": "http://evil.example"}), HOST, ticket="x")
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Sec-Fetch-Site": "cross-site"}), HOST, ticket="x")


def test_read_rejects_no_ticket():
    """旧的实现允许无 Origin 的同机 GET 直接开跑；现在没有 ticket 一律拒绝。"""
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({}), HOST)
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Origin": SAME}), HOST, ticket="")


def test_ticket_single_use():
    t = security.issue_ticket()
    security.check_read(Headers({"Origin": SAME}), HOST, ticket=t)
    with pytest.raises(security.Forbidden):  # 第二次用同一个 ticket 必须失败
        security.check_read(Headers({"Origin": SAME}), HOST, ticket=t)


def test_ticket_unknown_rejected():
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Origin": SAME}), HOST, ticket="never-issued")


def test_ticket_expires(monkeypatch):
    t = security.issue_ticket()
    real = security.time.time
    monkeypatch.setattr(security.time, "time", lambda: real() + security.TICKET_TTL + 1)
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Origin": SAME}), HOST, ticket=t)

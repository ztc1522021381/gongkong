"""本地写接口的来源校验：令牌、Content-Type、Origin / Sec-Fetch-Site。"""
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
        security.check_write(Headers({"Content-Type": "application/json", "Origin": SAME, "X-CSRF-Token": "nope"}), HOST)


def test_write_requires_json():
    with pytest.raises(security.Forbidden):
        security.check_write(Headers({"Content-Type": "text/plain", "Origin": SAME, "X-CSRF-Token": security.TOKEN}), HOST)


def test_write_rejects_cross_site_origin():
    with pytest.raises(security.Forbidden):
        security.check_write(Headers({"Content-Type": "application/json", "Origin": "http://evil.example", "X-CSRF-Token": security.TOKEN}), HOST)


def test_write_rejects_null_origin():
    with pytest.raises(security.Forbidden):
        security.check_write(Headers({"Content-Type": "application/json", "Origin": "null", "X-CSRF-Token": security.TOKEN}), HOST)


def test_write_rejects_cross_site_fetch_header():
    with pytest.raises(security.Forbidden):
        security.check_write(Headers({"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site", "X-CSRF-Token": security.TOKEN}), HOST)


def test_write_ok():
    security.check_write(
        Headers({"Content-Type": "application/json; charset=utf-8", "Origin": SAME, "X-CSRF-Token": security.TOKEN}), HOST
    )


def test_read_rejects_cross_site():
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Origin": "http://evil.example"}), HOST)
    with pytest.raises(security.Forbidden):
        security.check_read(Headers({"Sec-Fetch-Site": "cross-site"}), HOST)


def test_read_allows_same_origin_and_no_origin():
    security.check_read(Headers({"Origin": SAME}), HOST)
    security.check_read(Headers({}), HOST)  # curl / EventSource 不带 Origin 时放行

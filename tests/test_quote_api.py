"""/api/quote：登录、参数校验、错误码。上游打桩，不访问网络。"""
import urllib.error
from datetime import datetime

import pytest

from app import quotes
from app.quotes import CN
from conftest import ALICE, BOB
from test_auth import anon


def tencent_sample(open_="22.66", when=None):
    when = when or datetime.now(CN)
    ts = when.strftime("%Y%m%d%H%M%S")
    return (f'v_sz300364="51~中文在线~300364~22.20~23.30~{open_}~621203~293501~327702~22.19~38~22.18~170~22.17~35~22.16~75~22.15~163'
            f'~22.20~3258~22.21~205~22.22~2125~22.23~304~22.24~456~~{ts}~-1.10~-4.72~23.58~22.14~22.20/621203/1421725483~621203~142173~9.40~-57.";')


@pytest.fixture(autouse=True)
def clean_cache():
    from app import main

    quotes._cache.clear()
    quotes._down_until.clear()
    main._quote_hits.clear()
    yield
    quotes._cache.clear()
    quotes._down_until.clear()
    main._quote_hits.clear()


def test_requires_login(client):
    assert anon(client, "GET", "/api/quote", params={"code": "300364"}).status_code == 401


def test_returns_a_quote_with_todays_open(client, monkeypatch):
    monkeypatch.setattr(quotes, "_http_get", lambda url, headers, enc: tencent_sample())
    r = client.get("/api/quote", params={"code": "300364"})
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["price"] == 22.20 and q["open"] == 22.66 and q["prev_close"] == 23.30 and q["name"] == "中文在线"
    assert q["is_today"] is True and q["open_available"] is True and q["source"] == "tencent"
    assert q["closed"] is (datetime.now(CN).hour * 60 + datetime.now(CN).minute >= 900)      # 样本的行情时间是"现在"
    assert r.headers["cache-control"] == "no-store"


def test_before_the_open_there_is_no_open_price(client, monkeypatch):
    monkeypatch.setattr(quotes, "_http_get", lambda url, headers, enc: tencent_sample(open_="0.00"))
    q = client.get("/api/quote", params={"code": "300364"}).json()
    assert q["open_available"] is False and q["price"] == 22.20


@pytest.mark.parametrize("bad", ["AAPL", "00700", "12345", "1234567", "30036a", "a b"])
def test_only_six_digit_codes(client, monkeypatch, bad):
    called = []
    monkeypatch.setattr(quotes, "_http_get", lambda *a: called.append(1))
    assert client.get("/api/quote", params={"code": bad}).status_code == 422
    assert called == []


def test_code_is_required(client):
    assert client.get("/api/quote").status_code == 422


def test_unknown_stock_is_404_and_upstream_down_is_502(client, monkeypatch):
    monkeypatch.setattr(quotes, "_http_get", lambda url, headers, enc: 'v_pv_none_match="1";')
    r = client.get("/api/quote", params={"code": "999999"})
    assert r.status_code == 404 and "没有找到" in r.json()["detail"]

    def boom(url, headers, enc):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(quotes, "_http_get", boom)
    r = client.get("/api/quote", params={"code": "600519"})
    assert r.status_code == 502 and "腾讯" in r.json()["detail"] and "新浪" in r.json()["detail"]


def test_per_account_rate_limit_returns_429_with_retry_after(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "QUOTE_LIMIT", 5)
    monkeypatch.setattr(quotes, "_http_get", lambda url, headers, enc: tencent_sample())
    for _ in range(5):
        assert client.get("/api/quote", params={"code": "300364"}).status_code == 200
    r = client.get("/api/quote", params={"code": "300364"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and "太频繁" in r.json()["detail"]
    # 限制是按账号算的：bob 不受 alice 的影响
    assert client.get("/api/quote", params={"code": "300364"}, auth=BOB).status_code == 200


def test_rate_limit_window_slides(client, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "QUOTE_LIMIT", 2)
    assert main._quote_rate("u", 100.0) == 0 and main._quote_rate("u", 101.0) == 0
    assert main._quote_rate("u", 102.0) >= 1                           # 窗口内第 3 次：要等
    assert main._quote_rate("u", 100.0 + main.QUOTE_WINDOW) == 0       # 第一次已滑出窗口：又能取了

"""换手率和昨天同一时刻比：解析、换手率换算、缓存、接口。上游全部打桩，不访问网络。"""
import json

import pytest

from app import volcmp
from app.quotes import QuoteError
from test_auth import anon

SYM = "sz300364"
PREV = ["0930 10 100 1", "1000 10 500 2", "1054 10 900 3", "1130 10 1200 4", "1500 10 2000 6", "1505 10 2100 7"]


def days(today, prev=PREV, date="20261204", sym=SYM):
    return json.dumps({"code": 0, "data": {sym: {"data": [{"date": date, "data": today}, {"date": "20261203", "data": prev}]}}})


@pytest.fixture(autouse=True)
def clean():
    from app import main

    volcmp._cache.clear(); main._quote_hits.clear()
    yield
    volcmp._cache.clear()


def test_compares_cumulative_volume_with_yesterday_at_the_same_minute():
    p = volcmp.parse(days(["0930 10 150 1", "1054 10 1350 3"]), SYM)
    assert p == {"date": "2026-12-04", "time": "10:54", "closed": False, "prev_date": "2026-12-03",
                 "vol": 1350, "prev_same": 900, "prev_full": 2000, "est_full": 3000, "diff_pct": 50.0}      # 15:00 以后的盘后成交不算进昨天全天


def test_between_two_of_yesterdays_rows_uses_the_earlier_one_and_close_compares_full_days():
    assert volcmp.parse(days(["1010 10 400 1"]), SYM)["prev_same"] == 500
    done = volcmp.parse(days(["1459 10 1500 1", "1500 10 1800 2", "1507 10 1900 2"]), SYM)
    assert done["closed"] and done["vol"] == 1800 and done["prev_same"] == 2000 and done["diff_pct"] == -10.0


def test_no_volume_yesterday_at_that_minute_gives_no_ratio():
    p = volcmp.parse(days(["0930 10 150 1"], ["0930 10 0 0", "1500 10 2000 6"]), SYM)
    assert p["prev_same"] == 0 and p["diff_pct"] is None


def test_turnover_from_float_shares_and_none_without():
    p = volcmp.parse(days(["1054 10 1350 3"]), SYM)
    volcmp.add_turnover(p, 1_000_000)                       # 100 万股流通：1350 手 = 13.5%
    assert (p["turnover"], p["prev_same_turnover"], p["prev_full_turnover"]) == (13.5, 9.0, 20.0)
    volcmp.add_turnover(p, 0)
    assert p["turnover"] is None and p["prev_full_turnover"] is None


def test_full_day_estimate_scales_yesterday_and_is_withheld_early_and_after_close():
    p = volcmp.parse(days(["1054 10 1350 3"]), SYM)             # 昨天全天 2000 × 1350 ÷ 900
    volcmp.add_turnover(p, 1_000_000)
    assert p["est_full"] == 3000 and p["est_full_turnover"] == 30.0
    for rows in (["0931 10 150 1"], ["1500 10 1800 2"], ["0930 10 150 1"]):
        q = volcmp.parse(days(rows), SYM)
        volcmp.add_turnover(q, 1_000_000)
        assert q["est_full"] is None and q["est_full_turnover"] is None


@pytest.mark.parametrize("text", ["", "{}", json.dumps({"data": {SYM: {"data": [{"date": "20261204", "data": ["1054 10 9 3"]}]}}}),
                                  days([]), days(["1054 10 -5 3"]), days(["1054 10 9 3"], date="1204")])
def test_bad_upstream_text_is_an_error_not_a_number(text):
    with pytest.raises(QuoteError):
        volcmp.parse(text, SYM)


def test_endpoint_needs_login_caches_and_rejects_bad_codes(client, monkeypatch):
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        return days(["0930 10 150 1", "1054 10 1350 3"])

    monkeypatch.setattr(volcmp, "_http_get", fake)
    monkeypatch.setattr(volcmp, "_shares", lambda code: 1_000_000)
    assert anon(client, "GET", "/api/volcmp?code=300364").status_code == 401
    r = client.get("/api/volcmp?code=300364")
    assert r.status_code == 200
    j = r.json()
    assert j["code"] == "300364" and j["diff_pct"] == 50.0 and j["turnover"] == 13.5 and j["source_name"] == "腾讯财经"
    assert client.get("/api/volcmp?code=300364").json() == j and len(calls) == 1 and "code=sz300364" in calls[0]
    assert client.get("/api/volcmp?code=abc").status_code == 422


def test_page_shows_the_comparison_in_the_turnover_tile():
    from pathlib import Path

    html = Path("static/index.html").read_text(encoding="utf-8")
    assert "volcmp?code=" in html and "比昨日" in html and "maybeVol(q)" in html

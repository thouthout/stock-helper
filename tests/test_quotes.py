"""实时行情：解析、代码映射、缓存、备用源。不访问网络（用 2026-11-25 实测抓到的真实返回做样本，或打桩）。"""
import urllib.error
from datetime import datetime, timedelta

import pytest

from app import quotes
from app.quotes import CN, QuoteError

# 中文在线(300364) 2026-11-25 收盘后抓到的真实返回（腾讯只保留到第 39 项，足够解析）
TENCENT = ('v_sz300364="51~中文在线~300364~22.20~23.30~22.66~621203~293501~327702~22.19~38~22.18~170~22.17~35~22.16~75~22.15~163'
           '~22.20~3258~22.21~205~22.22~2125~22.23~304~22.24~456~~20261125161415~-1.10~-4.72~23.58~22.14'
           '~22.20/621203/1421725483~621203~142173~9.40~-57.";\n')
SINA = ('var hq_str_sz300364="中文在线,22.660,23.300,22.200,23.580,22.140,22.190,22.200,62120273,1421725483.130,3800,22.190,17000,22.180,'
        '3500,22.170,7500,22.160,16300,22.150,325818,22.200,20500,22.210,212500,22.220,30400,22.230,45600,22.240,2026-11-25,15:35:15,00,D";\n')
NOW = datetime(2026, 11, 25, 20, 0, tzinfo=CN)
TOMORROW = datetime(2026, 11, 26, 9, 0, tzinfo=CN)


@pytest.fixture(autouse=True)
def fresh_cache():
    quotes._cache.clear()
    quotes._down_until.clear()
    yield
    quotes._cache.clear()
    quotes._down_until.clear()


# ---------------------------------------------------------------- 代码 → 交易所
@pytest.mark.parametrize("code,prefix", [
    ("600519", "sh"), ("688981", "sh"), ("510300", "sh"), ("900901", "sh"),
    ("000001", "sz"), ("002594", "sz"), ("300364", "sz"), ("159915", "sz"), ("200011", "sz"),
    ("430047", "bj"), ("830799", "bj"), ("920001", "bj"),
])
def test_market_prefix(code, prefix):
    assert quotes.market_prefix(code) == prefix


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "AAPL", "00700.HK", "30036a", "７００３６４", "700000x", "300 364", "770000"])
def test_market_prefix_rejects_non_six_digit_or_unknown_ranges(bad):
    assert quotes.market_prefix(bad) is None


# ---------------------------------------------------------------- 解析
def test_parse_tencent_real_sample():
    q = quotes.parse_tencent(TENCENT, "300364", NOW)
    assert (q["name"], q["price"], q["open"], q["prev_close"], q["high"], q["low"]) == ("中文在线", 22.20, 22.66, 23.30, 23.58, 22.14)
    assert q["quote_time"] == "2026-11-25T16:14:15+08:00" and q["quote_date"] == "2026-11-25"
    assert q["is_today"] is True and q["open_available"] is True and q["source"] == "tencent"


def with_limits(text, up, down):
    """把样本补到 49 项，第 47/48 项放涨停价/跌停价（真实返回有 88 项）。"""
    body = text.split('"')[1].split("~")
    body += ["0"] * (49 - len(body))
    body[47], body[48] = up, down
    return 'v_sz300364="' + "~".join(body) + '";\n'


def test_limit_prices_come_from_tencent_fields_47_and_48():
    q = quotes.parse_tencent(with_limits(TENCENT, "27.96", "18.64"), "300364", NOW)      # 创业板 ±20%：23.30 → 27.96 / 18.64
    assert q["limit_up"] == 27.96 and q["limit_down"] == 18.64
    q = quotes.parse_tencent(TENCENT, "300364", NOW)                                      # 样本被截断、没有这两项
    assert q["limit_up"] is None and q["limit_down"] is None
    assert quotes.parse_sina(SINA, "300364", NOW)["limit_up"] is None                     # 备用源没有，不猜
    zero = quotes.parse_tencent(with_limits(TENCENT, "0.00", "0.00"), "300364", NOW)      # 0 视为没有
    assert zero["limit_up"] is None and zero["limit_down"] is None


def test_parse_sina_real_sample_matches_tencent():
    a, b = quotes.parse_tencent(TENCENT, "300364", NOW), quotes.parse_sina(SINA, "300364", NOW)
    for k in ("name", "price", "open", "prev_close", "high", "low", "quote_date", "is_today", "open_available"):
        assert a[k] == b[k], k
    assert b["source"] == "sina" and b["quote_time"] == "2026-11-25T15:35:15+08:00"


def test_closed_means_todays_quote_time_is_at_or_after_1500():
    assert quotes.parse_tencent(TENCENT, "300364", NOW)["closed"] is True                       # 16:14:15
    assert quotes.parse_sina(SINA, "300364", NOW)["closed"] is True                             # 15:35:15
    for hhmmss, closed in [("145959", False), ("150000", True), ("150003", True), ("113000", False), ("092500", False)]:
        q = quotes.parse_tencent(TENCENT.replace("20261125161415", "20261125" + hhmmss), "300364", NOW)
        assert q["closed"] is closed, hhmmss
    # 隔天早上拿到的是昨天 16:14 的行情：不是今天，所以今天还没有收盘价
    assert quotes.parse_tencent(TENCENT, "300364", TOMORROW)["closed"] is False


def test_quote_from_a_previous_day_is_not_today_and_has_no_open_price():
    q = quotes.parse_tencent(TENCENT, "300364", TOMORROW)          # 隔天早上、还没开盘：拿到的是昨天的收盘行情
    assert q["is_today"] is False and q["open_available"] is False
    assert q["price"] == 22.20                                       # 价格还是给，页面会标明不是今天的


def test_open_price_zero_means_not_available_even_if_today():
    q = quotes.parse_tencent(TENCENT.replace("~22.66~", "~0.00~", 1), "300364", NOW)    # 停牌/集合竞价前：今开为 0
    assert q["open"] == 0 and q["is_today"] is True and q["open_available"] is False


def test_not_found_and_garbage_are_distinguished():
    with pytest.raises(QuoteError) as e:
        quotes.parse_tencent('v_pv_none_match="1";\n', "999999", NOW)
    assert e.value.not_found is True
    with pytest.raises(QuoteError) as e:
        quotes.parse_sina('var hq_str_sz999999="";\n', "999999", NOW)
    assert e.value.not_found is True
    for bad in ['v_sz300364="";', 'v_sz300364="1~a~b";', "<html>blocked</html>", ""]:
        with pytest.raises(QuoteError) as e:
            quotes.parse_tencent(bad, "300364", NOW)
        assert e.value.not_found is False                            # 这是上游出问题，应该换备用源


def test_zero_price_is_rejected():
    with pytest.raises(QuoteError):
        quotes.parse_tencent(TENCENT.replace("~22.20~23.30~", "~0.00~23.30~", 1), "300364", NOW)


# ---------------------------------------------------------------- 取数：缓存与备用源
def stub(monkeypatch, tencent=None, sina=None):
    calls = {"tencent": 0, "sina": 0}

    def fake(url, headers, encoding):
        which = "tencent" if "gtimg" in url else "sina"
        calls[which] += 1
        r = tencent if which == "tencent" else sina
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(quotes, "_http_get", fake)
    return calls


def test_uses_tencent_first_and_caches_for_a_few_seconds(monkeypatch):
    calls = stub(monkeypatch, tencent=TENCENT, sina=SINA)
    a = quotes.get_quote("300364", NOW)
    b = quotes.get_quote("300364", NOW)
    assert a is b and a["source"] == "tencent" and calls == {"tencent": 1, "sina": 0}
    quotes._cache["300364"] = (0.0, a)                                # 缓存过期
    quotes.get_quote("300364", NOW)
    assert calls["tencent"] == 2


def test_falls_back_to_sina_when_tencent_is_down_or_garbled(monkeypatch):
    calls = stub(monkeypatch, tencent=urllib.error.URLError("timeout"), sina=SINA)
    assert quotes.get_quote("300364", NOW)["source"] == "sina"
    assert calls == {"tencent": 1, "sina": 1}
    quotes._cache.clear()
    stub(monkeypatch, tencent="<html>blocked</html>", sina=SINA)
    assert quotes.get_quote("300364", NOW)["source"] == "sina"


def test_both_down_reports_both_reasons(monkeypatch):
    stub(monkeypatch, tencent=urllib.error.URLError("x"), sina=TimeoutError())
    with pytest.raises(QuoteError) as e:
        quotes.get_quote("300364", NOW)
    assert "腾讯" in str(e.value) and "新浪" in str(e.value) and e.value.not_found is False
    assert "300364" not in quotes._cache                              # 失败不进缓存


def test_not_found_does_not_fall_back_and_is_not_cached(monkeypatch):
    calls = stub(monkeypatch, tencent='v_pv_none_match="1";', sina=SINA)
    with pytest.raises(QuoteError) as e:
        quotes.get_quote("999999", NOW)
    assert e.value.not_found is True and calls == {"tencent": 1, "sina": 0}
    assert "999999" not in quotes._cache


def test_unsupported_code_never_touches_the_network(monkeypatch):
    calls = stub(monkeypatch, tencent=TENCENT, sina=SINA)
    for bad in ["AAPL", "00700", "12345"]:
        with pytest.raises(QuoteError):
            quotes.get_quote(bad, NOW)
    assert calls == {"tencent": 0, "sina": 0}


# ---------------------------------------------------------------- 熔断：源刚失败就先别敲它
def test_failed_source_is_skipped_for_a_while_and_retried_after(monkeypatch):
    calls = stub(monkeypatch, tencent=urllib.error.URLError("403"), sina=SINA)
    quotes.get_quote("300364", NOW)
    assert calls == {"tencent": 1, "sina": 1}
    quotes._cache.clear()
    quotes.get_quote("300364", NOW)                                   # 腾讯还在熔断期：直接走新浪，不再去敲腾讯
    assert calls == {"tencent": 1, "sina": 2}
    quotes._down_until["腾讯"] = 0.0                                  # 熔断期过了：再试腾讯
    quotes._cache.clear()
    quotes.get_quote("300364", NOW)
    assert calls["tencent"] == 2


def test_success_clears_the_breaker(monkeypatch):
    stub(monkeypatch, tencent=TENCENT, sina=SINA)
    quotes._down_until["腾讯"] = 0.0
    quotes.get_quote("300364", NOW)
    assert "腾讯" not in quotes._down_until


def test_when_every_source_is_in_breaker_it_still_tries_them_all(monkeypatch):
    import time as _t

    calls = stub(monkeypatch, tencent=TENCENT, sina=SINA)
    quotes._down_until["腾讯"] = quotes._down_until["新浪"] = _t.monotonic() + 999
    assert quotes.get_quote("300364", NOW)["source"] == "tencent"      # 不能因为都"熔断"了就永远取不到
    assert calls["tencent"] == 1


def test_not_found_does_not_trip_the_breaker(monkeypatch):
    stub(monkeypatch, tencent='v_pv_none_match="1";', sina=SINA)
    with pytest.raises(QuoteError):
        quotes.get_quote("999999", NOW)
    assert quotes._down_until == {}                                    # "没有这只股票"不是源的问题


def test_cache_is_short_enough_for_a_3_second_poll():
    assert quotes.CACHE_TTL <= 2.5                                     # 上游约 3 秒更新一次，缓存比这短，3 秒一轮的页面每次都能拿到新数据


def test_turnover_comes_from_tencent_field_38_and_only_for_todays_quote():
    assert quotes.parse_tencent(TENCENT, "300364", NOW)["turnover"] == 9.40
    assert quotes.parse_sina(SINA, "300364", NOW)["turnover"] is None                     # 备用源没有，不猜
    assert quotes.parse_tencent(TENCENT, "300364", NOW + timedelta(days=1))["turnover"] is None   # 昨天的行情：不当成今天的换手率
    assert quotes.parse_tencent(TENCENT.replace("~9.40~", "~~"), "300364", NOW)["turnover"] is None


def test_market_caps_come_from_tencent_fields_44_and_45():
    f = TENCENT.split('"')[1].split("~")
    f += [""] * (46 - len(f))
    f[44], f[45] = "169.30", "186.57"
    q = quotes.parse_tencent('v_sz300364="' + "~".join(f) + '";', "300364", NOW)
    assert q["free_mcap_yi"] == 169.30 and q["total_mcap_yi"] == 186.57
    q = quotes.parse_tencent(TENCENT, "300364", NOW)                                        # 样本被截断、没有这两项
    assert q["free_mcap_yi"] is None and q["total_mcap_yi"] is None
    assert quotes.parse_sina(SINA, "300364", NOW)["total_mcap_yi"] is None                 # 备用源没有市值

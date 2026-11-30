"""龙虎榜和「被推荐的股票自查」：解析、席位标注、逐条对照的规则、作为 AI 助手工具的接线。上游全部打桩，不访问网络。"""
import json
from datetime import date

import pytest

from app import agent_tools, lhb, riskcheck
from app.quotes import QuoteError

SEAT = next(iter(lhb.SEAT_OWNER))                       # 表里随便一个有市场俗称的席位
OWNER = lhb.SEAT_OWNER[SEAT]


def hist_row(day="2026-11-30", reason="日涨幅偏离值达到7%的前5只证券", mcap=14_060_000_000, d1=None):
    return {"SECURITY_CODE": "002081", "SECURITY_NAME_ABBR": "金 螳 螂", "TRADE_DATE": day + " 00:00:00", "EXPLANATION": reason, "CLOSE_PRICE": 5.3,
            "CHANGE_RATE": 9.958, "TURNOVERRATE": 11.99, "BILLBOARD_NET_AMT": 278189000.0, "FREE_MARKET_CAP": mcap, "D1_CLOSE_ADJCHRATE": d1}


def seat_row(name, buy, sell):
    return {"OPERATEDEPT_NAME": name, "BUY": buy, "SELL": sell, "NET": buy - sell}


def stub_lhb(monkeypatch, hist, buy=(), sell=()):
    calls = []

    def fake(url, headers, enc):
        calls.append(url)
        assert headers.get("Referer")
        rows = hist if "DETAILSNEW" in url else list(buy) if "DAILYDETAILSBUY" in url else list(sell)
        return json.dumps({"success": True, "result": {"data": rows} if rows else None})

    monkeypatch.setattr(lhb, "_http_get", fake)
    lhb._cache.clear()
    return calls


@pytest.fixture(autouse=True)
def clear():
    lhb._cache.clear(); riskcheck._cache.clear()
    yield
    lhb._cache.clear(); riskcheck._cache.clear()


# ---------------------------------------------------------------- 龙虎榜
def test_seat_table_has_no_real_names_and_says_where_it_came_from():
    doc = json.loads((lhb.Path(lhb.__file__).parent / "data" / "youzi_seats.json").read_text(encoding="utf-8"))
    assert "MIT" in doc["_source"] and "uzi-skill" in doc["_source"] and doc["_as_of"] and "没有官方依据" in doc["_about"]
    assert len(doc["seats"]) >= 15 and all(set(p) <= {"nickname", "style", "seats", "min_mcap", "max_mcap"} for p in doc["seats"])   # 没有真实姓名之类的字段


def test_seat_kind_and_nickname_tagging():
    assert lhb.seat_kind("机构专用") == "机构专用" and lhb.seat_kind("深股通专用") == "沪深股通" and lhb.seat_kind(SEAT) == "营业部"
    assert lhb.tag_seat("某某证券股份有限公司不存在路证券营业部", 1e10) is None
    assert lhb.tag_seat(SEAT + "二部", 1e10) is None                                # 名称要完全一样才标注，不做模糊匹配
    t = lhb.tag_seat(SEAT, None)
    assert t["market_nickname"] == OWNER["nickname"] and t["mcap_in_usual_range"] is None


def test_lhb_lists_records_and_nets_out_institutions_and_stock_connect(monkeypatch):
    calls = stub_lhb(monkeypatch,
                     [hist_row(), hist_row(), hist_row("2026-08-25", d1=2.914)],                       # 同一天同一原因重复的行只算一次
                     buy=[seat_row("深股通专用", 265_462_000, 149_409_000), seat_row(SEAT, 120_000_000, 13_012_000), seat_row("机构专用", 30_000_000, 5_000_000)],
                     sell=[seat_row("机构专用", 30_000_000, 5_000_000), seat_row("机构专用", 1_000_000, 33_000_000), seat_row("某证券某营业部", 0, 9_000_000)])
    r = lhb.get_lhb("002081")
    assert r["on_list"] and r["name"] == "金螳螂" and r["detail_date"] == "2026-11-30" and r["free_market_cap_yi"] == 140.6
    assert [x["date"] for x in r["recent_records"]] == ["2026-11-30", "2026-08-25"] and r["recent_records"][1]["next_day_change_pct"] == 2.91
    assert r["recent_records"][0]["list_net_buy_wan"] == 27818.9 and r["count_in_recent_records"] == 2
    assert r["stock_connect_net_wan"] == 11605.3
    assert r["institution_net_wan"] == 2500.0                                        # 买卖两边都出现的同名席位只算一次
    tag = r["seats_with_market_nickname"]
    assert len(tag) == 1 and tag[0]["market_nickname"] == OWNER["nickname"] and tag[0]["net_wan"] == 10698.8
    assert "市场上流传" in r["note"] and "不是买卖信号" in r["note"]
    lhb.get_lhb("002081")
    assert len(calls) == 3                                                           # 第二次全走缓存
    assert lhb.get_lhb("002081", "2026-08-25")["detail_date"] == "2026-08-25" and lhb.get_lhb("002081", "1999-01-01")["detail_date"] == "2026-11-30"


def test_lhb_never_listed_bad_code_and_upstream_failure(monkeypatch):
    stub_lhb(monkeypatch, [])
    assert lhb.get_lhb("600519") == {"code": "600519", "on_list": False, "note": "这只股票没有查到龙虎榜上榜记录。"}
    with pytest.raises(QuoteError):
        lhb.get_lhb("AAPL")

    def boom(url, headers, enc):
        raise TimeoutError()

    monkeypatch.setattr(lhb, "_http_get", boom)
    lhb._cache.clear()
    with pytest.raises(QuoteError):
        lhb.get_lhb("002081")


# ---------------------------------------------------------------- 被推荐的股票自查
def bars(closes, vols=None):
    return [{"d": f"2026-11-{i + 1:02d}", "o": c, "c": c, "h": c, "l": c, "v": (vols[i] if vols else 1000.0)} for i, c in enumerate(closes)]


BASIC = {"name": "某某股份", "price": 10.0, "turnover_pct": 3.0, "pe_ttm": 20.0, "free_mcap_yi": 200.0, "total_mcap_yi": 300.0}
TODAY = date(2026, 11, 30)


def res(r, feature):
    return next(s["result"] for s in r["features"] if s["feature"] == feature)


def test_a_quiet_large_profitable_stock_matches_nothing():
    r = riskcheck.evaluate("600000", BASIC, bars([10.0] * 25), 0, "", TODAY)
    assert r["data_features_matched"] == 0 and r["data_features_total"] == 7 and r["overlap_level"] == "重合得少"
    assert {s["result"] for s in r["features"]} == {"不符合"} and r["words_in_how_you_heard"] is None
    assert len(r["cannot_check_here"]) == 5 and "不等于安全" in r["note"]


def test_each_data_feature_fires_on_its_own_threshold():
    up = [10.0] * 15 + [11.0, 12.1, 13.31, 13.4, 13.5, 13.6]                         # 三个涨停，5 日 +23.6%，10 日 +36%
    r = riskcheck.evaluate("600000", BASIC, bars(up), 0, "", TODAY)
    assert res(r, "连续涨停") == "符合" and res(r, "短期涨幅很大") == "不符合"
    r = riskcheck.evaluate("600000", BASIC, bars([10.0] * 20 + [12.6]), 0, "", TODAY)
    assert res(r, "短期涨幅很大") == "符合"
    r = riskcheck.evaluate("300001", BASIC, bars([10.0] * 15 + [11.0, 12.1, 13.31]), 0, "", TODAY)
    assert res(r, "连续涨停") == "不符合"                                             # 创业板涨停是 20%，涨 10% 不算
    weak = dict(BASIC, name="*ST某某", pe_ttm=-5.0, free_mcap_yi=12.0, turnover_pct=25.0)
    r = riskcheck.evaluate("600001", weak, bars([10.0] * 25), 4, "", TODAY)
    assert [res(r, f) for f in ("盘子小", "成交异常放大", "公司在亏钱", "被交易所标了风险警示", "频繁上龙虎榜")] == ["符合"] * 5
    assert r["overlap_level"] == "重合得多"
    r = riskcheck.evaluate("600000", BASIC, bars([10.0] * 25, [1000.0] * 24 + [3500.0]), 0, "", TODAY)
    assert res(r, "成交异常放大") == "符合"                                           # 量是均量的 3.5 倍


def test_missing_data_is_reported_as_unknown_not_as_a_pass():
    thin = dict(BASIC, turnover_pct=None, pe_ttm=None, free_mcap_yi=None)
    r = riskcheck.evaluate("600000", thin, bars([10.0, 10.1]), None, "", TODAY)
    assert r["data_features_unknown"] == 6 and r["data_features_matched"] == 0
    assert res(r, "短期涨幅很大") == "查不了" and res(r, "频繁上龙虎榜") == "查不了" and res(r, "被交易所标了风险警示") == "不符合"


def test_how_the_user_heard_about_it_counts_on_its_own():
    r = riskcheck.evaluate("600000", BASIC, bars([10.0] * 25), 0, "群里老师说有内幕，稳赚", TODAY)
    assert r["words_in_how_you_heard"] == {"source": ["群里", "老师"], "promise": ["内幕", "稳赚"]}
    assert r["data_features_matched"] == 0 and r["overlap_level"] == "有一些重合"          # 数据上一条不符合，光凭话术也要提醒
    assert riskcheck.evaluate("600000", BASIC, bars([10.0] * 25), 0, "我自己研究的", TODAY)["words_in_how_you_heard"] is None


def test_parsers_reject_garbage():
    f = ["51", "金 螳 螂", "002081", "5.30"] + ["0"] * 34 + ["11.99", "36.02", "0", "0", "0", "0", "140.60", "141.20"]
    b = riskcheck.parse_basic('v_sz002081="' + "~".join(f) + '";')
    assert b == {"name": "金螳螂", "price": 5.3, "turnover_pct": 11.99, "pe_ttm": 36.02, "free_mcap_yi": 140.6, "total_mcap_yi": 141.2}
    with pytest.raises(QuoteError):
        riskcheck.parse_basic('v_pv_none_match="1";')
    ok = json.dumps({"data": {"sz002081": {"qfqday": [["2026-11-27", "5.0", "5.1", "5.2", "4.9", "100"]]}}})
    assert riskcheck.parse_daily(ok, "sz002081") == [{"d": "2026-11-27", "o": 5.0, "c": 5.1, "h": 5.2, "l": 4.9, "v": 100.0}]
    for bad in ("", "{}", json.dumps({"data": {"sz002081": {"qfqday": [["2026-11-27", "5", "0", "5", "5", "1"]]}}})):
        with pytest.raises(QuoteError):
            riskcheck.parse_daily(bad, "sz002081")


# ---------------------------------------------------------------- 作为 AI 助手的工具
def test_tools_are_wired_and_validate_the_code(monkeypatch):
    tools = agent_tools.build("alice")
    seen = {}
    monkeypatch.setattr(lhb, "get_lhb", lambda code, day=None: seen.setdefault("lhb", (code, day)) and {"ok": 1})
    monkeypatch.setattr(riskcheck, "check", lambda code, heard="": seen.setdefault("risk", (code, heard)) and {"ok": 1})
    tools["get_lhb"].fn({"code": "002081", "date": " 2026-11-30 "})
    tools["check_recommended_stock"].fn({"code": "002081", "how_heard": "群里说的"})
    assert seen == {"lhb": ("002081", "2026-11-30"), "risk": ("002081", "群里说的")}
    for name in ("get_lhb", "check_recommended_stock"):
        with pytest.raises(ValueError):
            tools[name].fn({"code": "金螳螂"})
        assert tools[name].parameters["required"] == ["code"] and tools[name].label


def test_system_prompt_keeps_the_assistant_from_turning_these_into_advice():
    from app import agent

    assert "市场上流传" in agent.SYSTEM and "check_recommended_stock" in agent.SYSTEM and "不下\"是骗局\"或\"很安全\"的结论" in agent.SYSTEM

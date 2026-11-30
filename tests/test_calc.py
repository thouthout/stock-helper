from decimal import Decimal as D

from app.calc import aggregate, analyze


def T(seq, kind, price, shares):
    return {"seq": seq, "kind": kind, "price": D(str(price)), "shares": shares}


RULES = {"budget_amt": 3960, "max_n": 3, "plan_lot_f": 1000, "plan_lot_r": 1000}


def test_forward_t_win_and_reverse_t_loss_match_the_page_example():
    # 页面里的例子：正T 24.4 买 1000，24.6 卖 1000 → +200；反T 24.8 卖 500，25.3 买回 500 → -250
    a = analyze(4000, D("24.5"), RULES, [
        T(1, "fo", 24.4, 1000), T(2, "fc", 24.6, 1000), T(3, "ro", 24.8, 500), T(4, "rc", 25.3, 500)])
    assert a["realized"] == -50.0
    assert a["pnl"] == -50.0
    assert a["n_opened"] == 2 and a["wins"] == 1 and a["losses"] == 1
    assert a["final_shares"] == 4000 and a["share_gap"] == 0
    assert a["violations"] == []


def test_fifo_partial_close_splits_across_legs():
    a = analyze(4000, None, RULES, [
        T(1, "fo", 10.0, 500), T(2, "fo", 11.0, 500), T(3, "fc", 12.0, 700)])
    # 先平第一笔 500（+1000），再平第二笔 200（+200）
    assert a["realized"] == 1200.0
    assert [l["unclosed"] for l in a["legs"]] == [0, 300]
    assert any(v["code"] == "no_close_price" for v in a["violations"])  # 还有 300 股没平，又没填收盘价


def test_unclosed_leg_is_valued_at_close_price_and_flags_share_gap():
    a = analyze(4000, D("23.0"), RULES, [T(1, "fo", 24.0, 1000)])
    assert a["unrealized_at_close"] == -1000.0
    assert a["pnl"] == -1000.0
    codes = {v["code"] for v in a["violations"]}
    assert "close_shares" in codes
    assert a["share_gap"] == 1000


def test_over_budget_over_count_over_size_and_unmatched():
    rules = {"budget_amt": 500, "max_n": 1, "plan_lot_f": 1000, "plan_lot_r": 0}
    a = analyze(4000, D("20"), rules, [
        T(1, "fo", 24.0, 1500), T(2, "fc", 22.0, 1500),   # -3000，超预算且超计划股数
        T(3, "fo", 22.0, 100), T(4, "fc", 22.0, 200)])    # 多平 100 股
    codes = {v["code"] for v in a["violations"]}
    assert {"over_budget", "over_count", "over_size", "unmatched_close", "close_shares"} <= codes


def test_no_rules_flag_when_trading_without_budget():
    a = analyze(100, D("10"), {}, [T(1, "ro", 10.0, 100), T(2, "rc", 9.0, 100)])
    assert a["pnl"] == 100.0
    assert [v["code"] for v in a["violations"]] == ["no_rules"]


def test_empty_day():
    a = analyze(4000, None, RULES, [])
    assert a["n_opened"] == 0 and a["pnl"] == 0.0 and a["violations"] == []


def test_aggregate_win_rate_payoff_and_violations():
    d1 = {"day": "2026-11-24", "analysis": analyze(4000, None, RULES, [T(1, "fo", 10, 1000), T(2, "fc", 10.3, 1000)])}  # +300
    d2 = {"day": "2026-11-25", "analysis": analyze(4000, D("9"), RULES, [T(1, "ro", 10, 1000), T(2, "rc", 10.2, 1000)])}  # -200
    d3 = {"day": "2026-11-26", "analysis": analyze(4000, D("9.5"), RULES, [T(1, "fo", 10, 1000)])}  # 浮亏 500 + 股数差
    s = aggregate([d3, d1, d2])
    assert s["days"] == 3 and s["n_legs"] == 3
    assert s["wins"] == 1 and s["losses"] == 2
    assert s["total_pnl"] == -400.0
    assert s["max_single_loss"] == -500.0
    assert s["by_type"]["正T"]["n"] == 2 and s["by_type"]["反T"]["n"] == 1
    assert s["violations"]["close_shares"] == 1 and s["violation_days"] == 1
    assert [p["cum"] for p in s["series"]] == [300.0, 100.0, -400.0]   # 按日期升序累计
    assert s["worst_day"]["day"] == "2026-11-26" and s["best_day"]["day"] == "2026-11-24"


def test_each_leg_reports_close_price_and_signed_return():
    a = analyze(1000, None, RULES, [T(1, "fo", 21.89, 600), T(2, "fc", 22.48, 600)])
    leg = a["legs"][0]
    assert leg["pnl"] == 354.0 and leg["close_price"] == 22.48 and leg["pnl_pct"] == 2.70      # 354 ÷ (21.89 × 600)
    b = analyze(4000, D("9.9"), RULES, [T(1, "ro", 10.0, 500), T(2, "rc", 10.2, 200), T(3, "rc", 10.4, 100), T(4, "fo", 10.0, 100)])
    r, f = b["legs"]
    assert r["close_price"] == round((10.2 * 200 + 10.4 * 100) / 300, 4)                       # 分两次平：按股数加权
    assert r["pnl"] == -60.0 and r["pnl_pct"] == -1.2                                          # 已平 −80，没平的 200 股按收盘价 +20
    assert f["close_price"] is None and f["pnl"] == -10.0 and f["pnl_pct"] == -1.0             # 一股没平：没有平仓价


def test_fees_and_stamp_tax_are_deducted_when_the_day_has_them_in_settings():
    from decimal import Decimal as D
    from app.calc import analyze

    tr = [{"kind": "fo", "price": "22.38", "shares": 700, "seq": 1}, {"kind": "fc", "price": "22.88", "shares": 700, "seq": 2}]
    a = analyze(1000, None, {"fee": 5, "tax": 8}, tr)
    assert a["pnl"] == 327.19 and a["fees"] == 22.81 and a["legs"][0]["pnl"] == 327.19 and a["legs"][0]["fees"] == 22.81
    assert a["legs"][0]["pnl_pct"] == 2.09                                    # 327.19 ÷ 15666
    assert analyze(1000, None, {}, tr)["pnl"] == 350.0 and analyze(1000, None, {}, tr)["fees"] == 0.0      # 以前的记录没有这两项：不扣
    rev = analyze(4000, D("9.9"), {"fee": 5, "tax": 8}, [{"kind": "ro", "price": "10", "shares": 500, "seq": 1}])
    assert rev["pnl"] == 50 - (5 + 4) - 5 and rev["unrealized_at_close"] == 36.0                             # 卖出 5+4，按收盘价买回再 5


def test_each_day_reports_the_capital_used_for_t_and_the_return_on_it():
    from app.calc import aggregate, analyze

    tr = [{"kind": "fo", "price": "22.38", "shares": 700, "seq": 1}, {"kind": "fc", "price": "22.88", "shares": 700, "seq": 2},
          {"kind": "ro", "price": "10", "shares": 500, "seq": 3}, {"kind": "rc", "price": "9.8", "shares": 500, "seq": 4}]
    a = analyze(1000, None, {}, tr)
    assert a["base"] == 15666 + 5000 and a["pnl"] == 450.0
    s = aggregate([{"day": "2026-11-27", "analysis": a}, {"day": "2026-11-26", "analysis": analyze(1000, None, {}, [])}])["series"]
    assert s[0] == {"day": "2026-11-26", "pnl": 0.0, "cum": 0.0, "base": 0.0, "pct": None}                  # 没开 T 单：没有百分比
    assert s[1]["base"] == 20666.0 and s[1]["pct"] == 2.18                                                    # 450 ÷ 20666

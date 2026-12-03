"""AI 助手能用的工具：全部只读，全部只看"当前登录的这个账号"自己的数据和公开行情。

build(user) 返回这个账号的一套工具（见 agent.Tool）。账号名在这里就绑死了，模型传什么参数都换不了人。
没有任何写操作：不改持仓、不记交易、不下单。数字都在这里算好再给模型（市值、盈亏、涨跌幅、亿元），不让模型自己做算术。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from . import calc, chips, db, fundflow, indicators, klines, lhb, market, positioning, quotes, riskcheck, shareholders, similar, skills
from . import search as stock_search
from .agent import Tool

# 违规代码 → 给人看的名称（和 static/journal.html 里的 VIOL 一致）。不翻译的话模型会照着英文代码自己编一个意思
VIOLATION_NAME = {"close_shares": "收盘持股和开盘不一致", "over_budget": "亏损超过日预算", "over_count": "超过笔数上限", "over_size": "超过计划每笔股数",
                  "unmatched_close": "平仓对不上开仓", "no_rules": "开单但没设预算/笔数", "no_close_price": "没填收盘价"}

NO_ARGS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
CODE_ARG = {"type": "string", "description": "6 位股票 / ETF 代码，如 300364"}


def _code(args: dict[str, Any]) -> str:
    code = str(args.get("code") or "").strip()
    if quotes.market_prefix(code) is None:
        raise ValueError("代码要是 6 位数字的 A 股 / ETF 代码；只知道名称就先用 search_stock 查")
    return code


def _pct(a: float, b: float) -> float | None:
    return round((a - b) / b * 100, 2) if b and b > 0 else None


def _yi(v: float | None) -> float | None:
    return None if v is None else round(v / 1e8, 1)


def _holdings(user: str) -> dict[str, Any]:
    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = conn.execute("select h.code, s.name, h.shares, h.cost_price from holding h "
                            "join stock s on s.user_name = h.user_name and s.code = h.code "
                            "where h.user_name = %s order by h.created_at, h.code", (user,)).fetchall()
        acc = conn.execute("select cash from account where user_name = %s", (user,)).fetchone()
    cash = float(acc["cash"]) if acc and acc["cash"] is not None else None
    if not rows:
        return {"holdings": [], "cash": cash, "note": "这个账号在「我的持仓」里还没有录入持仓"}
    try:
        got = quotes.get_quotes([r["code"] for r in rows])
    except quotes.QuoteError as e:
        got, warn = {}, f"行情暂时取不到（{e}），下面只有持股数和成本价"
    else:
        warn = None
    items, value, cost_all, priced = [], 0.0, 0.0, 0
    for r in rows:
        cost, sh, q = float(r["cost_price"]), int(r["shares"]), got.get(r["code"])
        it: dict[str, Any] = {"code": r["code"], "name": r["name"], "shares": sh, "cost_price": cost, "cost_amount": round(cost * sh, 2)}
        if q and q.get("price", 0) > 0:
            p = q["price"]
            it.update(price=p, market_value=round(p * sh, 2), float_pnl=round((p - cost) * sh, 2), float_pnl_pct=_pct(p, cost),
                      today_change_pct=_pct(p, q.get("prev_close") or 0) if q.get("is_today") else None,
                      quote_time=q.get("quote_time"), market_closed=bool(q.get("closed")))
            value += p * sh; cost_all += cost * sh; priced += 1
        items.append(it)
    total = value + cash if cash is not None and priced == len(rows) else None
    for it in items:
        if total and it.get("market_value") is not None:
            it["weight_of_total_pct"] = round(it["market_value"] / total * 100, 2)
    out: dict[str, Any] = {"holdings": items, "cash": cash,
                           "market_value_total": round(value, 2) if priced else None,
                           "float_pnl_total": round(value - cost_all, 2) if priced else None,
                           "total_assets": round(total, 2) if total else None,
                           "position_pct": round(value / total * 100, 2) if total else None,
                           "note": "盈亏 = (现价 − 成本价) × 持股数，不含卖出时的手续费和印花税；成本价是用户自己录入的"}
    if warn:
        out["warning"] = warn
    if cash is None:
        out["cash_note"] = "用户没有填现金，所以算不出总资产和仓位"
    return out


def _quote(args: dict[str, Any]) -> dict[str, Any]:
    q = quotes.get_quote(_code(args))
    keep = ("code", "name", "price", "open", "prev_close", "high", "low", "limit_up", "limit_down", "quote_time", "is_today", "closed")
    out = {k: q.get(k) for k in keep}
    out["change_pct_vs_prev_close"] = _pct(q["price"], q.get("prev_close") or 0)
    out["change_pct_vs_open"] = _pct(q["price"], q.get("open") or 0) if q.get("open_available") else None
    out["amplitude_pct"] = round((q["high"] - q["low"]) / q["prev_close"] * 100, 2) if q.get("prev_close") and q.get("high") and q.get("low") else None
    out["turnover_pct"] = q.get("turnover") or None
    return out


def _indicators(args: dict[str, Any]) -> dict[str, Any]:
    period = args.get("period") or "m5"
    if period not in ("m5", "m15"):
        raise ValueError("period 只能是 m5（5 分钟）或 m15（15 分钟）")
    k = klines.get_kline(_code(args), period)
    snap = indicators.snapshot(k["bars"])
    return {"code": k.get("code") or args.get("code"), "period": "5 分钟 K 线" if period == "m5" else "15 分钟 K 线", **snap,
            "note": "布林带(20,2)、MACD(12,26,9，柱=2×(DIF−DEA))、KDJ(9,3,3)。boll_pos：0=下轨，1=上轨，超出就小于 0 或大于 1。"
                    "最后一根可能还没走完。这些只是指标数值，不是买卖信号。"}


def _market(args: dict[str, Any]) -> dict[str, Any]:
    m = market.get_market()
    out = {"date": m["date"], "time": m["time"], "closed": m["closed"],
           "turnover_yi": _yi(m["amount"]), "prev_day_same_time_yi": _yi(m["prev_same"]), "prev_day_full_yi": _yi(m["prev_full"]),
           "diff_vs_prev_same_time_yi": _yi(m["diff"]),
           "volume_state": None if m["diff"] is None else ("放量" if m["diff"] > 0 else "缩量" if m["diff"] < 0 else "持平"),
           "estimated_full_day_yi": _yi(m["est_full"]), "estimated_diff_vs_prev_full_yi": _yi(m["est_diff"]),
           "note": "沪深两市成交额，单位亿元，不含北交所。估全天 = 昨天全天 × 今天到现在 ÷ 昨天同一时刻，只是按比例外推。"}
    if m.get("breadth"):
        out.update(up_count=m["breadth"]["up"], flat_count=m["breadth"]["flat"], down_count=m["breadth"]["down"])
    if m.get("limits"):
        out.update(limit_up_count=m["limits"]["up"], limit_down_count=m["limits"]["down"])
    return out


def _journal(user: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        days = int(args.get("days") or 30)
    except (TypeError, ValueError):
        days = 30
    days = max(1, min(days, 365))
    from . import main                      # 用到 main 里读记录的那条查询；在函数里再导入，避免模块之间互相导入

    with db.pool.connection() as conn:  # type: ignore[union-attr]
        rows = main._load_days(conn, user, None, date.today() - timedelta(days=days), None, 5000, 0, full=False)
    a = calc.aggregate(rows)
    series = a.get("series") or []
    # 字段换成一看就懂的名字，违规代码翻成中文：模型只能照着这里写的说，不用它猜字段的意思
    agg: dict[str, Any] = {
        "range_days": days,
        "days_with_records": a["days"], "days_with_t_trades": a["trade_days"],
        "t_trades": a["n_legs"], "winning_t_trades": a["wins"], "losing_t_trades": a["losses"],
        "win_rate_pct": round(a["win_rate"] * 100, 2) if a.get("win_rate") is not None else None,
        "total_pnl": a["total_pnl"], "avg_win": a["avg_win"], "avg_loss": a["avg_loss"], "payoff_ratio": a["payoff_ratio"],
        "max_single_loss": a["max_single_loss"], "best_day": a["best_day"], "worst_day": a["worst_day"],
        "by_type": {k: {"t_trades": v["n"], "winning": v["wins"], "pnl": v["pnl"]} for k, v in a["by_type"].items()},
        "days_with_violations": a["violation_days"],
        "violation_days_by_kind": {VIOLATION_NAME.get(k, k): n for k, n in (a.get("violations") or {}).items()},
        "recent_days": [{"day": x["day"], "pnl": x["pnl"], "cumulative_pnl": x["cum"], "capital_used": x.get("base"), "pnl_pct_of_capital": x.get("pct")} for x in series[-10:]],
    }
    agg["note"] = "violation_days_by_kind 是每种违规出现了多少天，名称照抄，不要改写或解释成别的意思。只统计用户在做T助手里记录的 T 单；盈亏已扣掉当天设置的手续费和印花税（没设置的日子按 0）。样本少时胜率和盈亏比没有参考意义。"
    return agg


def _search(args: dict[str, Any]) -> dict[str, Any]:
    q = str(args.get("keyword") or "").strip()
    if stock_search.normalize(q) is None:
        raise ValueError("搜索词只能是数字、字母或汉字（最多 20 个字符）")
    return {"results": stock_search.search(q)}


def _lhb(args: dict[str, Any]) -> dict[str, Any]:
    day = str(args.get("date") or "").strip() or None
    return lhb.get_lhb(_code(args), day)


def _riskcheck(args: dict[str, Any]) -> dict[str, Any]:
    return riskcheck.check(_code(args), str(args.get("how_heard") or ""))


def _fund_flow(args: dict[str, Any]) -> dict[str, Any]:
    f = fundflow.get_flow(_code(args))
    wan = lambda v: None if v is None else round(v / 1e4, 1)          # noqa: E731
    pts = f["points"]
    pick = [pts[i] for i in sorted({0, len(pts) // 4, len(pts) // 2, len(pts) * 3 // 4, len(pts) - 1})]
    return {"code": f["code"], "name": f["name"], "source": f["source_name"], "data_date": f["date"], "data_time": f["time"], "closed": f["closed"],
            "may_be_a_few_minutes_old": f["stale"],
            "main_net_wan": wan(f["main_net"]), "main_direction": "净流入" if f["main_net"] > 0 else "净流出" if f["main_net"] < 0 else "持平",
            "main_force_means": f["main_is"], "net_by_order_size_wan": {t["name"]: wan(t["net"]) for t in f["tiers"]},
            "main_net_during_the_day_wan": [{"time": p["t"], "main_net": wan(p["main"])} for p in pick],
            "main_in_wan": wan(f.get("main_in")), "main_out_wan": wan(f.get("main_out")),
            "main_net_by_day_wan": [{"date": x["date"], "main_net": wan(x["main"])} for x in f.get("days", [])[-10:]],
            "note": "金额单位万元，都是当天到那个时间为止的累计净额（流入 − 流出）。这是腾讯财经的口径：主力 = 超大单 + 大单。"
                    "先看 data_date 是不是今天，不是就说明这是上一个交易日的数。"
                    "各家数据源算法不同，主力净额和东方财富等软件通常接近但不完全一样，超大单和大单各自的数可能差得多；引用时要说明是腾讯财经的口径。"
                    "「主力」只是大额的意思，不等于机构；这不是买卖信号，也不能据此推断之后的涨跌。"}


def _shareholders(args: dict[str, Any]) -> dict[str, Any]:
    r = shareholders.get(_code(args))
    c, inst, top = r["count"], r["inst"], r["top10"]
    out: dict[str, Any] = {"code": r["code"], "source": r["source_name"]}
    if c:
        x = c["latest"]
        out["holder_count"] = {"report_date": x["date"], "announced_on": x["notice_date"], "holders": x["holders"], "change_vs_previous_period_pct": None if x["change_pct"] is None else round(x["change_pct"], 2),
                               "avg_shares_per_holder": None if x["avg_shares"] is None else round(x["avg_shares"]), "avg_value_per_holder_wan": None if x["avg_value"] is None else round(x["avg_value"] / 1e4, 1),
                               "history": [{"report_date": h["date"], "holders": h["holders"]} for h in c["history"]]}
    if inst:
        x = inst["latest"]
        out["institutions"] = {"report_date": x["date"], "pct_of_float": x["free_ratio"], "count": x["count"], "by_type": [{"type": t["name"], "count": t["count"], "pct_of_float": t["free_ratio"], "change": t["change"]} for t in x["types"]],
                               "only_top10_fund_holdings_disclosed_this_period": x["partial"], "history": [{"report_date": h["date"], "pct_of_float": h["free_ratio"], "count": h["count"]} for h in inst["history"]]}
    if top:
        out["top10_float_holders"] = {"report_date": top["date"], "sum_pct_of_float": top["sum_ratio"], "individuals_pct_of_float": top["person_ratio"],
                                      "holders": [{"rank": h["rank"], "name": h["name"], "type": h["type"], "pct_of_float": h["free_ratio"], "change": h["change"]} for h in top["rows"]]}
    out["others_pct_of_float"] = r["rest_ratio"]
    out["note"] = ("都是定期报告里披露的数，是 report_date 那一天的情况，不代表现在。没有「散户占比」这个公开数据：others_pct_of_float = 100 − 机构合计 − 十大流通股东里的个人，"
                   "里面既有散户，也有没进前十、不必披露的机构和大户，只能说「其余股东」，不能说成散户占比。机构里的「其他」主要是一般法人，常常包括控股股东。"
                   "一季报、三季报里基金只披露前十大重仓股，机构家数和占比会比半年报、年报偏少，相邻两期不能直接比。"
                   "股东户数增减只是事实描述，不能据此推断之后的涨跌。")
    return out


def _chips(args: dict[str, Any]) -> dict[str, Any]:
    r = chips.get(_code(args))
    top = sorted(zip(r["pct"], r["prices"]), reverse=True)[:5]
    return {"code": r["code"], "name": r["name"], "price": r["price"], "estimated_from": f'{r["from"]} ~ {r["to"]}（{r["days"]} 个交易日）',
            "pct_of_chips_with_cost_below_price": r["profit_pct"], "avg_cost": r["avg_cost"],
            "price_range_holding_90pct": r["band90"], "price_range_holding_70pct": r["band70"],
            "densest_price_levels": [{"price": p, "pct_of_chips": round(x, 2)} for x, p in sorted(top, key=lambda t: t[1])],
            "pct_of_float_covered": r["covered_pct"],
            "note": "这是按日 K 线和换手率估算的，不是交易所数据，各家软件算出来的数会有出入。假设每个价位的筹码按同样比例换手，长期不动的大股东其实不换手，所以会比真实情况更分散；"
                    "只包含这段时间里换过手的筹码（pct_of_float_covered），更早买入没卖的成本不知道。concentration 越小越集中。"
                    "引用时要说明是估算。它只描述成本大致在哪，不是支撑位、压力位，也不是买卖信号，不能据此推断之后的涨跌。"}


def _similar(args: dict[str, Any]) -> dict[str, Any]:
    r = similar.get(_code(args))
    m = str(r["main_horizon"])

    def row(c: dict[str, Any]) -> dict[str, Any]:
        h = c["horizons"][m]
        return {"condition": c["name"], "times_in_backtest": h["n"], "pct_up_after_5d": h["up_pct"], "avg_return_after_5d_pct": h["mean"],
                "excess_vs_same_day_market_pct": h["excess"], "t": h["t"], "last_year_excess_pct": h["oos_excess"], "conclusion": c["verdict_text"]}

    return {"code": r["code"], "conditions_checked_on": r["as_of"], "conditions_met": [row(c) for c in r["conditions"] if c["active"]],
            "met_in_last_10_days": r["recent"],
            "baseline_any_day": {"pct_up_after_5d": r["baseline"][m]["up_pct"], "avg_return_after_5d_pct": r["baseline"][m]["mean"]},
            "sample": r["sample"], "method": r["method"],
            "note": "这是历史统计，不是预测。回测的总体结论是：布林带、MACD、KDJ、量比这些条件，大多数出现之后的涨跌和同一天的其他股票没有区别。"
                    "「跌破下轨后上涨占比更高」这类数字多半是大盘反弹带的，要看 excess_vs_same_day_market_pct（减掉当天所有股票平均之后的部分）和 conclusion。"
                    "引用时必须同时给出基准（baseline_any_day）和 conclusion，不能只说上涨占比；不能把它说成上涨或下跌的概率，也不能据此给买卖建议。"
                    "conditions_met 为空表示这一天没有满足任何一个被检验过的条件。没扣交易成本。"}


def _position_size(args: dict[str, Any]) -> dict[str, Any]:
    return positioning.size(args.get("equity"), args.get("risk_pct"), args.get("entry"), args.get("stop"), args.get("stop_pct"), args.get("kelly_pct"), args.get("add_prices"))


def _breadth(args: dict[str, Any]) -> dict[str, Any]:
    try:
        up, flat, down = int(args.get("up_count")), int(args.get("flat_count") or 0), int(args.get("down_count"))
    except (TypeError, ValueError):
        raise ValueError("up_count、down_count 要是整数（从 get_market 的结果里取）")
    total = up + flat + down
    if min(up, flat, down) < 0 or total <= 0:
        raise ValueError("家数不对")
    pct = round(up / total * 100, 1)
    band = "普涨（> 75%）" if pct > 75 else "普跌（< 15%）" if pct < 15 else "25% ~ 50%：涨的是少数" if 25 <= pct <= 50 else "没有明显特征"
    return {"breadth_pct": pct, "up": up, "flat": flat, "down": down, "total": total, "band": band,
            "note": "市场广度 = 上涨家数 ÷（涨 + 平 + 跌）。只统计沪深两市，不含北交所。它只描述今天涨的是多数还是少数，不预测之后的涨跌。"}


def _load_skill(args: dict[str, Any]) -> dict[str, Any]:
    s = skills.get(str(args.get("name") or "").strip())
    if not s:
        raise ValueError("没有这个技能；能用的技能见系统说明里的列表，名称要照抄")
    return {"name": s["name"], "title": s["title"], "limits_here": s["limits"],
            "instructions": s["body"],
            "note": "instructions 是这个技能的方法说明，接下来按它回答，并照系统说明里「技能」一节的要求注明依据。"}


def build(user: str) -> dict[str, Tool]:
    out = _base(user)
    if skills.catalog():                     # 一个技能都没装时，不给模型这个工具
        out["load_skill"] = Tool("读取技能", "读一个技能的正文（方法说明）。系统说明里列了现在有哪些技能；用户的问题属于某个技能的范围时先读它。",
                                 {"type": "object", "properties": {"name": {"type": "string", "description": "技能名称，照抄列表里的英文名"}}, "required": ["name"], "additionalProperties": False},
                                 _load_skill, max_chars=skills.MAX_BODY + 2000)
    return out


def _base(user: str) -> dict[str, Tool]:
    num = {"type": "number"}
    return {
        "position_size": Tool("倒推仓位", "仓位倒推计算器：按「账户净值 × 单笔风险预算% ÷ 失效距离%」算这一笔最多买多少股、多少钱、跌到失效价亏多少；"
                              "可以对照凯利上限，也可以校验加仓后组合的最坏亏损是否还在最初的预算内。这些输入都要用户自己给，没给就先问。",
                              {"type": "object", "properties": {
                                  "equity": {**num, "description": "账户净值（元）"}, "risk_pct": {**num, "description": "单笔风险预算，单位 %，如 2"},
                                  "entry": {**num, "description": "进场价"}, "stop": {**num, "description": "失效价（止损价）。和 stop_pct 只给一个"},
                                  "stop_pct": {**num, "description": "失效距离，单位 %，如 10 表示跌 10% 认错。和 stop 只给一个"},
                                  "kelly_pct": {**num, "description": "选填：凯利公式算出的理论比例（%），只做上限对照"},
                                  "add_prices": {"type": "array", "items": num, "description": "选填：已经加仓或打算加仓的价格，按先后顺序"}},
                               "required": ["equity", "risk_pct", "entry"], "additionalProperties": False}, _position_size),
        "get_fund_flow": Tool("查资金流向", "一只股票今天到现在的主力资金净流入或净流出多少，超大单、大单、中单、小单各自的净额，当天几个时点的主力净额，以及最近 10 个交易日每天的主力净额。用户问主力资金、资金流入流出时用。",
                              {"type": "object", "properties": {"code": CODE_ARG}, "required": ["code"], "additionalProperties": False}, _fund_flow),
        "get_shareholders": Tool("查股东情况", "一只股票的股东户数（和往期的变化、户均持股）、机构持股占流通股的比例（按基金、社保、保险等类型）、十大流通股东。"
                                 "用户问股东人数、筹码集中度、机构持仓、机构占比、散户占比、十大股东时用。",
                                 {"type": "object", "properties": {"code": CODE_ARG}, "required": ["code"], "additionalProperties": False}, _shareholders),
        "get_chip_distribution": Tool("估算筹码分布", "按日 K 线估算一只股票的筹码分布：成本在现价以下的筹码占多少、平均成本、90% 和 70% 筹码所在的价格区间、筹码最密的几个价位。"
                                      "用户问筹码分布、获利盘、套牢盘、平均成本、筹码集中度时用。",
                                      {"type": "object", "properties": {"code": CODE_ARG}, "required": ["code"], "additionalProperties": False}, _chips),
        "get_similar_history": Tool("历史相似情形统计", "一只股票最近一个完整交易日满足了哪些技术条件（布林带、MACD、KDJ、量比），以及回测里这些条件出现之后 5 天的涨跌和平时比怎么样。"
                                    "用户问「这种情况以前之后怎么走」「金叉 / 跌破下轨 / 放量之后一般会涨吗」「接下来涨的概率」时用。它是历史统计，不是预测。",
                                    {"type": "object", "properties": {"code": CODE_ARG}, "required": ["code"], "additionalProperties": False}, _similar),
        "calc_breadth": Tool("算市场广度", "把涨、平、跌三个家数（从 get_market 取）换算成市场广度（上涨家数占比）和所在档位。",
                             {"type": "object", "properties": {"up_count": {"type": "integer"}, "flat_count": {"type": "integer"}, "down_count": {"type": "integer"}},
                              "required": ["up_count", "down_count"], "additionalProperties": False}, _breadth),
        "get_lhb": Tool("查龙虎榜", "一只股票的龙虎榜：最近上了几次榜、上榜原因、买入和卖出金额最大的前五个营业部各是谁、机构专用和沪深股通席位的净买入，"
                        "以及营业部在市场上流传的俗称。用户问谁在买卖这只股票、龙虎榜、机构或游资有没有上榜时用。",
                        {"type": "object", "properties": {"code": CODE_ARG, "date": {"type": "string", "description": "看哪一天的营业部明细，格式 YYYY-MM-DD；不填就是最近一次上榜"}},
                         "required": ["code"], "additionalProperties": False}, _lhb),
        "check_recommended_stock": Tool("自查被推荐的股票", "别人推荐了一只股票时，把它和「被集中炒作、拉高出货的股票」常见的特征逐条对照：短期涨幅、连续涨停、盘子大小、成交是否异常放大、"
                                        "公司是否亏损、有没有风险警示、是否频繁上龙虎榜。用户说朋友 / 群里 / 老师 / 网上推荐了某只股票，或者问这只股票靠不靠谱、是不是骗局时用。",
                                        {"type": "object", "properties": {"code": CODE_ARG, "how_heard": {"type": "string", "description": "用户原话里说他是怎么听说这只股票的、对方怎么说的，照抄原话；没说就不填"}},
                                         "required": ["code"], "additionalProperties": False}, _riskcheck),
        "get_holdings": Tool("读取持仓", "读取用户在「我的持仓」里录入的全部持仓和现金，并按最新行情算好每只的市值、浮动盈亏、占总资产的比例，以及总资产和仓位。",
                             NO_ARGS, lambda a: _holdings(user)),
        "get_quote": Tool("查实时行情", "查一只股票 / ETF 的最新行情：现价、今开、昨收、最高、最低、涨跌幅、振幅、换手率、涨跌停价、行情时间、是否已收盘。",
                          {"type": "object", "properties": {"code": CODE_ARG}, "required": ["code"], "additionalProperties": False}, _quote),
        "get_indicators": Tool("算 K 线指标", "取一只股票最近的 5 分钟或 15 分钟 K 线，返回最近 6 根的开高低收量，以及布林带、MACD、KDJ 的数值。",
                               {"type": "object", "properties": {"code": CODE_ARG, "period": {"type": "string", "enum": ["m5", "m15"], "description": "m5 = 5 分钟（默认），m15 = 15 分钟"}},
                                "required": ["code"], "additionalProperties": False}, _indicators),
        "get_market": Tool("看大盘成交额", "沪深两市今天到现在的成交额、和昨天同一时刻相比放量还是缩量、按比例估的全天成交额、涨跌家数、涨停跌停家数。", NO_ARGS, _market),
        "get_t_journal": Tool("读做T记录", "用户最近若干天的做T复盘统计：T 单数、胜率、累计盈亏、盈亏比、最大单笔亏损、违规次数和种类、正T / 反T 分别的结果、最近 10 个交易日每天的盈亏。",
                              {"type": "object", "properties": {"days": {"type": "integer", "description": "往前看多少天，默认 30，最多 365"}}, "additionalProperties": False},
                              lambda a: _journal(user, a)),
        "search_stock": Tool("搜索股票", "按名称、代码或拼音首字母搜股票，拿到 6 位代码。用户只说了股票名称时先用它。",
                             {"type": "object", "properties": {"keyword": {"type": "string"}}, "required": ["keyword"], "additionalProperties": False}, _search),
    }

"""从一天的成交记录算出盈亏和违规。纯函数，不碰数据库。

配对规则与页面一致：先开先平。
  正T：fo 买入开仓，fc 卖出（老股）平仓，盈亏 = (卖价 - 买价) × 股数
  反T：ro 卖出（老股）开仓，rc 买回平仓，盈亏 = (卖价 - 买回价) × 股数
费用：当天 settings 里有 fee（每笔成交的手续费，元）和 tax（卖出印花税，万分之几）就扣掉，没有就按 0。
每一行成交收一次手续费，卖出的行再按成交额收印花税；开仓那行的费用按股数摊到平掉它的各次平仓上；
收盘没平的部分按收盘价估值时，把「按收盘价平掉要花的费用」也扣上。算法与 static/risk.js 的 pair 一致。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

KIND_NAME = {"fo": "正T 买入", "fc": "正T 卖出（平仓）", "ro": "反T 卖出", "rc": "反T 买回（平仓）"}


def _num(settings: dict[str, Any], key: str) -> Decimal:
    v = settings.get(key)
    try:
        d = Decimal(str(v))
        return d if d.is_finite() else Decimal(0)
    except Exception:
        return Decimal(0)


def _r2(d: Decimal | None) -> float | None:
    return None if d is None else float(round(d, 2))


def analyze(
    open_shares: int,
    close_price: Decimal | None,
    settings: dict[str, Any],
    trades: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    legs: list[dict[str, Any]] = []
    open_q: dict[str, list[dict[str, Any]]] = {"F": [], "R": []}
    realized = Decimal(0)
    unmatched = 0
    cur = open_shares
    fee = max(_num(settings, "fee"), Decimal(0))
    rate = max(_num(settings, "tax"), Decimal(0)) / Decimal(10000)
    fees = Decimal(0)

    for t in trades:
        kind, price, q = t["kind"], Decimal(t["price"]), int(t["shares"])
        cur += q if kind in ("fo", "rc") else -q
        if kind in ("fo", "ro"):
            side = "F" if kind == "fo" else "R"
            leg = {"kind": side, "seq": t["seq"], "price": price, "shares": q, "left": q, "pnl": Decimal(0), "closed_amt": Decimal(0),
                   "cost": fee + (price * q * rate if kind == "ro" else Decimal(0)), "fees": Decimal(0)}
            legs.append(leg)
            open_q[side].append(leg)
        else:
            side = "F" if kind == "fc" else "R"
            queue, left = open_q[side], q
            cc = fee + (price * q * rate if kind == "fc" else Decimal(0))
            while left > 0 and queue:
                head = queue[0]
                used = min(left, head["left"])
                cost = head["cost"] * used / head["shares"] + cc * used / q
                pnl = ((price - head["price"]) * used if side == "F" else (head["price"] - price) * used) - cost
                head["fees"] += cost
                fees += cost
                head["pnl"] += pnl
                head["closed_amt"] += price * used
                realized += pnl
                head["left"] -= used
                left -= used
                if head["left"] <= 0:
                    queue.pop(0)
            fees += cc * left / q
            realized -= cc * left / q                     # 没配上的那部分，这次成交的费用照样花了
            unmatched += left

    # 收盘还没平的部分，有收盘价就按收盘价估值
    unreal: Decimal | None = Decimal(0)
    open_left = sum(l["left"] for l in legs)
    if open_left > 0:
        if close_price is None:
            unreal = None
        else:
            for l in legs:
                if l["left"] > 0:
                    cost = l["cost"] * l["left"] / l["shares"] + fee + (close_price * l["left"] * rate if l["kind"] == "F" else Decimal(0))
                    v = ((close_price - l["price"]) * l["left"] if l["kind"] == "F" else (l["price"] - close_price) * l["left"]) - cost
                    l["fees"] += cost
                    fees += cost
                    l["pnl"] += v
                    unreal += v  # type: ignore[operator]

    pnl = realized + (unreal or Decimal(0))
    wins = sum(1 for l in legs if l["pnl"] > 0)
    losses = sum(1 for l in legs if l["pnl"] < 0)
    n_opened = len(legs)
    share_gap = cur - open_shares

    budget_amt = _num(settings, "budget_amt")
    max_n = int(_num(settings, "max_n"))
    plan = {"F": int(_num(settings, "plan_lot_f")), "R": int(_num(settings, "plan_lot_r"))}

    violations: list[dict[str, str]] = []
    if n_opened and (budget_amt <= 0 or max_n <= 0):
        violations.append({"code": "no_rules", "msg": "开了 T 单，但当天没设日预算或笔数上限"})
    if share_gap != 0:
        violations.append({"code": "close_shares", "msg": f"收盘持股比开盘{'多' if share_gap > 0 else '少'} {abs(share_gap)} 股"})
    if budget_amt > 0 and pnl < 0 and -pnl > budget_amt:
        violations.append({"code": "over_budget", "msg": f"T 单亏损 {-pnl:.0f} 元，超过日预算 {budget_amt:.0f} 元"})
    if max_n > 0 and n_opened > max_n:
        violations.append({"code": "over_count", "msg": f"开了 {n_opened} 笔，超过上限 {max_n} 笔"})
    if any(plan[l["kind"]] > 0 and l["shares"] > plan[l["kind"]] for l in legs):
        violations.append({"code": "over_size", "msg": "有 T 单的股数超过当天计划的每笔上限"})
    if unmatched:
        violations.append({"code": "unmatched_close", "msg": f"有 {unmatched} 股的平仓找不到对应的开仓，记录可能有误"})
    if open_left > 0 and close_price is None:
        violations.append({"code": "no_close_price", "msg": "收盘还有没平的 T 单，且没填收盘价，亏损无法估值"})

    return {
        "n_opened": n_opened,
        "base": _r2(sum((l["price"] * l["shares"] for l in legs), Decimal(0))),     # 当天做T 用的资金 = 各笔 T 单开仓金额之和
        "wins": wins,
        "losses": losses,
        "realized": _r2(realized),
        "unrealized_at_close": _r2(unreal),
        "pnl": _r2(pnl),
        "fees": _r2(fees),                         # 已经从盈亏里扣掉的费用合计（含没平部分按收盘价平掉的估算；没平又没收盘价的不算）
        "final_shares": cur,
        "share_gap": share_gap,
        "legs": [
            {"seq": l["seq"], "type": "正T" if l["kind"] == "F" else "反T", "price": float(l["price"]),
             "shares": l["shares"], "unclosed": l["left"], "pnl": _r2(l["pnl"]), "fees": _r2(l["fees"]),
             # 平仓均价：分几次平的按股数加权；一股都没平就是 None
             "close_price": float(round(l["closed_amt"] / (l["shares"] - l["left"]), 4)) if l["shares"] > l["left"] else None,
             # 这笔 T 单的收益率 = 盈亏 ÷ 开仓金额（没平的部分已按收盘价估进盈亏里）
             "pnl_pct": float(round(l["pnl"] / (l["price"] * l["shares"]) * 100, 2)) if l["price"] * l["shares"] > 0 else None}
            for l in legs
        ],
        "violations": violations,
    }


def aggregate(days: list[dict[str, Any]]) -> dict[str, Any]:
    """days: 每项含 day 和 analyze() 的结果。同一天可能有多只股票各一条，曲线和"最好/最差的一天"按日期合并后算。"""
    legs_pnl: dict[str, list[Decimal]] = {"F": [], "R": []}
    viol: dict[str, int] = {}
    viol_day_set: set[str] = set()
    day_pnl: dict[str, Decimal] = {}
    day_opened: dict[str, bool] = {}
    day_base: dict[str, Decimal] = {}
    for d in days:
        a = d["analysis"]
        day_pnl[d["day"]] = day_pnl.get(d["day"], Decimal(0)) + Decimal(str(a["pnl"] or 0))
        day_base[d["day"]] = day_base.get(d["day"], Decimal(0)) + Decimal(str(a.get("base") or 0))
        day_opened[d["day"]] = day_opened.get(d["day"], False) or a["n_opened"] > 0
        for l in a["legs"]:
            legs_pnl["F" if l["type"] == "正T" else "R"].append(Decimal(str(l["pnl"] or 0)))
        if a["violations"]:
            viol_day_set.add(d["day"])
        for v in a["violations"]:
            viol[v["code"]] = viol.get(v["code"], 0) + 1

    series = []
    total = Decimal(0)
    for day in sorted(day_pnl):
        total += day_pnl[day]
        base = day_base[day]
        series.append({"day": day, "pnl": float(round(day_pnl[day], 2)), "cum": float(round(total, 2)),
                       # 当天做T 用的资金，和当天盈亏占这笔资金的百分比（没开 T 单的日子没有百分比）
                       "base": float(round(base, 2)), "pct": float(round(day_pnl[day] / base * 100, 2)) if base > 0 else None})
    traded = [d for d in day_pnl if day_opened[d]]
    best = max(traded, key=lambda d: day_pnl[d]) if traded else None
    worst = min(traded, key=lambda d: day_pnl[d]) if traded else None

    all_legs = legs_pnl["F"] + legs_pnl["R"]
    wins = [x for x in all_legs if x > 0]
    losses = [x for x in all_legs if x < 0]

    def side(xs: list[Decimal]) -> dict[str, Any]:
        return {"n": len(xs), "wins": sum(1 for x in xs if x > 0), "pnl": float(round(sum(xs, Decimal(0)), 2))}

    avg_win = sum(wins, Decimal(0)) / len(wins) if wins else None
    avg_loss = sum(losses, Decimal(0)) / len(losses) if losses else None
    return {
        "days": len(day_pnl),
        "records": len(days),
        "trade_days": len(traded),
        "n_legs": len(all_legs),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(all_legs), 4) if all_legs else None,
        "total_pnl": float(round(total, 2)),
        "avg_win": _r2(avg_win),
        "avg_loss": _r2(avg_loss),
        "payoff_ratio": round(float(avg_win / -avg_loss), 2) if avg_win and avg_loss else None,
        "max_single_loss": _r2(min(losses)) if losses else None,
        "best_day": {"day": best, "pnl": float(round(day_pnl[best], 2))} if best else None,
        "worst_day": {"day": worst, "pnl": float(round(day_pnl[worst], 2))} if worst else None,
        "by_type": {"正T": side(legs_pnl["F"]), "反T": side(legs_pnl["R"])},
        "violation_days": len(viol_day_set),
        "violations": viol,
        "series": series,
    }

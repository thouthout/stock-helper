"""仓位倒推计算器：先定这一笔最多亏多少，再倒推能买多少股。纯计算，不取任何数据。

    单笔最大可承受损失 = 账户净值 × 单笔风险预算%
    仓位金额           = 单笔最大可承受损失 ÷ 失效距离%
    股数               = 仓位金额 ÷ 进场价（向下取整到 100 股，绝不超预算）

给「左侧 / 右侧仓位风控」这类技能用：技能要求仓位数字必须由计算器给出，不让模型口算。
账户净值、风险预算、进场价、失效价都由用户自己给，这里不替用户定任何一个。
加仓校验的口径：每一笔都按最初那份预算倒推出的金额建仓，最坏情况是全部仓位在「最后一笔的失效价」一起离场；
组合的最坏亏损必须仍在最初那一份预算之内（预算只有一份，不随笔数增加），否则就是摊平而不是加仓。
"""
from __future__ import annotations

from typing import Any

LOT = 100


def _num(v: Any, name: str) -> float:
    if isinstance(v, bool):
        raise ValueError(f"{name} 要是数字")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 要是数字")
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError(f"{name} 要是数字")
    return x


def size(equity: Any, risk_pct: Any, entry: Any, stop: Any = None, stop_pct: Any = None, kelly_pct: Any = None, add_prices: Any = None) -> dict[str, Any]:
    eq, rp, en = _num(equity, "账户净值"), _num(risk_pct, "单笔风险预算"), _num(entry, "进场价")
    if eq <= 0:
        raise ValueError("账户净值要大于 0")
    if en <= 0:
        raise ValueError("进场价要大于 0")
    if not 0 < rp <= 100:
        raise ValueError("单笔风险预算要在 0 到 100 之间（单位是 %，比如 2 表示 2%）")
    if (stop is None) == (stop_pct is None):
        raise ValueError("失效价（stop）和失效距离（stop_pct）要给一个，而且只给一个；用户没说就先问他，不要替他定")
    if stop is not None:
        st = _num(stop, "失效价")
        if not 0 < st < en:
            raise ValueError("失效价要低于进场价、且大于 0（这里只算买入的情况）")
        dist = (en - st) / en * 100
    else:
        dist = _num(stop_pct, "失效距离")
        if not 0 < dist < 100:
            raise ValueError("失效距离要在 0 到 100 之间（单位是 %）")
        st = en * (1 - dist / 100)
    max_loss = eq * rp / 100
    value = max_loss / (dist / 100)
    shares = int(value / en // LOT * LOT)                     # 向下取整到一手，绝不超预算
    actual_value, actual_loss = shares * en, shares * (en - st)
    out: dict[str, Any] = {
        "inputs": {"equity": eq, "risk_pct": rp, "entry": en, "stop": round(st, 4), "stop_distance_pct": round(dist, 3)},
        "max_loss_allowed": round(max_loss, 2),
        "position_value_by_formula": round(value, 2),
        "shares": shares, "position_value": round(actual_value, 2), "position_pct_of_equity": round(actual_value / eq * 100, 2),
        "loss_at_stop": round(actual_loss, 2), "loss_at_stop_pct_of_equity": round(actual_loss / eq * 100, 3),
        "steps": f"账户 {eq:,.0f} 元 × {rp:g}% = 最多可亏 {max_loss:,.0f} 元；{max_loss:,.0f} ÷ {dist:.2f}% = {value:,.0f} 元；"
                 f"按 100 股一手向下取整 = {shares} 股 × {en:g} = {actual_value:,.0f} 元；跌到失效价 {st:.3f} 时亏 {actual_loss:,.0f} 元",
    }
    if shares == 0:
        out["note"] = "按这个预算和失效距离，连 100 股都买不了。"
    if kelly_pct is not None:
        k = _num(kelly_pct, "凯利比例")
        out["kelly"] = {"kelly_pct": k, "position_within_kelly": actual_value / eq * 100 <= k,
                        "note": "凯利比例只当上限参考，不直接当仓位；真实胜率很难统计准。"}
    if add_prices:
        if not isinstance(add_prices, (list, tuple)) or len(add_prices) > 10:
            raise ValueError("加仓价格要是一个列表，最多 10 个")
        adds = [_num(p, "加仓价格") for p in add_prices]
        if any(p <= 0 for p in adds):
            raise ValueError("加仓价格要大于 0")
        rows, total_shares, total_cost = [], 0, 0.0
        for p in [en] + adds:
            s = int(value / p // LOT * LOT)
            total_shares, total_cost = total_shares + s, total_cost + s * p
            rows.append({"price": p, "shares": s, "value": round(s * p, 2)})
        final_stop = adds[-1] * (1 - dist / 100)
        worst = total_cost - total_shares * final_stop
        ok = worst <= max_loss + 1e-6
        out["addon_check"] = {
            "rows": rows, "total_shares": total_shares, "total_cost": round(total_cost, 2),
            "worst_case_stop_price": round(final_stop, 4), "worst_case_loss": round(worst, 2), "worst_case_loss_pct_of_equity": round(worst / eq * 100, 3),
            "budget": round(max_loss, 2), "within_budget": ok,
            "max_total_cost_within_budget": round(final_stop * total_shares + max_loss, 2),
            "verdict": "通过：组合最坏亏损仍在最初的风险预算内" if ok else "不通过：组合最坏亏损超出了最初的风险预算，按规则这属于摊平而不是加仓",
            "assumption": "每一笔都按最初那份预算倒推的金额建仓；最坏情况是全部仓位在最后一笔的失效价一起离场；预算只有一份，不随笔数增加。",
        }
    return out

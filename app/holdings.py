"""我的持仓：校验一批"代码 + 持股数 + 成本价"。纯函数，不碰数据库和行情。

手动录入、文件导入、图片识别都把结果整理成同一种形状交给这里：
    [{"code": "300364", "shares": 1000, "cost_price": "22.38"}, ...]
这里逐行检查，返回同样行数的结果；有问题的行带 error（说清楚是哪一项不对），没问题的行把值规整好。
调用方（接口）再去行情里查名称，全部通过才写库——所以导入和识别的预览、手动保存，用的是同一套规则。
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from .quotes import market_prefix

MAX_ITEMS = 300
MAX_SHARES = 1_000_000_000
MAX_COST = Decimal("1000000")
SOURCES = ("manual", "import", "ocr")


def _code(v: Any) -> str | None:
    """代码：允许带空格、带交易所前后缀（sz300364 / 300364.SZ），取出里面的 6 位数字。"""
    s = str(v if v is not None else "").strip().upper().replace(" ", "")
    for junk in ("SH", "SZ", "BJ", "."):
        s = s.replace(junk, "")
    return s if len(s) == 6 and s.isdigit() and market_prefix(s) else None


def _shares(v: Any) -> int | None:
    """持股数：正整数；导出的表格里常见 "1,000" 或 "1000.00"。"""
    if isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d != d.to_integral_value() or d <= 0 or d > MAX_SHARES:
        return None
    return int(d)


def _cost(v: Any) -> Decimal | None:
    """成本价：最多 4 位小数。允许 0 和负数（券商的摊薄成本在做T 赚够以后会这样）。"""
    if isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or abs(d) >= MAX_COST:
        return None
    q = d.quantize(Decimal("0.0001"))
    return q if q == d else None


def check_items(items: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    for i, raw in enumerate(items, 1):
        row: dict[str, Any] = {"row": i, "code": None, "name": None, "shares": None, "cost_price": None, "error": None}
        out.append(row)
        if not isinstance(raw, dict):
            row["error"] = "这一行的格式不对"
            continue
        code, shares, cost = _code(raw.get("code")), _shares(raw.get("shares")), _cost(raw.get("cost_price"))
        row["code"] = code or str(raw.get("code") or "").strip()[:20]
        row["shares"], row["cost_price"] = shares, (str(cost) if cost is not None else None)
        if code is None:
            row["error"] = "代码不对：要 6 位数字的 A 股 / ETF 代码"
        elif shares is None:
            row["error"] = "持股数不对：要大于 0 的整数"
        elif cost is None:
            row["error"] = "成本价不对：要数字，最多 4 位小数"
        elif code in seen:
            row["error"] = f"和第 {seen[code]} 行是同一只股票，重复了"
        else:
            seen[code] = i
    return out

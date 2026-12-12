"""回测模拟状态（非实盘指令）：从回测账户最后一个交易日的模拟成交提炼低吸/高抛卡片。"""
from __future__ import annotations

from typing import Any, Optional

def day_key(value: Any) -> str:
    """统一取日期部分 YYYY-MM-DD。

    equity 序列日期形如 '2026-12-10T00:00:00'（分时为 '2026-12-10T15:00:00'），
    成交日期形如 '2026-12-10'；直接字符串相等永远不成立，导致卡片全是「观望」。
    """
    if value is None:
        return ""
    if not isinstance(value, str) and hasattr(value, "isoformat"):
        value = value.isoformat()
    s = str(value).strip().replace("/", "-")
    return s[:10]



def build_signal_card(
    *,
    thscode: str,
    name: str,
    fills: list[dict[str, Any]],
    equity_series: list[dict[str, Any]],
    deployed: dict[str, Any],
    product_metrics: dict[str, Any],
    signal_date: Optional[str] = None,
) -> dict[str, Any]:
    """取指定日（默认最后交易日）的买卖信号；无成交则观望。"""
    if not equity_series:
        return {
            "thscode": thscode,
            "name": name,
            "date": signal_date,
            "tag": "观望",
            "tag_key": "hold",
            "price": None,
            "pct": None,
            "position_rate": None,
            "note": "无回测路径",
        }

    last = equity_series[-1]
    day = day_key(signal_date or last["date"])
    day_fills = [f for f in fills if day_key(f.get("date")) == day]
    price = last["price"]
    # 仓率：持仓市值 / 初始权益近似
    pos_val = last["quantity"] * last["price"]
    # 用权益里的数量相对设计满仓（n_down+n_up）*q
    n = (deployed.get("n_down") or 0) + (deployed.get("n_up") or 0)
    q = deployed.get("quantity_per_grid") or 0
    full_qty = max(n * q, 1)
    position_rate = min(1.0, last["quantity"] / full_qty)

    P0 = deployed.get("P0") or price
    if day_fills:
        # 优先展示卖出，否则买入；多笔则汇总
        sells = [f for f in day_fills if f["side"] == "sell"]
        buys = [f for f in day_fills if f["side"] == "buy"]
        if sells:
            f0 = sells[-1]
            pct = f0["price"] / P0 - 1.0 if P0 else 0.0
            return {
                "thscode": thscode,
                "name": name,
                "date": day,
                "tag": "高抛",
                "tag_key": "sell",
                "price": f0["price"],
                "qty": f0["qty"],
                "pct": round(pct, 6),
                "pct_label": f"较基准 {pct:+.2%}",
                "position_rate": round(position_rate, 4),
                "note": "回测模拟触发卖出（非实盘指令）",
            }
        if buys:
            f0 = buys[-1]
            pct = f0["price"] / P0 - 1.0 if P0 else 0.0
            return {
                "thscode": thscode,
                "name": name,
                "date": day,
                "tag": "低吸",
                "tag_key": "buy",
                "price": f0["price"],
                "qty": f0["qty"],
                "pct": round(pct, 6),
                "pct_label": f"较基准 {pct:+.2%}",
                "position_rate": round(position_rate, 4),
                "note": "回测模拟触发买入（非实盘指令）",
            }

    # 无成交：观望，展示现价相对基准
    pct = price / P0 - 1.0 if P0 else 0.0
    return {
        "thscode": thscode,
        "name": name,
        "date": day,
        "tag": "观望",
        "tag_key": "hold",
        "price": price,
        "qty": 0,
        "pct": round(pct, 6),
        "pct_label": f"较基准 {pct:+.2%}",
        "position_rate": round(position_rate, 4),
        "note": "回测模拟当日无成交（非实盘指令）",
        "alpha": product_metrics.get("alpha"),
    }

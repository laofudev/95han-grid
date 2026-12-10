"""极端行情测算：单边上涨清仓 vs 单边下跌满仓（按格线逐步触发，理论估算）。"""
from __future__ import annotations

from typing import Any

from backend.app.domain.config import CostConfig, GridCandidate
from backend.app.research.candidates import trade_fee


def extreme_scenarios(
    cand: GridCandidate,
    *,
    budget: float,
    costs: CostConfig,
    initial_inventory: int | None = None,
    cash_after_setup: float | None = None,
) -> dict[str, Any]:
    """从当前设计仓位出发：

    - 单边上涨：上方每格依次卖出，直到无持仓 → 清仓价、账户收益、ROIC、卖出次数
    - 单边下跌：下方每格依次买入，直到现金不足或买完 → 满仓价、亏损率、ROIC、买入次数
    """
    lines = cand.lines
    n_down, n_up, q = cand.n_down, cand.n_up, cand.quantity_per_grid
    P0 = cand.P0
    init_qty = initial_inventory if initial_inventory is not None else cand.initial_inventory
    if cash_after_setup is None:
        init_notional = init_qty * P0
        init_fee = trade_fee(init_notional, costs, "buy") if init_qty else 0.0
        cash = budget - init_notional - init_fee
    else:
        cash = cash_after_setup

    # —— 单边上涨：按 sell levels 从低到高卖
    cash_up = cash
    qty_up = init_qty
    sell_count = 0
    last_sell_price = P0
    realized = 0.0
    fees_up = 0.0
    # 上方卖出价 = lines[n_down+1 ...]
    for i in range(1, n_up + 1):
        px = lines[n_down + i]
        sell_q = min(q, qty_up)
        if sell_q <= 0:
            break
        fee = trade_fee(sell_q * px, costs, "sell")
        cash_up += sell_q * px - fee
        qty_up -= sell_q
        fees_up += fee
        # 简化：假设卖出成本约 P0
        realized += sell_q * (px - P0) - fee
        sell_count += 1
        last_sell_price = px
        if qty_up <= 0:
            break
    equity_up = cash_up + qty_up * last_sell_price
    # 清仓后若 qty=0，权益=cash
    if qty_up == 0:
        equity_up = cash_up
    pnl_up = equity_up - budget
    # 上涨情景投入资金近似初始底仓成本
    used_up = max(init_qty * P0, 1.0)
    up = {
        "label": "单边上涨·卖出至清仓",
        "clear_price": round(last_sell_price, 6),
        "account_return": round(pnl_up / budget, 6),
        "roic": round(pnl_up / used_up, 6),
        "sell_count": sell_count,
        "remaining_qty": qty_up,
        "final_equity": round(equity_up, 2),
        "note": f"约 {sell_count} 次网格卖出后{'清仓' if qty_up == 0 else '仍有剩余仓位'}",
    }

    # —— 单边下跌：按 buy levels 从高到低买
    cash_dn = cash
    qty_dn = init_qty
    buy_count = 0
    last_buy_price = P0
    fees_dn = 0.0
    for i in range(n_down - 1, -1, -1):
        px = lines[i]
        cost = q * px
        fee = trade_fee(cost, costs, "buy")
        need = cost + fee
        if cash_dn < need:
            break
        cash_dn -= need
        qty_dn += q
        fees_dn += fee
        buy_count += 1
        last_buy_price = px
    # 满仓后按最后买价估值
    equity_dn = cash_dn + qty_dn * last_buy_price
    pnl_dn = equity_dn - budget
    used_dn = max(budget - cash_dn, init_qty * P0, 1.0)
    down = {
        "label": "单边下跌·买入至满仓",
        "full_price": round(last_buy_price, 6),
        "account_return": round(pnl_dn / budget, 6),
        "roic": round(pnl_dn / used_dn, 6),
        "buy_count": buy_count,
        "final_qty": qty_dn,
        "final_equity": round(equity_dn, 2),
        "note": f"约 {buy_count} 次网格买入后满仓（或现金不足停止）",
    }

    return {
        "budget": budget,
        "anchor_price": P0,
        "initial_inventory": init_qty,
        "up": up,
        "down": down,
        "bar": {
            "full_price": down["full_price"],
            "anchor": P0,
            "clear_price": up["clear_price"],
        },
        "disclaimer": "极端测算按格线依次触价的理论路径估算，忽略路径内的部分成交与滑点细节，用于建立预期，不是预测。",
    }

"""满仓持有基准：与网格同一起跑线（首日开盘价买入，扣同一套佣金与滑点）。"""
from __future__ import annotations

from typing import Optional

from backend.app.domain.config import CostConfig


def buy_hold_position(
    open0: float, budget: float, lot: int = 100, costs: Optional[CostConfig] = None
) -> tuple[int, float, float]:
    """首日开盘尽量满仓买入：返回 (份数, 买入后剩余现金, 实际成交价)。

    costs 给出时：成交价按滑点上浮，并扣买入佣金 + 每笔会计滑点；保证剩余现金不为负。
    """
    from backend.app.research.candidates import trade_fee

    px = float(open0)
    if costs is not None:
        px = costs.buy_exec(px)
    if px <= 0 or budget <= 0:
        return 0, float(budget), px
    lot = max(int(lot), 1)
    q = int(budget // (px * lot)) * lot

    def _cost(qty: int) -> float:
        if qty <= 0:
            return 0.0
        if costs is None:
            return qty * px
        return qty * px + trade_fee(qty * px, costs, "buy") + costs.slip_buy

    while q > 0 and _cost(q) > budget + 1e-9:
        q -= lot
    if q <= 0:
        return 0, float(budget), px
    return q, float(budget) - _cost(q), px

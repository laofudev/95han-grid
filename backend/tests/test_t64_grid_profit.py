from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from backend.app.domain.config import CostConfig
from backend.app.domain.types import AccountState, Fill
from backend.app.product.grid_profit import estimate_grid_profit, realized_grid_cycles
from backend.app.research.candidates import trade_fee

COSTS = CostConfig(commission_rate=0.00025, min_commission=5.0, slippage_ticks=0)


def _cand(lines, q, p0, delta=0.003):
    return SimpleNamespace(lines=lines, quantity_per_grid=q, P0=p0, delta=delta)


def test_estimate_matches_pair_formula_with_min_commission():
    cand = _cand([1.586, 1.591, 1.596, 1.601, 1.605], 14000, 1.595721)
    est = estimate_grid_profit(cand, COSTS, buy_delta=0.003, sell_delta=0.003)
    assert est["ok"]
    a = est["at_anchor"]
    # 中枢价 1.595721 附近一格：1.591 买入 → 1.596 卖出
    assert (a["buy_price"], a["sell_price"]) == (1.591, 1.596)
    gross = 14000 * (1.596 - 1.591)
    fees = trade_fee(14000 * 1.591, COSTS, "buy") + trade_fee(14000 * 1.596, COSTS, "sell")
    assert abs(a["gross"] - gross) < 0.01
    assert abs(a["net"] - (gross - fees)) < 0.01
    assert abs(a["net"] - 58.85) < 0.01
    assert est["net_min"] <= a["net"] <= est["net_max"]
    assert len(est["pairs"]) == 4


def test_estimate_asymmetric_uses_actual_adjacent_lines():
    # 非对称：下方买入步长 0.36%，上方卖出步长 0.24%
    lines = [1.584, 1.59, 1.596, 1.6, 1.603]
    est = estimate_grid_profit(_cand(lines, 14000, 1.595721), COSTS, buy_delta=0.0036, sell_delta=0.0024)
    assert est["asymmetric"]
    a = est["at_anchor"]
    assert (a["buy_price"], a["sell_price"]) == (1.59, 1.596)
    assert abs(a["gross"] - 14000 * 0.006) < 0.01


def _fill(lot, side, price, qty, fee, reason="path", day=1):
    return Fill(
        fill_id="x", lot_id=lot, episode_id="e", side=side, qty=qty, price=price, fee=fee,
        slip_cost=0.0, trading_date=date(2026, 8, day), reason=reason, scenario="", path_tag="",
    )


def test_realized_pairs_by_lot_and_separates_initial_inventory():
    st = AccountState(cash=0.0)
    st.fills = [
        _fill("init", "buy", 1.513, 200, 5.0, reason="init", day=1),
        _fill("A", "sell", 1.591, 100, 5.0, day=2),  # 底仓卖出
        _fill("B", "sell", 1.596, 100, 5.0, day=2),  # 底仓卖出
        _fill("A", "buy", 1.586, 100, 5.0, day=3),
        _fill("A", "sell", 1.591, 100, 5.0, day=4),  # 网格来回
        _fill("B", "buy", 1.591, 100, 5.0, day=3),  # 尚未卖出
    ]
    st.completed_cycles = 3
    r = realized_grid_cycles(st)
    assert r["completed_cycles"] == 1
    assert r["initial_inventory_sells"] == 2
    assert r["open_grid_buys"] == 1
    assert abs(r["net_total"] - (100 * (1.591 - 1.586) - 10.0)) < 0.01
    # 底仓卖出：买入成本按底仓价，买入费按数量比例分摊（5 元 / 200 份 × 100 份）
    exp_init = (100 * (1.591 - 1.513) - 2.5 - 5.0) + (100 * (1.596 - 1.513) - 2.5 - 5.0)
    assert abs(r["initial_inventory_net_total"] - exp_init) < 0.01

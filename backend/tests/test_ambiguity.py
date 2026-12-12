"""歧义 K 线占比口径（报告 6.3）：逐根 K 线、从相同盘前状态比较两条日内路径。"""
from __future__ import annotations

import pandas as pd

from backend.app.backtest.metrics import bar_level_ambiguity
from backend.app.domain.config import AccountConfig, CostConfig, GridCandidate, SettlementRule


def _cand(lines, n_down, n_up, q):
    return GridCandidate(
        episode_id="amb", P0=lines[n_down], atr20=0.05, atr_pct=0.01, k=1, width_down=1, width_up=1,
        delta=0.01, n_down=n_down, n_up=n_up, lines=lines, quantity_per_grid=q,
        initial_inventory=n_up * q, lower_buy_notional=0, D=0, q_budget=0, q_risk=0,
        stress_price=0, stress_loss=0, stress_loss_rate=0, narrowest_pair={},
    )


def _acct():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0, slippage_ticks=0)


def test_one_sided_bars_are_not_ambiguous():
    # 每根 K 线只朝一个方向穿越格线：两条路径结果相同 → 无歧义
    lines = [3.8, 3.9, 4.0, 4.1, 4.2]
    cand = _cand(lines, 2, 2, 1000)
    bars = pd.DataFrame(
        [
            {"date": "2024-01-02", "open": 4.0, "high": 4.05, "low": 3.95, "close": 4.0},
            {"date": "2024-01-03", "open": 4.0, "high": 4.0, "low": 3.85, "close": 3.88},  # 只向下
            {"date": "2024-01-04", "open": 3.88, "high": 3.89, "low": 3.86, "close": 3.87},
            {"date": "2024-01-05", "open": 3.87, "high": 3.87, "low": 3.85, "close": 3.86},
        ]
    )
    bars["date"] = pd.to_datetime(bars["date"])
    r = bar_level_ambiguity(bars, cand, _costs(), _acct())
    assert r["ambiguous_bars"] == 0
    assert r["ratio_all"] == 0.0


def test_bar_touching_buy_and_sell_lines_is_ambiguous_but_later_bars_not_counted_twice():
    lines = [3.8, 3.9, 4.0, 4.1, 4.2]
    cand = _cand(lines, 2, 2, 1000)
    rows = [
        {"date": "2024-01-02", "open": 4.0, "high": 4.12, "low": 3.88, "close": 4.0},  # 同日上下都触及
    ]
    # 之后是完全平静、不碰任何格线的 K 线
    for i in range(3, 30):
        rows.append({"date": f"2024-02-{i-2:02d}", "open": 4.0, "high": 4.0, "low": 4.0, "close": 4.0})
    bars = pd.DataFrame(rows)
    bars["date"] = pd.to_datetime(bars["date"])
    # t75：T+1 下首日建的初始底仓当天不可卖，首根 K 线就不再有「先卖还是先买」之分；
    # 这里用 T+0 账户检验逐根比较口径本身。
    acct_t0 = _acct().model_copy(update={"settlement": SettlementRule.T0})
    r = bar_level_ambiguity(bars, cand, _costs(), acct_t0)
    # 只有第一根有歧义；平静的后续 K 线不会因为两条独立路径的累计差异而被计入
    assert r["ambiguous_bars"] == 1
    assert abs(r["ratio_all"] - 1 / len(bars)) < 1e-12

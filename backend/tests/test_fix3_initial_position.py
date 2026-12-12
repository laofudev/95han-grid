"""fix3：初始底仓按窗口首根 K 线开盘价成交；槽位按开盘价所在格位分配；锚点（波段基准价）不变。"""
from __future__ import annotations

import pandas as pd

from backend.app.backtest.execution import ExecRules
from backend.app.backtest.ledger import initialize_account
from backend.app.backtest.scenarios import run_neutral_heuristic
from backend.app.domain.config import AccountConfig, CostConfig, SettlementRule
from datetime import date


def _acct():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0, slippage_ticks=0)


def _bars(rows):
    return pd.DataFrame(
        [{"date": pd.Timestamp(d), "open": o, "high": h, "low": l, "close": c} for d, o, h, l, c in rows]
    )


def test_default_init_price_keeps_legacy_layout():
    # 不传 init_price：S = P0，等价旧规则「锚点上方卖出线各一份底仓」
    lines = [3.8, 3.9, 4.0, 4.1, 4.2]
    st = initialize_account(100_000, lines, 2, 2, 1000, 4.0, _costs(), "e", date(2026, 1, 5), SettlementRule.T1)
    init = [f for f in st.fills if f.reason == "init"][0]
    assert init.price == 4.0
    assert init.qty == 2000
    held = sorted(l.target_sell for l in st.lots if l.qty > 0)
    assert held == [4.1, 4.2]


def test_open_above_upper_sell_lines_not_prebought():
    # 159915 式：锚点 2.805，开盘 3.35，13% 步长 4 笔格线
    lines = [2.197, 2.482, 2.805, 3.17, 3.582]
    bars = _bars([("2026-07-30", 3.35, 3.379, 3.182, 3.27), ("2026-07-31", 3.30, 3.40, 3.25, 3.368)])
    st = run_neutral_heuristic(bars, lines, 2, 2, 5900, 2.805, _costs(), _acct(), "e", ExecRules(True, 0.001))
    init = [f for f in st.fills if f.reason == "init"][0]
    assert init.price == 3.35  # 初始底仓按首日开盘价
    assert init.qty == 5900  # 只有 3.582 这条卖出线在开盘价上方
    # 首日不再出现「按 3.35 卖出、成本却是 2.805」的跳空卖出
    day1_sells = [f for f in st.fills if f.side == "sell" and f.trading_date == date(2026, 7, 30)]
    assert day1_sells == []


def test_open_above_all_lines_means_no_initial_inventory():
    lines = [4.045, 4.166, 4.291, 4.42, 4.552]
    bars = _bars([("2026-07-30", 4.63, 4.66, 4.60, 4.605)])
    st = run_neutral_heuristic(bars, lines, 2, 2, 5000, 4.291, _costs(), _acct(), "e", ExecRules(True, 0.001))
    assert [f for f in st.fills if f.reason == "init"] == []
    assert st.total_qty() == 0
    assert abs(st.cash - 100_000) < 1e-6


def test_open_below_anchor_holds_more_slots_at_open():
    lines = [2.283, 2.327, 2.371, 2.416, 2.462]
    bars = _bars([("2026-11-20", 2.26, 2.27, 2.25, 2.257)])
    st = run_neutral_heuristic(bars, lines, 2, 2, 9500, 2.371, _costs(), _acct(), "e", ExecRules(True, 0.001))
    init = [f for f in st.fills if f.reason == "init"][0]
    assert init.price == 2.26
    assert init.qty == 38000  # 4 个槽位的卖出目标都在开盘价上方
    assert st.cash >= -1e-6

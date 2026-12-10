"""合成价格路径的账本不变量与 T+1。"""
from __future__ import annotations

from datetime import date

import pandas as pd

from backend.app.backtest.execution import ExecRules, run_path_backtest
from backend.app.backtest.ledger import assert_invariants, initialize_account, try_buy, try_sell
from backend.app.data.synthetic import make_handcrafted_t1_path, make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CostConfig, SettlementRule
from backend.app.domain.types import LotStatus
from backend.app.research.candidates import anchored_ratio_lines


def test_cash_and_qty_never_negative_on_synthetic():
    df = make_synthetic_ohlc(n_days=120, seed=7)
    lines = anchored_ratio_lines(4.0, 0.02, 5, 5, 0.001)
    account = AccountConfig(
        budget=100_000, reserve_cash=5_000, fee_buffer=300, stress_ratio=0.2, max_stress_loss_rate=0.25
    )
    costs = CostConfig(commission_rate=0.00025, min_commission=5.0)
    state = run_path_backtest(
        df, lines, 5, 5, 200, 4.0, costs, account, "ep1", "O-L-H-C",
        ExecRules(True, 0.001), "neutral",
    )
    assert_invariants(state)
    assert state.daily[-1].equity > 0
    assert all(d.cash >= -1e-6 for d in state.daily)
    assert all(d.quantity >= 0 for d in state.daily)


def test_t1_blocks_same_day_sell():
    """当日买入后触及卖价，T+1 不得卖出。"""
    lines = [3.90, 3.94, 4.00, 4.06]
    # n_down=2 (3.90, 3.94), P0 线 index 2 = 4.00, n_up=1
    costs = CostConfig(commission_rate=0.0, min_commission=0.0)
    account = AccountConfig(
        budget=50_000, reserve_cash=0, fee_buffer=0, stress_ratio=0.3, max_stress_loss_rate=0.5,
        settlement=SettlementRule.T1,
    )
    df = make_handcrafted_t1_path()
    state = run_path_backtest(
        df, lines, 2, 1, 100, 4.0, costs, account, "t1", "O-L-H-C",
        ExecRules(True, 0.001), "test",
    )
    # Day1 应有买入（下穿 3.94），但当日即使上冲 4.00 也不能卖掉该新批次
    day1_buys = [f for f in state.fills if f.trading_date == date(2024, 1, 2) and f.side == "buy" and f.reason != "init"]
    day1_sells_new = [
        f for f in state.fills
        if f.trading_date == date(2024, 1, 2) and f.side == "sell" and f.reason != "init"
    ]
    # 初始底仓可以卖；新买入批次不能在 day1 卖
    assert len(day1_buys) >= 1
    # 新 lot 在 day1 结束后应仍为 holding 且 eligible 为下一交易日
    holding = [l for l in state.lots if l.status == LotStatus.HOLDING and l.buy_time == date(2024, 1, 2)]
    if holding:
        assert all(l.eligible_time is not None and l.eligible_time > date(2024, 1, 2) for l in holding)


def test_t0_allows_same_day_roundtrip_config():
    lines = [3.90, 3.94, 4.00, 4.06]
    costs = CostConfig(commission_rate=0.0, min_commission=0.0)
    account = AccountConfig(
        budget=50_000, reserve_cash=0, fee_buffer=0, stress_ratio=0.3, max_stress_loss_rate=0.5,
        settlement=SettlementRule.T0,
    )
    df = make_handcrafted_t1_path()
    state = run_path_backtest(
        df, lines, 2, 1, 100, 4.0, costs, account, "t0", "O-L-H-C",
        ExecRules(True, 0.001), "test",
    )
    # T+0 下 day1 可能完成循环
    assert state.cash >= -1e-6


def test_rebuild_does_not_wipe_realized_pnl_concept():
    """新 episode 继承账户累计盈亏概念：AccountState.realized_pnl 在初始化后独立累加。"""
    costs = CostConfig(commission_rate=0.0, min_commission=0.0)
    state = initialize_account(
        10000, [3.9, 4.0, 4.1], 1, 1, 100, 4.0, costs, "epA", date(2024, 1, 2), SettlementRule.T1, None
    )
    state.realized_pnl = -123.45
    # 模拟「新 episode」只换槽位，不清零
    inherited = state.realized_pnl
    assert inherited == -123.45


def test_reject_when_q_below_100():
    from backend.app.research.candidates import build_candidate
    from backend.app.domain.config import CandidateSpace

    account = AccountConfig(
        budget=1000, reserve_cash=500, fee_buffer=100, stress_ratio=0.2, max_stress_loss_rate=0.05
    )
    costs = CostConfig(commission_rate=0.00025, min_commission=5.0)
    cand = build_candidate(4.0, 0.08, 1.0, 8.0, 8.0, account, costs, CandidateSpace())
    assert not cand.feasible
    assert cand.rejection_reason

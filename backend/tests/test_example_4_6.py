"""报告 4.6 假设算例复算。"""
from __future__ import annotations

from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.research.candidates import (
    anchored_ratio_lines,
    build_candidate,
    compute_D,
    pair_net,
)


def test_example_4_6_grid_and_quantity():
    P0 = 4.0
    ATR20 = 0.08
    a = ATR20 / P0
    assert abs(a - 0.02) < 1e-12

    delta = 0.015
    w = 8 * a  # 0.16 —— 在 build 里 width_multiple 是相对 a 的倍数
    # n = round(0.16 / ln(1.015))
    import math

    n = round(0.16 / math.log1p(delta))
    assert n == 11

    lines = anchored_ratio_lines(P0, delta, 11, 11, 0.001)
    assert lines[0] == 3.396
    assert lines[-1] == 4.712
    assert lines[11] == 4.0

    D, D_down = compute_D(lines, 11, 11, P0)
    assert abs(D_down - 40.285) < 1e-3
    assert abs(D - 84.285) < 1e-3

    account = AccountConfig(
        budget=100_000,
        reserve_cash=10_000,
        fee_buffer=500,
        stress_ratio=0.2,
        max_stress_loss_rate=0.2,
    )
    # S = 0.8 * L
    assert abs(0.8 * 3.396 - 2.7168) < 1e-6
    # 报告写 2.717
    S = round(0.8 * 3.396, 3)
    assert S == 2.717

    costs = CostConfig(commission_rate=0.00025, min_commission=5.0, slippage_ticks=0)
    space = CandidateSpace()
    # width_down/up 传入的是倍数（相对 a），build_candidate 内部: n = round(w * a / ln1p(delta))
    # 所以传入 w_down=8 表示 8*a 宽度
    cand = build_candidate(P0, ATR20, k=delta / a, w_down=8.0, w_up=8.0, account=account, costs=costs, space=space)

    assert cand.feasible, cand.rejection_reason
    assert cand.n_down == 11 and cand.n_up == 11
    assert abs(cand.q_budget - 1061.87) < 0.1
    assert abs(cand.q_risk - 795.56) < 0.1
    assert cand.quantity_per_grid == 700
    assert cand.initial_inventory == 7700
    assert abs(cand.lower_buy_notional - 28199.5) < 0.1
    assert abs(cand.stress_loss - 17657.7) < 0.1  # 费用复核后可能略有差异
    assert abs(cand.stress_loss_rate - 0.1766) < 0.01

    nearest = pair_net(3.941, 4.0, 700, costs)
    assert abs(nearest["gross"] - 41.3) < 1e-6
    # 两侧各最低 5 元
    assert nearest["fee_buy"] == 5.0
    assert nearest["fee_sell"] == 5.0
    assert abs(nearest["net"] - 31.3) < 1e-6

"""三情景：保守 / 中性 / 乐观。"""
from __future__ import annotations

from copy import deepcopy

import pandas as pd

from backend.app.backtest.execution import (
    ExecRules,
    heuristic_path,
    run_path_backtest,
)
from backend.app.backtest.metrics import (
    bar_level_ambiguity,
    compute_scenario_metrics,
    path_disagreement_ratio,
)
from backend.app.domain.config import AccountConfig, CostConfig, GridCandidate, ScenarioMetrics
from backend.app.domain.types import AccountState


def run_three_scenarios(
    bars: pd.DataFrame,
    cand: GridCandidate,
    costs: CostConfig,
    account: AccountConfig,
    compute_ambiguity: bool = True,
) -> tuple[dict[str, AccountState], dict[str, ScenarioMetrics], float, dict]:
    lines = cand.lines
    n_down, n_up, q, P0 = cand.n_down, cand.n_up, cand.quantity_per_grid, cand.P0
    eid = cand.episode_id

    touch = ExecRules(touch_fills=True, tick=account.tick_size)
    pierce = ExecRules(touch_fills=False, tick=account.tick_size)

    # 两条完整路径
    s_ohlc = run_path_backtest(
        bars, lines, n_down, n_up, q, P0, costs, account, eid + "_ohlc",
        "O-H-L-C", touch, "path_ohlc",
    )
    s_olhc = run_path_backtest(
        bars, lines, n_down, n_up, q, P0, costs, account, eid + "_olhc",
        "O-L-H-C", touch, "path_olhc",
    )

    # 保守：穿价规则下两条路径取较差
    c_ohlc = run_path_backtest(
        bars, lines, n_down, n_up, q, P0, costs, account, eid + "_c_ohlc",
        "O-H-L-C", pierce, "conservative",
    )
    c_olhc = run_path_backtest(
        bars, lines, n_down, n_up, q, P0, costs, account, eid + "_c_olhc",
        "O-L-H-C", pierce, "conservative",
    )

    # 中性：启发式路径 + 触价
    # 逐 bar 路径不同，需要按日切换——简化为：若整体收涨趋势用 OLHC，否则 OHLC
    # 报告要求：若 C≥O 用 O→L→H→C，否则 O→H→L→C —— 这是逐 bar 的。
    # 实现逐 bar 混合路径回测：
    neutral = run_neutral_heuristic(
        bars, lines, n_down, n_up, q, P0, costs, account, eid, touch
    )

    eq_ohlc = s_ohlc.daily[-1].equity if s_ohlc.daily else account.budget
    eq_olhc = s_olhc.daily[-1].equity if s_olhc.daily else account.budget
    optimistic_state = s_ohlc if eq_ohlc >= eq_olhc else s_olhc
    optimistic_label = "O-H-L-C" if eq_ohlc >= eq_olhc else "O-L-H-C"

    ce1 = c_ohlc.daily[-1].equity if c_ohlc.daily else account.budget
    ce2 = c_olhc.daily[-1].equity if c_olhc.daily else account.budget
    conservative_state = c_ohlc if ce1 <= ce2 else c_olhc
    conservative_label = "O-H-L-C(穿价)" if ce1 <= ce2 else "O-L-H-C(穿价)"

    # 报告 6.3：逐根 K 线、相同盘前状态下比较两条路径（不是两条独立路径的累计日终差异）
    # 产品页（首页榜单 / 详情）不展示歧义占比，可跳过这一步以提速（结果中记为 None）。
    if compute_ambiguity:
        amb_detail = bar_level_ambiguity(bars, cand, costs, account)
        amb = amb_detail["ratio_all"]
    else:
        amb_detail = {}
        amb = None
    legacy_cum_ratio = path_disagreement_ratio(s_ohlc, s_olhc)
    amb_detail["legacy_cumulative_eod_ratio"] = legacy_cum_ratio

    # 双基准
    bh = buy_hold_final(bars, account.budget, account.lot_size)
    static = static_benchmark_final(bars, account.budget, cand.initial_inventory, P0, costs)

    states = {
        "conservative": conservative_state,
        "neutral": neutral,
        "optimistic": optimistic_state,
    }
    metrics = {
        "conservative": compute_scenario_metrics(
            conservative_state, "conservative", conservative_label, bh, static, amb
        ),
        "neutral": compute_scenario_metrics(
            neutral, "neutral", "收盘方向启发式", bh, static, amb
        ),
        "optimistic": compute_scenario_metrics(
            optimistic_state, "optimistic", optimistic_label, bh, static, amb
        ),
    }
    return states, metrics, amb, amb_detail


def run_neutral_heuristic(
    bars, lines, n_down, n_up, q, P0, costs, account, episode_id, rules
) -> AccountState:
    from backend.app.backtest.execution import (
        mark_to_market,
        path_segments,
        process_open_gap,
        process_segment,
        unlock_lots,
        assert_invariants,
    )
    from backend.app.backtest.ledger import initialize_account

    calendar = [d.date() if hasattr(d, "date") else d for d in pd.to_datetime(bars["date"])]
    state = initialize_account(
        account.budget, lines, n_down, n_up, q, P0, costs, episode_id,
        calendar[0], account.settlement, calendar,
        init_price=float(bars.iloc[0]["open"]),  # 初始底仓按窗口首根 K 线开盘价成交
    )
    L, U = lines[0], lines[-1]
    # 用列数组代替 iterrows（结果相同，速度快数倍）
    opens = bars["open"].to_numpy(dtype=float)
    highs = bars["high"].to_numpy(dtype=float)
    lows = bars["low"].to_numpy(dtype=float)
    closes = bars["close"].to_numpy(dtype=float)
    for i in range(len(opens)):
        trading_date = calendar[i]
        bar = {
            "open": float(opens[i]),
            "high": float(highs[i]),
            "low": float(lows[i]),
            "close": float(closes[i]),
        }
        path = heuristic_path(bar)
        unlock_lots(state, trading_date)
        process_open_gap(
            state, bar["open"], lines, n_down, q, costs, trading_date,
            account.settlement, calendar, rules, "neutral", path,
        )
        for a, b in path_segments(bar, path):
            process_segment(
                state, a, b, lines, q, costs, trading_date,
                account.settlement, calendar, rules, "neutral", path, L,
            )
        mark_to_market(state, trading_date, bar["close"], L, U)
        bar_idx = len(state.daily) - 1
        for f in state.fills:
            if f.bar_index is None:
                f.bar_index = bar_idx
        assert_invariants(state)
    return state


def buy_hold_final(bars: pd.DataFrame, budget: float, lot: int) -> float:
    if bars.empty:
        return budget
    p0 = float(bars.iloc[0]["close"])
    q = int(budget // (p0 * lot)) * lot
    if q <= 0:
        return budget
    cash = budget - q * p0
    pt = float(bars.iloc[-1]["close"])
    return cash + q * pt


def static_benchmark_final(
    bars: pd.DataFrame, budget: float, init_qty: int, P0: float, costs: CostConfig
) -> float:
    from backend.app.research.candidates import trade_fee

    if bars.empty:
        return budget
    fee = trade_fee(init_qty * P0, costs, "buy") if init_qty else 0.0
    cash = budget - init_qty * P0 - fee
    pt = float(bars.iloc[-1]["close"])
    return cash + init_qty * pt

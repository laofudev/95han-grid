"""三情景：保守 / 中性 / 乐观。

中性口径：触价规则下 O-H-L-C 与 O-L-H-C 两条日内路径的权益等指标取平均，
不再使用「收盘方向启发式」（永远先走对网格有利的一段）。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Optional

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
from backend.app.domain.types import AccountState, DailyEquity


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

    # 中性：复用上面两条触价完整路径取平均（降偏乐观）；交割明细另用 O-L-H-C
    neutral = average_account_states(s_ohlc, s_olhc)

    def _eq(st: AccountState) -> float:
        return st.daily[-1].equity if st.daily else st.initial_equity

    def _trades(st: AccountState) -> int:
        return len([f for f in st.fills if f.reason != "init"])

    neutral_meta = {
        "grid_cycles_ohlc": s_ohlc.grid_completed_cycles,
        "grid_cycles_olhc": s_olhc.grid_completed_cycles,
        "grid_cycles_min": min(s_ohlc.grid_completed_cycles, s_olhc.grid_completed_cycles),
        "init_lot_sells_avg": (s_ohlc.init_lot_sells + s_olhc.init_lot_sells) / 2.0,
        "method": "dual_path_average",
        "paths": ["O-H-L-C", "O-L-H-C"],
        "display_path": "O-L-H-C",
        "equity_ohlc": round(_eq(s_ohlc), 2),
        "equity_olhc": round(_eq(s_olhc), 2),
        "equity_avg": round(_eq(neutral), 2),
        "trade_count_ohlc": _trades(s_ohlc),
        "trade_count_olhc": _trades(s_olhc),
        "trade_count_avg": (_trades(s_ohlc) + _trades(s_olhc)) / 2.0,
        "completed_cycles_avg": neutral.completed_cycles,
        "note": (
            "中性收益按 O-H-L-C 与 O-L-H-C 双路径平均；"
            "交割单与图上买卖点按 O-L-H-C 单路径展开，"
            "单路径期末权益不必与双路径平均逐笔对平。"
        ),
    }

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
    bh = buy_hold_final(bars, account.budget, account.lot_size, costs)
    # 静态底仓基准：与网格同一份初始底仓（首日开盘按同口径成交）持有到期末
    static = static_benchmark_final(
        bars, account.budget, s_olhc.initial_inventory_qty, P0, costs
    )

    states = {
        "conservative": conservative_state,
        "neutral": neutral,
        "neutral_display": s_olhc,  # 交割单/买卖点用的单路径；不参与情景指标
        "optimistic": optimistic_state,
    }
    metrics = {
        "conservative": compute_scenario_metrics(
            conservative_state, "conservative", conservative_label, bh, static, amb
        ),
        "neutral": compute_scenario_metrics(
            neutral, "neutral", "双路径平均(O-H-L-C与O-L-H-C)", bh, static, amb
        ),
        "optimistic": compute_scenario_metrics(
            optimistic_state, "optimistic", optimistic_label, bh, static, amb
        ),
    }
    amb_detail["neutral_dual_path"] = neutral_meta
    return states, metrics, amb, amb_detail


def average_account_states(a: AccountState, b: AccountState) -> AccountState:
    """逐日权益 / 现金 / 持仓等取算术平均，用于中性口径指标与权益曲线。

    不含成交明细（fills 置空）：交割单需对应一条具体路径，由调用方另取 display_state。
    """
    n = min(len(a.daily), len(b.daily))
    daily: list[DailyEquity] = []
    for i in range(n):
        da, db = a.daily[i], b.daily[i]
        daily.append(
            DailyEquity(
                trading_date=da.trading_date,
                cash=(da.cash + db.cash) / 2.0,
                quantity=int(round((da.quantity + db.quantity) / 2.0)),
                mark_price=da.mark_price,
                equity=(da.equity + db.equity) / 2.0,
                realized_pnl=(da.realized_pnl + db.realized_pnl) / 2.0,
                unrealized_pnl=(da.unrealized_pnl + db.unrealized_pnl) / 2.0,
                fees_cum=(da.fees_cum + db.fees_cum) / 2.0,
                inventory_lots=int(round((da.inventory_lots + db.inventory_lots) / 2.0)),
                out_of_band=bool(da.out_of_band or db.out_of_band),
            )
        )
    from backend.app.product.metrics_ext import idle_stats

    ia, sa = idle_stats(a)
    ib, sb = idle_stats(b)
    return AccountState(
        cash=(a.cash + b.cash) / 2.0,
        lots=[],
        fills=[],
        daily=daily,
        fees_cum=(a.fees_cum + b.fees_cum) / 2.0,
        realized_pnl=(a.realized_pnl + b.realized_pnl) / 2.0,
        completed_cycles=int(round((a.completed_cycles + b.completed_cycles) / 2.0)),
        grid_completed_cycles=int(round((a.grid_completed_cycles + b.grid_completed_cycles) / 2.0)),
        init_lot_sells=int(round((a.init_lot_sells + b.init_lot_sells) / 2.0)),
        days_out_of_band=int(round((a.days_out_of_band + b.days_out_of_band) / 2.0)),
        initial_equity=a.initial_equity,
        initial_inventory_qty=a.initial_inventory_qty,
        initial_cash_after_setup=a.initial_cash_after_setup,
        idle_cash_ratio=(ia + ib) / 2.0,
        max_idle_streak_ratio=(sa + sb) / 2.0,
    )


def run_neutral_dual_path_average(
    bars, lines, n_down, n_up, q, P0, costs, account, episode_id, rules
) -> tuple[AccountState, dict]:
    """中性：O-H-L-C 与 O-L-H-C 两条触价路径的平均状态 + 元数据。

    返回的 AccountState 用于 Alpha / 权益曲线；meta['display_state'] 为 O-L-H-C，
    供交割单与买卖点展示（单路径明细）。
    """
    s_ohlc = run_path_backtest(
        bars, lines, n_down, n_up, q, P0, costs, account, episode_id + "_n_ohlc",
        "O-H-L-C", rules, "neutral",
    )
    s_olhc = run_path_backtest(
        bars, lines, n_down, n_up, q, P0, costs, account, episode_id + "_n_olhc",
        "O-L-H-C", rules, "neutral",
    )
    avg = average_account_states(s_ohlc, s_olhc)
    def _eq(st: AccountState) -> float:
        return st.daily[-1].equity if st.daily else st.initial_equity
    def _trades(st: AccountState) -> int:
        return len([f for f in st.fills if f.reason != "init"])
    meta = {
        "grid_cycles_ohlc": s_ohlc.grid_completed_cycles,
        "grid_cycles_olhc": s_olhc.grid_completed_cycles,
        "grid_cycles_min": min(s_ohlc.grid_completed_cycles, s_olhc.grid_completed_cycles),
        "grid_cycles_avg": (s_ohlc.grid_completed_cycles + s_olhc.grid_completed_cycles) / 2.0,
        "init_lot_sells_avg": (s_ohlc.init_lot_sells + s_olhc.init_lot_sells) / 2.0,
        "method": "dual_path_average",
        "paths": ["O-H-L-C", "O-L-H-C"],
        "display_path": "O-L-H-C",
        "equity_ohlc": round(_eq(s_ohlc), 2),
        "equity_olhc": round(_eq(s_olhc), 2),
        "equity_avg": round(_eq(avg), 2),
        "trade_count_ohlc": _trades(s_ohlc),
        "trade_count_olhc": _trades(s_olhc),
        "trade_count_avg": (_trades(s_ohlc) + _trades(s_olhc)) / 2.0,
        "completed_cycles_avg": avg.completed_cycles,
        "note": (
            "中性收益按 O-H-L-C 与 O-L-H-C 双路径平均；"
            "交割单与图上买卖点按 O-L-H-C 单路径展开，"
            "单路径期末权益不必与双路径平均逐笔对平。"
        ),
        "display_state": s_olhc,
        "state_ohlc": s_ohlc,
        "state_olhc": s_olhc,
    }
    return avg, meta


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


def buy_hold_final(
    bars: pd.DataFrame, budget: float, lot: int, costs: Optional[CostConfig] = None
) -> float:
    """满仓持有基准：首日开盘价尽量满仓买入（与网格初始底仓同一时点），
    costs 给出时按同一套佣金与滑点扣费；持有到期末收盘。"""
    from backend.app.backtest.benchmark import buy_hold_position

    if bars.empty:
        return budget
    o0 = float(bars.iloc[0]["open"]) if "open" in bars.columns else float(bars.iloc[0]["close"])
    q, cash, _px = buy_hold_position(o0, budget, lot, costs)
    if q <= 0:
        return budget
    pt = float(bars.iloc[-1]["close"])
    return cash + q * pt


def static_benchmark_final(
    bars: pd.DataFrame, budget: float, init_qty: int, P0: float, costs: CostConfig
) -> float:
    from backend.app.research.candidates import trade_fee

    if bars.empty:
        return budget
    # 与网格初始底仓同口径：首日开盘价（缺失时退回 P0）+ 滑点，扣买入佣金与会计滑点
    o0 = float(bars.iloc[0]["open"]) if "open" in bars.columns else float(P0)
    px = costs.buy_exec(o0)
    fee = (trade_fee(init_qty * px, costs, "buy") + costs.slip_buy) if init_qty else 0.0
    cash = budget - init_qty * px - fee
    pt = float(bars.iloc[-1]["close"])
    return cash + init_qty * pt

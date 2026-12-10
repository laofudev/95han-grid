"""绩效指标与双基准。"""
from __future__ import annotations

import pandas as pd

from typing import Optional

from backend.app.domain.config import ScenarioMetrics
from backend.app.domain.types import AccountState


def max_drawdown(equities: list[float]) -> float:
    if not equities:
        return 0.0
    peak = equities[0]
    mdd = 0.0
    for v in equities:
        if v > peak:
            peak = v
        if peak > 0:
            dd = 1 - v / peak
            if dd > mdd:
                mdd = dd
    return mdd


def annualized_return(total_return: float, days: int) -> Optional[float]:
    if days <= 0:
        return None
    return (1 + total_return) ** (365.25 / days) - 1


def compute_scenario_metrics(
    state: AccountState,
    name: str,
    path_label: str,
    buy_hold_final: float,
    static_final: float,
    ambiguous_ratio: Optional[float] = None,
) -> ScenarioMetrics:
    if not state.daily:
        return ScenarioMetrics(
            name=name,  # type: ignore
            path_label=path_label,
            final_equity=state.initial_equity,
            total_return=0.0,
            annualized_return=None,
            max_drawdown=0.0,
            total_fees=state.fees_cum,
            completed_cycles=0,
            open_lots=0,
            avg_inventory=0.0,
            max_inventory=0.0,
            days_out_of_band=0,
            ambiguous_bar_ratio=ambiguous_ratio,
            buy_hold_final=buy_hold_final,
            static_final=static_final,
        )
    eqs = [d.equity for d in state.daily]
    final = eqs[-1]
    v0 = state.initial_equity
    tr = final / v0 - 1 if v0 else 0.0
    days = (state.daily[-1].trading_date - state.daily[0].trading_date).days or len(eqs)
    qtys = [d.quantity for d in state.daily]
    return ScenarioMetrics(
        name=name,  # type: ignore
        path_label=path_label,
        final_equity=round(final, 2),
        total_return=round(tr, 6),
        annualized_return=round(annualized_return(tr, days) or 0, 6),
        max_drawdown=round(max_drawdown(eqs), 6),
        total_fees=round(state.fees_cum, 2),
        completed_cycles=state.completed_cycles,
        open_lots=sum(1 for l in state.lots if l.status.value == "holding" and l.qty > 0),
        avg_inventory=round(sum(qtys) / len(qtys), 2),
        max_inventory=float(max(qtys)),
        days_out_of_band=state.days_out_of_band,
        ambiguous_bar_ratio=ambiguous_ratio,
        buy_hold_final=round(buy_hold_final, 2),
        static_final=round(static_final, 2),
    )


def path_disagreement_ratio(a: AccountState, b: AccountState) -> float:
    """比较两路径日终现金与库存是否不同。"""
    n = min(len(a.daily), len(b.daily))
    if n == 0:
        return 0.0
    diff = 0
    for i in range(n):
        da, db = a.daily[i], b.daily[i]
        if abs(da.cash - db.cash) > 1e-4 or da.quantity != db.quantity:
            diff += 1
    return diff / n


def bar_level_ambiguity(
    bars,
    cand,
    costs,
    account,
) -> dict:
    """按报告 6.3 计算「歧义 K 线」：对每根 K 线，从**相同的盘前状态**分别执行
    O→H→L→C 与 O→L→H→C 两条日内路径，比较本根 K 线内的成交序列、日终现金和库存；
    只要不同，该 K 线记为歧义。参考盘前状态沿中性（收盘方向启发式）路径逐日推进。

    注意：不能直接比较两条各自独立推进的全样本路径的日终状态——一旦某天出现差异，
    之后每天的累计状态都会不同，占比会被推高到接近 100%。
    """
    from copy import deepcopy

    from backend.app.backtest.execution import (
        ExecRules,
        bar_dict,
        heuristic_path,
        process_bar,
    )
    from backend.app.backtest.ledger import initialize_account

    lines = cand.lines
    n_down, n_up, q, P0 = cand.n_down, cand.n_up, cand.quantity_per_grid, cand.P0
    calendar = [d.date() if hasattr(d, "date") else d for d in pd.to_datetime(bars["date"])]
    ref = initialize_account(
        account.budget, lines, n_down, n_up, q, P0, costs, cand.episode_id + "_amb",
        calendar[0], account.settlement, calendar,
        init_price=float(bars.iloc[0]["open"]),
    )
    rules = ExecRules(touch_fills=True, tick=account.tick_size)
    bounds = (lines[0], lines[-1])

    def sig(fills):
        return [(f.side, int(f.qty), round(float(f.price), 6)) for f in fills]

    per_bar = []
    amb_count = 0
    event_count = 0
    amb_event_count = 0
    for i, row in bars.iterrows():
        trading_date = calendar[i] if i < len(calendar) else row["date"]
        bar = bar_dict(row)
        a = deepcopy(ref)
        b = deepcopy(ref)
        fa = process_bar(a, bar, "O-H-L-C", lines, n_down, q, costs, trading_date,
                         account.settlement, calendar, rules, "amb", "O-H-L-C", bounds)
        fb = process_bar(b, bar, "O-L-H-C", lines, n_down, q, costs, trading_date,
                         account.settlement, calendar, rules, "amb", "O-L-H-C", bounds)
        da, db = a.daily[-1], b.daily[-1]
        differs = (
            sig(fa) != sig(fb)
            or abs(da.cash - db.cash) > 1e-4
            or da.quantity != db.quantity
        )
        has_event = bool(fa) or bool(fb)
        if differs:
            amb_count += 1
        if has_event:
            event_count += 1
            if differs:
                amb_event_count += 1
        if differs:
            per_bar.append(
                {
                    "date": trading_date.isoformat(),
                    "fills_ohlc": len(fa),
                    "fills_olhc": len(fb),
                    "cash_diff": round(da.cash - db.cash, 2),
                    "qty_diff": int(da.quantity - db.quantity),
                }
            )
        # 参考状态沿中性启发式推进
        hp = heuristic_path(bar)
        process_bar(ref, bar, hp, lines, n_down, q, costs, trading_date,
                    account.settlement, calendar, rules, "amb_ref", hp, bounds)

    n = len(bars)
    per_bar.sort(key=lambda r: -(abs(r["cash_diff"]) + abs(r["qty_diff"]) * float(cand.P0)))
    return {
        "ratio_all": amb_count / n if n else 0.0,
        "ratio_event_days": amb_event_count / event_count if event_count else 0.0,
        "ambiguous_bars": amb_count,
        "event_days": event_count,
        "ambiguous_event_days": amb_event_count,
        "total_bars": n,
        "top_dates": per_bar[:10],
        "definition": (
            "对每根日线，从相同的盘前状态（沿中性路径推进）分别执行 O→H→L→C 与 O→L→H→C，"
            "若本根 K 线内成交序列、日终现金或库存不同，则记为歧义 K 线。"
        ),
    }

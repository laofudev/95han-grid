"""日线路径成交：跳空、多格穿越、触价/穿价。"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from typing import Callable, Iterable, Literal, Optional

import pandas as pd

from backend.app.backtest.ledger import (
    assert_invariants,
    initialize_account,
    mark_to_market,
    try_buy,
    try_sell,
)
from backend.app.domain.config import AccountConfig, CostConfig, SettlementRule
from backend.app.domain.types import AccountState, LotStatus


PathName = Literal["O-H-L-C", "O-L-H-C"]


def path_segments(bar: dict, path: PathName) -> list[tuple[float, float]]:
    o, h, l, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
    if path == "O-H-L-C":
        return [(o, h), (h, l), (l, c)]
    return [(o, l), (l, h), (h, c)]


def heuristic_path(bar: dict) -> PathName:
    if float(bar["close"]) >= float(bar["open"]):
        return "O-L-H-C"
    return "O-H-L-C"


def crossed_lines(a: float, b: float, lines: list[float]) -> list[float]:
    """从 a 到 b 方向穿越的格线（不含起点，含终点触及）。"""
    if abs(a - b) < 1e-12:
        return []
    lo, hi = min(a, b), max(a, b)
    hit = [g for g in lines if lo <= g <= hi]
    if a > b:
        # 向下：从高到低
        hit = sorted([g for g in hit if g < a or abs(g - a) < 1e-12], reverse=True)
        # 起点恰好在格线上不重复触发买入（已在该位）
        hit = [g for g in hit if g < a - 1e-12]
    else:
        hit = sorted([g for g in hit if g > a + 1e-12])
    return hit


@dataclass
class ExecRules:
    touch_fills: bool = True  # False = 需穿价一个 tick
    tick: float = 0.001
    extra_miss_prob: float = 0.0  # 保守漏单（本版默认 0，由穿价规则体现）


def price_allows_buy(limit: float, path_low: float, rules: ExecRules) -> bool:
    if rules.touch_fills:
        return path_low <= limit + 1e-12
    return path_low <= limit - rules.tick + 1e-12


def price_allows_sell(limit: float, path_high: float, rules: ExecRules) -> bool:
    if rules.touch_fills:
        return path_high >= limit - 1e-12
    return path_high >= limit + rules.tick - 1e-12


def fill_price_buy(limit: float, open_price: float, is_gap: bool) -> float:
    # 限价买单：跳空时按更优开盘价；否则按限价
    if is_gap and open_price < limit:
        return open_price
    return limit


def fill_price_sell(limit: float, open_price: float, is_gap: bool) -> float:
    if is_gap and open_price > limit:
        return open_price
    return limit


def process_open_gap(
    state: AccountState,
    open_price: float,
    lines: list[float],
    n_down: int,
    q: int,
    costs: CostConfig,
    trading_date: date,
    settlement: SettlementRule,
    calendar: list[date] | None,
    rules: ExecRules,
    scenario: str,
    path_tag: str,
) -> None:
    # 开盘相对昨收的跳空在日线模型中：用 open 与各限价比较
    # 买单：open < limit 可按 open 成交
    for lot in state.lots:
        if lot.status == LotStatus.WAITING_BUY:
            limit = lines[lot.grid_index]
            if open_price < limit - 1e-12:
                px = fill_price_buy(limit, open_price, True)
                try_buy(
                    state, lot, px, q, costs, trading_date, settlement, calendar,
                    scenario, path_tag, "gap",
                )
    for lot in state.lots:
        if lot.status == LotStatus.HOLDING and lot.target_sell is not None:
            limit = lot.target_sell
            if open_price > limit + 1e-12:
                if lot.eligible_time and lot.eligible_time <= trading_date:
                    px = fill_price_sell(limit, open_price, True)
                    try_sell(state, lot, px, costs, trading_date, scenario, path_tag, "gap")


def process_segment(
    state: AccountState,
    a: float,
    b: float,
    lines: list[float],
    q: int,
    costs: CostConfig,
    trading_date: date,
    settlement: SettlementRule,
    calendar: list[date] | None,
    rules: ExecRules,
    scenario: str,
    path_tag: str,
    L: float,
) -> None:
    crossed = crossed_lines(a, b, lines)
    downward = a > b
    for line in crossed:
        if downward:
            # 只处理该买入线对应的等待槽；下破下轨不新增网格外买单
            if line < L - 1e-12:
                continue
            for lot in state.lots:
                if lot.status == LotStatus.WAITING_BUY and abs(lines[lot.grid_index] - line) < 1e-9:
                    # 段内最低价为 min(a,b)=b
                    if price_allows_buy(line, min(a, b), rules):
                        px = line  # 限价成交，不差于限价
                        try_buy(
                            state, lot, px, q, costs, trading_date, settlement, calendar,
                            scenario, path_tag, "path",
                        )
                    break
        else:
            for lot in state.lots:
                if (
                    lot.status == LotStatus.HOLDING
                    and lot.target_sell is not None
                    and abs(lot.target_sell - line) < 1e-9
                ):
                    if price_allows_sell(line, max(a, b), rules):
                        try_sell(
                            state, lot, line, costs, trading_date, scenario, path_tag, "path",
                        )


def unlock_lots(state: AccountState, trading_date: date) -> None:
    # eligible_time 已在买入时设定；此处仅作显式步骤
    return


def run_path_backtest(
    bars: pd.DataFrame,
    lines: list[float],
    n_down: int,
    n_up: int,
    q: int,
    P0: float,
    costs: CostConfig,
    account_cfg: AccountConfig,
    episode_id: str,
    path: PathName,
    rules: ExecRules,
    scenario: str,
) -> AccountState:
    calendar = [d.date() if hasattr(d, "date") else d for d in pd.to_datetime(bars["date"])]
    init_date = calendar[0]
    state = initialize_account(
        account_cfg.budget,
        lines,
        n_down,
        n_up,
        q,
        P0,
        costs,
        episode_id,
        init_date,
        account_cfg.settlement,
        calendar,
        init_price=float(bars.iloc[0]["open"]),  # 初始底仓按窗口首根 K 线开盘价成交
    )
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
        process_bar(
            state, bar, path, lines, n_down, q, costs, trading_date,
            account_cfg.settlement, calendar, rules, scenario, path,
        )
    return state


def bar_dict(row) -> dict:
    return {
        "open": float(row["open"]),
        "high": float(row["high"]),
        "low": float(row["low"]),
        "close": float(row["close"]),
    }


def process_bar(
    state: AccountState,
    bar: dict,
    path,
    lines: list[float],
    n_down: int,
    q: int,
    costs: CostConfig,
    trading_date: date,
    settlement: SettlementRule,
    calendar: list[date] | None,
    rules: ExecRules,
    scenario: str,
    path_tag: str,
    bounds: tuple[float, float] | None = None,
) -> list:
    """处理一根日线：解锁 → 开盘跳空 → 按路径逐段穿越 → 收盘估值。返回本根 K 线新增的成交。"""
    L, U = bounds if bounds is not None else (lines[0], lines[-1])
    n_before = len(state.fills)
    unlock_lots(state, trading_date)
    process_open_gap(
        state, bar["open"], lines, n_down, q, costs, trading_date,
        settlement, calendar, rules, scenario, path_tag,
    )
    for a, b in path_segments(bar, path):
        process_segment(
            state, a, b, lines, q, costs, trading_date,
            settlement, calendar, rules, scenario, path_tag, L,
        )
    mark_to_market(state, trading_date, bar["close"], L, U)
    bar_idx = len(state.daily) - 1
    for f in state.fills[n_before:]:
        if f.bar_index is None:
            f.bar_index = bar_idx
    assert_invariants(state)
    return state.fills[n_before:]

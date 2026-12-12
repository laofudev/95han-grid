"""槽位账本：现金、批次、费用、总权益；不在重建时清零历史盈亏。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional
from uuid import uuid4

from backend.app.domain.config import AccountConfig, CostConfig, SettlementRule
from backend.app.domain.types import (
    AccountState,
    DailyEquity,
    Fill,
    Lot,
    LotStatus,
)
from backend.app.research.candidates import trade_fee


def next_trading_day(d: date, calendar: list[date] | None = None) -> date:
    if calendar:
        for x in calendar:
            if x > d:
                return x
        return d + timedelta(days=1)
    # 简化：跳过周末
    x = d + timedelta(days=1)
    while x.weekday() >= 5:
        x += timedelta(days=1)
    return x


def initialize_account(
    budget: float,
    lines: list[float],
    n_down: int,
    n_up: int,
    q: int,
    P0: float,
    costs: CostConfig,
    episode_id: str,
    init_date: date,
    settlement: SettlementRule,
    calendar: list[date] | None = None,
    init_price: Optional[float] = None,
) -> AccountState:
    """建立网格槽位与初始底仓。

    P0 只是网格线锚点（产品口径 = 回测窗价格波动中枢）。
    init_price 是初始底仓的实际成交价 = 回测窗第一根 K 线的开盘价；缺省时退回 P0（旧研究口径里
    锚点本身就是首日开盘）。

    槽位按「窗口开始时的开盘价」分配（网格常识：开盘价上方的格线挂卖单、需要底仓；
    开盘价下方的格线挂买单、留现金）：
      槽位 j（买入线 lines[j]，卖出目标 lines[j+1]）在 lines[j+1] > 开盘价 时为已持有底仓，
      否则为等待买入。开盘价等于锚点时，等价于旧规则「锚点上方的卖出线各配一份底仓」。
      开盘已经越过的上方卖出线对应的槽位不再预先买入——否则会在开盘按同一价格卖出，白付两次费用。
    """
    cash = budget
    lots: list[Lot] = []
    fills: list[Fill] = []
    fees = 0.0

    start_px = float(P0) if init_price is None else float(init_price)
    # 实际成交价计入滑点（买入上浮）；槽位划分仍按开盘价本身
    exec_px = costs.buy_exec(start_px)
    # 初始底仓的可卖日：T+1 下首日买入的底仓次一交易日才能卖；T+0 当日可卖
    if settlement == SettlementRule.T0:
        init_eligible = init_date
    else:
        init_eligible = next_trading_day(init_date, calendar)
    n_slots = n_down + n_up
    held_slots = 0
    for j in range(n_slots):
        target = lines[j + 1]
        if target > start_px + 1e-12:
            held_slots += 1
            lots.append(
                Lot(
                    lot_id=Lot.new_id(),
                    episode_id=episode_id,
                    grid_index=j,
                    qty=q,
                    buy_time=init_date,
                    eligible_time=init_eligible,
                    buy_price=exec_px,
                    target_sell=target,
                    status=LotStatus.HOLDING,
                    from_init=True,
                )
            )
        else:
            lots.append(
                Lot(
                    lot_id=Lot.new_id(),
                    episode_id=episode_id,
                    grid_index=j,
                    qty=0,
                    buy_time=None,
                    eligible_time=None,
                    buy_price=None,
                    target_sell=target,
                    status=LotStatus.WAITING_BUY,
                )
            )

    init_qty = held_slots * q
    init_notional = init_qty * exec_px
    init_fee = trade_fee(init_notional, costs, "buy") if init_qty > 0 else 0.0
    cash -= init_notional + init_fee
    fees += init_fee
    if init_qty > 0:
        fills.append(
            Fill(
                fill_id=uuid4().hex[:12],
                lot_id="init",
                episode_id=episode_id,
                side="buy",
                qty=init_qty,
                price=exec_px,
                fee=init_fee,
                slip_cost=costs.slip_buy,
                trading_date=init_date,
                reason="init",
                scenario="",
                path_tag="",
            )
        )
        cash -= costs.slip_buy
        fees += costs.slip_buy

    if cash < -1e-6 and init_qty > 0:
        # 开盘价远低于锚点、底仓槽位变多时可能超出预算：从目标卖价最低（最接近开盘价）的
        # 底仓槽位开始整槽放弃，保证现金不为负且每槽仍是整份 q。
        held = sorted(
            [l for l in lots if l.status == LotStatus.HOLDING and l.qty > 0],
            key=lambda l: l.target_sell,
        )
        for l in held:
            if cash >= -1e-6:
                break
            init_qty -= l.qty
            l.qty = 0
            l.status = LotStatus.WAITING_BUY
            l.buy_price = None
            l.buy_time = None
            l.eligible_time = None
            l.from_init = False
            init_notional = init_qty * exec_px
            init_fee = trade_fee(init_notional, costs, "buy") if init_qty > 0 else 0.0
            slip = costs.slip_buy if init_qty > 0 else 0.0
            cash = budget - init_notional - init_fee - slip
            fees = init_fee + slip
        for f in fills:
            if f.reason == "init":
                f.qty = init_qty
                f.fee = init_fee
        fills = [f for f in fills if not (f.reason == "init" and f.qty <= 0)]
    if cash < -1e-6:
        raise ValueError(f"初始化后现金为负: {cash}")

    state = AccountState(
        cash=cash,
        lots=lots,
        fills=fills,
        fees_cum=fees,
        initial_equity=budget,
        initial_inventory_qty=init_qty,
        initial_cash_after_setup=cash,
    )
    return state


def try_buy(
    state: AccountState,
    lot: Lot,
    price: float,
    q: int,
    costs: CostConfig,
    trading_date: date,
    settlement: SettlementRule,
    calendar: list[date] | None,
    scenario: str,
    path_tag: str,
    reason: str,
) -> bool:
    if lot.status != LotStatus.WAITING_BUY:
        return False
    price = costs.buy_exec(price)  # 计入滑点后的实际成交价
    notional = q * price
    fee = trade_fee(notional, costs, "buy")
    slip = costs.slip_buy
    total = notional + fee + slip
    if state.cash + 1e-9 < total:
        return False
    state.cash -= total
    state.fees_cum += fee + slip
    lot.qty = q
    lot.buy_time = trading_date
    lot.buy_price = price
    lot.from_init = False
    if settlement == SettlementRule.T0:
        lot.eligible_time = trading_date
    else:
        lot.eligible_time = next_trading_day(trading_date, calendar)
    lot.status = LotStatus.HOLDING
    state.fills.append(
        Fill(
            fill_id=uuid4().hex[:12],
            lot_id=lot.lot_id,
            episode_id=lot.episode_id,
            side="buy",
            qty=q,
            price=price,
            fee=fee,
            slip_cost=slip,
            trading_date=trading_date,
            reason=reason,
            scenario=scenario,
            path_tag=path_tag,
        )
    )
    return True


def try_sell(
    state: AccountState,
    lot: Lot,
    price: float,
    costs: CostConfig,
    trading_date: date,
    scenario: str,
    path_tag: str,
    reason: str,
) -> bool:
    if lot.status not in (LotStatus.HOLDING, LotStatus.LEGACY):
        return False
    if lot.eligible_time is None or lot.eligible_time > trading_date:
        return False
    if lot.target_sell is None:
        return False
    q = lot.qty
    price = costs.sell_exec(price)  # 计入滑点后的实际成交价
    notional = q * price
    fee = trade_fee(notional, costs, "sell")
    slip = costs.slip_sell
    state.cash += notional - fee - slip
    state.fees_cum += fee + slip
    buy_price = lot.buy_price or 0.0
    pnl = q * (price - buy_price) - fee - slip - (0.0)  # 买入费已在买入时计入现金
    # 已实现：价差净额（买入费已付，此处再扣卖出费与滑点）；为展示把买入费也计入循环
    # 报告口径：net = gross - Fb - Fs - Ib - Is；买入费已在 fees_cum
    state.realized_pnl += q * (price - buy_price) - fee - slip
    lot.realized_pnl += q * (price - buy_price) - fee - slip
    lot.fees_paid += fee + slip
    state.completed_cycles += 1
    if lot.from_init:
        state.init_lot_sells += 1
    else:
        state.grid_completed_cycles += 1
    state.fills.append(
        Fill(
            fill_id=uuid4().hex[:12],
            lot_id=lot.lot_id,
            episode_id=lot.episode_id,
            side="sell",
            qty=q,
            price=price,
            fee=fee,
            slip_cost=slip,
            trading_date=trading_date,
            reason=reason,
            scenario=scenario,
            path_tag=path_tag,
        )
    )
    # 卖出后：普通网格槽重新等待回补；legacy 关闭
    was_legacy = lot.status == LotStatus.LEGACY or reason == "legacy"
    lot.qty = 0
    lot.buy_time = None
    lot.eligible_time = None
    lot.buy_price = None
    lot.from_init = False
    lot.status = LotStatus.CLOSED if was_legacy else LotStatus.WAITING_BUY
    return True


def mark_to_market(
    state: AccountState,
    trading_date: date,
    price: float,
    L: float,
    U: float,
) -> DailyEquity:
    qty = state.total_qty()
    eq = state.cash + qty * price
    cost_basis = sum(
        (l.buy_price or 0) * l.qty
        for l in state.lots
        if l.status in (LotStatus.HOLDING, LotStatus.LEGACY)
    )
    unreal = qty * price - cost_basis
    oob = price < L or price > U
    if oob:
        state.days_out_of_band += 1
    row = DailyEquity(
        trading_date=trading_date,
        cash=state.cash,
        quantity=qty,
        mark_price=price,
        equity=eq,
        realized_pnl=state.realized_pnl,
        unrealized_pnl=unreal,
        fees_cum=state.fees_cum,
        inventory_lots=sum(1 for l in state.lots if l.status == LotStatus.HOLDING and l.qty > 0),
        out_of_band=oob,
    )
    state.daily.append(row)
    return row


def assert_invariants(state: AccountState, eps: float = 1e-6) -> None:
    assert state.cash >= -eps, f"现金为负: {state.cash}"
    assert state.total_qty() >= -eps
    for lot in state.lots:
        if lot.status == LotStatus.HOLDING:
            assert lot.qty > 0
            assert lot.buy_price is not None
            assert lot.eligible_time is not None
        if lot.status == LotStatus.WAITING_BUY:
            assert lot.qty == 0

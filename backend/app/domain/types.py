"""纯领域类型：槽位、成交、日权益。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Optional
from uuid import uuid4


TICK = Decimal("0.001")
MONEY_Q = Decimal("0.01")


def d(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def round_tick(price, tick: float = 0.001) -> float:
    t = d(tick)
    p = d(price)
    return float((p / t).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * t)


def floor_lot(q: float | int, lot: int = 100) -> int:
    q = int(q) if isinstance(q, float) and q == int(q) else int(q)
    return (int(q) // lot) * lot


class LotStatus(str, Enum):
    WAITING_BUY = "waiting_buy"
    HOLDING = "holding"
    CLOSED = "closed"
    LEGACY = "legacy"


@dataclass
class Lot:
    lot_id: str
    episode_id: str
    grid_index: int  # 买入格线索引；上方底仓用目标卖出格 -1 的买入索引概念
    qty: int
    buy_time: Optional[date]
    eligible_time: Optional[date]
    buy_price: Optional[float]
    target_sell: Optional[float]
    status: LotStatus
    realized_pnl: float = 0.0
    fees_paid: float = 0.0
    # True = 这份持仓是回测首日建的初始底仓（卖出它不算「网格买入 → 卖出」闭环）
    from_init: bool = False

    @staticmethod
    def new_id() -> str:
        return uuid4().hex[:12]


@dataclass
class Fill:
    fill_id: str
    lot_id: str
    episode_id: str
    side: str  # buy / sell
    qty: int
    price: float
    fee: float
    slip_cost: float
    trading_date: date
    reason: str  # gap / path / init
    scenario: str
    path_tag: str
    # 成交所在 K 线序号（与 AccountState.daily 对齐）；分时同一交易日多根 K 线时用于定位时刻
    bar_index: Optional[int] = None


@dataclass
class DailyEquity:
    trading_date: date
    cash: float
    quantity: int
    mark_price: float
    equity: float
    realized_pnl: float
    unrealized_pnl: float
    fees_cum: float
    inventory_lots: int
    out_of_band: bool


@dataclass
class AccountState:
    cash: float
    lots: list[Lot] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    daily: list[DailyEquity] = field(default_factory=list)
    fees_cum: float = 0.0
    realized_pnl: float = 0.0
    completed_cycles: int = 0  # 全部卖出次数（含卖出初始底仓），兼容旧字段
    grid_completed_cycles: int = 0  # 真正的网格闭环：网格买入 → 后续卖出
    init_lot_sells: int = 0  # 卖出初始底仓的次数（不算网格闭环）
    days_out_of_band: int = 0
    initial_equity: float = 0.0
    initial_inventory_qty: int = 0
    initial_cash_after_setup: float = 0.0
    # 双路径平均时由 average_account_states 写入（两条路径各自的空仓占比取平均）；单路径为 None，现算
    idle_cash_ratio: Optional[float] = None
    max_idle_streak_ratio: Optional[float] = None

    def total_qty(self) -> int:
        return sum(l.qty for l in self.lots if l.status in (LotStatus.HOLDING, LotStatus.LEGACY))

    def equity(self, price: float) -> float:
        return self.cash + self.total_qty() * price

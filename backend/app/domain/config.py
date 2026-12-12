"""研究配置 schema：无隐含默认的关键字段；可选字段有明确文档。"""
from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class SettlementRule(str, Enum):
    T1 = "T+1"
    T0 = "T+0"


class PriceBasis(str, Enum):
    FORWARD_ADJUSTED = "forward_adjusted"
    UNADJUSTED = "unadjusted"


class AccountingMode(str, Enum):
    RESEARCH_ESTIMATE = "research_estimate"
    STRICT_LEDGER = "strict_ledger"


class CostConfig(BaseModel):
    """费用与滑点压力（会计压力成本，不改变限价成交价）。"""

    commission_rate: float = Field(..., ge=0, description="比例佣金，如 0.00025")
    min_commission: float = Field(..., ge=0, description="最低佣金（元）")
    other_fee_buy: float = Field(0.0, ge=0, description="买入侧其他费用")
    other_fee_sell: float = Field(0.0, ge=0, description="卖出侧其他费用")
    slip_buy: float = Field(0.0, ge=0, description="买入会计滑点（元/笔）")
    slip_sell: float = Field(0.0, ge=0, description="卖出会计滑点（元/笔）")
    net_margin_lambda: float = Field(
        0.0, ge=0, description="净循环收益相对费用的安全边际 λ"
    )
    # 成交价滑点：每笔按最小报价单位计（买入价上浮、卖出价下浮），默认 1 跳 × 0.001 元
    slippage_ticks: int = Field(1, ge=0, description="每笔成交价滑点跳数（买入上浮 / 卖出下浮）")
    tick_size: float = Field(0.001, gt=0, description="最小报价单位（元），ETF 默认 0.001")

    @property
    def slip_per_share(self) -> float:
        return float(self.slippage_ticks) * float(self.tick_size)

    def buy_exec(self, price: float) -> float:
        """限价/开盘价 → 计入滑点后的实际买入成交价。"""
        return round(float(price) + self.slip_per_share, 6)

    def sell_exec(self, price: float) -> float:
        """限价/开盘价 → 计入滑点后的实际卖出成交价。"""
        return round(max(float(price) - self.slip_per_share, 0.0), 6)


class AccountConfig(BaseModel):
    budget: float = Field(..., gt=0, description="总预算 B（元）")
    reserve_cash: float = Field(..., ge=0, description="预留现金 C_res")
    fee_buffer: float = Field(..., ge=0, description="初始/下方买入费用缓冲 F_buf")
    stress_ratio: float = Field(
        0.2, gt=0, lt=1, description="压力价相对下轨比例，S=L×(1-s)；也可用 stress_price"
    )
    stress_price: Optional[float] = Field(
        None, gt=0, description="绝对压力价 S；若给出则覆盖 stress_ratio"
    )
    max_stress_loss_rate: float = Field(
        0.2, gt=0, le=1, description="最大压力损失率 d_max"
    )
    settlement: SettlementRule = SettlementRule.T1
    lot_size: int = Field(100, ge=1, description="最小交易单位（份）")
    tick_size: float = Field(0.001, gt=0, description="最小价格变动")


class CandidateSpace(BaseModel):
    atr_window: int = Field(20, ge=2)
    k_values: list[float] = Field(default_factory=lambda: [0.5, 0.75, 1.0, 1.5, 2.0])
    width_multiples: list[float] = Field(default_factory=lambda: [4.0, 6.0, 8.0, 12.0])
    max_grids: int = Field(60, ge=2, description="最大区间数上限")
    asymmetric: bool = Field(False, description="是否允许上下宽度不对称")


class DataRequest(BaseModel):
    thscode: str = Field(..., min_length=1, description="ETF 代码，如 510300.SH")
    start: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    use_synthetic: bool = Field(
        False, description="无 Key 时强制使用内置示例数据"
    )
    price_basis: PriceBasis = PriceBasis.FORWARD_ADJUSTED


class ResearchConfig(BaseModel):
    """一次研究的完整配置。"""

    schema_version: Literal["1.0"] = "1.0"
    data: DataRequest
    account: AccountConfig
    costs: CostConfig
    candidates: CandidateSpace = Field(default_factory=CandidateSpace)
    accounting_mode: AccountingMode = AccountingMode.RESEARCH_ESTIMATE
    # 手动覆盖：若提供 lines 与 quantity，则跳过候选搜索，直接回测该方案
    manual_lines: Optional[list[float]] = None
    manual_quantity: Optional[int] = None
    # 报告 4.6 复算专用：固定 ATR 与 δ、宽度
    fixed_atr: Optional[float] = None
    fixed_delta: Optional[float] = None
    fixed_width_multiple: Optional[float] = None
    seed: int = 42

    @model_validator(mode="after")
    def check_dates(self) -> "ResearchConfig":
        if self.data.end < self.data.start:
            raise ValueError("end 不得早于 start")
        return self


class GridCandidate(BaseModel):
    episode_id: str
    grid_type: Literal["geometric_equal_quantity"] = "geometric_equal_quantity"
    P0: float
    atr20: float
    atr_pct: float
    k: float
    width_down: float
    width_up: float
    delta: float
    n_down: int
    n_up: int
    lines: list[float]
    quantity_per_grid: int
    initial_inventory: int
    lower_buy_notional: float
    D: float
    q_budget: float
    q_risk: float
    stress_price: float
    stress_loss: float
    stress_loss_rate: float
    narrowest_pair: dict
    rejection_reason: Optional[str] = None
    feasible: bool = True


class ScenarioMetrics(BaseModel):
    name: Literal["conservative", "neutral", "optimistic"]
    path_label: str
    final_equity: float
    total_return: float
    annualized_return: Optional[float]
    max_drawdown: float
    total_fees: float
    completed_cycles: int
    open_lots: int
    avg_inventory: float
    max_inventory: float
    days_out_of_band: int
    ambiguous_bar_ratio: Optional[float] = None
    buy_hold_final: float
    static_final: float


class ResearchResultSummary(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    research_id: str
    created_at: str
    code_version: str
    data_source: Literal["fuyao", "synthetic"]
    is_synthetic: bool
    data: dict
    accounting_mode: str
    selected_parameters: Optional[dict]
    validation: dict
    scenarios: dict
    warnings: list[str]
    artifact_hashes: dict
    rejected_candidates: list[dict] = Field(default_factory=list)
    candidate_count: int = 0
    feasible_count: int = 0

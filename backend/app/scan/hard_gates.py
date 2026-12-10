"""硬门槛预检（研究报告 5.1 / 5.4）：不满足即标记不适合按当前规模研究。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd

from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.research.candidates import generate_candidates, select_robust_candidate
from backend.app.research.indicators import atr_at_end


@dataclass
class HardGateResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def _median_amount(df: pd.DataFrame) -> float:
    if "amount" not in df.columns or df.empty:
        return float("nan")
    s = pd.to_numeric(df["amount"], errors="coerce").dropna()
    s = s[s > 0]
    if s.empty:
        return 0.0
    return float(s.median())


def _gap_stats(df: pd.DataFrame) -> dict[str, Any]:
    if len(df) < 2:
        return {"max_gap_calendar_days": 0, "gap_count_gt_10": 0}
    dates = pd.to_datetime(df["date"]).sort_values()
    deltas = dates.diff().dt.days.dropna()
    # 交易日之间周末约 3 天；>10 视为异常缺口
    big = deltas[deltas > 10]
    return {
        "max_gap_calendar_days": int(deltas.max()) if len(deltas) else 0,
        "gap_count_gt_10": int(len(big)),
    }


def check_hard_gates(
    df: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
    *,
    min_trading_days: int = 250,
    min_median_amount: float = 5_000_000.0,
    max_order_to_amount_ratio: float = 0.05,
    min_price: float = 0.2,
    asof_index: Optional[int] = None,
) -> HardGateResult:
    """只用 asof_index（含）及之前的数据；默认用全部已给数据（调用方应截断到扫描日）。"""
    reasons: list[str] = []
    details: dict[str, Any] = {}
    if df is None or df.empty:
        return HardGateResult(False, ["无历史日线"], {})

    work = df.reset_index(drop=True)
    if asof_index is not None:
        work = work.iloc[: asof_index + 1].copy()

    n = len(work)
    details["trading_days"] = n
    if n < min_trading_days:
        reasons.append(f"有效交易日 {n} < 最低要求 {min_trading_days}")

    gaps = _gap_stats(work)
    details.update(gaps)
    if gaps["gap_count_gt_10"] > 3:
        reasons.append(f"数据缺口偏多（日历间隔>10天的段数 {gaps['gap_count_gt_10']}）")

    med_amt = _median_amount(work)
    details["median_amount"] = None if med_amt != med_amt else round(med_amt, 2)
    if med_amt != med_amt or med_amt < min_median_amount:
        reasons.append(
            f"成交额中位数不足（{med_amt if med_amt == med_amt else '缺失'} < {min_median_amount:.0f}）"
        )

    last = work.iloc[-1]
    P0 = float(last["close"])
    details["anchor_price"] = P0
    details["anchor_date"] = str(pd.Timestamp(last["date"]).date())
    details["anchor_field"] = "close"
    if P0 < min_price:
        reasons.append(f"最新价 {P0} 过低，最小价位取整易失真")

    # ATR / 候选：只用最后一根之前的历史算 ATR 尺度；锚点用最新收盘（当日已可见）
    if n < space.atr_window + 2:
        reasons.append(f"历史不足以计算 ATR{space.atr_window}")
        return HardGateResult(False, reasons, details)

    hist = work.iloc[:-1]
    try:
        atr = atr_at_end(hist, space.atr_window)
    except ValueError as e:
        reasons.append(str(e))
        return HardGateResult(False, reasons, details)

    cands = generate_candidates(hist, P0, account, costs, space, fixed_atr=atr)
    feasible = [c for c in cands if c.feasible]
    details["candidate_count"] = len(cands)
    details["feasible_count"] = len(feasible)
    if not feasible:
        # 汇总主要淘汰原因
        dist: dict[str, int] = {}
        for c in cands:
            r = c.rejection_reason or "未知"
            dist[r] = dist.get(r, 0) + 1
        top = sorted(dist.items(), key=lambda x: -x[1])[:2]
        tip = "；".join(f"{k}×{v}" for k, v in top) if top else "无可行候选"
        reasons.append(f"当前约束下无可行网格（{tip}）")
        details["rejection_distribution"] = dist
        return HardGateResult(False, reasons, details)

    sel = select_robust_candidate(cands)
    assert sel is not None
    details["probe_delta"] = round(sel.delta, 6)
    details["probe_quantity"] = sel.quantity_per_grid
    details["probe_stress_loss_rate"] = round(sel.stress_loss_rate, 6)
    order_notional = sel.quantity_per_grid * P0
    details["order_notional"] = round(order_notional, 2)
    if med_amt == med_amt and med_amt > 0:
        ratio = order_notional / med_amt
        details["order_to_median_amount"] = round(ratio, 6)
        if ratio > max_order_to_amount_ratio:
            reasons.append(
                f"每格订单金额约占近期成交额中位数的 {ratio:.2%}，超过上限 {max_order_to_amount_ratio:.0%}"
            )

    # 最窄格净收益（可行候选已保证，再写入明细）
    if sel.narrowest_pair:
        details["narrowest_net"] = sel.narrowest_pair.get("net")

    return HardGateResult(passed=len(reasons) == 0, reasons=reasons, details=details)

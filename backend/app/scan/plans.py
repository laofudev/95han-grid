"""当前网格方案：以最近可见价格为锚点，给出密集/适中/宽松候选。"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, GridCandidate
from backend.app.research.candidates import generate_candidates, select_robust_candidate
from backend.app.research.indicators import atr_at_end


PLAN_LABELS = {
    "dense": "密集",
    "medium": "适中",
    "wide": "宽松",
}


def _pack(c: GridCandidate, label_key: str, anchor_date: str, atr: float) -> dict[str, Any]:
    return {
        "label": PLAN_LABELS[label_key],
        "label_key": label_key,
        "framing": "当前约束下的稳健候选",
        "anchor_price": c.P0,
        "anchor_date": anchor_date,
        "anchor_field": "close",
        "anchor_note": f"锚点取最近交易日 {anchor_date} 的收盘价（当日结束后可见；用于下一交易日开网研究，不是盘中实时报价）。",
        "atr": atr,
        "atr_pct": c.atr_pct,
        "k": c.k,
        "delta": c.delta,
        "width_down": c.width_down,
        "width_up": c.width_up,
        "n_down": c.n_down,
        "n_up": c.n_up,
        "lines": c.lines,
        "lower": c.lines[0] if c.lines else None,
        "upper": c.lines[-1] if c.lines else None,
        "quantity_per_grid": c.quantity_per_grid,
        "initial_inventory": c.initial_inventory,
        "lower_buy_notional": c.lower_buy_notional,
        "reserve_cash_config": None,  # 由调用方填入账户配置
        "stress_price": c.stress_price,
        "stress_loss": c.stress_loss,
        "stress_loss_rate": c.stress_loss_rate,
        "narrowest_pair": c.narrowest_pair,
        "feasible": c.feasible,
        "rejection_reason": c.rejection_reason,
    }


def build_current_plans(
    df: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
    *,
    asof_index: Optional[int] = None,
) -> dict[str, Any]:
    work = df.reset_index(drop=True)
    if asof_index is not None:
        work = work.iloc[: asof_index + 1].copy()
    if len(work) < space.atr_window + 2:
        return {"ok": False, "reason": "历史不足，无法生成当前网格方案", "plans": []}

    last = work.iloc[-1]
    P0 = float(last["close"])
    anchor_date = str(pd.Timestamp(last["date"]).date())
    hist = work.iloc[:-1]
    try:
        atr = atr_at_end(hist, space.atr_window)
    except ValueError as e:
        return {"ok": False, "reason": str(e), "plans": []}

    cands = [c for c in generate_candidates(hist, P0, account, costs, space, fixed_atr=atr) if c.feasible]
    if not cands:
        return {
            "ok": False,
            "reason": "当前约束下无可行网格方案",
            "anchor_price": P0,
            "anchor_date": anchor_date,
            "plans": [],
        }

    # 按间距排序：密集 / 适中 / 宽松
    by_delta = sorted(cands, key=lambda c: c.delta)
    dense = by_delta[0]
    wide = by_delta[-1]
    medium = select_robust_candidate(cands) or by_delta[len(by_delta) // 2]

    # 若三者撞车，尽量挑不同 delta
    picked: list[tuple[str, GridCandidate]] = [("dense", dense)]
    if abs(medium.delta - dense.delta) > 1e-12:
        picked.append(("medium", medium))
    else:
        mid = by_delta[len(by_delta) // 2]
        picked.append(("medium", mid))
    if abs(wide.delta - picked[-1][1].delta) > 1e-12 and abs(wide.delta - dense.delta) > 1e-12:
        picked.append(("wide", wide))
    elif len(by_delta) >= 3:
        picked.append(("wide", by_delta[-1]))

    # 去重保序
    seen = set()
    plans = []
    for key, c in picked:
        sig = (round(c.delta, 8), c.quantity_per_grid, c.n_down, c.n_up)
        if sig in seen:
            continue
        seen.add(sig)
        pack = _pack(c, key, anchor_date, atr)
        pack["reserve_cash_config"] = account.reserve_cash
        pack["budget"] = account.budget
        pack["fee_buffer"] = account.fee_buffer
        plans.append(pack)

    return {
        "ok": True,
        "anchor_price": P0,
        "anchor_date": anchor_date,
        "anchor_field": "close",
        "atr": atr,
        "feasible_count": len(cands),
        "plans": plans,
        "disclaimer": "以下为当前约束下的稳健候选，不是最优、稳赚或推荐买入结论；失效情形包括单边趋势、破网与费用上升。",
    }

"""策略证据：用训练窗选参，在最近样本外窗部署并跑三情景（禁止用测试窗调参）。"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.backtest.scenarios import run_three_scenarios
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.research.anchor import resolve_anchor
from backend.app.research.candidates import build_candidate, generate_candidates, select_robust_candidate


def evaluate_recent_oos(
    df: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
    *,
    oos_days: int = 126,
    asof_index: Optional[int] = None,
) -> dict[str, Any]:
    """时间顺序：训练选参 → 测试首日开盘锚定部署 → 三情景样本外。

    asof_index：只用到该行（含），用于「扫描不使用未来数据」测试。
    """
    work = df.reset_index(drop=True)
    if asof_index is not None:
        work = work.iloc[: asof_index + 1].copy()

    if len(work) < oos_days + space.atr_window + 30:
        return {
            "ok": False,
            "reason": f"历史不足以切出 {oos_days} 日样本外（当前 {len(work)} 根）",
        }

    train = work.iloc[:-oos_days].reset_index(drop=True)
    test = work.iloc[-oos_days:].reset_index(drop=True)

    try:
        train_anchor = resolve_anchor(train, warmup=None, atr_window=space.atr_window)
    except ValueError as e:
        return {"ok": False, "reason": f"训练窗锚点失败：{e}"}

    hist_for_gen = train.iloc[: train_anchor.trading_start_index]
    if len(hist_for_gen) < 5:
        return {"ok": False, "reason": "训练窗 ATR 预热不足"}

    train_cands = generate_candidates(
        hist_for_gen,
        train_anchor.P0,
        account,
        costs,
        space,
        fixed_atr=train_anchor.atr,
    )
    selected_train = select_robust_candidate(train_cands)
    if selected_train is None:
        return {
            "ok": False,
            "reason": "训练窗无可行网格参数",
            "train_start": str(pd.Timestamp(train.iloc[0]["date"]).date()),
            "train_end": str(pd.Timestamp(train.iloc[-1]["date"]).date()),
            "test_start": str(pd.Timestamp(test.iloc[0]["date"]).date()),
            "test_end": str(pd.Timestamp(test.iloc[-1]["date"]).date()),
        }

    try:
        test_anchor = resolve_anchor(test, warmup=train, atr_window=space.atr_window)
    except ValueError as e:
        return {"ok": False, "reason": f"测试窗锚点失败：{e}"}

    test_trade = test.iloc[test_anchor.trading_start_index :].reset_index(drop=True)
    atr_hist_test = pd.concat(
        [train, test.iloc[: test_anchor.trading_start_index]], ignore_index=True
    )

    deployed = build_candidate(
        test_anchor.P0,
        test_anchor.atr,
        selected_train.k,
        selected_train.width_down,
        selected_train.width_up,
        account,
        costs,
        space,
    )
    redeploy_note = None
    if not deployed.feasible:
        deployed2 = select_robust_candidate(
            generate_candidates(
                atr_hist_test, test_anchor.P0, account, costs, space, fixed_atr=test_anchor.atr
            )
        )
        if deployed2 is None:
            return {
                "ok": False,
                "reason": f"测试窗部署失败：{deployed.rejection_reason}",
                "train_selected": {
                    "k": selected_train.k,
                    "width": selected_train.width_down,
                    "delta": selected_train.delta,
                },
            }
        deployed = deployed2
        redeploy_note = "训练选出的 k/宽度在测试锚定后不可行，已改为测试窗稳健候选"

    _states, metrics, amb, amb_detail = run_three_scenarios(test_trade, deployed, costs, account)
    neutral = metrics["neutral"]
    cons = metrics["conservative"]
    opt = metrics["optimistic"]
    spread = abs(opt.final_equity - cons.final_equity) / max(account.budget, 1.0)
    oob_ratio = neutral.days_out_of_band / max(len(test_trade), 1)

    return {
        "ok": True,
        "train_start": str(pd.Timestamp(train.iloc[0]["date"]).date()),
        "train_end": str(pd.Timestamp(train.iloc[-1]["date"]).date()),
        "test_start": str(pd.Timestamp(test_trade.iloc[0]["date"]).date()),
        "test_end": str(pd.Timestamp(test_trade.iloc[-1]["date"]).date()),
        "oos_days": int(len(test_trade)),
        "train_selected": {
            "k": selected_train.k,
            "width_down": selected_train.width_down,
            "width_up": selected_train.width_up,
            "delta": selected_train.delta,
            "quantity_per_grid": selected_train.quantity_per_grid,
            "P0": selected_train.P0,
            "anchor_date": train_anchor.anchor_date,
        },
        "deployed": {
            "k": deployed.k,
            "width_down": deployed.width_down,
            "width_up": deployed.width_up,
            "delta": deployed.delta,
            "quantity_per_grid": deployed.quantity_per_grid,
            "initial_inventory": deployed.initial_inventory,
            "P0": deployed.P0,
            "anchor_date": test_anchor.anchor_date,
            "lines": deployed.lines,
            "lower": deployed.lines[0],
            "upper": deployed.lines[-1],
            "stress_price": deployed.stress_price,
            "stress_loss": deployed.stress_loss,
            "stress_loss_rate": deployed.stress_loss_rate,
        },
        "redeploy_note": redeploy_note,
        "scenarios": {k: v.model_dump() for k, v in metrics.items()},
        "neutral_return": neutral.total_return,
        "neutral_mdd": neutral.max_drawdown,
        "neutral_final": neutral.final_equity,
        "days_out_of_band": neutral.days_out_of_band,
        "oob_ratio": oob_ratio,
        "ambiguous_bar_ratio": amb,
        "ambiguity": amb_detail,
        "scenario_spread": spread,
        "completed_cycles": neutral.completed_cycles,
        "buy_hold_final": neutral.buy_hold_final,
    }

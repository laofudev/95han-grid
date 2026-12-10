"""按回测窗口超额 Alpha 最高选参（对齐手册：量化回测找超额收益最高组合）。

与旧「稳健候选」（压力损失、不用历史收益）不同：此处在窗口内对候选做中性情景回测，
取全账户收益 − 满仓持有 最大者。这是手册口径的在窗寻优，不是样本外承诺。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.backtest.execution import ExecRules
from backend.app.backtest.scenarios import buy_hold_final, run_neutral_heuristic
from backend.app.domain.config import AccountConfig, CostConfig, GridCandidate
from backend.app.product.manual_step import build_manual_candidate
from backend.app.product.metrics_ext import enrich_metrics_with_prices, product_return_metrics
from backend.app.research.indicators import atr_at_end


# 对称步长搜索空间（百分比小数）。
# 旧版最大只到 5%，日线下跌窗口里「窗口内 Alpha 最高」常落在 5% 边界上（被上限截断）。
# 现扩展到 0.3%~20%：小步长 0.1 个百分点一档，大步长逐步放宽。
def _pct_grid() -> tuple[float, ...]:
    vals: list[float] = []
    x = 3  # 0.3%
    while x <= 50:  # 0.3% ~ 5.0%，步距 0.1%
        vals.append(x)
        x += 1
    for x in range(55, 101, 5):  # 5.5% ~ 10%，步距 0.5%
        vals.append(x)
    for x in range(110, 201, 10):  # 11% ~ 20%，步距 1%
        vals.append(x)
    return tuple(v / 1000 for v in vals)


DEFAULT_STEP_PCTS = _pct_grid()
# 资金切分笔数；手册极端测算与配置单常出现 6 笔
DEFAULT_SLICES = (4, 6, 8, 10)
# 旧首页粗档位：已停用（首页与详情页统一用 DEFAULT_STEP_PCTS × DEFAULT_SLICES），仅保留常量以免外部引用报错
FAST_STEP_PCTS = (
    0.004, 0.006, 0.008, 0.010, 0.012, 0.015, 0.018, 0.020,
    0.025, 0.030, 0.035, 0.040, 0.050, 0.060, 0.080, 0.100, 0.120, 0.150,
)
FAST_SLICES = (4, 6, 8)


def compute_band_center(df: pd.DataFrame) -> dict[str, Any]:
    """回测窗价格波动中枢：优先成交额加权收盘均价，否则高低点中位均价。"""
    work = df.reset_index(drop=True)
    if work.empty:
        return {"ok": False, "center": None, "method": "empty"}
    closes = work["close"].astype(float)
    if "amount" in work.columns and float(work["amount"].astype(float).clip(lower=0).sum()) > 0:
        w = work["amount"].astype(float).clip(lower=0)
        center = float((closes * w).sum() / w.sum())
        method = "window_vwap_close"
    elif "high" in work.columns and "low" in work.columns:
        mid = (work["high"].astype(float) + work["low"].astype(float)) / 2.0
        center = float(mid.mean())
        method = "window_hl_mid_mean"
    else:
        center = float(closes.median())
        method = "window_close_median"
    return {
        "ok": True,
        "center": round(center, 6),
        "method": method,
        "high": float(work["high"].astype(float).max()) if "high" in work.columns else float(closes.max()),
        "low": float(work["low"].astype(float).min()) if "low" in work.columns else float(closes.min()),
        "bars": int(len(work)),
    }


def asymmetric_deltas(
    base_delta: float,
    *,
    current_price: float,
    center: float,
    expand: float = 1.2,
    shrink: float = 0.8,
) -> tuple[float, float, str]:
    """非对称：相对中枢判断趋势。

    上涨（价在中枢上方）：扩大卖出步长、缩小买入步长，减少踏空。
    下跌（价在中枢下方）：扩大买入步长、缩小卖出步长，避免深套。
    """
    if center <= 0 or base_delta <= 0:
        return base_delta, base_delta, "neutral"
    if current_price > center * 1.002:
        return base_delta * shrink, base_delta * expand, "uptrend"
    if current_price < center * 0.998:
        return base_delta * expand, base_delta * shrink, "downtrend"
    return base_delta, base_delta, "neutral"


def buffer_pct_for_window(window_days: int) -> float:
    """手册配置单出现缓冲 3% / 6% / 7%，按窗口粗映射。"""
    if window_days <= 40:
        return 0.03
    if window_days <= 120:
        return 0.06
    return 0.07


def _eval_alpha(
    bars: pd.DataFrame,
    cand: GridCandidate,
    account: AccountConfig,
    costs: CostConfig,
) -> dict[str, Any]:
    rules = ExecRules(touch_fills=True, tick=account.tick_size)
    state = run_neutral_heuristic(
        bars,
        cand.lines,
        cand.n_down,
        cand.n_up,
        cand.quantity_per_grid,
        cand.P0,
        costs,
        account,
        cand.episode_id + "_alpha",
        rules,
    )
    bh = buy_hold_final(bars, account.budget, account.lot_size)
    prod = product_return_metrics(state, bh)
    prices = [float(x) for x in bars["close"].tolist()]
    prod = enrich_metrics_with_prices(prod, state, prices, account.budget, account.lot_size)
    trades = len([f for f in state.fills if f.reason != "init"])
    return {
        "alpha": prod["alpha"],
        "product_metrics": prod,
        "state": state,
        "trade_count": trades,
        "completed_cycles": state.completed_cycles,
    }


def search_max_alpha(
    bars: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    *,
    P0: Optional[float] = None,
    step_pcts: tuple[float, ...] | None = None,
    slices_list: tuple[int, ...] | None = None,
    asymmetric: bool = False,
    current_price: Optional[float] = None,
    max_candidates: int = 5000,
) -> dict[str, Any]:
    """在 bars 窗口内网格寻优：对称步长 × 切分笔数，选 Alpha 最高可行解。"""
    work = bars.reset_index(drop=True)
    if len(work) < 5:
        return {"ok": False, "reason": "回测窗口过短"}

    step_pcts = tuple(step_pcts) if step_pcts is not None else DEFAULT_STEP_PCTS
    slices_list = tuple(slices_list) if slices_list is not None else DEFAULT_SLICES

    center_info = compute_band_center(work)
    if not center_info["ok"]:
        return {"ok": False, "reason": "无法估计波段中枢"}
    anchor = float(P0) if P0 is not None else float(center_info["center"])
    px_now = float(current_price) if current_price is not None else float(work.iloc[-1]["close"])

    try:
        atr = atr_at_end(work.iloc[:-1] if len(work) > 5 else work, min(20, max(2, len(work) // 3)))
    except Exception:
        atr = anchor * 0.02

    tried = 0
    best: Optional[dict[str, Any]] = None
    rejected = 0

    for n_slices in slices_list:
        for step in step_pcts:
            if tried >= max_candidates:
                break
            buy_d, sell_d = step, step
            trend = "symmetric"
            if asymmetric:
                buy_d, sell_d, trend = asymmetric_deltas(step, current_price=px_now, center=anchor)
            cand = build_manual_candidate(
                anchor, buy_d, sell_d, n_slices, account, costs, atr=atr
            )
            tried += 1
            if not cand.feasible:
                rejected += 1
                continue
            try:
                ev = _eval_alpha(work, cand, account, costs)
            except Exception:
                rejected += 1
                continue
            row = {
                "candidate": cand,
                "buy_delta": buy_d,
                "sell_delta": sell_d,
                "n_slices": n_slices,
                "base_step": step,
                "trend": trend,
                "alpha": ev["alpha"],
                "product_metrics": ev["product_metrics"],
                "state": ev["state"],
                "trade_count": ev["trade_count"],
                "completed_cycles": ev["completed_cycles"],
            }
            if best is None or row["alpha"] > best["alpha"]:
                best = row
        if tried >= max_candidates:
            break

    if best is None:
        return {
            "ok": False,
            "reason": f"无可行网格参数（尝试 {tried}，拒绝 {rejected}）",
            "band_center": center_info,
            "anchor_price": anchor,
        }

    steps_sorted = sorted(set(float(x) for x in step_pcts))
    best_step = float(best["base_step"])
    at_upper = best_step >= steps_sorted[-1] - 1e-12
    at_lower = best_step <= steps_sorted[0] + 1e-12
    boundary = "upper" if at_upper else ("lower" if at_lower else None)
    boundary_note = None
    if boundary == "upper":
        boundary_note = (
            f"寻优选中的步长 {best_step:.1%} 位于搜索空间上限 {steps_sorted[-1]:.1%}，可能仍被上限截断。"
        )
    elif boundary == "lower":
        boundary_note = (
            f"寻优选中的步长 {best_step:.1%} 位于搜索空间下限 {steps_sorted[0]:.1%}，可能仍被下限截断。"
        )

    return {
        "ok": True,
        "band_center": center_info,
        "search_boundary": boundary,
        "search_boundary_note": boundary_note,
        "search_space": {
            "step_min": steps_sorted[0],
            "step_max": steps_sorted[-1],
            "step_count": len(steps_sorted),
            "slices": list(slices_list),
        },
        "anchor_price": anchor,
        "selection_rule": "max_alpha_in_window",
        "selection_note": (
            "在回测窗口内按中性情景比较候选，选取超额 Alpha（全账户−满仓持有）最高的参数组合；"
            "属于手册口径的在窗寻优，历史最优不代表未来。"
            "注意：单边下跌窗口里，Alpha 最高往往对应较大步长、较少交易（网格接近「少卖少动、少亏」），"
            "不一定是网格来回套利收益最高的组合；此处未额外加交易次数约束。"
        ),
        "asymmetric": asymmetric,
        "buy_delta": best["buy_delta"],
        "sell_delta": best["sell_delta"],
        "base_step": best["base_step"],
        "trend": best["trend"],
        "n_slices": best["n_slices"],
        "candidate": best["candidate"],
        "alpha": best["alpha"],
        "product_metrics": best["product_metrics"],
        "state": best["state"],
        "trade_count": best["trade_count"],
        "completed_cycles": best["completed_cycles"],
        "search_stats": {"tried": tried, "rejected": rejected},
    }

"""按回测窗口超额 Alpha 较高选参（对齐手册：量化回测找超额收益较高的组合）。

此处在窗口内对候选做中性情景回测（O-H-L-C 与 O-L-H-C 双路径平均），
取全账户收益 − 满仓持有 较大者。这是窗口内寻优，不是样本外承诺；同口径样本外见 window_backtest。

步长尺度：研究报告「ATR 提供尺度、费用提供下限」。候选步长不得超过 ATR% × k_max
（默认 k_max=2.0，与 CandidateSpace.k_values 上限一致）。ATR 由调用方用回测窗开始前的
K 线算好传入（无前视）。过窄的档位由建格可行性剔除：最窄格价差至少 5 个最小报价单位，
且单格毛利覆盖往返佣金与双边滑点。另优先真正完成过「网格买入 → 卖出」闭环的候选
（卖出初始底仓不算），避免下跌窗里靠超宽步长、低仓位少交易相对满仓基准虚增 Alpha。

网内时间占比：在以上候选里，优先「收盘价落在网格区间内的 K 线占比 ≥ 50%」的候选，再取 Alpha 较高者；
若整个候选池没有一个达到 50%（窗口单边走势明显），退回池内 Alpha 较高者并标记 in_band_fallback=True。
不设最少切分笔数限制。日线与分时共用本函数，规则相同。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.backtest.execution import ExecRules
from backend.app.backtest.scenarios import buy_hold_final, run_neutral_dual_path_average
from backend.app.domain.config import AccountConfig, CostConfig, GridCandidate
from backend.app.product.manual_step import build_manual_candidate
from backend.app.product.metrics_ext import (
    IN_BAND_MIN_RATIO,
    enrich_metrics_with_prices,
    in_band_warning,
    product_return_metrics,
)
from backend.app.research.indicators import atr_at_end


# 对称步长搜索空间（百分比小数）。
# 绝对档位仍覆盖到 20%，真正参与选参的上限由「本窗口 ATR% × VOL_K_MAX」逐标的算出
# （研究报告：ATR 提供尺度；CandidateSpace.k_values 上限为 2.0）。
# 0.3%~5% 步距 0.1 个百分点；5.5%~20% 步距 0.5 个百分点。
def _pct_grid() -> tuple[float, ...]:
    vals: list[float] = []
    x = 3  # 0.3%
    while x <= 50:  # 0.3% ~ 5.0%，步距 0.1%
        vals.append(x)
        x += 1
    for x in range(55, 201, 5):  # 5.5% ~ 20%，步距 0.5%
        vals.append(x)
    return tuple(v / 1000 for v in vals)


DEFAULT_STEP_PCTS = _pct_grid()
# 资金切分笔数；手册极端测算与配置单常出现 6 笔
DEFAULT_SLICES = (4, 6, 8, 10)
# 步长相对 ATR% 的倍数上限（与 CandidateSpace.k_values 最大值一致）
VOL_K_MAX = 2.0
# 兼容旧测试/调用：不再作为选参硬上限；保留常量指向「绝对搜索网格最大值」
USABLE_STEP_MAX = max(DEFAULT_STEP_PCTS)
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
    """非对称：用「参考价相对参考均线」判断趋势。

    产品口径里参考价 = 回测窗开始前最后一根收盘，参考均线 = 窗前 20 日收盘均线（无前视）。
    上涨（参考价在均线上方）：扩大卖出步长、缩小买入步长，减少踏空。
    下跌（参考价在均线下方）：扩大买入步长、缩小卖出步长，避免深套。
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
    o0 = float(bars.iloc[0]["open"]) if len(bars) else None
    state, meta = run_neutral_dual_path_average(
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
    bh = buy_hold_final(bars, account.budget, account.lot_size, costs)
    prod = product_return_metrics(state, bh)
    prices = [float(x) for x in bars["close"].tolist()]
    prod = enrich_metrics_with_prices(
        prod, state, prices, account.budget, account.lot_size, open0=o0, costs=costs,
        lower=cand.lines[0] if cand.lines else None,
        upper=cand.lines[-1] if cand.lines else None,
    )
    trades = int(round(float(meta.get("trade_count_avg") or 0)))
    return {
        "alpha": prod["alpha"],
        "in_band_ratio": float(prod.get("in_band_ratio") or 0.0),
        "idle_cash_ratio": float(prod.get("idle_cash_ratio") or 0.0),
        "product_metrics": prod,
        "state": state,
        "trade_count": trades,
        "completed_cycles": state.completed_cycles,
        "grid_cycles_min": int(meta.get("grid_cycles_min") or 0),
        "grid_cycles_avg": float(meta.get("grid_cycles_avg") or 0.0),
        "neutral_meta": meta,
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
    atr: Optional[float] = None,
    vol_k_max: float = VOL_K_MAX,
    atr_source: Optional[str] = None,
    atr_note: Optional[str] = None,
    trend_ref: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """在 bars 窗口内网格寻优：对称步长 × 切分笔数，选 Alpha 最高可行解。

    步长约束（有依据，非固定百分比上限）：
    - 上限 = vol_k_max × ATR%（默认 vol_k_max=2.0，对齐 CandidateSpace.k_values）；
      atr 应由调用方用回测窗开始前的 K 线算出（无前视）；未传时退回窗内估计并在 atr_source 标明含前视；
    - 下限由建格可行性保证：最窄格价差 ≥ 5 个最小报价单位，相邻格净循环收益须覆盖往返佣金与双边滑点；
    - 若存在两条路径都至少完成 1 次「网格买入 → 卖出」闭环的候选，只在这些候选里取 Alpha 较高者。
    - 非对称：趋势只看 trend_ref（窗前参考价 vs 窗前均线）；未提供时按中性（不调整），不再用窗口末收盘价。
    """
    work = bars.reset_index(drop=True)
    if len(work) < 5:
        return {"ok": False, "reason": "回测窗口过短"}

    step_pcts = tuple(step_pcts) if step_pcts is not None else DEFAULT_STEP_PCTS
    slices_list = tuple(slices_list) if slices_list is not None else DEFAULT_SLICES
    k_max = float(vol_k_max) if vol_k_max and vol_k_max > 0 else VOL_K_MAX

    center_info = compute_band_center(work)
    if not center_info["ok"]:
        return {"ok": False, "reason": "无法估计波段中枢"}
    anchor = float(P0) if P0 is not None else float(center_info["center"])

    del current_price  # 不再用窗口末收盘判断趋势（前视）；保留参数兼容旧调用
    if atr is not None and float(atr) > 0:
        atr_val = float(atr)
        atr_source = atr_source or "provided"
    else:
        atr_source = "window_in_sample_fallback"
        atr_note = atr_note or "未提供窗前 ATR，退回用回测窗内 K 线估计（含前视，仅兜底）。"
        try:
            atr_val = atr_at_end(
                work.iloc[:-1] if len(work) > 5 else work,
                min(20, max(2, len(work) // 3)),
            )
        except Exception:
            atr_source = "fallback_2pct"
            atr_val = anchor * 0.02
    atr_pct = float(atr_val) / float(anchor) if anchor > 0 else 0.02
    if atr_pct <= 0:
        atr_pct = 0.02
        atr_source = "fallback_2pct"
    vol_step_max = k_max * atr_pct

    tried = 0
    rejected = 0
    evaluated: list[dict[str, Any]] = []

    for n_slices in slices_list:
        for step in step_pcts:
            if tried >= max_candidates:
                break
            buy_d, sell_d = step, step
            trend = "symmetric"
            if asymmetric:
                if trend_ref and trend_ref.get("price") and trend_ref.get("center"):
                    buy_d, sell_d, trend = asymmetric_deltas(
                        step,
                        current_price=float(trend_ref["price"]),
                        center=float(trend_ref["center"]),
                    )
                else:
                    trend = "neutral_no_pre_window"
            cand = build_manual_candidate(
                anchor, buy_d, sell_d, n_slices, account, costs, atr=atr_val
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
            evaluated.append(
                {
                    "candidate": cand,
                    "buy_delta": buy_d,
                    "sell_delta": sell_d,
                    "n_slices": n_slices,
                    "base_step": step,
                    "trend": trend,
                    "alpha": ev["alpha"],
                    "in_band_ratio": ev["in_band_ratio"],
                    "idle_cash_ratio": ev["idle_cash_ratio"],
                    "product_metrics": ev["product_metrics"],
                    "state": ev["state"],
                    "trade_count": ev["trade_count"],
                    "completed_cycles": ev["completed_cycles"],
                    "grid_cycles_min": ev["grid_cycles_min"],
                    "grid_cycles_avg": ev["grid_cycles_avg"],
                }
            )
        if tried >= max_candidates:
            break

    # 按 ATR 尺度过滤：超过 k_max×ATR% 的档位不参与主选参。
    usable = [r for r in evaluated if float(r["base_step"]) <= vol_step_max + 1e-12]
    used_vol_fallback = False
    if not usable:
        # 极端情况（ATR 极小导致无档位）：退回全部可行候选，并披露
        usable = list(evaluated)
        used_vol_fallback = True
    # 真闭环：两条日内路径都至少有 1 次「网格买入 → 卖出」（卖出初始底仓不算）
    cycle_pool = [r for r in usable if int(r.get("grid_cycles_min") or 0) >= 1]
    pool = cycle_pool if cycle_pool else usable
    preferred_completed_cycles = bool(cycle_pool)
    best: Optional[dict[str, Any]] = None
    in_band_pool: list[dict[str, Any]] = []
    in_band_fallback = False
    if pool:
        in_band_pool = [r for r in pool if float(r["in_band_ratio"]) >= IN_BAND_MIN_RATIO - 1e-12]
        # 优先网内占比达标的候选；一个都没有时才退回池内 Alpha 较高者（单边窗口兜底）
        in_band_fallback = not in_band_pool
        best = max(in_band_pool or pool, key=lambda r: float(r["alpha"]))

    if best is None:
        return {
            "ok": False,
            "reason": f"无可行网格参数（尝试 {tried}，拒绝 {rejected}）",
            "band_center": center_info,
            "anchor_price": anchor,
            "atr20": round(atr_val, 6),
            "atr_pct": round(atr_pct, 6),
            "vol_step_max": round(vol_step_max, 6),
        }

    # 对用户展示的搜索空间 = 绝对档位与 ATR 上限的交集
    steps_in_grid = sorted(set(float(x) for x in step_pcts))
    steps_sorted = [s for s in steps_in_grid if s <= vol_step_max + 1e-12]
    if not steps_sorted:
        steps_sorted = steps_in_grid
    best_step = float(best["base_step"])
    at_upper = best_step >= steps_sorted[-1] - 1e-12
    at_lower = best_step <= steps_sorted[0] + 1e-12
    boundary = "upper" if at_upper else ("lower" if at_lower else None)
    selected_k = best_step / atr_pct if atr_pct > 0 else None
    boundary_note = None
    if boundary == "upper":
        boundary_note = (
            f"选中的步长 {best_step:.1%} 已顶到本标的波动上限 "
            f"{steps_sorted[-1]:.1%}（约 {k_max:g}×ATR {atr_pct:.2%}）。"
            f"再宽的步长会超过近端日均波幅尺度，不像能随波动来回成交的网格。"
        )
    elif boundary == "lower":
        boundary_note = (
            f"选中的步长 {best_step:.1%} 位于搜索空间下限 {steps_sorted[0]:.1%}；"
            f"更密的档位常因往返费用覆盖不足被可行性规则剔除。"
        )

    atr_label = "回测窗开始前 ATR20" if str(atr_source).startswith("pre_window") else (
        "日线 ATR20（窗前）" if str(atr_source).startswith("daily_pre_window") else "ATR20"
    )
    if used_vol_fallback or best_step > vol_step_max + 1e-12:
        # 2×ATR 低于费用 / 最小跳数下限：不再写「上限 X%」与「选中 Y%」自相矛盾
        min_feasible = min((float(r["base_step"]) for r in evaluated), default=best_step)
        step_rationale = (
            f"该标的波动极低：{atr_label} 仅 {atr_pct:.2%}，{k_max:g}×ATR 约 {vol_step_max:.2%}，"
            f"低于能覆盖往返手续费与 5 个最小报价单位的最小步长（本窗口约 {min_feasible:.1%}），"
            f"故不再按 ATR 设上限，改为在能覆盖手续费的步长里搜索；本次选中 {best_step:.1%}。"
            "这类标的网格成交机会少，单格利润主要被费用下限决定，请谨慎参考。"
        )
        boundary = None
        boundary_note = None
    elif selected_k is not None:
        step_rationale = (
            f"步长按{atr_label}（{atr_pct:.2%}）定尺度：搜索不超过 {k_max:g} 倍 ATR"
            f"（上限 {vol_step_max:.1%}）；最窄格价差不足 5 个最小报价单位、或单格毛利盖不住往返佣金与滑点的档位不参与。"
            f"本次选中 {best_step:.1%}，约合 {selected_k:.2f}×ATR。"
        )
    else:
        step_rationale = f"步长按本窗口 ATR20 定尺度，上限 {k_max:g}×ATR。"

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
            "grid_step_min": steps_in_grid[0],
            "grid_step_max": steps_in_grid[-1],
            "vol_step_max": round(vol_step_max, 6),
            "atr_pct": round(atr_pct, 6),
            "vol_k_max": k_max,
        },
        "anchor_price": anchor,
        "atr20": round(atr_val, 6),
        "atr_pct": round(atr_pct, 6),
        "atr_source": atr_source,
        "atr_note": atr_note,
        "trend_ref": trend_ref,
        "vol_step_max": round(vol_step_max, 6),
        "selected_k": None if selected_k is None else round(float(selected_k), 4),
        "step_rationale": step_rationale,
        "step_floor_override": bool(used_vol_fallback or best_step > vol_step_max + 1e-12),
        "selection_rule": "max_alpha_in_window_atr_scaled",
        "selection_note": (
            "在回测窗口内按中性情景（O-H-L-C 与 O-L-H-C 双路径平均）比较候选；成交价计入每笔 1 跳滑点。"
            f"步长尺度取回测窗开始前 ATR20 的最多 {k_max:g} 倍（研究报告：ATR 提供尺度；"
            "费用提供下限：最窄格价差至少 5 个最小报价单位，单格毛利须覆盖往返佣金与双边滑点）。"
            "若存在两条路径都至少完成 1 次「网格买入 → 卖出」闭环的候选（卖出初始底仓不算），"
            "则只在这些候选里取 Alpha 较高者；否则退回波动尺度内全部可行候选中的 Alpha 较高者。"
            f"在此基础上优先收盘价停留在网格区间内的时间占比不低于 {IN_BAND_MIN_RATIO:.0%} 的候选；"
            "若没有任何候选达到该占比（窗口单边走势明显），退回池内 Alpha 较高者并明确提示。"
            "属于窗口内寻优，历史表现不代表未来；同口径样本外验证见详情页。"
        ),
        "selection_constraints": {
            "vol_k_max": k_max,
            "vol_step_max": round(vol_step_max, 6),
            "atr_pct": round(atr_pct, 6),
            "atr_source": atr_source,
            "step_max": steps_sorted[-1],
            "prefer_completed_cycles": True,
            "cycle_definition": "grid_buy_then_sell_both_paths",
            "used_completed_cycle_pool": preferred_completed_cycles,
            "used_vol_fallback": used_vol_fallback,
            "completed_cycle_candidates": len(cycle_pool),
            "usable_candidates": len(usable),
            "in_band_min_ratio": IN_BAND_MIN_RATIO,
            "in_band_candidates": len(in_band_pool),
            "in_band_pool_size": len(pool),
            "in_band_fallback": in_band_fallback,
            "evaluated_candidates": len(evaluated),
            # 兼容旧字段名：不再表示固定 8% 上限
            "usable_step_max": round(vol_step_max, 6),
        },
        "asymmetric": asymmetric,
        "buy_delta": best["buy_delta"],
        "sell_delta": best["sell_delta"],
        "base_step": best["base_step"],
        "trend": best["trend"],
        "n_slices": best["n_slices"],
        "candidate": best["candidate"],
        "alpha": best["alpha"],
        "in_band_ratio": best["in_band_ratio"],
        "idle_cash_ratio": best["idle_cash_ratio"],
        "max_idle_streak_ratio": best["product_metrics"].get("max_idle_streak_ratio"),
        "in_band_fallback": in_band_fallback,
        "in_band_warning": in_band_warning(best["in_band_ratio"], in_band_fallback),
        "product_metrics": best["product_metrics"],
        "state": best["state"],
        "trade_count": best["trade_count"],
        "completed_cycles": best["completed_cycles"],
        "grid_cycles_min": best["grid_cycles_min"],
        "grid_cycles_avg": best["grid_cycles_avg"],
        "search_stats": {"tried": tried, "rejected": rejected},
    }

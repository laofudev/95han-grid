"""手动步长测算：自定义买卖步长与分仓笔数，与系统步长对比。"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.backtest.scenarios import run_three_scenarios
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, GridCandidate
from backend.app.domain.types import floor_lot, round_tick
from backend.app.product.metrics_ext import enrich_metrics_with_prices, in_band_warning, product_return_metrics
from backend.app.research.candidates import (
    all_pairs_meet_net,
    anchored_ratio_lines,
    compute_D,
    quantity_from_constraints,
    strictly_increasing_unique,
    trade_fee,
)
from backend.app.research.indicators import atr_at_end
import uuid

# 最窄相邻格价差至少要有几个最小报价单位：低价 ETF 步长太密时，1 跳滑点就吃掉大部分格差，
# 回测里靠跳空开盘价「捡」到的利润在实盘不可复现（过拟合）。
MIN_STEP_TICKS = 5

# 手动步长输入范围
MANUAL_STEP_MIN_PCT = 0.2
MANUAL_STEP_MAX_PCT = 30.0
MANUAL_SLICES_MIN = 2
MANUAL_SLICES_MAX = 60


def validate_manual_inputs(
    buy_pct: Optional[float], sell_pct: Optional[float], slices: Optional[float]
) -> Optional[str]:
    """校验手动步长输入；合法返回 None，否则返回直白的中文提示（不再静默改值）。"""
    import math

    for label, v in (("买入步长", buy_pct), ("卖出步长", sell_pct)):
        if v is None:
            return f"请填写{label}（%）。"
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return f"{label}需要填数字（单位 %），例如 3 表示 3%。"
        if not math.isfinite(fv) or fv < MANUAL_STEP_MIN_PCT or fv > MANUAL_STEP_MAX_PCT:
            return (
                f"{label}需在 {MANUAL_STEP_MIN_PCT:g}% ~ {MANUAL_STEP_MAX_PCT:g}% 之间（填数字即可，例如 3 表示 3%），"
                f"当前填的是 {v}。"
            )
    if slices is not None:
        try:
            fs = float(slices)
        except (TypeError, ValueError):
            return "切分笔数需要填整数，例如 10；留空则用系统切分笔数。"
        if not math.isfinite(fs) or fs != int(fs):
            return "切分笔数需要填整数，例如 10；留空则用系统切分笔数。"
        if fs < MANUAL_SLICES_MIN or fs > MANUAL_SLICES_MAX:
            return f"切分笔数需在 {MANUAL_SLICES_MIN} ~ {MANUAL_SLICES_MAX} 笔之间（上下各至少 1 格），当前填的是 {int(fs)}。"
    return None


def humanize_reason(reason: Optional[str], account: Optional[AccountConfig] = None) -> Optional[str]:
    """把可行性检查的内部原因改写成用户能看懂的大白话。"""
    if not reason:
        return reason
    r = str(reason)
    lot = account.lot_size if account is not None else 100
    if "每格份额不足" in r or "连续上限" in r:
        return (
            f"可用资金偏小，扣除预留资金后不足以按 {lot} 份整数倍切分网格，"
            "请提高可用资金、减少切分笔数，或换单价更低的 ETF。"
        )
    if "相邻格净循环收益不足" in r:
        return "步长太窄或每格份数太少，一格的价差盖不住买卖两边佣金和滑点，请放宽步长或提高可用资金。"
    if "最窄格价差" in r:
        return "步长太窄：相邻两格价差不足 5 个最小报价单位（低价 ETF 尤其明显），1 跳滑点就会吃掉大部分利润，请放宽步长。"
    if "格线重复" in r or "非严格递增" in r:
        return "步长太窄：按 0.001 元取整后相邻格线重叠，请放宽步长。"
    if "无可行网格参数" in r:
        return (
            f"当前资金与费用条件下找不到可行的网格：可用资金偏小时，扣除预留资金后不足以按 {lot} 份整数倍切分网格，"
            "或一格价差盖不住佣金。请提高可用资金，或换单价更低 / 波动更大的 ETF。"
        )
    return r


def build_manual_candidate(
    P0: float,
    buy_delta: float,
    sell_delta: float,
    n_slices: int,
    account: AccountConfig,
    costs: CostConfig,
    *,
    atr: Optional[float] = None,
) -> GridCandidate:
    """用买卖步长与切分笔数构造候选。

    对称：buy_delta==sell_delta 时用标准等比格。
    非对称：下方用 buy_delta、上方用 sell_delta 分别延拓（格线仍保持严格递增）。
    n_slices 尽量均分到上下两侧。
    """
    n_slices = max(2, int(n_slices))
    n_down = n_slices // 2
    n_up = n_slices - n_down
    n_down = max(1, n_down)
    n_up = max(1, n_up)

    tick = account.tick_size
    if abs(buy_delta - sell_delta) < 1e-15:
        lines = anchored_ratio_lines(P0, buy_delta, n_down, n_up, tick)
    else:
        lines = []
        for i in range(n_down, 0, -1):
            lines.append(round_tick(P0 / ((1 + buy_delta) ** i), tick))
        lines.append(round_tick(P0, tick))
        for i in range(1, n_up + 1):
            lines.append(round_tick(P0 * ((1 + sell_delta) ** i), tick))

    atr20 = atr if atr is not None else P0 * max(buy_delta, sell_delta)
    atr_pct = atr20 / P0 if P0 else 0.0
    delta = (buy_delta + sell_delta) / 2.0
    k = delta / atr_pct if atr_pct > 0 else 0.0

    if not strictly_increasing_unique(lines):
        return GridCandidate(
            episode_id=uuid.uuid4().hex[:12],
            P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
            width_down=float(n_down), width_up=float(n_up), delta=delta,
            n_down=n_down, n_up=n_up, lines=lines,
            quantity_per_grid=0, initial_inventory=0, lower_buy_notional=0,
            D=0, q_budget=0, q_risk=0, stress_price=0, stress_loss=0,
            stress_loss_rate=0, narrowest_pair={},
            rejection_reason="取整后格线重复或非严格递增", feasible=False,
        )

    min_gap = min(b - a for a, b in zip(lines, lines[1:])) if len(lines) > 1 else 0.0
    if min_gap < MIN_STEP_TICKS * tick - 1e-9:
        return GridCandidate(
            episode_id=uuid.uuid4().hex[:12],
            P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
            width_down=float(n_down), width_up=float(n_up), delta=delta,
            n_down=n_down, n_up=n_up, lines=lines,
            quantity_per_grid=0, initial_inventory=0, lower_buy_notional=0,
            D=0, q_budget=0, q_risk=0, stress_price=0, stress_loss=0,
            stress_loss_rate=0, narrowest_pair={"min_gap": round(min_gap, 6)},
            rejection_reason=f"最窄格价差 {min_gap:.3f} 元不足 {MIN_STEP_TICKS} 个最小报价单位（{MIN_STEP_TICKS * tick:.3f} 元）",
            feasible=False,
        )

    q, q_budget, q_risk, S, stress_loss, reason = quantity_from_constraints(
        lines, n_down, n_up, P0, account, costs
    )
    D, D_down = compute_D(lines, n_down, n_up, P0)
    if reason:
        return GridCandidate(
            episode_id=uuid.uuid4().hex[:12],
            P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
            width_down=float(n_down), width_up=float(n_up), delta=delta,
            n_down=n_down, n_up=n_up, lines=lines,
            quantity_per_grid=q, initial_inventory=n_up * q,
            lower_buy_notional=D_down * max(q, 0),
            D=D, q_budget=q_budget, q_risk=q_risk,
            stress_price=S, stress_loss=stress_loss or 0.0,
            stress_loss_rate=(stress_loss or 0) / account.budget if account.budget else 0,
            narrowest_pair={}, rejection_reason=reason, feasible=False,
        )
    ok, narrowest = all_pairs_meet_net(lines, q, costs)
    if not ok:
        return GridCandidate(
            episode_id=uuid.uuid4().hex[:12],
            P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
            width_down=float(n_down), width_up=float(n_up), delta=delta,
            n_down=n_down, n_up=n_up, lines=lines,
            quantity_per_grid=q, initial_inventory=n_up * q,
            lower_buy_notional=sum(g * q for g in lines[:n_down]),
            D=D, q_budget=q_budget, q_risk=q_risk,
            stress_price=S, stress_loss=stress_loss,
            stress_loss_rate=stress_loss / account.budget,
            narrowest_pair=narrowest,
            rejection_reason="相邻格净循环收益不足", feasible=False,
        )
    return GridCandidate(
        episode_id=uuid.uuid4().hex[:12],
        P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
        width_down=float(n_down), width_up=float(n_up), delta=delta,
        n_down=n_down, n_up=n_up, lines=lines,
        quantity_per_grid=q, initial_inventory=n_up * q,
        lower_buy_notional=sum(g * q for g in lines[:n_down]),
        D=D, q_budget=q_budget, q_risk=q_risk,
        stress_price=S, stress_loss=stress_loss,
        stress_loss_rate=stress_loss / account.budget,
        narrowest_pair=narrowest, feasible=True,
    )


def compare_manual_step(
    bars: pd.DataFrame,
    system_cand: GridCandidate,
    account: AccountConfig,
    costs: CostConfig,
    *,
    buy_delta: float,
    sell_delta: float,
    n_slices: int,
) -> dict[str, Any]:
    """在同一价格序列上对比系统候选与手动步长。"""
    P0 = system_cand.P0
    # ATR 仅用于展示
    try:
        atr = atr_at_end(bars.iloc[:-1] if len(bars) > 1 else bars, 20)
    except Exception:
        atr = P0 * buy_delta

    manual = build_manual_candidate(
        P0, buy_delta, sell_delta, n_slices, account, costs, atr=atr
    )
    if not manual.feasible:
        return {
            "ok": False,
            "reason": humanize_reason(manual.rejection_reason, account),
            "manual": None,
            "system": _pack_run(None, system_cand, None),
        }

    # 系统
    s_states, s_metrics, _, s_amb = run_three_scenarios(bars, system_cand, costs, account, compute_ambiguity=False)
    # 手动
    m_states, m_metrics, _, m_amb = run_three_scenarios(bars, manual, costs, account, compute_ambiguity=False)

    prices = [float(x) for x in bars["close"].tolist()]
    s_prod = product_return_metrics(s_states["neutral"], s_metrics["neutral"].buy_hold_final)
    s_prod = enrich_metrics_with_prices(
        s_prod, s_states["neutral"], prices, account.budget, account.lot_size,
        lower=system_cand.lines[0], upper=system_cand.lines[-1],
    )
    m_prod = product_return_metrics(m_states["neutral"], m_metrics["neutral"].buy_hold_final)
    m_prod = enrich_metrics_with_prices(
        m_prod, m_states["neutral"], prices, account.budget, account.lot_size,
        lower=manual.lines[0], upper=manual.lines[-1],
    )

    return {
        "ok": True,
        "system": {
            "delta": system_cand.delta,
            "buy_pct": round(system_cand.delta * 100, 4),
            "sell_pct": round(system_cand.delta * 100, 4),
            "n_slices": system_cand.n_down + system_cand.n_up,
            "quantity_per_grid": system_cand.quantity_per_grid,
            "metrics": s_prod,
            "trade_count": _dual_path_trades(s_amb, s_states),
            "completed_cycles": s_states["neutral"].completed_cycles,
            "in_band_ratio": s_prod.get("in_band_ratio"),
            "idle_cash_ratio": s_prod.get("idle_cash_ratio"),
        },
        "manual": {
            "buy_delta": buy_delta,
            "sell_delta": sell_delta,
            "buy_pct": round(buy_delta * 100, 4),
            "sell_pct": round(sell_delta * 100, 4),
            "asymmetric": abs(buy_delta - sell_delta) > 1e-15,
            "n_slices": manual.n_down + manual.n_up,
            "quantity_per_grid": manual.quantity_per_grid,
            "lines": manual.lines,
            "metrics": m_prod,
            "trade_count": _dual_path_trades(m_amb, m_states),
            "completed_cycles": m_states["neutral"].completed_cycles,
            "in_band_ratio": m_prod.get("in_band_ratio"),
            "idle_cash_ratio": m_prod.get("idle_cash_ratio"),
            "in_band_warning": in_band_warning(m_prod.get("in_band_ratio"), False),
            "feasible": True,
        },
        "benchmark_return": s_prod.get("benchmark_return"),
    }


def _dual_path_trades(amb: dict, states: dict) -> int:
    """中性口径是双路径平均（无逐笔成交，fills 为空），交易次数取两条路径成交笔数的平均（不含初始底仓）。"""
    meta = (amb or {}).get("neutral_dual_path") or {}
    avg = meta.get("trade_count_avg")
    if avg is not None:
        return int(round(float(avg)))
    disp = states.get("neutral_display")
    if disp is not None:
        return len([f for f in disp.fills if f.reason != "init"])
    return 0


def _pack_run(state, cand, prod):
    return {
        "delta": cand.delta if cand else None,
        "metrics": prod,
    }

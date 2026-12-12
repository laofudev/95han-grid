"""ATR 等比网格候选生成与硬约束筛选。"""
from __future__ import annotations

import math
import uuid
from typing import Optional

from backend.app.domain.config import (
    AccountConfig,
    CandidateSpace,
    CostConfig,
    GridCandidate,
)
from backend.app.domain.types import floor_lot, round_tick
from backend.app.research.indicators import atr_at_end, log1p_safe


def anchored_ratio_lines(
    P0: float, delta: float, n_down: int, n_up: int, tick: float = 0.001
) -> list[float]:
    lines = []
    for i in range(-n_down, n_up + 1):
        lines.append(round_tick(P0 * ((1 + delta) ** i), tick))
    return lines


def strictly_increasing_unique(lines: list[float]) -> bool:
    for a, b in zip(lines, lines[1:]):
        if not (b > a):
            return False
    return len(lines) == len(set(lines))


def trade_fee(notional: float, costs: CostConfig, side: str) -> float:
    rate_fee = costs.commission_rate * notional
    base = max(costs.min_commission, rate_fee)
    other = costs.other_fee_buy if side == "buy" else costs.other_fee_sell
    return base + other


def pair_net(pb: float, ps: float, q: int, costs: CostConfig) -> dict:
    """相邻一格的单次闭环净额：毛价差按计入双边滑点后的成交价算，再扣往返佣金与会计滑点。"""
    slip_px = getattr(costs, "slip_per_share", 0.0) or 0.0
    pb_x = pb + slip_px
    ps_x = ps - slip_px
    gross = q * (ps_x - pb_x)
    fb = trade_fee(q * pb_x, costs, "buy")
    fs = trade_fee(q * ps_x, costs, "sell")
    ib = costs.slip_buy
    is_ = costs.slip_sell
    net = gross - fb - fs - ib - is_
    fees = fb + fs + ib + is_
    return {
        "buy": pb,
        "sell": ps,
        "qty": q,
        "gross": round(gross, 4),
        "fee_buy": round(fb, 4),
        "fee_sell": round(fs, 4),
        "slip_buy": ib,
        "slip_sell": is_,
        "price_slip_cost": round(2 * slip_px * q, 4),
        "net": round(net, 4),
        "fee_ratio": round(fees / gross, 6) if gross > 0 else None,
        "meets_margin": net >= costs.net_margin_lambda * fees if fees > 0 else net > 0,
    }


def all_pairs_meet_net(lines: list[float], q: int, costs: CostConfig) -> tuple[bool, dict]:
    pairs = []
    ok = True
    for i in range(len(lines) - 1):
        info = pair_net(lines[i], lines[i + 1], q, costs)
        pairs.append(info)
        if info["net"] <= 0 or not info["meets_margin"]:
            ok = False
    # 最窄格 = 毛价差最小
    narrowest = min(pairs, key=lambda x: x["gross"]) if pairs else {}
    return ok, narrowest


def compute_D(lines: list[float], n_down: int, n_up: int, P0: float) -> tuple[float, float]:
    lower = lines[:n_down]
    D_down = sum(lower)
    D = n_up * P0 + D_down
    return D, D_down


def quantity_from_constraints(
    lines: list[float],
    n_down: int,
    n_up: int,
    P0: float,
    account: AccountConfig,
    costs: CostConfig,
) -> tuple[int, float, float, float, float, str | None]:
    """返回 q, q_budget, q_risk, stress_price, stress_loss, reject_reason."""
    N = n_down + n_up
    D, D_down = compute_D(lines, n_down, n_up, P0)
    L = lines[0]
    S = account.stress_price if account.stress_price is not None else round_tick(
        L * (1 - account.stress_ratio), account.tick_size
    )
    if S >= L:
        return 0, 0, 0, S, 0, "压力价 S 必须低于下轨 L"

    B = account.budget
    C_res = account.reserve_cash
    F_buf = account.fee_buffer
    q_budget = (B - C_res - F_buf) / D if D > 0 else 0.0
    denom = D - N * S
    if denom > 0:
        q_risk = (account.max_stress_loss_rate * B - F_buf) / denom
    else:
        q_risk = q_budget  # 压力情景不构成额外上限

    q_cont = min(q_budget, q_risk)
    q = floor_lot(q_cont, account.lot_size)
    if q < account.lot_size:
        return q, q_budget, q_risk, S, 0, f"每格份额不足 {account.lot_size}（连续上限约 {q_cont:.2f}）"

    # 用真实费用复核，逐档减少
    while q >= account.lot_size:
        init_qty = n_up * q
        init_notional = init_qty * P0
        init_fee = trade_fee(init_notional, costs, "buy")
        lower_notional = sum(g * q for g in lines[:n_down])
        # 粗估全部下方买入费用
        lower_fees = sum(trade_fee(g * q, costs, "buy") for g in lines[:n_down])
        cash_needed = init_notional + init_fee + lower_notional + lower_fees + C_res
        if cash_needed > B:
            q -= account.lot_size
            continue
        # 压力损失：全部下方成交、无卖出，持有 N*q，估值 S
        # 花费 ≈ q*D + 实际费用；权益 ≈ 剩余现金 + N*q*S
        spent = init_notional + init_fee + lower_notional + lower_fees
        remaining_cash = B - spent
        equity_stress = remaining_cash + (N * q) * S
        loss = B - equity_stress
        if loss > account.max_stress_loss_rate * B + 1e-6:
            q -= account.lot_size
            continue
        # 报告 4.5/4.6 近似：q*(D-N*S)+F_buf；真实费用口径与近似一并可供展示
        approx_loss = q * (D - N * S) + F_buf
        stress_loss = approx_loss  # 看板默认展示与报告一致的近似压力损失
        return q, q_budget, q_risk, S, stress_loss, None

    return 0, q_budget, q_risk, S, 0, "费用复核后每格份额不足最小交易单位"


def build_candidate(
    P0: float,
    atr20: float,
    k: float,
    w_down: float,
    w_up: float,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
) -> GridCandidate:
    atr_pct = atr20 / P0
    delta = k * atr_pct
    if delta <= 0:
        return _reject(P0, atr20, atr_pct, k, w_down, w_up, delta, "间距 δ≤0")
    try:
        n_down = round(w_down * atr_pct / log1p_safe(delta))
        n_up = round(w_up * atr_pct / log1p_safe(delta))
    except ValueError:
        return _reject(P0, atr20, atr_pct, k, w_down, w_up, delta, "对数间距无效")

    n_down = max(1, int(n_down))
    n_up = max(1, int(n_up))
    N = n_down + n_up
    if N > space.max_grids:
        return _reject(
            P0, atr20, atr_pct, k, w_down, w_up, delta,
            f"区间数 {N} 超过上限 {space.max_grids}",
            n_down=n_down, n_up=n_up,
        )

    lines = anchored_ratio_lines(P0, delta, n_down, n_up, account.tick_size)
    if not strictly_increasing_unique(lines):
        return _reject(
            P0, atr20, atr_pct, k, w_down, w_up, delta,
            "取整后格线重复或非严格递增",
            n_down=n_down, n_up=n_up, lines=lines,
        )

    q, q_budget, q_risk, S, stress_loss, reason = quantity_from_constraints(
        lines, n_down, n_up, P0, account, costs
    )
    D, D_down = compute_D(lines, n_down, n_up, P0)
    if reason:
        return GridCandidate(
            episode_id=uuid.uuid4().hex[:12],
            P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
            width_down=w_down, width_up=w_up, delta=delta,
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
            width_down=w_down, width_up=w_up, delta=delta,
            n_down=n_down, n_up=n_up, lines=lines,
            quantity_per_grid=q, initial_inventory=n_up * q,
            lower_buy_notional=sum(g * q for g in lines[:n_down]),
            D=D, q_budget=q_budget, q_risk=q_risk,
            stress_price=S, stress_loss=stress_loss,
            stress_loss_rate=stress_loss / account.budget,
            narrowest_pair=narrowest,
            rejection_reason="存在相邻格线净循环收益不足（含最低佣金/安全边际）",
            feasible=False,
        )

    return GridCandidate(
        episode_id=uuid.uuid4().hex[:12],
        P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
        width_down=w_down, width_up=w_up, delta=delta,
        n_down=n_down, n_up=n_up, lines=lines,
        quantity_per_grid=q, initial_inventory=n_up * q,
        lower_buy_notional=sum(g * q for g in lines[:n_down]),
        D=D, q_budget=q_budget, q_risk=q_risk,
        stress_price=S, stress_loss=stress_loss,
        stress_loss_rate=stress_loss / account.budget,
        narrowest_pair=narrowest, feasible=True,
    )


def _reject(P0, atr20, atr_pct, k, w_down, w_up, delta, reason, n_down=0, n_up=0, lines=None):
    return GridCandidate(
        episode_id=uuid.uuid4().hex[:12],
        P0=P0, atr20=atr20, atr_pct=atr_pct, k=k,
        width_down=w_down, width_up=w_up, delta=delta,
        n_down=n_down, n_up=n_up, lines=lines or [],
        quantity_per_grid=0, initial_inventory=0, lower_buy_notional=0,
        D=0, q_budget=0, q_risk=0, stress_price=0, stress_loss=0,
        stress_loss_rate=0, narrowest_pair={},
        rejection_reason=reason, feasible=False,
    )


def generate_candidates(
    history_df,
    P0: float,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
    fixed_atr: Optional[float] = None,
    fixed_delta: Optional[float] = None,
    fixed_width_multiple: Optional[float] = None,
) -> list[GridCandidate]:
    atr20 = fixed_atr if fixed_atr is not None else atr_at_end(history_df, space.atr_window)
    out: list[GridCandidate] = []

    if fixed_delta is not None and fixed_width_multiple is not None:
        # 报告算例 / 手动固定间距
        atr_pct = atr20 / P0
        k = fixed_delta / atr_pct if atr_pct > 0 else 0
        w = fixed_width_multiple
        out.append(build_candidate(P0, atr20, k, w, w, account, costs, space))
        return out

    widths = space.width_multiples
    for k in space.k_values:
        if space.asymmetric:
            for wd in widths:
                for wu in widths:
                    out.append(build_candidate(P0, atr20, k, wd, wu, account, costs, space))
        else:
            for w in widths:
                out.append(build_candidate(P0, atr20, k, w, w, account, costs, space))
    return out


def select_robust_candidate(cands: list[GridCandidate]) -> Optional[GridCandidate]:
    """研究/扫描层备用：在可行集中选「间距适中、压力损失率较低」的稳健候选。

    产品首页与详情已改为按窗口超额 Alpha 最高选参（见 product.alpha_search）。
    本函数保留给 Walk-forward / 扫描证据等研究路径，刻意不看历史收益。
    """
    feasible = [c for c in cands if c.feasible]
    if not feasible:
        return None
    # 评分：优先较低压力损失率，其次适中格数（避免过密）
    def score(c: GridCandidate) -> tuple:
        return (c.stress_loss_rate, abs(c.n_down + c.n_up - 20), -c.delta)

    feasible.sort(key=score)
    return feasible[0]

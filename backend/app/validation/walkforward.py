"""时间顺序 Walk-forward、稳定平台与训练评分（报告第 7 节）。"""
from __future__ import annotations

import hashlib
import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Optional

import numpy as np
import pandas as pd

from backend.app.backtest.execution import ExecRules, run_path_backtest
from backend.app.backtest.metrics import max_drawdown
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, GridCandidate
from backend.app.domain.types import AccountState, LotStatus
from backend.app.research.candidates import generate_candidates
from backend.app.research.indicators import atr_at_end


# 预登记评分权重（不得用测试窗调权）
LAMBDA = {
    "iqr": 0.5,
    "mdd": 0.8,
    "oob": 0.3,
    "amb": 0.4,
    "cost": 0.6,
}
PLATEAU_TOLERANCE = 0.02  # 评分差异容忍（绝对）


@dataclass
class BlockResult:
    start: str
    end: str
    total_return: float
    annualized: float
    max_drawdown: float
    oob_ratio: float
    final_equity: float


@dataclass
class TrialRecord:
    window_id: str
    train_start: str
    train_end: str
    k: float
    width: float
    delta: float
    n_down: int
    n_up: int
    quantity: int
    lines_hash: str
    score: float
    feasible: bool
    rejection_reason: Optional[str]
    median_R: float
    iqr_R: float
    max_DD: float
    mean_X: float
    selected: bool = False
    plateau_member: bool = False


@dataclass
class WindowResult:
    window_id: str
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    trial_count: int
    feasible_count: int
    selected: Optional[dict]
    score: Optional[float]
    plateau_size: int
    independent_test: Optional[dict]
    continuous_snapshot: Optional[dict]
    train_hash: str
    warnings: list[str] = field(default_factory=list)


def _to_date(x) -> date:
    if isinstance(x, date) and not hasattr(x, "hour"):
        return x
    return pd.Timestamp(x).date()


def dataframe_hash(df: pd.DataFrame) -> str:
    return hashlib.sha256(df.to_csv(index=False).encode()).hexdigest()


def add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    # clamp day
    import calendar

    last = calendar.monthrange(y, m)[1]
    return date(y, m, min(d.day, last))


def rolling_test_starts(
    df: pd.DataFrame,
    train_months: int = 24,
    test_months: int = 6,
    step_months: int = 6,
) -> list[tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp, pd.Timestamp]]:
    """返回 [(train_start, train_end, test_start, test_end), ...]，仅用日历切分。"""
    if df.empty:
        return []
    dates = pd.to_datetime(df["date"]).sort_values()
    t0 = dates.iloc[0].date()
    t1 = dates.iloc[-1].date()
    windows = []
    # 第一个测试起点：数据起点 + train_months
    test_start = add_months(t0, train_months)
    while True:
        test_end = add_months(test_start, test_months)
        train_start = add_months(test_start, -train_months)
        train_end = test_start  # exclusive-ish: before test_start
        if test_start > t1:
            break
        # 需要训练与测试都有数据
        train_mask = (dates >= pd.Timestamp(train_start)) & (dates < pd.Timestamp(test_start))
        test_mask = (dates >= pd.Timestamp(test_start)) & (dates < pd.Timestamp(min(test_end, add_months(t1, 1))))
        if int(train_mask.sum()) >= 40 and int(test_mask.sum()) >= 10:
            te = min(test_end, t1 + pd.Timedelta(days=1).to_pytimedelta() if False else test_end)
            # clip test_end to last available
            last_test = dates[test_mask].iloc[-1].date()
            windows.append(
                (
                    pd.Timestamp(dates[train_mask].iloc[0].date()),
                    pd.Timestamp(dates[train_mask].iloc[-1].date()),
                    pd.Timestamp(test_start),
                    pd.Timestamp(last_test),
                )
            )
        test_start = add_months(test_start, step_months)
        if test_start > t1:
            break
    return windows


def chronological_blocks(df: pd.DataFrame, block_months: int = 6) -> list[pd.DataFrame]:
    if df.empty:
        return []
    dates = pd.to_datetime(df["date"])
    start = dates.iloc[0].date()
    end = dates.iloc[-1].date()
    blocks = []
    cur = start
    while cur <= end:
        nxt = add_months(cur, block_months)
        mask = (dates >= pd.Timestamp(cur)) & (dates < pd.Timestamp(nxt))
        part = df.loc[mask].copy()
        if len(part) >= 15:
            blocks.append(part.reset_index(drop=True))
        cur = nxt
    return blocks


def _annualize(total_return: float, days: int) -> float:
    if days <= 0:
        return 0.0
    return (1 + total_return) ** (365.25 / days) - 1


def evaluate_candidate_on_bars(
    bars: pd.DataFrame,
    cand: GridCandidate,
    costs: CostConfig,
    account: AccountConfig,
) -> BlockResult:
    if bars.empty or not cand.feasible:
        return BlockResult("", "", 0, 0, 0, 0, account.budget)
    state = run_path_backtest(
        bars,
        cand.lines,
        cand.n_down,
        cand.n_up,
        cand.quantity_per_grid,
        cand.P0,
        costs,
        account,
        cand.episode_id,
        "O-L-H-C",
        ExecRules(True, account.tick_size),
        "train_block",
    )
    eqs = [d.equity for d in state.daily]
    v0 = state.initial_equity
    tr = eqs[-1] / v0 - 1 if eqs and v0 else 0.0
    days = max(1, (state.daily[-1].trading_date - state.daily[0].trading_date).days) if state.daily else 1
    oob = state.days_out_of_band / max(1, len(state.daily))
    return BlockResult(
        start=str(bars.iloc[0]["date"])[:10],
        end=str(bars.iloc[-1]["date"])[:10],
        total_return=tr,
        annualized=_annualize(tr, days),
        max_drawdown=max_drawdown(eqs),
        oob_ratio=oob,
        final_equity=eqs[-1] if eqs else v0,
    )


def robust_score(
    block_results: list[BlockResult],
    amb_ratio: float = 0.0,
    cost_stress_delta: float = 0.0,
) -> tuple[float, dict]:
    if not block_results:
        return -1e9, {}
    Rs = [b.annualized for b in block_results]
    DDs = [b.max_drawdown for b in block_results]
    Xs = [b.oob_ratio for b in block_results]
    med = float(np.median(Rs))
    iqr = float(np.percentile(Rs, 75) - np.percentile(Rs, 25)) if len(Rs) >= 2 else 0.0
    mdd = float(max(DDs)) if DDs else 0.0
    mean_x = float(np.mean(Xs)) if Xs else 0.0
    j = (
        med
        - LAMBDA["iqr"] * iqr
        - LAMBDA["mdd"] * mdd
        - LAMBDA["oob"] * mean_x
        - LAMBDA["amb"] * amb_ratio
        - LAMBDA["cost"] * max(0.0, cost_stress_delta)
    )
    return j, {
        "median_R": med,
        "iqr_R": iqr,
        "max_DD": mdd,
        "mean_X": mean_x,
        "amb": amb_ratio,
        "cost_delta": cost_stress_delta,
        "score": j,
    }


def lines_hash(lines: list[float]) -> str:
    return hashlib.sha256(",".join(f"{x:.3f}" for x in lines).encode()).hexdigest()[:12]


def dedupe_candidates(cands: list[GridCandidate]) -> list[GridCandidate]:
    """取整后相同格线+份额视为同一试验。"""
    seen = {}
    out = []
    for c in cands:
        key = (lines_hash(c.lines), c.quantity_per_grid)
        if key in seen:
            continue
        seen[key] = True
        out.append(c)
    return out


def select_stable_plateau(
    scored: list[tuple[float, GridCandidate, dict]],
    tolerance: float = PLATEAU_TOLERANCE,
) -> tuple[Optional[GridCandidate], list[GridCandidate], list[str]]:
    """从顶部候选中选邻域密度高的 medoid。"""
    warnings: list[str] = []
    feasible = [(s, c, m) for s, c, m in scored if c.feasible]
    if not feasible:
        return None, [], ["无可行候选"]
    feasible.sort(key=lambda x: -x[0])
    best = feasible[0][0]
    top = [(s, c, m) for s, c, m in feasible if abs(s - best) <= tolerance]
    if len(top) == 1:
        warnings.append("稳定平台仅含孤立尖点，邻域敏感性偏弱")
        return top[0][1], [top[0][1]], warnings

    # 参数向量：k, width, N, q（标准化）
    def vec(c: GridCandidate) -> np.ndarray:
        return np.array(
            [
                c.k,
                c.width_down,
                float(c.n_down + c.n_up),
                float(c.quantity_per_grid) / 100.0,
            ],
            dtype=float,
        )

    mats = np.vstack([vec(c) for _, c, _ in top])
    # 标准化
    std = mats.std(axis=0)
    std[std < 1e-9] = 1.0
    mats_n = (mats - mats.mean(axis=0)) / std

    # 邻域密度：到其他点的平均距离越近越好；再看分数接近
    best_i = 0
    best_key = None
    for i in range(len(top)):
        dists = np.linalg.norm(mats_n - mats_n[i], axis=1)
        dens = float(np.mean(np.delete(dists, i))) if len(top) > 1 else 0.0
        # 越小越好；分数取负
        key = (dens, -top[i][0])
        if best_key is None or key < best_key:
            best_key = key
            best_i = i
    plateau = [c for _, c, _ in top]
    return top[best_i][1], plateau, warnings


def _prior_bars(all_bars: pd.DataFrame, start) -> pd.DataFrame:
    """start 之前的全部 K 线（严格早于 start）。"""
    dates = pd.to_datetime(all_bars["date"])
    return all_bars[dates < pd.Timestamp(start)].reset_index(drop=True)


def anchor_segment(
    segment: pd.DataFrame,
    prior: pd.DataFrame,
    atr_window: int,
):
    """对一段模拟区间确定可执行锚点（首日开盘）与只用首日之前数据的 ATR。"""
    from backend.app.research.anchor import resolve_anchor

    ctx = resolve_anchor(segment, prior, atr_window=atr_window)
    seg = segment.iloc[ctx.trading_start_index:].reset_index(drop=True)
    return ctx, seg


def rebuild_with_anchor(
    template: GridCandidate,
    P0: float,
    atr: float,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
) -> GridCandidate:
    """用同一组相对参数 (k, 宽度倍数)，在给定锚点与 ATR 下重建格线与每格份额。"""
    from backend.app.research.candidates import build_candidate

    c = build_candidate(
        P0, atr, template.k, template.width_down, template.width_up, account, costs, space
    )
    return c


def score_candidates_on_train(
    train: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
    warmup: Optional[pd.DataFrame] = None,
) -> tuple[list[tuple[float, GridCandidate, dict]], list[TrialRecord], list[str]]:
    """训练窗内评分。

    报告 4.1/7.1：每个被模拟的子块都用**该子块开始时可见**的锚点（子块首日开盘）
    和只用子块首日之前数据的 ATR 重建格线；不能用训练窗末尾的收盘价给更早的子块定锚。
    试验登记中的候选以训练窗末（= 测试开始前一刻）可见的锚点表示。
    """
    warnings: list[str] = []
    if len(train) < space.atr_window + 5:
        return [], [], ["训练窗过短，无法生成 ATR 与候选"]

    # 试验登记中的候选：锚点 = 训练窗最后一根 K 线的收盘（测试窗开始前一刻可见的当前价），
    # ATR = 截至训练窗末的数据。真正部署到测试窗时，按测试窗首日开盘这一可执行价重新锚定
    # （见 run_walk_forward）；相对参数 k、宽度倍数保持训练选出的值。
    P0 = float(train.iloc[-1]["close"])
    hist = train.iloc[:-1] if len(train) > 1 else train
    raw = generate_candidates(hist, P0, account, costs, space)
    cands = dedupe_candidates(raw)
    blocks = chronological_blocks(train, block_months=6)
    all_hist = (
        pd.concat([warmup, train], ignore_index=True)
        if warmup is not None and len(warmup)
        else train
    )

    def anchored(template: GridCandidate, seg: pd.DataFrame):
        """返回 (子块, 以子块首日可见锚点重建的候选)；无法只用过去数据锚定/重建不可行时返回 None。
        绝不回退到用训练窗末尾价格定锚的模板格线。"""
        prior = _prior_bars(all_hist, seg.iloc[0]["date"])
        try:
            ctx, seg2 = anchor_segment(seg, prior, space.atr_window)
        except ValueError:
            return None
        c2 = rebuild_with_anchor(template, ctx.P0, ctx.atr, account, costs, space)
        if not c2.feasible or len(seg2) == 0:
            return None
        return seg2, c2

    def eval_anchored(template: GridCandidate, seg: pd.DataFrame, cst: CostConfig):
        r = anchored(template, seg)
        if r is None:
            # 该子块无法在不使用未来数据的前提下建立网格：按「全程持币」处理（收益 0）并标记
            return BlockResult(str(seg.iloc[0]["date"])[:10], str(seg.iloc[-1]["date"])[:10], 0, 0, 0, 0, account.budget), False
        b2, c2 = r
        return evaluate_candidate_on_bars(b2, c2, cst, account), True

    if len(blocks) < 2:
        warnings.append("训练窗内时间子块不足 2 个，评分稳定性较弱")

    # 费用加倍压力成本
    stress_costs = costs.model_copy(deep=True)
    stress_costs.commission_rate = costs.commission_rate * 2
    stress_costs.min_commission = costs.min_commission * 2

    scored: list[tuple[float, GridCandidate, dict]] = []
    trials: list[TrialRecord] = []
    for c in cands:
        if not c.feasible:
            trials.append(
                TrialRecord(
                    window_id="",
                    train_start=str(train.iloc[0]["date"])[:10],
                    train_end=str(train.iloc[-1]["date"])[:10],
                    k=c.k,
                    width=c.width_down,
                    delta=c.delta,
                    n_down=c.n_down,
                    n_up=c.n_up,
                    quantity=c.quantity_per_grid,
                    lines_hash=lines_hash(c.lines) if c.lines else "",
                    score=-1e9,
                    feasible=False,
                    rejection_reason=c.rejection_reason,
                    median_R=0,
                    iqr_R=0,
                    max_DD=0,
                    mean_X=0,
                )
            )
            continue
        block_res = []
        for b in blocks:
            br, ok_b = eval_anchored(c, b, costs)
            block_res.append(br)
        base, _ = eval_anchored(c, train, costs)
        stressed, _ = eval_anchored(c, train, stress_costs)
        cost_delta = max(0.0, base.annualized - stressed.annualized)
        j, meta = robust_score(block_res, amb_ratio=0.0, cost_stress_delta=cost_delta)
        scored.append((j, c, meta))
        trials.append(
            TrialRecord(
                window_id="",
                train_start=str(train.iloc[0]["date"])[:10],
                train_end=str(train.iloc[-1]["date"])[:10],
                k=c.k,
                width=c.width_down,
                delta=c.delta,
                n_down=c.n_down,
                n_up=c.n_up,
                quantity=c.quantity_per_grid,
                lines_hash=lines_hash(c.lines),
                score=j,
                feasible=True,
                rejection_reason=None,
                median_R=meta["median_R"],
                iqr_R=meta["iqr_R"],
                max_DD=meta["max_DD"],
                mean_X=meta["mean_X"],
            )
        )
    return scored, trials, warnings


def run_independent_test(
    test: pd.DataFrame,
    cand: GridCandidate,
    costs: CostConfig,
    account: AccountConfig,
) -> dict:
    br = evaluate_candidate_on_bars(test, cand, costs, account)
    return {
        "total_return": br.total_return,
        "annualized": br.annualized,
        "max_drawdown": br.max_drawdown,
        "oob_ratio": br.oob_ratio,
        "final_equity": br.final_equity,
        "initial_equity": account.budget,
    }


def convert_lots_to_new_episode(
    state: AccountState,
    cand: GridCandidate,
    mark_price: float,
    costs: CostConfig,
    trading_date: date,
) -> AccountState:
    """参数切换：旧仓标 legacy，按市价概念保留；新建等待买入槽与缺失底仓。
    现金、累计费用、已实现盈亏连续继承，不清零。"""
    from uuid import uuid4
    from backend.app.domain.types import Lot

    # 将现有持仓标为 legacy，目标仍可按原 target 或市价退出（简化：保留原 target）
    for lot in state.lots:
        if lot.status == LotStatus.HOLDING and lot.qty > 0:
            lot.status = LotStatus.LEGACY
            lot.episode_id = lot.episode_id  # keep
        elif lot.status == LotStatus.WAITING_BUY:
            lot.status = LotStatus.CLOSED

    # 过滤掉已关闭空槽
    state.lots = [l for l in state.lots if l.status in (LotStatus.HOLDING, LotStatus.LEGACY)]

    # 新 episode 下方等待槽
    for i in range(cand.n_down):
        state.lots.append(
            Lot(
                lot_id=Lot.new_id(),
                episode_id=cand.episode_id,
                grid_index=i,
                qty=0,
                buy_time=None,
                eligible_time=None,
                buy_price=None,
                target_sell=cand.lines[i + 1],
                status=LotStatus.WAITING_BUY,
            )
        )

    # 若库存不足新上方底仓需求，用现金补买差额（按 mark_price）；多余不强制卖
    need = cand.initial_inventory
    have = state.total_qty()
    if have < need:
        buy_qty = need - have
        # 向下取整到 lot
        buy_qty = (buy_qty // account_lot(cand)) * account_lot(cand)
        if buy_qty > 0:
            from backend.app.research.candidates import trade_fee

            fee = trade_fee(buy_qty * mark_price, costs, "buy")
            cost = buy_qty * mark_price + fee
            if state.cash >= cost:
                state.cash -= cost
                state.fees_cum += fee
                # 分配到新上方目标
                q = cand.quantity_per_grid
                remaining = buy_qty
                for k in range(1, cand.n_up + 1):
                    if remaining <= 0:
                        break
                    take = min(q, remaining)
                    state.lots.append(
                        Lot(
                            lot_id=Lot.new_id(),
                            episode_id=cand.episode_id,
                            grid_index=cand.n_down + k - 1,
                            qty=take,
                            buy_time=trading_date,
                            eligible_time=trading_date,
                            buy_price=mark_price,
                            target_sell=cand.lines[cand.n_down + k],
                            status=LotStatus.HOLDING,
                        )
                    )
                    remaining -= take
    return state


def account_lot(cand: GridCandidate) -> int:
    return 100


def run_continuous_segment(
    bars: pd.DataFrame,
    cand: GridCandidate,
    costs: CostConfig,
    account_cfg: AccountConfig,
    inherited: Optional[AccountState],
) -> AccountState:
    """在测试窗上继续跑；若有继承账户则转换 episode 后接续路径回测的简化版。"""
    from backend.app.backtest.execution import (
        assert_invariants,
        heuristic_path,
        mark_to_market,
        path_segments,
        process_open_gap,
        process_segment,
        unlock_lots,
    )
    from backend.app.backtest.ledger import initialize_account

    calendar = [d.date() if hasattr(d, "date") else d for d in pd.to_datetime(bars["date"])]
    if inherited is None:
        return run_path_backtest(
            bars,
            cand.lines,
            cand.n_down,
            cand.n_up,
            cand.quantity_per_grid,
            cand.P0,
            costs,
            account_cfg,
            cand.episode_id,
            "O-L-H-C",
            ExecRules(True, account_cfg.tick_size),
            "oos_continuous",
        )

    # 继承：保留现金/盈亏/费用/legacy 仓，接新格线
    state = inherited
    # 参数切换时补足底仓：按新测试窗首日开盘这一可执行价成交（不用当日收盘）
    first_px = float(bars.iloc[0]["open"])
    first_dt = calendar[0]
    # 保存历史 daily，继续追加
    prior_daily = list(state.daily)
    prior_realized = state.realized_pnl
    prior_fees = state.fees_cum
    prior_cycles = state.completed_cycles
    state = convert_lots_to_new_episode(state, cand, first_px, costs, first_dt)
    # convert 不重置这些
    state.realized_pnl = prior_realized
    state.fees_cum = prior_fees
    state.completed_cycles = prior_cycles
    # 不要清空 prior daily——连续曲线
    state.daily = prior_daily

    L, U = cand.lines[0], cand.lines[-1]
    q = cand.quantity_per_grid
    rules = ExecRules(True, account_cfg.tick_size)
    for _, row in bars.iterrows():
        trading_date = row["date"].date() if hasattr(row["date"], "date") else row["date"]
        bar = {
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        }
        path = heuristic_path(bar)
        unlock_lots(state, trading_date)
        process_open_gap(
            state, bar["open"], cand.lines, cand.n_down, q, costs, trading_date,
            account_cfg.settlement, calendar, rules, "oos_continuous", path,
        )
        for a, b in path_segments(bar, path):
            process_segment(
                state, a, b, cand.lines, q, costs, trading_date,
                account_cfg.settlement, calendar, rules, "oos_continuous", path, L,
            )
        # legacy 也可在触及原 target 时卖出
        from backend.app.backtest.ledger import try_sell

        for lot in list(state.lots):
            if lot.status == LotStatus.LEGACY and lot.target_sell and bar["high"] >= lot.target_sell:
                if lot.eligible_time and lot.eligible_time <= trading_date:
                    try_sell(state, lot, lot.target_sell, costs, trading_date, "oos_continuous", path, "legacy")
        mark_to_market(state, trading_date, bar["close"], L, U)
        assert_invariants(state)
    return state


def build_heatmap(trials: list[TrialRecord]) -> list[dict]:
    cells = []
    for t in trials:
        if not t.feasible:
            continue
        cells.append(
            {
                "k": round(t.k, 4),
                "width": t.width,
                "score": round(t.score, 6),
                "quantity": t.quantity,
                "selected": t.selected,
                "plateau_member": t.plateau_member,
            }
        )
    return cells


def run_walk_forward(
    df: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace,
    train_months: int = 24,
    test_months: int = 6,
    step_months: int = 6,
    warmup: Optional[pd.DataFrame] = None,
) -> dict[str, Any]:
    warnings: list[str] = []
    windows_meta = rolling_test_starts(df, train_months, test_months, step_months)
    if len(windows_meta) < 2:
        # 尝试更短窗口
        for tm, tsm in ((18, 6), (12, 3), (9, 3)):
            windows_meta = rolling_test_starts(df, tm, tsm, tsm)
            if len(windows_meta) >= 2:
                train_months, test_months, step_months = tm, tsm, tsm
                warnings.append(
                    f"数据长度不足以支撑 24+6，已降级为 {tm}+{tsm} 个月滚动（工程敏感性，非调参最优）"
                )
                break
    if not windows_meta:
        return {
            "ok": False,
            "warnings": warnings + ["无法切分出有效 Walk-forward 窗口"],
            "windows": [],
            "trials": [],
            "heatmap": [],
            "continuous_equity": [],
            "train_months": train_months,
            "test_months": test_months,
        }

    if len(windows_meta) < 3:
        warnings.append(f"Walk-forward 窗口仅 {len(windows_meta)} 个，样本外结论可信度偏低")

    all_trials: list[TrialRecord] = []
    window_results: list[WindowResult] = []
    continuous: Optional[AccountState] = None
    continuous_equity: list[dict] = []
    dates = pd.to_datetime(df["date"])

    total_trials = 0
    for i, (tr_s, tr_e, te_s, te_e) in enumerate(windows_meta):
        wid = f"W{i+1}"
        train = df[(dates >= tr_s) & (dates <= tr_e)].reset_index(drop=True)
        test = df[(dates >= te_s) & (dates <= te_e)].reset_index(drop=True)
        th = dataframe_hash(train)
        scored, trials, wwarn = score_candidates_on_train(train, account, costs, space, warmup=warmup)
        prior_test = df[dates < te_s].reset_index(drop=True)
        if warmup is not None and len(warmup):
            prior_test = pd.concat([warmup, prior_test], ignore_index=True)
        for t in trials:
            t.window_id = wid
        total_trials += len(trials)
        chosen, plateau, pwarn = select_stable_plateau(scored)
        wwarn = list(wwarn) + list(pwarn)

        plateau_ids = {id(c) for c in plateau}
        for s, c, m in scored:
            for t in trials:
                if t.feasible and t.lines_hash == lines_hash(c.lines) and t.quantity == c.quantity_per_grid:
                    if c in plateau or id(c) in plateau_ids:
                        t.plateau_member = True
                    if chosen is not None and c.episode_id == chosen.episode_id:
                        t.selected = True

        indep = None
        snap = None
        selected_dict = None
        score_val = None
        deployed = None
        anchor_meta = None
        if chosen is not None:
            score_val = next((s for s, c, _ in scored if c.episode_id == chosen.episode_id), None)
            # 部署锚点：测试窗首日开盘（可执行）；ATR 只用测试首日之前的数据
            try:
                ctx, test_use = anchor_segment(test, _prior_bars(prior_test, test.iloc[0]["date"]), space.atr_window)
                deployed = rebuild_with_anchor(chosen, ctx.P0, ctx.atr, account, costs, space)
                anchor_meta = {
                    "anchor_date": ctx.anchor_date,
                    "anchor_source": ctx.anchor_source,
                    "P0": ctx.P0,
                    "atr": ctx.atr,
                    "atr_bars_used": ctx.atr_bars_used,
                    "train_end_close_anchor": chosen.P0,
                }
                if not deployed.feasible:
                    wwarn = list(wwarn) + [
                        f"按测试首日开盘重新锚定后该参数不可行（{deployed.rejection_reason}），沿用训练登记格线"
                    ]
                    deployed = chosen
                    test_use = test
            except ValueError:
                deployed = chosen
                test_use = test
            selected_dict = deployed.model_dump()
            selected_dict["anchor"] = anchor_meta
            indep = run_independent_test(test_use, deployed, costs, account)
            continuous = run_continuous_segment(test_use, deployed, costs, account, continuous)
            # 追加本窗新增的 daily 点（连续账户已含全部）
            snap = {
                "cash": continuous.cash,
                "equity": continuous.daily[-1].equity if continuous.daily else None,
                "realized_pnl": continuous.realized_pnl,
                "fees_cum": continuous.fees_cum,
                "quantity": continuous.total_qty(),
            }

        all_trials.extend(trials)
        window_results.append(
            WindowResult(
                window_id=wid,
                train_start=str(tr_s.date()),
                train_end=str(tr_e.date()),
                test_start=str(te_s.date()),
                test_end=str(te_e.date()),
                trial_count=len(trials),
                feasible_count=sum(1 for t in trials if t.feasible),
                selected=selected_dict,
                score=score_val,
                plateau_size=len(plateau),
                independent_test=indep,
                continuous_snapshot=snap,
                train_hash=th,
                warnings=wwarn,
            )
        )

    if continuous and continuous.daily:
        # 仅样本外段：从第一窗 test_start 起
        oos_start = window_results[0].test_start
        for d in continuous.daily:
            if d.trading_date.isoformat() >= oos_start:
                continuous_equity.append(
                    {
                        "date": d.trading_date.isoformat(),
                        "equity": round(d.equity, 2),
                        "cash": round(d.cash, 2),
                        "quantity": d.quantity,
                        "realized_pnl": round(d.realized_pnl, 2),
                    }
                )

    if total_trials > 50 and len(windows_meta) < 4:
        warnings.append(
            f"试验次数较多（{total_trials}）而窗口偏少（{len(windows_meta)}），选择偏差风险上升"
        )

    # 费用敏感性：对最后一窗入选参数做费用加倍对比
    fee_sensitivity = []
    if window_results and window_results[-1].selected:
        last = window_results[-1]
        from backend.app.domain.config import GridCandidate as GC

        cand = GC(**{k: v for k, v in last.selected.items() if k in GC.model_fields})
        te_s = pd.Timestamp(last.test_start)
        te_e = pd.Timestamp(last.test_end)
        test = df[(dates >= te_s) & (dates <= te_e)].reset_index(drop=True)
        base = run_independent_test(test, cand, costs, account)
        sc = costs.model_copy(deep=True)
        sc.commission_rate *= 2
        sc.min_commission *= 2
        stressed = run_independent_test(test, cand, sc, account)
        fee_sensitivity.append(
            {
                "scenario": "基准费用",
                "final_equity": base["final_equity"],
                "total_return": base["total_return"],
            }
        )
        fee_sensitivity.append(
            {
                "scenario": "费用加倍",
                "final_equity": stressed["final_equity"],
                "total_return": stressed["total_return"],
            }
        )

    return {
        "ok": True,
        "method": "walk_forward",
        "train_months": train_months,
        "test_months": test_months,
        "step_months": step_months,
        "window_count": len(window_results),
        "trial_count": total_trials,
        "warnings": warnings,
        "windows": [asdict(w) for w in window_results],
        "trials": [asdict(t) for t in all_trials],
        "heatmap": build_heatmap(all_trials),
        "continuous_equity": continuous_equity,
        "fee_sensitivity": fee_sensitivity,
        "score_lambdas": LAMBDA,
        "plateau_tolerance": PLATEAU_TOLERANCE,
        "note": "主样本外曲线为连续账户视图；独立窗口结果见表格。PBO/DSR 未估计（样本与试验结构由页面提示）。",
    }

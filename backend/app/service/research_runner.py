"""端到端研究流水线。"""
from __future__ import annotations

import hashlib
from typing import Any

import pandas as pd

from backend.app.backtest.scenarios import run_three_scenarios
from backend.app.data.fuyao import FuyaoDataError, fetch_daily_bars
from backend.app.data.quality import validate_bars
from backend.app.data.synthetic import dataframe_sha256
from backend.app.domain.config import GridCandidate, ResearchConfig
from backend.app.export.results import CODE_VERSION, export_research_run
from backend.app.research.candidates import (
    build_candidate,
    generate_candidates,
    select_robust_candidate,
)
from backend.app.research.anchor import resolve_anchor
from backend.app.validation.walkforward import run_walk_forward


def research_id_for(cfg: ResearchConfig, raw_sha: str) -> str:
    payload = cfg.model_dump_json() + raw_sha + CODE_VERSION
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def run_research(cfg: ResearchConfig) -> dict[str, Any]:
    warnings: list[str] = []
    try:
        df, source, w = fetch_daily_bars(
            cfg.data.thscode,
            cfg.data.start,
            cfg.data.end,
            cfg.data.price_basis.value,
            use_synthetic=cfg.data.use_synthetic,
        )
    except FuyaoDataError as e:
        # 真实数据获取失败：明确报错，不用示例数据冒充
        return {
            "ok": False,
            "error": "扶摇真实数据获取失败",
            "error_category": e.category,
            "issues": [e.message],
            "warnings": warnings,
            "is_synthetic": False,
            "data_source": "fuyao",
            "adjust_hints": [
                "检查本地环境变量 FUYAO_API_KEY 是否正确，修改后需重启服务",
                "把研究区间调整到扶摇可用范围（约近 5 年）之内",
                "如只想演示流程，可勾选「使用内置示例数据」（结果会标注为示例数据）",
            ],
        }
    warnings.extend(w)
    is_synthetic = source == "synthetic"

    # 质量门：合成数据放宽最低天数
    min_rows = 30 if is_synthetic else 60
    qr = validate_bars(df, min_rows=min_rows)
    warnings.extend(qr.warnings)
    if not qr.ok:
        return {
            "ok": False,
            "error": "数据质量门未通过",
            "issues": qr.issues,
            "warnings": warnings,
            "is_synthetic": is_synthetic,
        }

    df = df.sort_values("date").reset_index(drop=True)
    raw_sha = df.attrs.get("raw_sha256") or dataframe_sha256(df)
    rid = research_id_for(cfg, raw_sha)

    # 锚点（报告 4.1）：历史回测的锚点与初始底仓只能用回测开始时当时可见的价格。
    # 采用可执行锚点：P0 = 回测首日开盘价；初始底仓在首日开盘按同一价格建仓。
    # ATR 只用首日之前的预热 K 线。绝不能用样本末尾收盘价在首日建仓（未来函数）。
    anchor_info: dict[str, Any] = {}
    fixed_demo = (
        cfg.fixed_atr is not None and cfg.fixed_delta is not None and cfg.fixed_width_multiple is not None
    )
    warmup = _load_warmup(cfg, df, is_synthetic, warnings)
    try:
        anchor = resolve_anchor(df, warmup, atr_window=cfg.candidates.atr_window)
    except ValueError as e:
        return {
            "ok": False,
            "error": "锚点之前可见数据不足，无法确定 ATR 尺度",
            "issues": [str(e)],
            "warnings": warnings,
            "is_synthetic": is_synthetic,
        }
    warnings.extend(anchor.notes)
    trade_df = df.iloc[anchor.trading_start_index:].reset_index(drop=True)
    atr_hist = pd.concat(
        [warmup, df.iloc[: anchor.trading_start_index]], ignore_index=True
    ) if warmup is not None else df.iloc[: anchor.trading_start_index]
    if fixed_demo:
        # 报告 4.6 固定参数演示强制 P0=4.0，保证算例可复算；仅用于参数解释演示
        P0 = 4.0
        anchor_info = {"P0": 4.0, "anchor_source": "fixed_demo_4_6"}
    else:
        P0 = anchor.P0
        anchor_info = {
            "P0": anchor.P0,
            "anchor_date": anchor.anchor_date,
            "anchor_source": anchor.anchor_source,
            "anchor_price_field": "open",
            "initial_inventory_price": anchor.P0,
            "atr": anchor.atr,
            "atr_bars_used": anchor.atr_bars_used,
            "atr_window": anchor.atr_window,
            "atr_history_start": anchor.atr_history_start,
            "atr_history_end": anchor.atr_history_end,
            "warmup_bars_before_start": anchor.warmup_bars_available,
            "trading_start": str(trade_df.iloc[0]["date"])[:10],
        }
    anchor_atr = None if fixed_demo else anchor.atr

    if cfg.manual_lines and cfg.manual_quantity:
        lines = cfg.manual_lines
        # 推断 n_down：P0 最接近的线
        idx = min(range(len(lines)), key=lambda i: abs(lines[i] - P0))
        n_down = idx
        n_up = len(lines) - 1 - idx
        atr20 = cfg.fixed_atr or anchor.atr
        from backend.app.research.candidates import (
            all_pairs_meet_net,
            compute_D,
            quantity_from_constraints,
        )
        import uuid

        D, D_down = compute_D(lines, n_down, n_up, P0)
        q = cfg.manual_quantity
        S = cfg.account.stress_price or lines[0] * (1 - cfg.account.stress_ratio)
        ok, narrow = all_pairs_meet_net(lines, q, cfg.costs)
        selected = GridCandidate(
            episode_id=uuid.uuid4().hex[:12],
            P0=P0,
            atr20=atr20,
            atr_pct=atr20 / P0,
            k=0,
            width_down=0,
            width_up=0,
            delta=0,
            n_down=n_down,
            n_up=n_up,
            lines=lines,
            quantity_per_grid=q,
            initial_inventory=n_up * q,
            lower_buy_notional=sum(g * q for g in lines[:n_down]),
            D=D,
            q_budget=0,
            q_risk=0,
            stress_price=S,
            stress_loss=0,
            stress_loss_rate=0,
            narrowest_pair=narrow,
            feasible=ok,
            rejection_reason=None if ok else "手动方案未通过净收益检查",
        )
        all_cands = [selected]
    else:
        all_cands = generate_candidates(
            atr_hist,
            P0,
            cfg.account,
            cfg.costs,
            cfg.candidates,
            fixed_atr=cfg.fixed_atr if fixed_demo else anchor.atr,
            fixed_delta=cfg.fixed_delta,
            fixed_width_multiple=cfg.fixed_width_multiple,
        )
        selected = select_robust_candidate(all_cands)

    rejected = [
        {"k": c.k, "width": c.width_down, "reason": c.rejection_reason}
        for c in all_cands
        if not c.feasible
    ]

    if selected is None or not selected.feasible:
        reasons = {}
        for c in all_cands:
            r = c.rejection_reason or "未知"
            reasons[r] = reasons.get(r, 0) + 1
        return {
            "ok": False,
            "error": "当前约束下无可行网格参数",
            "rejection_distribution": reasons,
            "rejected_candidates": rejected,
            "candidate_count": len(all_cands),
            "feasible_count": 0,
            "warnings": warnings
            + ["系统拒绝开网：请检查预算、费率、压力损失或增大间距候选"],
            "is_synthetic": is_synthetic,
            "P0": P0,
            "research_id": rid,
            "adjust_hints": [
                "增大间距倍数 k 可能改善最低佣金占比",
                "降低每格风险预算或提高压力损失上限（需用户明确接受）",
                "确认费率与滑点是否符合实际账户",
            ],
        }

    # 回测用整段数据（演示）；P3 再做 Walk-forward 样本外
    states, metrics, amb, amb_detail = run_three_scenarios(trade_df, selected, cfg.costs, cfg.account)

    if amb > 0.3:
        warnings.append("日线成交敏感：两路径差异较大，结果可信度已降级展示")
    cons = metrics["conservative"].final_equity
    opt = metrics["optimistic"].final_equity
    if abs(opt - cons) / max(cfg.account.budget, 1) > 0.05:
        warnings.append("保守与乐观情景终值差异超过预算的 5%，请谨慎解读中性情景")

    # P3 Walk-forward（时间顺序）；短数据自动降级窗口并警告
    # Walk-forward 只在正式回测区间内滚动；预热 K 线仅供首个窗口之前的 ATR 使用
    wf = run_walk_forward(trade_df, cfg.account, cfg.costs, cfg.candidates, warmup=warmup_for_wf(warmup, df, anchor.trading_start_index))
    warnings.extend(wf.get("warnings") or [])
    if wf.get("window_count", 0) == 0:
        warnings.append("Walk-forward 未产生有效窗口")

    out_dir = export_research_run(
        cfg,
        rid,
        df,
        source,
        is_synthetic,
        raw_sha,
        selected,
        all_cands,
        states,
        metrics,
        warnings,
        amb,
        walkforward=wf,
        extra={
            "anchor": anchor_info,
            "ambiguity": amb_detail,
        },
    )

    # 前端图表序列
    neutral = states["neutral"]
    equity_series = [
        {
            "date": d.trading_date.isoformat(),
            "equity": round(d.equity, 2),
            "cash": round(d.cash, 2),
            "quantity": d.quantity,
            "price": d.mark_price,
            "drawdown": None,
        }
        for d in neutral.daily
    ]
    # 回撤
    peak = equity_series[0]["equity"] if equity_series else 0
    for row in equity_series:
        peak = max(peak, row["equity"])
        row["drawdown"] = round(1 - row["equity"] / peak, 6) if peak else 0

    price_series = [
        {
            "date": (r.date.date().isoformat() if hasattr(r.date, "date") else str(r.date)[:10]),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
        }
        for r in df.itertuples()
    ]

    return {
        "ok": True,
        "research_id": rid,
        "result_dir": str(out_dir),
        "is_synthetic": is_synthetic,
        "data_source": source,
        "P0": P0,
        "selected": selected.model_dump(),
        "scenarios": {k: v.model_dump() for k, v in metrics.items()},
        "equity_series": equity_series,
        "price_series": price_series,
        "trades": [
            {
                "date": f.trading_date.isoformat(),
                "side": f.side,
                "qty": f.qty,
                "price": f.price,
                "fee": f.fee,
                "reason": f.reason,
            }
            for f in neutral.fills
            if f.reason != "init"
        ],
        "warnings": warnings,
        "candidate_count": len(all_cands),
        "feasible_count": sum(1 for c in all_cands if c.feasible),
        "rejected_candidates": rejected,
        "ambiguous_bar_ratio": amb,
        "ambiguity": amb_detail,
        "anchor": anchor_info,
        "accounting_mode": cfg.accounting_mode.value,
        "price_basis": cfg.data.price_basis.value,
        "code_version": CODE_VERSION,
        "walkforward": wf,
    }


WARMUP_CALENDAR_DAYS = 120


def _load_warmup(cfg: ResearchConfig, df: pd.DataFrame, is_synthetic: bool, warnings: list[str]) -> pd.DataFrame:
    """取回测首日之前的 K 线，仅用于 ATR 预热与锚点说明；不进入回测成交。

    真实数据：向扶摇请求首日之前约 120 个自然日（受扶摇约 5 年可用范围限制）。
    示例数据：内置示例序列从请求起点开始，没有更早数据。
    """
    cols = list(df.columns)
    empty = pd.DataFrame(columns=cols)
    if df.empty:
        return empty
    first = pd.Timestamp(df.iloc[0]["date"])
    if is_synthetic:
        return empty
    warm_start = (first - pd.Timedelta(days=WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    warm_end = (first - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        wdf, _, _ = fetch_daily_bars(
            cfg.data.thscode, warm_start, warm_end, cfg.data.price_basis.value, use_synthetic=False
        )
    except FuyaoDataError as e:
        warnings.append(f"未能获取回测开始前的预热 K 线（{e.category}），ATR 预热将只使用区间内开头的数据。")
        return empty
    wdf = wdf[pd.to_datetime(wdf["date"]) < first].sort_values("date").reset_index(drop=True)
    return wdf[cols] if len(wdf) else empty


def warmup_for_wf(warmup: pd.DataFrame | None, df: pd.DataFrame, start_idx: int) -> pd.DataFrame:
    parts = []
    if warmup is not None and len(warmup):
        parts.append(warmup)
    if start_idx > 0:
        parts.append(df.iloc[:start_idx])
    if not parts:
        return pd.DataFrame(columns=list(df.columns))
    return pd.concat(parts, ignore_index=True)

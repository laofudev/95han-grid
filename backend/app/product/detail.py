"""单只 ETF 详情：适用性评分 + 回测 + 分仓建议 + 收益模拟 + 配置单 + 交割单 + 极端测算。

全页共用同一套「窗口内 Alpha 最高」参数（配置单 / 模拟 / 交割 / 极端 / 手动对比）。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.data.fuyao import beijing_today, fetch_daily_bars, fetch_etf_ticker_map
from backend.app.data.quality import validate_bars
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, SettlementRule
from backend.app.product.alpha_search import buffer_pct_for_window
from backend.app.product.chip_center import estimate_chip_center
from backend.app.product.config_sheet import build_config_sheet
from backend.app.product.delivery import build_delivery_sheet
from backend.app.product.grid_profit import build_grid_profit
from backend.app.product.extreme import extreme_scenarios
from backend.app.product.manual_step import compare_manual_step
from backend.app.product.settlement_infer import infer_settlement
from backend.app.product.window_backtest import run_product_window
from backend.app.scan.hard_gates import check_hard_gates
from backend.app.scan.recent_state import compute_recent_state
from backend.app.scan.evidence import evaluate_recent_oos
from backend.app.scan.score import score_etf
from backend.app.scan.universe import load_universe


SCORE_LABELS = [
    (0.85, "很适合做网格（研究口径）"),
    (0.70, "比较适合做网格"),
    (0.55, "一般，可以试着做"),
    (0.40, "勉强能做，留意破网"),
    (0.0, "当前不太适合硬做"),
]


def _score_label(score: Optional[float]) -> str:
    if score is None:
        return "暂无评分"
    for thr, lab in SCORE_LABELS:
        if score >= thr:
            return lab
    return "适配性偏弱"


def _apply_user_capital(
    account: AccountConfig,
    *,
    available_cash: Optional[float],
    current_holdings: Optional[int],
) -> AccountConfig:
    """手册：持仓股数填网格仓（底仓另算填 0），可用资金填网格预算。"""
    data = account.model_dump()
    if available_cash is not None and available_cash > 0:
        data["budget"] = float(available_cash)
        # 预留与费用缓冲按比例缩放，避免大资金时约束过紧/过松
        scale = float(available_cash) / max(account.budget, 1.0)
        data["reserve_cash"] = round(account.reserve_cash * scale, 2)
        data["fee_buffer"] = round(account.fee_buffer * scale, 2)
    # current_holdings 在配置单建议里作参考，不改 AccountConfig
    del current_holdings
    return AccountConfig(**data)


def run_detail(
    thscode: str,
    account: AccountConfig,
    costs: CostConfig,
    *,
    window_days: int = 90,
    start: Optional[str] = None,
    end: Optional[str] = None,
    use_synthetic: bool = False,
    space: Optional[CandidateSpace] = None,
    manual_buy_pct: Optional[float] = None,
    manual_sell_pct: Optional[float] = None,
    manual_slices: Optional[int] = None,
    mode: str = "daily",  # daily | intraday
    asymmetric: bool = False,
    available_cash: Optional[float] = None,
    current_holdings: Optional[int] = None,
    minute_scale: int = 5,
) -> dict[str, Any]:
    space = space or CandidateSpace()
    today = beijing_today()
    end = end or today.isoformat()
    start = start or "2022-01-04"
    from backend.app.domain.symbols import normalize_thscode

    thscode = normalize_thscode(thscode)
    mode = "intraday" if mode == "intraday" else "daily"

    name = thscode
    category = "未分类"
    uni = load_universe()
    for it in uni["items"]:
        if it["thscode"] == thscode:
            name = it.get("name") or name
            category = it.get("category") or category
            break
    if not use_synthetic and mode == "daily":
        try:
            tmap = fetch_etf_ticker_map()
            if thscode in tmap:
                name = tmap[thscode].get("name") or name
        except Exception:
            pass

    # 交收：用户未强制时按类别推断
    if account.settlement == SettlementRule.T1:
        inferred = infer_settlement(category, thscode)
        if inferred != account.settlement and mode == "intraday":
            account = account.model_copy(update={"settlement": inferred})

    account = _apply_user_capital(
        account, available_cash=available_cash, current_holdings=current_holdings
    )

    warnings: list[str] = []
    df = None
    data_source = "fuyao"
    bar_unit = "day"
    intraday_meta: dict[str, Any] = {}

    if mode == "intraday":
        from backend.app.data.sina_mins import SinaMinsError, fetch_sina_mins, trading_day_count

        try:
            df, meta, w = fetch_sina_mins(thscode, scale=minute_scale)
            warnings.extend(w)
            intraday_meta = {
                "scale": minute_scale,
                "rows": meta.get("rows"),
                "start": meta.get("start"),
                "end": meta.get("end"),
                "source": meta.get("source"),
                "trading_days": trading_day_count(df),
            }
            data_source = "sina_mins"
            bar_unit = "minute"
            # 分时窗口：手册 7/15/20 天；若仍传 30/90/365 则夹到可用交易日
            if window_days in (30, 90, 365):
                # 前端日线默认值误传入时，映射到分时常用窗
                window_days = {30: 15, 90: 15, 365: 20}.get(window_days, 15)
        except SinaMinsError as e:
            return {
                "ok": False,
                "error": f"分时数据不可用：{e.message}。未伪造分钟数据。",
                "thscode": thscode,
                "name": name,
                "mode": "intraday_hf",
                "mode_label": "分时高频版",
                "intraday_available": False,
            }
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "error": f"分时数据拉取失败：{e}。未伪造分钟数据。",
                "thscode": thscode,
                "name": name,
                "mode": "intraday_hf",
                "mode_label": "分时高频版",
                "intraday_available": False,
            }
    else:
        try:
            df, meta, w = fetch_daily_bars(thscode, start, end, use_synthetic=use_synthetic)
            warnings.extend(w)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e), "thscode": thscode, "name": name}
        data_source = "synthetic" if use_synthetic else "fuyao"

    assert df is not None
    min_rows = 30 if mode == "intraday" else 60
    qr = validate_bars(df, min_rows=min_rows)
    if not qr.ok and mode == "daily":
        return {
            "ok": False,
            "error": "；".join(qr.issues),
            "thscode": thscode,
            "name": name,
            "warnings": warnings,
        }

    # 适用性评分：日线用原扫描证据；分时用 Alpha/震荡次数近似（标明为我们的近似）
    scored = None
    score_100 = None
    score_comment = "暂无评分"
    components_display: list[dict[str, Any]] = []
    suitability_framing = ""

    if mode == "daily":
        hard = check_hard_gates(df, account, costs, space)
        recent = compute_recent_state(df)
        evidence = evaluate_recent_oos(df, account, costs, space, oos_days=max(window_days, 63))
        scored = score_etf(
            hard_passed=hard.passed, hard_reasons=hard.reasons, recent=recent, evidence=evidence
        )
        score_100 = None if scored["score"] is None else round(scored["score"] * 100)
        score_comment = _score_label(scored["score"])
        suitability_framing = (
            "评分由公开权重的子项加权得到；分数高只说明最近研究窗口更像震荡、网格证据更好，"
            "不是稳赚承诺。手册未公开其评分公式，本评分是我们的研究近似。"
        )
        for key, comp in (scored.get("components") or {}).items():
            components_display.append(
                {
                    "key": key,
                    "label": {
                        "recent_range_fit": "最近震荡拟合",
                        "oos_net_return": "样本外净收益",
                        "oos_drawdown": "样本外回撤控制",
                        "in_band": "价格在网格区间内时间",
                        "path_clarity": "日线路径清晰度",
                        "scenario_agreement": "三情景一致性",
                    }.get(key, key),
                    "score": comp.get("score"),
                    "weight": comp.get("weight"),
                    "weighted": comp.get("weighted"),
                    "raw": {k: v for k, v in comp.items() if k not in ("score", "weight", "weighted")},
                }
            )
    else:
        suitability_framing = (
            "分时适用性评分：用窗口超额 Alpha、成交次数与资金利用率构造的近似分，"
            "手册未公开算法，不能声称与竞品一致。"
        )

    chip = estimate_chip_center(df if mode == "daily" else _daily_agg(df), lookback=60)

    window = run_product_window(
        df,
        account,
        costs,
        space,
        window_days=window_days,
        asymmetric=asymmetric,
        bar_unit=bar_unit,
    )

    # —— 统一参数：全部来自 window 选中的 candidate ——
    config_sheet = None
    extreme = None
    delivery = None
    grid_profit = None
    sim = None
    backtest_blurb = None
    manual = None
    match = None

    if window.get("ok"):
        state = window.pop("state")
        cand = window.pop("candidate")
        match = cand
        pm = window["product_metrics"]
        util = pm["capital_utilization"]
        alpha = pm["alpha"]
        trades = window.get("trade_count") or len(window.get("fills") or [])
        backtest_blurb = (
            f"在约 {window['window_days']} 个{'交易日' if mode == 'daily' else '交易日（分钟线）'}窗口内，"
            f"资金利用率约 {util:.1%} 时，网格全账户收益 {pm['full_account_return']:+.2%}，"
            f"相对满仓持有超额（Alpha）{alpha:+.2%}；约 {trades} 笔；"
            f"ROIC {pm['roic']:+.2%}。"
            "参数按窗口内超额 Alpha 最高选取；以上为历史研究估算，不是收益承诺。"
        )

        # 分时近似评分
        if mode == "intraday":
            score_100, score_comment, components_display = _approx_intraday_score(pm, trades)

        # 权益序列日期：分钟线用 bar 时间戳对齐
        equity_series = window["equity_series"]
        if bar_unit == "minute" and len(equity_series) == len(
            df.iloc[-len(equity_series) :] if len(df) >= len(equity_series) else df
        ):
            # 已由引擎按 bar 产出；补充时间若被截成日
            pass

        prices_by_date = {e["date"]: e["price"] for e in equity_series}
        delivery = build_delivery_sheet(
            state,
            prices_by_date=prices_by_date,
            buy_hold_final=pm["benchmark_final"],
            budget=account.budget,
            lot=account.lot_size,
            bar_timestamps=[e["date"] for e in equity_series],
            bar_unit=bar_unit,
        )
        npth = window.get("neutral_path") or {}
        if delivery is not None and npth:
            delivery = dict(delivery)
            delivery["path_note"] = npth.get("note")
            delivery["display_path"] = npth.get("display_path")
            delivery["equity_avg"] = npth.get("equity_avg")
            delivery["equity_display_path"] = npth.get("equity_olhc")
        sim = {
            "metrics": pm,
            "equity_series": equity_series,
            "fills": window["fills"],
            "test_start": window["test_start"],
            "test_end": window["test_end"],
            "deployed": window["deployed"],
            "selection_rule": window.get("selection_rule"),
            "trade_count": trades,
        }

        last = df.iloc[-1]
        cur_px = float(last["close"])
        cur_date = str(pd.Timestamp(last["date"]))
        if mode == "daily":
            cur_date = str(pd.Timestamp(last["date"]).date())

        buf = window.get("buffer_pct") or buffer_pct_for_window(window_days)
        bd = window.get("buy_delta") or cand.delta
        sd = window.get("sell_delta") or cand.delta
        config_sheet = build_config_sheet(
            cand,
            etf_name=name,
            etf_code=thscode,
            anchor_date=window["test_start"],
            window_end=window["test_end"],
            current_price=cur_px,
            current_price_date=cur_date,
            chip=chip if chip.get("ok") else None,
            buffer_pct=buf,
            buy_delta=bd,
            sell_delta=sd,
            asymmetric=asymmetric or abs(bd - sd) > 1e-12,
            budget=account.budget,
            trend_label=window.get("trend"),
        )
        # 用户已有持仓时，覆盖建议底仓展示
        if current_holdings is not None and current_holdings >= 0:
            config_sheet["user_current_holdings"] = int(current_holdings)
            if current_holdings > 0:
                config_sheet["suggested_initial_inventory"] = int(current_holdings)

        grid_profit = build_grid_profit(cand, state, costs, buy_delta=bd, sell_delta=sd)

        extreme = extreme_scenarios(cand, budget=account.budget, costs=costs)
        extreme["assumption"] = "以当前预算、约 50% 底仓设计、资金切分约 6 笔为参照的理论路径"

        # 手动步长：与系统同一套窗口 bars
        test_start = window["test_start"]
        test_end = window["test_end"]
        if bar_unit == "day":
            mask = (pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d") >= test_start[:10]) & (
                pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d") <= test_end[:10]
            )
            bars = df.loc[mask].reset_index(drop=True)
        else:
            from backend.app.data.sina_mins import slice_last_trading_days

            bars = slice_last_trading_days(df, window["window_days"])

        if manual_buy_pct is not None and manual_sell_pct is not None:
            slices = manual_slices if manual_slices is not None else (cand.n_down + cand.n_up)
            if len(bars) >= 5:
                manual = compare_manual_step(
                    bars,
                    cand,
                    account,
                    costs,
                    buy_delta=manual_buy_pct / 100.0,
                    sell_delta=manual_sell_pct / 100.0,
                    n_slices=int(slices),
                )
                # 修正 system 侧展示买卖步长（可能非对称）
                if manual.get("ok"):
                    manual["system"]["buy_pct"] = round(bd * 100, 4)
                    manual["system"]["sell_pct"] = round(sd * 100, 4)
        else:
            manual = {
                "ok": True,
                "hint": "步长%与分仓笔数可留空由系统寻优；填写后可对比手动方案。",
                "system_defaults": {
                    "buy_pct": round(bd * 100, 4),
                    "sell_pct": round(sd * 100, 4),
                    "n_slices": cand.n_down + cand.n_up,
                },
            }
    else:
        backtest_blurb = window.get("reason") or "窗口回测失败"

    per_trade = None
    if match is not None:
        per_trade = match.quantity_per_grid
    elif window.get("ok"):
        per_trade = window["deployed"]["quantity_per_grid"]

    allocation = {
        "chip": chip,
        "advice": chip.get("advice") if chip.get("ok") else "筹码中枢暂不可用。",
        "suggested_position_hint": chip.get("position_hint") if chip.get("ok") else "半仓",
        "quantity_per_grid": per_trade,
        "budget": account.budget,
        "available_cash": available_cash,
        "current_holdings": current_holdings,
        "note": (
            f"建议每笔网格交易约 {per_trade} 份。" if per_trade else "暂无每笔数量。"
        ),
    }

    return {
        "ok": True,
        "thscode": thscode,
        "name": name,
        "category": category,
        "mode": "intraday_hf" if mode == "intraday" else "daily_robust",
        "mode_label": "分时高频版" if mode == "intraday" else "日线稳健版",
        "intraday_available": True,
        "intraday_meta": intraday_meta or None,
        "intraday_note": (
            None
            if mode != "intraday"
            else "基于新浪免费分钟 K 线回测；深度受单次约 1970 根限制；失败时不会伪造。"
        ),
        "window_days": window.get("window_days") if window.get("ok") else window_days,
        "requested_window_days": window_days,
        "asymmetric": asymmetric,
        "settlement": account.settlement.value,
        "data_source": data_source,
        "is_synthetic": use_synthetic and mode == "daily",
        "price_basis": "forward_adjusted" if mode == "daily" else "unadjusted_intraday",
        "warnings": warnings,
        "suitability": {
            "score_100": score_100,
            "score_01": None if scored is None else scored.get("score"),
            "label": score_comment,
            "status": None if scored is None else scored.get("status"),
            "summary": None if scored is None else scored.get("summary"),
            "reasons": [] if scored is None else (scored.get("reasons") or []),
            "components": components_display,
            "framing": suitability_framing,
        },
        "backtest_blurb": backtest_blurb,
        "allocation": allocation,
        "simulation": sim,
        "config_sheet": config_sheet,
        "delivery": delivery,
        "grid_profit": grid_profit,
        "extreme": extreme,
        "anchor_comparison": window.get("anchor_comparison") if isinstance(window, dict) else None,
        "manual_step": manual,
        "window_meta": {
            "ok": window.get("ok"),
            "reason": window.get("reason"),
            "test_start": window.get("test_start"),
            "test_end": window.get("test_end"),
            "selection_rule": window.get("selection_rule"),
            "selection_note": window.get("selection_note"),
            "band_center": window.get("band_center"),
            "buy_delta": window.get("buy_delta"),
            "sell_delta": window.get("sell_delta"),
            "buffer_pct": window.get("buffer_pct"),
            "search_stats": window.get("search_stats"),
            "search_boundary": window.get("search_boundary"),
            "search_boundary_note": window.get("search_boundary_note"),
            "search_space": window.get("search_space"),
            "step_rationale": window.get("step_rationale"),
            "atr20": window.get("atr20"),
            "atr_pct": window.get("atr_pct"),
            "atr_source": window.get("atr_source"),
            "vol_step_max": window.get("vol_step_max"),
            "selected_k": window.get("selected_k"),
            "selection_constraints": window.get("selection_constraints"),
            "initial_position": window.get("initial_position"),
            "anchor_comparison": window.get("anchor_comparison"),
            "primary_anchor_kind": window.get("primary_anchor_kind"),
            "neutral_path": window.get("neutral_path"),
            # 对照腿（中枢）边界警告，便于详情页单独展示
            "comparison_search_boundary": ((window.get("anchor_comparison") or {}).get("center_anchor") or {}).get("search_boundary"),
            "comparison_search_boundary_note": ((window.get("anchor_comparison") or {}).get("center_anchor") or {}).get("search_boundary_note"),
        }
        if isinstance(window, dict)
        else None,
        "disclaimer": (
            "历史回测不代表未来表现。参数按窗口内超额 Alpha 选取，不是收益承诺。"
            "请独立核验交易规则、费用与数据口径。"
        ),
    }


def _daily_agg(mins: pd.DataFrame) -> pd.DataFrame:
    """分钟线聚合成日线，供筹码中枢估算。"""
    w = mins.copy()
    w["day"] = pd.to_datetime(w["date"]).dt.strftime("%Y-%m-%d")
    rows = []
    for day, g in w.groupby("day", sort=True):
        rows.append(
            {
                "date": pd.Timestamp(day),
                "open": float(g["open"].iloc[0]),
                "high": float(g["high"].max()),
                "low": float(g["low"].min()),
                "close": float(g["close"].iloc[-1]),
                "volume": float(g["volume"].sum()),
                "amount": float(g["amount"].sum()) if "amount" in g.columns else float(g["volume"].sum()),
            }
        )
    return pd.DataFrame(rows)


def _approx_intraday_score(pm: dict, trades: int) -> tuple[int, str, list[dict]]:
    """手册未公开评分；用 Alpha / 利用率 / 成交活跃度近似。"""
    alpha = float(pm.get("alpha") or 0)
    util = float(pm.get("capital_utilization") or 0)
    win = float(pm.get("win_rate") or 0.5)
    # 成交次数适中更好（太多可能步长过密）
    trade_score = min(1.0, trades / 40.0) if trades < 80 else max(0.3, 1.0 - (trades - 80) / 120.0)
    alpha_score = max(0.0, min(1.0, (alpha + 0.05) / 0.15))
    util_score = max(0.0, min(1.0, util / 0.7))
    total = 0.45 * alpha_score + 0.25 * win + 0.15 * util_score + 0.15 * trade_score
    score_100 = int(round(total * 100))
    label = _score_label(total)
    comps = [
        {"key": "alpha", "label": "窗口超额 Alpha", "score": alpha_score, "weight": 0.45, "weighted": 0.45 * alpha_score, "raw": {"alpha": alpha}},
        {"key": "win_rate", "label": "胜率", "score": win, "weight": 0.25, "weighted": 0.25 * win, "raw": {}},
        {"key": "utilization", "label": "资金利用率", "score": util_score, "weight": 0.15, "weighted": 0.15 * util_score, "raw": {"util": util}},
        {"key": "trades", "label": "成交活跃度", "score": trade_score, "weight": 0.15, "weighted": 0.15 * trade_score, "raw": {"trades": trades}},
    ]
    return score_100, label, comps

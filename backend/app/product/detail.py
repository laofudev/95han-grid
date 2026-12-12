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
from backend.app.product.config_sheet import build_config_sheet, build_live_candidate
from backend.app.product.delivery import build_delivery_sheet
from backend.app.product.grid_profit import build_grid_profit
from backend.app.product.extreme import extreme_scenarios
from backend.app.product.manual_step import compare_manual_step, humanize_reason, validate_manual_inputs
from backend.app.product.settlement_infer import resolve_settlement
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


NOT_FOUND_HINT = "暂不支持该标的或找不到该 ETF，请检查 6 位代码与市场后缀（如 510300.SH）。"


def public_error(msg: Any) -> str:
    """对外报错：去掉数据供应商名称与内部业务码，换成中性提示。"""
    s = str(msg or "加载失败")
    if any(k in s for k in ("不支持该标的", "找不到该基金", "Fund not found", "3001")):
        return NOT_FOUND_HINT
    if "Key" in s and ("无效" in s or "未配置" in s):
        return "行情数据服务暂不可用，请稍后再试。"
    if "过于频繁" in s:
        return "行情数据请求过于频繁，请稍后再试。"
    if "无法连接" in s:
        return "暂时连不上行情数据服务，请检查网络后重试。"
    if "参数错误" in s:
        return "代码或日期格式有误：" + NOT_FOUND_HINT
    import re

    s = s.replace("扶摇", "行情数据源")
    s = re.sub(r"（?(HTTP \d+，)?业务 code [^）)]*[）)]?", "", s)
    return s


def validate_user_capital(available_cash: Optional[float], current_holdings: Optional[float]) -> Optional[str]:
    """可用资金必须 > 0；当前持仓不能为负、必须是整数。合法返回 None。"""
    import math

    if available_cash is not None:
        try:
            v = float(available_cash)
        except (TypeError, ValueError):
            return "可用资金需要填数字（单位：元），例如 100000。"
        if not math.isfinite(v) or v <= 0:
            return "可用资金必须大于 0 元（例如 100000）；不填则按默认 10 万元测算。"
    if current_holdings is not None:
        try:
            h = float(current_holdings)
        except (TypeError, ValueError):
            return "当前持仓需要填整数份数，没有持仓填 0。"
        if not math.isfinite(h) or h < 0:
            return "当前持仓不能为负数；没有持仓请填 0。"
        if h != int(h):
            return "当前持仓需要填整数份数，没有持仓填 0。"
    return None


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
    requested_window_days = window_days

    cap_err = validate_user_capital(available_cash, current_holdings)
    if cap_err:
        return {"ok": False, "error": cap_err, "error_kind": "invalid_input", "thscode": thscode, "name": thscode}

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

    # 交收：用户未强制时按品种推断（日线 / 分时统一；跨境、商品、债券等为 T+0）
    account = resolve_settlement(account, category, thscode)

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
                "error": public_error(f"分时数据不可用：{e.message}。未伪造分钟数据。"),
                "thscode": thscode,
                "name": name,
                "mode": "intraday_hf",
                "mode_label": "分时高频版",
                "intraday_available": False,
            }
        except Exception as e:  # noqa: BLE001
            return {
                "ok": False,
                "error": public_error(f"分时数据拉取失败：{e}。未伪造分钟数据。"),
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
            return {"ok": False, "error": public_error(e), "thscode": thscode, "name": name}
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

    window = run_product_window(
        df,
        account,
        costs,
        space,
        window_days=window_days,
        asymmetric=asymmetric,
        bar_unit=bar_unit,
        with_oos=True,
    )
    oos_block = window.get("oos") if window.get("ok") else None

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
        evidence = _patch_evidence_with_same_rule_oos(evidence, oos_block)
        scored = score_etf(
            hard_passed=hard.passed, hard_reasons=hard.reasons, recent=recent, evidence=evidence
        )
        score_100 = None if scored["score"] is None else round(scored["score"] * 100)
        score_comment = _score_label(scored["score"])
        suitability_framing = (
            "评分由公开权重的子项加权得到；分数高只说明最近研究窗口更像震荡、网格证据更好，"
            "不是收益承诺。手册未公开其评分公式，本评分是我们的研究近似。"
            "「样本外净收益」「样本外回撤控制」两项取自下方同口径样本外验证（前窗选参 → 本窗验证），"
            "与页面展示的网格参数是同一套选参规则。"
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
        gnc = pm.get("grid_net_contribution")
        heff = pm.get("holding_effect")
        split_txt = (
            f"其中仓位效应（少持仓抗跌 / 少涨）{heff:+.2%}、网格操作净贡献 {gnc:+.2%}；"
            if gnc is not None and heff is not None
            else ""
        )
        backtest_blurb = (
            f"在约 {window['window_days']} 个{'交易日' if mode == 'daily' else '交易日（分钟线）'}窗口内，"
            f"峰值资金利用率约 {util:.1%} 时，网格全账户收益 {pm['full_account_return']:+.2%}，"
            f"相对满仓持有超额（Alpha）{alpha:+.2%}；{split_txt}约 {trades} 笔；"
            f"ROIC {pm['roic']:+.2%}。"
            "参数按窗口内超额 Alpha 较高选取（窗口内寻优）；以上为历史研究估算，不是收益承诺。"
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
            open0=(window.get("initial_position") or {}).get("first_bar_open"),
            costs=costs,
        )
        npth = window.get("neutral_path") or {}
        if delivery is not None and npth:
            delivery = dict(delivery)
            delivery["path_note"] = npth.get("note")
            delivery["display_path"] = npth.get("display_path")
            delivery["equity_avg"] = npth.get("equity_avg")
            delivery["equity_display_path"] = npth.get("equity_olhc")
            eq_avg = npth.get("equity_avg")
            eq_disp = npth.get("equity_olhc")
            delivery["dual_path"] = {
                "equity_avg": eq_avg,
                "equity_ohlc": npth.get("equity_ohlc"),
                "equity_olhc": eq_disp,
                "equity_diff": None if eq_avg is None or eq_disp is None else round(float(eq_disp) - float(eq_avg), 2),
                "return_avg": None if eq_avg is None else round(float(eq_avg) / account.budget - 1.0, 6),
                "return_display": None if eq_disp is None else round(float(eq_disp) / account.budget - 1.0, 6),
                "trade_count_avg": npth.get("trade_count_avg"),
                "trade_count_ohlc": npth.get("trade_count_ohlc"),
                "trade_count_olhc": npth.get("trade_count_olhc"),
                "rows_trade_count": len([r for r in (delivery.get("rows") or []) if r.get("reason") != "init"]),
                "grid_cycles_ohlc": npth.get("grid_cycles_ohlc"),
                "grid_cycles_olhc": npth.get("grid_cycles_olhc"),
                "explain": (
                    "上方卡片按 O-H-L-C 与 O-L-H-C 两条日内路径的平均计算；本交割单只能展开其中一条具体路径（O-L-H-C），"
                    "同一根 K 线里先到高点还是先到低点会改变成交顺序与笔数，所以两者期末权益和成交笔数可能不同。"
                ),
            }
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
        live_cand, live_reason = build_live_candidate(
            cand, cur_px, buy_delta=bd, sell_delta=sd, account=account, costs=costs
        )
        config_sheet = build_config_sheet(
            cand,
            live_candidate=(live_cand, live_reason),
            mode_label="分时高频版" if mode == "intraday" else "日线稳健版",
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
            account=account,
            costs=costs,
            user_holdings=current_holdings,
            available_cash=available_cash,
        )

        # 每格利润 / 极端测算与配置单同一套：最新收盘价基准 + 重算后的每格份数与底仓；
        # 「回测实际完成的网格来回」仍取自回测成交记录（回测锚点与回测份数）。
        grid_profit = build_grid_profit(live_cand, state, costs, buy_delta=bd, sell_delta=sd)
        grid_profit["basis"] = "latest_close"
        grid_profit["backtest_quantity_per_grid"] = cand.quantity_per_grid
        grid_profit["backtest_anchor_price"] = cand.P0
        if grid_profit.get("ok"):
            grid_profit["note"] = (
                f"按配置单参数估算（基准价 = 最新收盘价 {live_cand.P0}、每格 {live_cand.quantity_per_grid} 份）："
                + grid_profit.get("note", "")
            )
        if isinstance(grid_profit.get("realized"), dict):
            grid_profit["realized"]["basis_note"] = (
                f"回测实际来回按回测锚点 {cand.P0}、每格 {cand.quantity_per_grid} 份成交；"
                f"上方估算按配置单最新收盘价 {live_cand.P0}、每格 {live_cand.quantity_per_grid} 份。"
            )
        if config_sheet.get("small_capital_warning"):
            grid_profit["small_capital_warning"] = config_sheet["small_capital_warning"]

        extreme = extreme_scenarios(live_cand, budget=account.budget, costs=costs)
        extreme["basis"] = "latest_close"
        extreme["assumption"] = (
            f"与配置单同一套参数：基准价 = 最新收盘价 {live_cand.P0}，底仓 {live_cand.initial_inventory} 份、"
            f"资金切分 {live_cand.n_down + live_cand.n_up} 笔、每格 {live_cand.quantity_per_grid} 份，按格线依次触价的理论路径"
        )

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

        manual_err = None
        if manual_buy_pct is not None or manual_sell_pct is not None or manual_slices is not None:
            manual_err = validate_manual_inputs(manual_buy_pct, manual_sell_pct, manual_slices)
        if manual_err:
            manual = {"ok": False, "reason": manual_err, "error_kind": "invalid_input"}
        elif manual_buy_pct is not None and manual_sell_pct is not None:
            slices = manual_slices if manual_slices is not None else (cand.n_down + cand.n_up)
            if len(bars) < 5:
                manual = {"ok": False, "reason": "回测窗口 K 线太少，暂时无法做手动步长对比。"}
            else:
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
        backtest_blurb = humanize_reason(window.get("reason"), account) or "窗口回测失败"

    per_trade = None
    if config_sheet is not None:
        per_trade = config_sheet.get("quantity_per_grid")
    elif match is not None:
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
        "backtest_quantity_per_grid": match.quantity_per_grid if match is not None else None,
        "note": (
            (
                f"建议每笔网格交易约 {per_trade} 份（与配置单一致，按最新收盘价重算）"
                + (
                    f"；历史回测里每笔为 {match.quantity_per_grid} 份（按回测锚点 {match.P0} 计算，仅用于历史验证）。"
                    if match is not None and match.quantity_per_grid != per_trade
                    else "。"
                )
            )
            if per_trade
            else "暂无每笔数量。"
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
        "requested_window_days": requested_window_days,
        "actual_window_days": window.get("window_days") if window.get("ok") else window_days,
        "window_note": (
            f"分时模式使用最近 {window.get('window_days') if window.get('ok') else window_days} 个交易日的分钟线"
            f"（你选择的是 {requested_window_days} 天；分时数据深度有限，按分时常用窗口计算）。"
            if mode == "intraday" and requested_window_days != (window.get("window_days") if window.get("ok") else window_days)
            else None
        ),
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
        "in_band_ratio": window.get("in_band_ratio"),
        "idle_cash_ratio": window.get("idle_cash_ratio"),
        "max_idle_streak_ratio": window.get("max_idle_streak_ratio"),
        "in_band_fallback": bool(window.get("in_band_fallback")),
        "in_band_warning": window.get("in_band_warning"),
        "oos_validation": oos_block,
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
            "step_floor_override": window.get("step_floor_override"),
            "atr20": window.get("atr20"),
            "atr_pct": window.get("atr_pct"),
            "atr_source": window.get("atr_source"),
            "atr_note": window.get("atr_note"),
            "trend_ref": window.get("trend_ref"),
            "pre_window_bars": window.get("pre_window_bars"),
            "grid_cycles_min": window.get("grid_cycles_min"),
            "grid_cycles_avg": window.get("grid_cycles_avg"),
            "init_lot_sells_avg": window.get("init_lot_sells_avg"),
            "vol_step_max": window.get("vol_step_max"),
            "selected_k": window.get("selected_k"),
            "selection_constraints": window.get("selection_constraints"),
            "in_band_ratio": window.get("in_band_ratio"),
            "idle_cash_ratio": window.get("idle_cash_ratio"),
            "in_band_fallback": bool(window.get("in_band_fallback")),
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
        {"key": "win_rate", "label": "跑赢满仓天数占比", "score": win, "weight": 0.25, "weighted": 0.25 * win, "raw": {}},
        {"key": "utilization", "label": "资金利用率", "score": util_score, "weight": 0.15, "weighted": 0.15 * util_score, "raw": {"util": util}},
        {"key": "trades", "label": "成交活跃度", "score": trade_score, "weight": 0.15, "weighted": 0.15 * trade_score, "raw": {"trades": trades}},
    ]
    return score_100, label, comps


def _patch_evidence_with_same_rule_oos(evidence: dict[str, Any], oos: Optional[dict[str, Any]]) -> dict[str, Any]:
    """适用性评分的样本外分项改用同口径样本外（与页面网格参数同一套选参规则），不再混用旧研究引擎。"""
    ev = dict(evidence or {})
    if oos and oos.get("ok"):
        o = oos.get("oos") or {}
        ev["neutral_return"] = o.get("full_account_return")
        ev["neutral_mdd"] = o.get("max_drawdown")
        ev["oos_source"] = "same_rule_prev_window"
    else:
        ev["neutral_return"] = None
        ev["neutral_mdd"] = None
        ev["oos_source"] = "unavailable"
        ev["oos_unavailable_reason"] = (oos or {}).get("reason") or "同口径样本外不可用"
    return ev

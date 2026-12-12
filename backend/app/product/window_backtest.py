"""固定窗口产品回测：按窗口内超额 Alpha 较高选参，波段基准价取首日开盘。

主口径锚点 = 回测段第一根 K 线开盘价（窗口开始时已知，无前视）。
步长上限用回测窗开始前 20 个交易日的日线 ATR20（分时模式同样用日线 ATR，由分钟线聚合）；
非对称模式的趋势也只看窗前（窗前最后收盘 vs 窗前 20 日均线）。
中枢锚点（成交额加权，用了整个窗口价格）仅作对照参考。
中性情景 = O-H-L-C 与 O-L-H-C 双路径平均。
同一套参数供收益模拟 / 交割单 / 手动对比使用；配置单另按最新收盘价重建格线。
同口径样本外：紧邻本窗之前的等长窗口按同一规则选参，原样拿到本窗验证。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.backtest.scenarios import buy_hold_final, run_three_scenarios
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, GridCandidate
from backend.app.product.alpha_search import (
    asymmetric_deltas,
    buffer_pct_for_window,
    search_max_alpha,
)
from backend.app.product.manual_step import build_manual_candidate
from backend.app.product.metrics_ext import enrich_metrics_with_prices, in_band_warning, product_return_metrics
from backend.app.research.indicators import atr_at_end

PRE_ATR_WINDOW = 20


def daily_agg(mins: pd.DataFrame) -> pd.DataFrame:
    """分钟线聚合成日线（开=首根开、高低=极值、收=末根收）。"""
    if mins is None or mins.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "amount"])
    w = mins.copy()
    w["_day"] = pd.to_datetime(w["date"]).dt.strftime("%Y-%m-%d")
    rows = []
    for day, g in w.groupby("_day", sort=True):
        rows.append(
            {
                "date": pd.Timestamp(day),
                "open": float(g["open"].iloc[0]),
                "high": float(g["high"].max()),
                "low": float(g["low"].min()),
                "close": float(g["close"].iloc[-1]),
                "volume": float(g["volume"].sum()) if "volume" in g.columns else 0.0,
                "amount": float(g["amount"].sum()) if "amount" in g.columns else 0.0,
            }
        )
    return pd.DataFrame(rows)


def pre_window_context(pre_daily: pd.DataFrame, anchor: float, *, daily_from_minutes: bool = False) -> dict[str, Any]:
    """回测窗开始前的日线：算 ATR20（步长尺度）与趋势参考（非对称用），全部无前视。

    窗前不足 21 根时用可用的窗前段（至少 3 根）估计并写明；更少则返回 atr=None，由调用方兜底。
    """
    pre = pre_daily.reset_index(drop=True) if pre_daily is not None else pd.DataFrame()
    n = int(len(pre))
    src_prefix = "daily_pre_window" if daily_from_minutes else "pre_window"
    kind = "日线（由分钟线聚合）" if daily_from_minutes else "日线"
    out: dict[str, Any] = {"pre_bars": n, "atr": None, "atr_source": None, "atr_note": None, "trend_ref": None}
    if n >= 3:
        tail = pre.tail(PRE_ATR_WINDOW + 1)
        win = min(PRE_ATR_WINDOW, len(tail) - 1) if len(tail) > PRE_ATR_WINDOW else max(2, len(tail) - 1)
        try:
            atr = atr_at_end(tail, win)
        except Exception:  # noqa: BLE001
            atr = None
        if atr and atr > 0:
            out["atr"] = float(atr)
            if win >= PRE_ATR_WINDOW:
                out["atr_source"] = f"{src_prefix}_atr20"
                out["atr_note"] = (
                    f"步长上限用回测窗开始前 {PRE_ATR_WINDOW} 个交易日的{kind} ATR20，窗口开始时已知，无前视。"
                )
            else:
                out["atr_source"] = f"{src_prefix}_atr{win}_partial"
                out["atr_note"] = (
                    f"回测窗开始前只有 {n} 根{kind}，ATR 按窗前 {win} 根估计（不足 20 根，仍无前视）。"
                )
        closes = pre["close"].astype(float).tail(PRE_ATR_WINDOW)
        if len(closes) >= 3:
            out["trend_ref"] = {
                "price": round(float(closes.iloc[-1]), 6),
                "center": round(float(closes.mean()), 6),
                "bars": int(len(closes)),
                "source": "pre_window_close_vs_ma",
                "note": f"窗前最后收盘 vs 窗前 {len(closes)} 日收盘均线",
            }
    if out["atr"] is None:
        out["atr_note"] = (
            f"回测窗开始前可用{kind}不足（{n} 根），步长尺度退回用窗内 K 线估计（含前视，仅兜底）。"
        )
    del anchor
    return out


def _day_keys(df: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")


def split_windows(work: pd.DataFrame, window_days: int, bar_unit: str, offset_windows: int = 0) -> Optional[tuple[pd.DataFrame, pd.DataFrame, bool]]:
    """切出 (窗前日线, 回测窗 bars, 窗前是否由分钟线聚合)。offset_windows=1 表示往前挪一个等长窗口。"""
    if bar_unit == "minute":
        keys = _day_keys(work)
        uniq = sorted(keys.unique())
        end = len(uniq) - offset_windows * window_days
        start = end - window_days
        if start < 0 or end <= 0:
            return None
        test_days = set(uniq[start:end])
        test = work[keys.isin(test_days)].reset_index(drop=True)
        pre_min = work[keys < uniq[start]].reset_index(drop=True)
        return daily_agg(pre_min), test, True
    n = len(work)
    end = n - offset_windows * window_days
    start = end - window_days
    if start < 0:
        return None
    return work.iloc[:start].reset_index(drop=True), work.iloc[start:end].reset_index(drop=True), False



def _fill_bar_index(f: Any, equity_series: list) -> Optional[int]:
    """成交所在 K 线序号（与 equity_series 对齐）。

    回测内核在每根 K 线处理完后给本根新产生的成交打上 bar_index；分时同一交易日有多根
    5 分钟 K 线，用它可以把 B/S 标记落到实际成交的那一根。初始底仓在首根 K 线开盘成交，
    内核未记录时记为 0。
    """
    bi = getattr(f, "bar_index", None)
    if bi is None and getattr(f, "reason", "") == "init":
        bi = 0
    if bi is None:
        return None
    bi = int(bi)
    if 0 <= bi < len(equity_series):
        return bi
    return None


def run_product_window(
    df: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    space: CandidateSpace | None = None,
    *,
    window_days: int = 90,
    asof_index: Optional[int] = None,
    asymmetric: bool = False,
    bar_unit: str = "day",
    fast: bool = False,
    with_oos: bool = False,
    daily_atr_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """对日线：window_days = 交易日数；对分钟线：window_days = 交易日数（截取全日分钟）。

    with_oos=True 时额外跑同口径样本外（前窗选参 → 本窗验证），详情页使用。
    """
    del space  # 产品窗改用百分比×切分寻优；保留参数兼容旧调用
    work = df.reset_index(drop=True)
    if asof_index is not None:
        work = work.iloc[: asof_index + 1].copy()

    if bar_unit == "minute":
        from backend.app.data.sina_mins import slice_last_trading_days, trading_day_count

        avail_days = trading_day_count(work)
        if avail_days < max(3, min(window_days, 5)):
            return {
                "ok": False,
                "reason": f"分钟线交易日不足（当前约 {avail_days} 日，需要约 {window_days} 日）",
            }
        use_days = min(window_days, avail_days)
        test = slice_last_trading_days(work, use_days)
        hist_note = f"分钟线最近 {use_days} 个交易日"
        sp = split_windows(work, use_days, "minute")
        pre_daily = sp[0] if sp else pd.DataFrame()
        pre_from_minutes = True
    else:
        if len(work) < window_days + 5:
            return {
                "ok": False,
                "reason": f"历史不足以切出 {window_days} 日窗口（当前 {len(work)} 根）",
            }
        test = work.iloc[-window_days:].reset_index(drop=True)
        use_days = int(len(test))
        hist_note = f"日线最近 {use_days} 根"
        pre_daily = work.iloc[:-window_days].reset_index(drop=True)
        pre_from_minutes = False

    current_price = float(test.iloc[-1]["close"])
    fo_anchor = first_bar_open(test)
    if fo_anchor is None:
        return {
            "ok": False,
            "reason": "回测段首根 K 线无有效开盘价，无法用首日开盘锚点选参",
            "test_start": str(pd.Timestamp(test.iloc[0]["date"]).date()) if len(test) else None,
            "test_end": str(pd.Timestamp(test.iloc[-1]["date"]).date()) if len(test) else None,
        }
    # 步长尺度：回测窗开始前 20 个交易日的日线 ATR20（真无前视；分时模式也用日线 ATR）。
    # 非对称趋势：窗前最后收盘 vs 窗前 20 日均线。
    if daily_atr_override is not None and daily_atr_override.get("atr"):
        pre_ctx = dict(daily_atr_override)
    else:
        pre_ctx = pre_window_context(pre_daily, fo_anchor, daily_from_minutes=pre_from_minutes)
    search = search_max_alpha(
        test,
        account,
        costs,
        P0=fo_anchor,
        asymmetric=asymmetric,
        atr=pre_ctx.get("atr"),
        atr_source=pre_ctx.get("atr_source"),
        atr_note=pre_ctx.get("atr_note"),
        trend_ref=pre_ctx.get("trend_ref"),
    )
    if not search.get("ok"):
        return {
            "ok": False,
            "reason": search.get("reason") or "寻优失败",
            "band_center": search.get("band_center"),
            "test_start": str(pd.Timestamp(test.iloc[0]["date"]).date()) if len(test) else None,
            "test_end": str(pd.Timestamp(test.iloc[-1]["date"]).date()) if len(test) else None,
        }

    deployed: GridCandidate = search["candidate"]
    # 正式指标用三情景中性（与旧 API 字段兼容）；选参阶段只用中性加速。
    # 首页与详情页都用同一套细步长档位（DEFAULT_STEP_PCTS × DEFAULT_SLICES）；
    # fast 仅表示「产品页不展示的歧义 K 线统计可跳过」，不再改变搜索档位。
    del fast
    states, metrics, amb, amb_detail = run_three_scenarios(
        test, deployed, costs, account, compute_ambiguity=False
    )
    neutral_state = states["neutral"]
    neutral_meta = (amb_detail or {}).get("neutral_dual_path") or {}
    display_state = states.get("neutral_display") or neutral_state
    bh = metrics["neutral"].buy_hold_final
    prod = product_return_metrics(neutral_state, bh)
    prices = [float(x) for x in test["close"].tolist()]
    prod = enrich_metrics_with_prices(
        prod, neutral_state, prices, account.budget, account.lot_size, open0=fo_anchor, costs=costs,
        lower=deployed.lines[0], upper=deployed.lines[-1],
    )
    in_band_fallback = bool(search.get("in_band_fallback"))
    band_warning = in_band_warning(prod.get("in_band_ratio"), in_band_fallback)

    eq0 = neutral_state.initial_equity or account.budget
    p0_nav = prices[0] if prices else 1.0
    equity_series = []
    n = min(len(neutral_state.daily), len(test))
    for i in range(n):
        d = neutral_state.daily[i]
        # 分钟线用原始 K 线时间戳，避免同日多根被截成同一天
        bar_ts = test.iloc[i]["date"]
        if hasattr(bar_ts, "isoformat"):
            date_str = bar_ts.isoformat()
        else:
            date_str = str(bar_ts)
        equity_series.append(
            {
                "date": date_str,
                "equity": round(d.equity, 2),
                "equity_nav": round(d.equity / eq0, 6),
                "cash": round(d.cash, 2),
                "quantity": d.quantity,
                "price": round(d.mark_price, 6),
                "price_nav": round(d.mark_price / p0_nav, 6) if p0_nav else None,
            }
        )

    fills = []
    init_fill_info = None
    for f in display_state.fills:
        td = f.trading_date
        if f.reason == "init":
            # 初始底仓：按窗口首根 K 线开盘价成交；日期格式与其它成交一致
            init_fill_info = {
                "date": td.isoformat() if hasattr(td, "isoformat") else str(td),
                "bar_index": _fill_bar_index(f, equity_series),
                "side": f.side,
                "price": f.price,
                "qty": f.qty,
                "fee": round(f.fee, 2),
                "reason": f.reason,
            }
            fills.append(init_fill_info)
            continue
        fills.append(
            {
                "date": td.isoformat() if hasattr(td, "isoformat") else str(td),
                "bar_index": _fill_bar_index(f, equity_series),
                "side": f.side,
                "price": f.price,
                "qty": f.qty,
                "fee": round(f.fee, 2),
                "reason": f.reason,
            }
        )

    center = search["band_center"]
    buf = buffer_pct_for_window(use_days if bar_unit == "day" else use_days * 2)
    # 日线 30/90/365 映射；分钟用交易日近似
    if bar_unit == "day":
        buf = buffer_pct_for_window(window_days)

    test_start = equity_series[0]["date"][:10] if equity_series else str(pd.Timestamp(test.iloc[0]["date"]).date())
    test_end = equity_series[-1]["date"][:10] if equity_series else str(pd.Timestamp(test.iloc[-1]["date"]).date())

    # 对照：中枢锚点。主口径已是首日开盘；这里用窗口价格波动中枢独立再搜一次作参考。
    anchor_comparison = build_anchor_comparison(
        test,
        account,
        costs,
        main_search=search,
        main_alpha=prod["alpha"],
        asymmetric=asymmetric,
        current_price=current_price,
        first_bar_label=test_start,
    )

    oos = None
    if with_oos:
        try:
            oos = run_same_rule_oos(
                work,
                use_days,
                bar_unit,
                account,
                costs,
                asymmetric=asymmetric,
                test=test,
                test_pre_ctx=pre_ctx,
                in_sample={
                    "full_account_return": prod.get("full_account_return"),
                    "alpha": prod.get("alpha"),
                    "grid_net_contribution": prod.get("grid_net_contribution"),
                    "benchmark_return": prod.get("benchmark_return"),
                    "trade_count": search["trade_count"],
                    "grid_cycles_min": search.get("grid_cycles_min"),
                    "buy_delta": search["buy_delta"],
                    "sell_delta": search["sell_delta"],
                    "n_slices": search["n_slices"],
                    "max_drawdown": metrics["neutral"].max_drawdown,
                    "in_band_ratio": prod.get("in_band_ratio"),
                    "idle_cash_ratio": prod.get("idle_cash_ratio"),
                },
            )
        except Exception as e:  # noqa: BLE001
            oos = {"ok": False, "reason": f"样本外验证异常：{type(e).__name__}"}

    return {
        "ok": True,
        "window_days": use_days,
        "requested_window_days": window_days,
        "bar_unit": bar_unit,
        "hist_note": hist_note,
        "train_start": None,  # 手册口径为在窗寻优，无独立训练窗
        "train_end": None,
        "test_start": test_start,
        "test_end": test_end,
        "band_center": center,
        "buffer_pct": buf,
        "selection_rule": search["selection_rule"],
        "selection_note": search["selection_note"],
        "search_boundary": search.get("search_boundary"),
        "search_boundary_note": search.get("search_boundary_note"),
        "search_space": search.get("search_space"),
        "step_rationale": search.get("step_rationale"),
        "step_floor_override": search.get("step_floor_override"),
        "atr20": search.get("atr20"),
        "atr_pct": search.get("atr_pct"),
        "atr_source": search.get("atr_source"),
        "atr_note": search.get("atr_note"),
        "trend_ref": search.get("trend_ref"),
        "pre_window_bars": pre_ctx.get("pre_bars"),
        "vol_step_max": search.get("vol_step_max"),
        "selected_k": search.get("selected_k"),
        "selection_constraints": search.get("selection_constraints"),
        "in_band_ratio": prod.get("in_band_ratio"),
        "idle_cash_ratio": prod.get("idle_cash_ratio"),
        "max_idle_streak_ratio": prod.get("max_idle_streak_ratio"),
        "in_band_fallback": in_band_fallback,
        "in_band_warning": band_warning,
        "asymmetric": asymmetric,
        "buy_delta": search["buy_delta"],
        "sell_delta": search["sell_delta"],
        "trend": search.get("trend"),
        "deployed": _cand_brief(
            deployed,
            anchor_date=test_start,
            buy_delta=search["buy_delta"],
            sell_delta=search["sell_delta"],
        ),
        "train_selected": {
            "delta": deployed.delta,
            "buy_delta": search["buy_delta"],
            "sell_delta": search["sell_delta"],
            "n_slices": search["n_slices"],
            "P0": deployed.P0,
            "anchor_date": test_start,
            "rule": search["selection_rule"],
        },
        "redeploy_note": None,
        "product_metrics": prod,
        "scenario_neutral": metrics["neutral"].model_dump(),
        "ambiguous_bar_ratio": amb,
        "ambiguity": {k: amb_detail[k] for k in ("ratio_all", "ratio_event_days", "definition") if k in amb_detail},
        "equity_series": equity_series,
        "fills": fills,
        "trade_count": search["trade_count"],
        "grid_cycles_min": search.get("grid_cycles_min"),
        "grid_cycles_avg": search.get("grid_cycles_avg"),
        "init_lot_sells_avg": neutral_meta.get("init_lot_sells_avg"),
        "oos": oos,
        "initial_position": {
            "fill": init_fill_info,
            "first_bar_open": float(test.iloc[0]["open"]),
            "first_bar_close": float(test.iloc[0]["close"]),
            "grid_slots": int(deployed.n_down + deployed.n_up),
            "held_slots": int(init_fill_info["qty"] // deployed.quantity_per_grid) if init_fill_info and deployed.quantity_per_grid else 0,
            "note": (
                "初始底仓在回测窗第一根 K 线开盘时按开盘价（计 1 跳滑点）买入；底仓槽位 = 卖出目标线高于该开盘价的槽位"
                "（开盘价上方挂卖单所需的底仓）。波段基准价（网格线锚点）同为首日开盘价。"
                + ("T+1 品种首日买入的底仓次一交易日才可卖出。" if account.settlement.value == "T+1" else "T+0 品种底仓当日可卖。")
            ),
        },
        "search_stats": search.get("search_stats"),
        "anchor_comparison": anchor_comparison,
        "primary_anchor_kind": "first_bar_open",
        "neutral_path": {
            "method": neutral_meta.get("method"),
            "paths": neutral_meta.get("paths"),
            "display_path": neutral_meta.get("display_path"),
            "equity_ohlc": neutral_meta.get("equity_ohlc"),
            "equity_olhc": neutral_meta.get("equity_olhc"),
            "equity_avg": neutral_meta.get("equity_avg"),
            "trade_count_ohlc": neutral_meta.get("trade_count_ohlc"),
            "trade_count_olhc": neutral_meta.get("trade_count_olhc"),
            "trade_count_avg": neutral_meta.get("trade_count_avg"),
            "grid_cycles_ohlc": neutral_meta.get("grid_cycles_ohlc"),
            "grid_cycles_olhc": neutral_meta.get("grid_cycles_olhc"),
            "note": neutral_meta.get("note"),
        },
        "candidate": deployed,
        "state": display_state,  # 交割单 / 买卖点用单路径；指标已按双路径平均写入 product_metrics
        "state_metrics": neutral_state,
    }


def _cand_brief(
    c: GridCandidate,
    anchor_date: str,
    buy_delta: float | None = None,
    sell_delta: float | None = None,
) -> dict[str, Any]:
    bd = buy_delta if buy_delta is not None else c.delta
    sd = sell_delta if sell_delta is not None else c.delta
    return {
        "P0": c.P0,
        "anchor_date": anchor_date,
        "delta": c.delta,
        "buy_delta": bd,
        "sell_delta": sd,
        "k": c.k,
        "n_down": c.n_down,
        "n_up": c.n_up,
        "fund_slices": c.n_down + c.n_up,
        "quantity_per_grid": c.quantity_per_grid,
        "initial_inventory": c.initial_inventory,
        "lines": c.lines,
        "lower": c.lines[0] if c.lines else None,
        "upper": c.lines[-1] if c.lines else None,
        "stress_loss": c.stress_loss,
        "stress_loss_rate": c.stress_loss_rate,
        "stress_price": c.stress_price,
    }


ANCHOR_COMPARISON_NOTE = (
    "主口径用首日开盘锚点：回测段第一根 K 线开盘价，窗口开始时已知，无前视；"
    "选参、配置单、榜单排序都按这一锚点。"
    "中枢锚点（成交额加权收盘均价）用了整个回测窗口的价格，窗口开始时并不知道，仅作参考对照。"
    "两者超额 Alpha 的差距反映事后知道中枢带来的差异。以上均为历史回测，不代表未来。"
)


def first_bar_open(test: pd.DataFrame) -> Optional[float]:
    """回测段第一根 K 线的开盘价。"""
    if test is None or len(test) == 0 or "open" not in test.columns:
        return None
    v = test.iloc[0]["open"]
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if not (v > 0) or v != v:
        return None
    return v


def _side(label: str, kind: str, anchor_price: Optional[float], *, ok: bool, alpha=None,
          buy_delta=None, sell_delta=None, n_slices=None, reason=None, anchor_date=None,
          search_boundary=None, search_boundary_note=None, is_primary: bool = False) -> dict[str, Any]:
    return {
        "ok": ok,
        "label": label,
        "anchor_kind": kind,
        "anchor_price": None if anchor_price is None else round(float(anchor_price), 6),
        "anchor_date": anchor_date,
        "alpha": None if alpha is None else float(alpha),
        "buy_delta": None if buy_delta is None else float(buy_delta),
        "sell_delta": None if sell_delta is None else float(sell_delta),
        "fund_slices": None if n_slices is None else int(n_slices),
        "reason": reason,
        "search_boundary": search_boundary,
        "search_boundary_note": search_boundary_note,
        "is_primary": bool(is_primary),
    }


def build_anchor_comparison(
    test: pd.DataFrame,
    account: AccountConfig,
    costs: CostConfig,
    *,
    main_search: dict[str, Any],
    main_alpha: float,
    asymmetric: bool = False,
    current_price: Optional[float] = None,
    first_bar_label: Optional[str] = None,
) -> dict[str, Any]:
    """首日开盘锚点（主口径） vs 中枢锚点（对照，独立再搜一次）。"""
    fo = first_bar_open(test)
    fo_side = _side(
        "首日开盘锚点（主口径）",
        "first_bar_open",
        main_search.get("anchor_price") if fo is not None else None,
        ok=True,
        alpha=main_alpha,
        buy_delta=main_search.get("buy_delta"),
        sell_delta=main_search.get("sell_delta"),
        n_slices=main_search.get("n_slices"),
        anchor_date=first_bar_label,
        search_boundary=main_search.get("search_boundary"),
        search_boundary_note=main_search.get("search_boundary_note"),
        is_primary=True,
    )

    center_info = main_search.get("band_center") or {}
    center_px = center_info.get("center")
    if center_px is None:
        center_side = _side(
            "中枢锚点（参考）",
            "window_band_center",
            None,
            ok=False,
            reason="无法估计波段中枢",
            is_primary=False,
        )
    else:
        try:
            # 与主口径共用同一 ATR 尺度，避免对照腿因 ATR 估计不同而不可比
            cmp_atr = main_search.get("atr20")
            cmp_search = search_max_alpha(
                test,
                account,
                costs,
                P0=float(center_px),
                asymmetric=asymmetric,
                current_price=current_price,
                atr=float(cmp_atr) if cmp_atr else None,
                atr_source=main_search.get("atr_source"),
                trend_ref=main_search.get("trend_ref"),
            )
        except Exception as e:  # noqa: BLE001
            cmp_search = {"ok": False, "reason": f"对照搜索异常：{type(e).__name__}"}
        if cmp_search.get("ok"):
            center_side = _side(
                "中枢锚点（参考）",
                "window_band_center",
                float(center_px),
                ok=True,
                alpha=cmp_search["alpha"],
                buy_delta=cmp_search.get("buy_delta"),
                sell_delta=cmp_search.get("sell_delta"),
                n_slices=cmp_search.get("n_slices"),
                search_boundary=cmp_search.get("search_boundary"),
                search_boundary_note=cmp_search.get("search_boundary_note"),
                is_primary=False,
            )
        else:
            center_side = _side(
                "中枢锚点（参考）",
                "window_band_center",
                float(center_px),
                ok=False,
                reason=cmp_search.get("reason"),
                is_primary=False,
            )

    gap = None
    if center_side["alpha"] is not None and fo_side["alpha"] is not None:
        gap = round(float(center_side["alpha"]) - float(fo_side["alpha"]), 6)
    return {
        "primary_anchor_kind": "first_bar_open",
        "center_anchor": center_side,
        "first_open_anchor": fo_side,
        "alpha_gap_center_minus_first_open": gap,
        "note": ANCHOR_COMPARISON_NOTE,
    }


OOS_NOTE = (
    "同口径样本外：用紧邻本回测窗之前的等长窗口，按与主口径完全相同的规则（窗前 ATR20 定尺度、"
    "首日开盘锚点、双路径平均、真闭环优先、计滑点）选出步长与份数，"
    "再原样拿到本回测窗（锚点 = 本窗首日开盘价）跑一遍。参数在本窗开始前就已确定，不含本窗信息。"
)


def run_same_rule_oos(
    work: pd.DataFrame,
    window_days: int,
    bar_unit: str,
    account: AccountConfig,
    costs: CostConfig,
    *,
    asymmetric: bool,
    test: pd.DataFrame,
    test_pre_ctx: dict[str, Any],
    in_sample: dict[str, Any],
) -> dict[str, Any]:
    """前窗选参 → 本窗样本外验证（同一套选参规则、同一套成本与执行口径）。"""
    sp = split_windows(work, window_days, bar_unit, offset_windows=1)
    if sp is None:
        return {"ok": False, "reason": "历史不足以切出前一个等长窗口", "note": OOS_NOTE, "in_sample": in_sample}
    prev_pre, prev, from_min = sp
    if len(prev) < 5:
        return {"ok": False, "reason": "前一个窗口 K 线过少", "note": OOS_NOTE, "in_sample": in_sample}
    prev_anchor = first_bar_open(prev)
    if prev_anchor is None:
        return {"ok": False, "reason": "前窗首根 K 线无有效开盘价", "note": OOS_NOTE, "in_sample": in_sample}
    prev_ctx = pre_window_context(prev_pre, prev_anchor, daily_from_minutes=from_min)
    s_prev = search_max_alpha(
        prev,
        account,
        costs,
        P0=prev_anchor,
        asymmetric=asymmetric,
        atr=prev_ctx.get("atr"),
        atr_source=prev_ctx.get("atr_source"),
        atr_note=prev_ctx.get("atr_note"),
        trend_ref=prev_ctx.get("trend_ref"),
    )
    train_start = str(pd.Timestamp(prev.iloc[0]["date"]).date())
    train_end = str(pd.Timestamp(prev.iloc[-1]["date"]).date())
    base = {
        "note": OOS_NOTE,
        "train_start": train_start,
        "train_end": train_end,
        "test_start": str(pd.Timestamp(test.iloc[0]["date"]).date()),
        "test_end": str(pd.Timestamp(test.iloc[-1]["date"]).date()),
        "in_sample": in_sample,
    }
    if not s_prev.get("ok"):
        return {**base, "ok": False, "reason": f"前窗选参失败：{s_prev.get('reason')}"}
    step = float(s_prev["base_step"])
    n_slices = int(s_prev["n_slices"])
    bd, sd, trend = step, step, "symmetric"
    if asymmetric:
        tr = test_pre_ctx.get("trend_ref") or {}
        if tr.get("price") and tr.get("center"):
            bd, sd, trend = asymmetric_deltas(step, current_price=float(tr["price"]), center=float(tr["center"]))
        else:
            trend = "neutral_no_pre_window"
    anchor = first_bar_open(test)
    cand = build_manual_candidate(
        float(anchor), bd, sd, n_slices, account, costs, atr=test_pre_ctx.get("atr")
    )
    train_info = {
        "base_step": step,
        "buy_delta": bd,
        "sell_delta": sd,
        "n_slices": n_slices,
        "trend": trend,
        "train_alpha": s_prev.get("alpha"),
        "train_full_account_return": (s_prev.get("product_metrics") or {}).get("full_account_return"),
        "train_atr_pct": s_prev.get("atr_pct"),
        "train_atr_source": s_prev.get("atr_source"),
        # 前窗选参与主口径同一条规则：优先网内占比 ≥ 50%，没有达标候选时兜底
        "train_in_band_ratio": s_prev.get("in_band_ratio"),
        "train_idle_cash_ratio": s_prev.get("idle_cash_ratio"),
        "train_in_band_fallback": bool(s_prev.get("in_band_fallback")),
    }
    if not cand.feasible:
        return {
            **base,
            "ok": False,
            "selected": train_info,
            "reason": f"前窗选出的步长在本窗锚点下不可行：{cand.rejection_reason}",
        }
    states, metrics, _amb, amb_detail = run_three_scenarios(
        test, cand, costs, account, compute_ambiguity=False
    )
    nst = states["neutral"]
    nmeta = (amb_detail or {}).get("neutral_dual_path") or {}
    prod = product_return_metrics(nst, metrics["neutral"].buy_hold_final)
    prices = [float(x) for x in test["close"].tolist()]
    prod = enrich_metrics_with_prices(
        prod, nst, prices, account.budget, account.lot_size, open0=float(anchor), costs=costs,
        lower=cand.lines[0], upper=cand.lines[-1],
    )
    oos_metrics = {
        "full_account_return": prod.get("full_account_return"),
        "alpha": prod.get("alpha"),
        "grid_net_contribution": prod.get("grid_net_contribution"),
        "static_base_return": prod.get("static_base_return"),
        "benchmark_return": prod.get("benchmark_return"),
        "trade_count": int(round(float(nmeta.get("trade_count_avg") or 0))),
        "grid_cycles_min": nmeta.get("grid_cycles_min"),
        "max_drawdown": metrics["neutral"].max_drawdown,
        "quantity_per_grid": cand.quantity_per_grid,
        "in_band_ratio": prod.get("in_band_ratio"),
        "idle_cash_ratio": prod.get("idle_cash_ratio"),
    }
    def _diff(k: str) -> Optional[float]:
        a, b = oos_metrics.get(k), in_sample.get(k)
        if a is None or b is None:
            return None
        return round(float(a) - float(b), 6)
    return {
        **base,
        "ok": True,
        "selected": train_info,
        "oos": oos_metrics,
        "decay": {
            "alpha": _diff("alpha"),
            "full_account_return": _diff("full_account_return"),
            "grid_net_contribution": _diff("grid_net_contribution"),
        },
        "same_params_as_in_sample": bool(
            abs(step - float(in_sample.get("buy_delta") or -1)) < 1e-12
            and n_slices == int(in_sample.get("n_slices") or -1)
        ),
    }

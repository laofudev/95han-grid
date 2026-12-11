"""固定窗口产品回测：按窗口内超额 Alpha 最高选参，波段基准价取首日开盘。

主口径锚点 = 回测段第一根 K 线开盘价（窗口开始时已知，无前视）。
中枢锚点（成交额加权，用了整个窗口价格）仅作对照参考。
中性情景 = O-H-L-C 与 O-L-H-C 双路径平均。
同一套参数供配置单 / 收益模拟 / 交割单 / 手动对比使用。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from backend.app.backtest.scenarios import buy_hold_final, run_three_scenarios
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, GridCandidate
from backend.app.product.alpha_search import (
    buffer_pct_for_window,
    search_max_alpha,
)
from backend.app.product.metrics_ext import enrich_metrics_with_prices, product_return_metrics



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
) -> dict[str, Any]:
    """对日线：window_days = 交易日数；对分钟线：window_days = 交易日数（截取全日分钟）。"""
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
        # 中枢用测试窗本身
        hist_note = f"分钟线最近 {use_days} 个交易日"
    else:
        if len(work) < window_days + 5:
            return {
                "ok": False,
                "reason": f"历史不足以切出 {window_days} 日窗口（当前 {len(work)} 根）",
            }
        test = work.iloc[-window_days:].reset_index(drop=True)
        use_days = int(len(test))
        hist_note = f"日线最近 {use_days} 根"

    current_price = float(test.iloc[-1]["close"])
    fo_anchor = first_bar_open(test)
    if fo_anchor is None:
        return {
            "ok": False,
            "reason": "回测段首根 K 线无有效开盘价，无法用首日开盘锚点选参",
            "test_start": str(pd.Timestamp(test.iloc[0]["date"]).date()) if len(test) else None,
            "test_end": str(pd.Timestamp(test.iloc[-1]["date"]).date()) if len(test) else None,
        }
    # 步长尺度用回测窗自身 ATR（search 内用窗内、末根之前的 K 线估计），
    # 与本窗波动相称；不用窗前预热 ATR——预热波段常更大，会把上限放得过宽。
    search = search_max_alpha(
        test,
        account,
        costs,
        P0=fo_anchor,
        asymmetric=asymmetric,
        current_price=current_price,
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
    prod = enrich_metrics_with_prices(prod, neutral_state, prices, account.budget, account.lot_size)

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
        "atr20": search.get("atr20"),
        "atr_pct": search.get("atr_pct"),
        "atr_source": search.get("atr_source"),
        "vol_step_max": search.get("vol_step_max"),
        "selected_k": search.get("selected_k"),
        "selection_constraints": search.get("selection_constraints"),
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
        "initial_position": {
            "fill": init_fill_info,
            "first_bar_open": float(test.iloc[0]["open"]),
            "first_bar_close": float(test.iloc[0]["close"]),
            "grid_slots": int(deployed.n_down + deployed.n_up),
            "held_slots": int(init_fill_info["qty"] // deployed.quantity_per_grid) if init_fill_info and deployed.quantity_per_grid else 0,
            "note": (
                "初始底仓在回测窗第一根 K 线开盘时按开盘价买入；底仓槽位 = 卖出目标线高于该开盘价的槽位"
                "（开盘价上方挂卖单所需的底仓）。波段基准价（网格线锚点）同为首日开盘价。"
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

"""首页：周期切换的超额收益榜 + 每日交易信号回顾；支持日线稳健 / 分时高频。"""
from __future__ import annotations

import multiprocessing
import os
import time
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Optional

import pandas as pd

from backend.app.data.fuyao import (
    FuyaoDataError,
    beijing_today,
    fetch_daily_bars,
    fetch_daily_bars_batch,
    fetch_etf_ticker_map,
)
from backend.app.data.quality import validate_bars
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.product.settlement_infer import resolve_settlement
from backend.app.product.ranking_tiers import (
    LOSS_REDUCED_SECTION_TITLE,
    reorder_signals_like_ranking,
    sort_ranking_by_tiers,
)
from backend.app.product.signals import build_signal_card
from backend.app.product.window_backtest import run_product_window
from backend.app.scan.universe import enrich_names_from_ticker_map, load_universe

WINDOW_CHOICES_DAILY = {30, 90, 365}
WINDOW_CHOICES_INTRADAY = {7, 15, 20}
# 待回测标的数不超过该值时不开进程池（spawn 启动一批解释器比直接算还慢）
SERIAL_MAX_ITEMS = 4


def resolve_home_workers(workers: Optional[int] = None) -> int:
    """并行进程数：显式参数 > 环境变量 GRID_HOME_WORKERS > min(4, CPU 核数)。"""
    if workers is not None:
        return max(1, int(workers))
    raw = os.getenv("GRID_HOME_WORKERS", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return max(1, min(4, os.cpu_count() or 2))


def _process_one(args: tuple) -> dict[str, Any]:
    """单只 ETF：选参回测 + 信号卡。模块顶层函数，只收轻量参数，可被 spawn 子进程 pickle。

    任何异常都只记成该只失败，不会拖垮整批。
    """
    code, base, category, df, account, costs, space, window_days, asymmetric, bar_unit = args
    try:
        # 日线 / 分时统一按品种推断 T+0 / T+1（跨境、商品、债券等为 T+0）
        acc = resolve_settlement(account, category, code)

        result = run_product_window(
            df, acc, costs, space, window_days=window_days, asymmetric=asymmetric, bar_unit=bar_unit, fast=True
        )
        if not result.get("ok"):
            return {"row": {**base, "ok": False, "reason": result.get("reason"), "alpha": None}, "card": None}

        pm = result["product_metrics"]
        row = {
            **base,
            "ok": True,
            "alpha": pm["alpha"],
            "full_account_return": pm["full_account_return"],
            "roic": pm["roic"],
            "benchmark_return": pm["benchmark_return"],
            "capital_utilization": pm["capital_utilization"],
            "win_rate": pm.get("win_rate"),
            "outperform_days_ratio": pm.get("win_rate"),
            "static_base_return": pm.get("static_base_return"),
            "grid_net_contribution": pm.get("grid_net_contribution"),
            "holding_effect": pm.get("holding_effect"),
            "grid_cycles_min": result.get("grid_cycles_min"),
            "in_band_ratio": result.get("in_band_ratio"),
            "idle_cash_ratio": result.get("idle_cash_ratio"),
            "in_band_fallback": bool(result.get("in_band_fallback")),
            "in_band_low": result.get("in_band_ratio") is not None and float(result["in_band_ratio"]) < 0.5,
            "in_band_warning": result.get("in_band_warning"),
            "atr_pct": result.get("atr_pct"),
            "atr_source": result.get("atr_source"),
            "max_drawdown": result["scenario_neutral"]["max_drawdown"],
            "test_start": result["test_start"],
            "test_end": result["test_end"],
            "window_days": result["window_days"],
            "delta": result["deployed"]["delta"],
            "buy_delta": result["deployed"].get("buy_delta"),
            "sell_delta": result["deployed"].get("sell_delta"),
            "quantity_per_grid": result["deployed"]["quantity_per_grid"],
            "fund_slices": result["deployed"].get("fund_slices"),
            "P0": result["deployed"]["P0"],
            "trade_count": result.get("trade_count"),
            "settlement": acc.settlement.value,
            # 主口径=首日开盘；对照=中枢锚点
            "anchor_comparison": result.get("anchor_comparison"),
            "first_open_anchor_alpha": ((result.get("anchor_comparison") or {}).get("first_open_anchor") or {}).get("alpha"),
            "center_anchor_alpha": ((result.get("anchor_comparison") or {}).get("center_anchor") or {}).get("alpha"),
            "P0_kind": "first_bar_open",
        }
        card = build_signal_card(
            thscode=code,
            name=base["name"],
            fills=result["fills"],
            equity_series=result["equity_series"],
            deployed=result["deployed"],
            product_metrics=pm,
        )
        return {"row": row, "card": card}
    except Exception as e:  # noqa: BLE001
        return {
            "row": {**base, "ok": False, "reason": f"回测异常（{type(e).__name__}），已跳过该只", "alpha": None},
            "card": None,
        }


def _run_work_items(work_items: list[tuple[int, tuple]], workers: int) -> list[tuple[int, dict[str, Any]]]:
    """返回 [(序号, 结果)]，序号与输入一致。workers<=1 或标的数 <=4 时在本进程串行（省掉 spawn 开销）。"""
    if workers <= 1 or len(work_items) <= SERIAL_MAX_ITEMS:
        return [(idx, _process_one(a)) for idx, a in work_items]

    done: dict[int, dict[str, Any]] = {}
    try:
        # spawn：在带后台线程的 uvicorn 进程里 fork 可能死锁，spawn 起全新解释器最稳
        ctx = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=min(workers, len(work_items)), mp_context=ctx) as ex:
            futs = [(idx, ex.submit(_process_one, a)) for idx, a in work_items]
            for idx, fut in futs:
                try:
                    done[idx] = fut.result()
                except Exception:  # noqa: BLE001  池崩溃 / 子进程被杀：这只退回主进程重算
                    pass
    except Exception:  # noqa: BLE001  无法起进程池（受限环境）：整批退回串行
        pass
    for idx, a in work_items:
        if idx not in done:
            done[idx] = _process_one(a)
    return [(idx, done[idx]) for idx, _ in work_items]


def run_home(
    account: AccountConfig,
    costs: CostConfig,
    *,
    window_days: int = 90,
    start: Optional[str] = None,
    end: Optional[str] = None,
    thscodes: Optional[list[str]] = None,
    use_synthetic: bool = False,
    space: Optional[CandidateSpace] = None,
    sleep_between_batches: float = 0.6,
    mode: str = "daily",
    asymmetric: bool = False,
    minute_scale: int = 5,
    workers: Optional[int] = None,
) -> dict[str, Any]:
    mode = "intraday" if mode == "intraday" else "daily"
    if mode == "daily" and window_days not in WINDOW_CHOICES_DAILY:
        return {"ok": False, "error": f"日线 window_days 仅支持 {sorted(WINDOW_CHOICES_DAILY)}"}
    if mode == "intraday" and window_days not in WINDOW_CHOICES_INTRADAY:
        # 兼容误传日线周期
        if window_days in WINDOW_CHOICES_DAILY:
            window_days = {30: 15, 90: 15, 365: 20}[window_days]
        else:
            return {"ok": False, "error": f"分时 window_days 仅支持 {sorted(WINDOW_CHOICES_INTRADAY)}"}

    space = space or CandidateSpace()
    today = beijing_today()
    end = end or today.isoformat()
    start = start or "2022-01-04"

    uni = load_universe()
    items = uni["items"]
    if thscodes:
        want = {c.strip().upper() for c in thscodes}
        items = [it for it in items if it["thscode"] in want]
        known = {it["thscode"] for it in items}
        for c in want:
            if c not in known:
                items.append({"thscode": c, "name": c, "category": "自定义"})

    list_note = ""
    if mode == "daily" and not use_synthetic:
        try:
            tmap = fetch_etf_ticker_map()
            items = enrich_names_from_ticker_map(items, tmap)
            list_note = f"已用扶摇 ETF 目录补全名称（约 {len(tmap)} 只）。"
        except Exception as e:  # noqa: BLE001
            list_note = f"扶摇目录不可用（{type(e).__name__}），沿用本地清单名称。"
    elif mode == "intraday":
        list_note = (
            f"分时高频版使用新浪 {minute_scale} 分钟 K 线（非官方，单次约 1970 根上限）；"
            "失败标的会明确报错，不伪造数据。"
        )

    codes = [it["thscode"] for it in items]
    meta = {it["thscode"]: it for it in items}
    bars_by: dict[str, pd.DataFrame] = {}
    fetch_errors: dict[str, str] = {}
    warnings: list[str] = []
    data_source = "fuyao"

    if mode == "intraday":
        from backend.app.data.sina_mins import SinaMinsError, fetch_sina_mins

        data_source = "sina_mins"
        for code in codes:
            try:
                df, _m, w = fetch_sina_mins(code, scale=minute_scale)
                bars_by[code] = df
                warnings.extend(w)
                time.sleep(0.15)  # 礼貌限速
            except SinaMinsError as e:
                fetch_errors[code] = e.message
            except Exception as e:  # noqa: BLE001
                fetch_errors[code] = str(e)
    elif use_synthetic:
        data_source = "synthetic"
        for code in codes:
            try:
                df, _, w = fetch_daily_bars(code, start, end, use_synthetic=True)
                bars_by[code] = df
                warnings.extend(w)
            except Exception as e:  # noqa: BLE001
                fetch_errors[code] = str(e)
    else:
        for i in range(0, len(codes), 10):
            chunk = codes[i : i + 10]
            try:
                got, w = fetch_daily_bars_batch(chunk, start, end)
                bars_by.update(got)
                warnings.extend(w)
            except FuyaoDataError as e:
                warnings.append(f"批量失败（{e.category}），改逐只：{','.join(chunk)}")
                for code in chunk:
                    try:
                        df, _, w = fetch_daily_bars(code, start, end, use_synthetic=False)
                        bars_by[code] = df
                        warnings.extend(w)
                    except FuyaoDataError as e2:
                        fetch_errors[code] = e2.message
            if i + 10 < len(codes) and sleep_between_batches > 0:
                time.sleep(sleep_between_batches)

    ranking = []
    signals = []
    signal_date = None
    bar_unit = "minute" if mode == "intraday" else "day"

    # 逐只回测：先在主进程里挑出「有行情、可回测」的标的，其余直接记失败；
    # 可回测的交给 _process_one（串行或多进程并行，输出一致），最后按清单顺序合并。
    outcomes: list[Optional[dict[str, Any]]] = [None] * len(codes)
    work_items: list[tuple[int, tuple]] = []
    for idx, code in enumerate(codes):
        m = meta[code]
        base = {"thscode": code, "name": m.get("name") or code, "category": m.get("category")}
        if code in fetch_errors:
            outcomes[idx] = {"row": {**base, "ok": False, "reason": fetch_errors[code], "alpha": None}, "card": None}
            continue
        df = bars_by.get(code)
        if df is None or df.empty:
            outcomes[idx] = {"row": {**base, "ok": False, "reason": "无行情", "alpha": None}, "card": None}
            continue
        if mode == "daily":
            qr = validate_bars(df, min_rows=min(60, window_days))
            if not qr.ok:
                outcomes[idx] = {
                    "row": {**base, "ok": False, "reason": "；".join(qr.issues[:2]), "alpha": None},
                    "card": None,
                }
                continue
        work_items.append(
            (idx, (code, base, m.get("category"), df, account, costs, space, window_days, asymmetric, bar_unit))
        )

    n_workers = resolve_home_workers(workers)
    for idx, out in _run_work_items(work_items, n_workers):
        outcomes[idx] = out

    for out in outcomes:
        ranking.append(out["row"])
        card = out.get("card")
        if card is not None:
            signals.append(card)
            signal_date = signal_date or card.get("date")

    sort_ranking_by_tiers(ranking)
    signals = reorder_signals_like_ranking(signals, ranking)

    if mode == "daily":
        period_label = {30: "近30个交易日", 90: "近90个交易日", 365: "近365个交易日"}.get(
            window_days, f"近{window_days}日"
        )
    else:
        period_label = {7: "近7个交易日", 15: "近15个交易日", 20: "近20个交易日"}.get(
            window_days, f"近{window_days}个交易日"
        )

    return {
        "ok": True,
        "mode": "intraday_hf" if mode == "intraday" else "daily_robust",
        "mode_label": "分时高频版" if mode == "intraday" else "日线稳健版",
        "intraday_available": True,
        "intraday_note": (
            None
            if mode == "daily"
            else f"新浪 {minute_scale} 分钟线；持仓周期按天计、适合不超过约一个月的高频网格。"
        ),
        "window_days": window_days,
        "period_label": period_label,
        "asymmetric": asymmetric,
        "data_source": data_source if not use_synthetic else "synthetic",
        "is_synthetic": use_synthetic and mode == "daily",
        "price_basis": "forward_adjusted" if mode == "daily" else "unadjusted_intraday",
        "universe_count": len(codes),
        "universe_note": (
            "手册写选取约 27～28 只热门指数 ETF；"
            f"当前用本地可编辑清单 {len(codes)} 只，涵盖常见宽基、行业、跨境与商品 ETF，可自行增删。"
        ),
        "ranking": ranking,
        "ranking_order": "segmented_by_full_account_return",
        "ranking_segments": {
            "positive": "整体收益（网格全账户收益率）> 0，段内按超额 Alpha 从高到低",
            "loss_reduced": "整体收益 ≤ 0，段内按超额 Alpha 从高到低；标「减少亏损」：比满仓持有亏得少，但整体仍亏",
            "failed": "回测失败，放最后",
        },
        "loss_reduced_section_title": LOSS_REDUCED_SECTION_TITLE,
        "signals": signals,
        "signal_date": signal_date,
        "list_note": list_note,
        "warnings": warnings[:30],
        "metric_definitions": {
            "alpha": "超额 Alpha = 网格全账户收益率 − 满仓持有基准收益率",
            "full_account_return": "全账户收益率含闲置现金",
            "roic": "ROIC = 网格收益金额 / 实际投入资金",
            "benchmark": "基准 = 窗口首根 K 线开盘价尽量满仓买入（扣同一套佣金与 1 跳滑点）后持有不动",
            "win_rate": "跑赢满仓天数占比 = 网格累计收益高于满仓持有的（日/bar）占比；不是单笔交易胜率",
            "grid_net_contribution": "网格净贡献 = 全账户收益 − 同一份初始底仓静态持有的收益；超额 Alpha = 仓位效应（少持仓抗跌）+ 网格净贡献",
            "static_base_return": "静态底仓收益 = 与网格相同的初始底仓在首日开盘买入后不动、其余现金闲置的全账户收益",
            "in_band_ratio": "网内占比 = 回测窗内收盘价落在网格区间内的 K 线占比；低于 50% 说明窗口里大部分时间价格在网格之外",
            "idle_cash_ratio": "空仓占比 = 回测窗内日终持仓为 0 的 K 线占比（双路径各自计算后取平均）",
            "signal": "回测模拟状态：回测账户在最后一个交易日的模拟成交，不是实盘买卖指令",
            "selection": "参数按窗口内首日开盘锚点、中性双路径平均下的超额 Alpha 较高者选取；步长不超过回测窗开始前 ATR20 的 2 倍；最窄格价差不足 5 个最小报价单位、或单格毛利盖不住往返佣金与滑点的档位不参与；优先两条路径都完成过「网格买入 → 卖出」闭环的候选；再优先价格停留在网格区间内的时间占比不低于 50% 的候选，没有任何候选达标时兜底并标「窗口单边」",
            "ranking_order": "榜单分两段：整体收益为正的在前，整体收益为负的在后并标「减少亏损」；各段内按超额 Alpha 从高到低",
            "anchor_comparison": (
                "超额 Alpha 主口径用首日开盘锚点（回测段第一根 K 线开盘价，窗口开始时已知，无前视）；"
                "中性情景为 O-H-L-C 与 O-L-H-C 双路径平均；"
                "步长按回测窗开始前 ATR20×最多 2 倍定尺度（研究报告口径），费用与 5 跳最小格距定下限。"
                "「中枢锚点超额」是把网格锚点换成窗口价格波动中枢后独立重新选参得到的参考超额；"
                "中枢用了整个窗口的价格。榜单排序只按主口径（首日开盘）。"
            ),
        },
        "disclaimer": (
            "榜单按历史窗口内 Alpha 寻优结果排序，不是最优、稳赚或投资建议；"
            "单边行情下网格可能跑输持有。"
        ),
    }

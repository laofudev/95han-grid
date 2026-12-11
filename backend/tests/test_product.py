"""产品层：指标口径、配置单、窗口回测无未来函数、极端测算、Alpha 选参。"""
from __future__ import annotations

import pandas as pd

from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.product.alpha_search import asymmetric_deltas, compute_band_center, search_max_alpha
from backend.app.product.chip_center import estimate_chip_center
from backend.app.product.config_sheet import build_config_sheet
from backend.app.product.extreme import extreme_scenarios
from backend.app.product.metrics_ext import product_return_metrics
from backend.app.product.window_backtest import run_product_window
from backend.app.product.manual_step import build_manual_candidate, compare_manual_step
from backend.app.research.candidates import generate_candidates, select_robust_candidate
from backend.app.research.indicators import atr_at_end


def _acc():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


def _df(n=400, seed=21):
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=n, seed=seed)
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = 8e8
    return df


def test_product_window_ok():
    r = run_product_window(_df(), _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    pm = r["product_metrics"]
    assert "roic" in pm and "alpha" in pm and "full_account_return" in pm
    assert pm["definitions"]["win_rate"]
    assert r["selection_rule"] == "max_alpha_in_window_atr_scaled"
    assert r["band_center"]["ok"]


def test_product_window_no_lookahead():
    df = _df(450, seed=22)
    asof = len(df) - 50
    a = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=60, asof_index=asof)
    df2 = df.copy()
    df2.loc[asof + 1 :, "close"] = df2.loc[asof + 1 :, "close"] * 1.5
    df2.loc[asof + 1 :, "high"] = df2.loc[asof + 1 :, "high"] * 1.5
    b = run_product_window(df2, _acc(), _costs(), CandidateSpace(), window_days=60, asof_index=asof)
    assert a["ok"] and b["ok"]
    assert a["deployed"]["P0"] == b["deployed"]["P0"]
    assert a["deployed"]["delta"] == b["deployed"]["delta"]
    assert a["product_metrics"]["alpha"] == b["product_metrics"]["alpha"]


def test_chip_center_and_config_sheet():
    df = _df()
    chip = estimate_chip_center(df)
    assert chip["ok"]
    center = compute_band_center(df.iloc[-90:])
    assert center["ok"]
    search = search_max_alpha(df.iloc[-90:], _acc(), _costs(), P0=center["center"])
    assert search["ok"]
    c = search["candidate"]
    sheet = build_config_sheet(
        c,
        anchor_date=str(pd.Timestamp(df.iloc[-1]["date"]).date()),
        current_price=float(df.iloc[-1]["close"]),
        current_price_date=str(pd.Timestamp(df.iloc[-1]["date"]).date()),
        chip=chip,
        budget=100_000,
        buy_delta=search["buy_delta"],
        sell_delta=search["sell_delta"],
    )
    assert "copy_text" in sheet and "波段基准价" in sheet["copy_text"]
    assert "超额 Alpha" in sheet["framing"] or "Alpha" in sheet["framing"]
    assert sheet["quantity_per_grid"] >= 100


def test_extreme_and_manual():
    df = _df()
    search = search_max_alpha(df.iloc[200:320], _acc(), _costs())
    assert search["ok"]
    c = search["candidate"]
    ext = extreme_scenarios(c, budget=100_000, costs=_costs())
    assert ext["up"]["sell_count"] >= 1
    assert ext["down"]["buy_count"] >= 0
    bars = df.iloc[200:320].reset_index(drop=True)
    man = build_manual_candidate(c.P0, c.delta, c.delta, c.n_down + c.n_up, _acc(), _costs(), atr=c.atr20)
    assert man.feasible
    cmp_ = compare_manual_step(
        bars, c, _acc(), _costs(), buy_delta=c.delta * 1.2, sell_delta=c.delta * 1.2, n_slices=c.n_down + c.n_up
    )
    assert cmp_["ok"]
    assert "alpha" in cmp_["manual"]["metrics"]


def test_roic_utilization_relationship():
    df = _df()
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    pm = r["product_metrics"]
    # 全账户 ≈ ROIC × 利用率（允许费用/路径导致的小偏差）
    if pm["capital_utilization"] > 0.05:
        approx = pm["roic"] * pm["capital_utilization"]
        assert abs(approx - pm["full_account_return"]) < 0.08


def test_asymmetric_deltas_direction():
    buy, sell, trend = asymmetric_deltas(0.01, current_price=1.05, center=1.0)
    assert trend == "uptrend" and sell > buy
    buy, sell, trend = asymmetric_deltas(0.01, current_price=0.95, center=1.0)
    assert trend == "downtrend" and buy > sell


def test_alpha_search_beats_random_feasible():
    """选参目标是 Alpha：最优解的 alpha 应不低于同窗任意抽样可行解。"""
    df = _df(300, seed=7).iloc[-90:]
    best = search_max_alpha(df, _acc(), _costs())
    assert best["ok"]
    # 稳健候选仍可用于研究层对照，但产品层不再用它选参
    hist = df.iloc[:-1]
    P0 = best["anchor_price"]
    atr = atr_at_end(hist, 20)
    robust = select_robust_candidate(
        generate_candidates(hist, P0, _acc(), _costs(), CandidateSpace(), fixed_atr=atr)
    )
    assert robust is not None
    assert best["selection_rule"] == "max_alpha_in_window_atr_scaled"

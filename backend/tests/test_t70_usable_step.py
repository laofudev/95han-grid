"""t70 遗留：抑制下跌窗宽步长虚增 Alpha。

t72 起改为 ATR×k_max 定尺度（不再用固定 8% 上限），本文件保留「下跌窗不选超宽步长」回归。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.product.alpha_search import DEFAULT_STEP_PCTS, VOL_K_MAX, search_max_alpha
from backend.app.product.window_backtest import first_bar_open, run_product_window
from backend.app.research.indicators import atr_at_end


def _acc():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


def _declining_from_high_open(n: int = 90, start: float = 5.0, end: float = 3.8) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-02", periods=n)
    closes = np.linspace(start * 0.99, end, n)
    noise = 0.012 * np.sin(np.linspace(0, 10 * np.pi, n))
    closes = closes * (1.0 + noise)
    opens = np.empty(n)
    opens[0] = start
    opens[1:] = closes[:-1]
    highs = np.maximum(opens, closes) * 1.008
    lows = np.minimum(opens, closes) * 0.992
    highs[0] = max(float(highs[0]), start * 1.002)
    return pd.DataFrame(
        {
            "date": dates,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": 1e6,
            "amount": 5e8,
        }
    )


def test_declining_first_open_does_not_pick_ultra_wide_step():
    bars = _declining_from_high_open()
    fo = float(bars.iloc[0]["open"])
    atr = atr_at_end(bars.iloc[:-1], min(20, max(2, len(bars) // 3)))
    vol_max = VOL_K_MAX * (atr / fo)
    wide = tuple(list(DEFAULT_STEP_PCTS) + [0.09, 0.10, 0.12, 0.15, 0.18, 0.19, 0.20])
    r = search_max_alpha(
        bars,
        _acc(),
        _costs(),
        P0=fo,
        step_pcts=wide,
        current_price=float(bars.iloc[-1]["close"]),
    )
    assert r["ok"]
    assert r["base_step"] <= vol_max + 1e-9
    assert r["base_step"] < 0.15
    cons = r["selection_constraints"]
    assert cons["prefer_completed_cycles"] is True
    assert cons["vol_k_max"] == 2.0
    if cons["used_completed_cycle_pool"]:
        assert r["completed_cycles"] >= 1


def test_product_window_keeps_first_open_and_atr_scaled_step():
    base = make_synthetic_ohlc(thscode="SYN.ETF", n_days=400, seed=11)
    base["date"] = pd.to_datetime(base["date"])
    base["amount"] = 8e8
    tail = _declining_from_high_open(
        90,
        start=float(base.iloc[-91]["close"]) * 1.15,
        end=float(base.iloc[-1]["close"]) * 0.85,
    )
    df = base.copy().reset_index(drop=True)
    df.loc[df.index[-90]:, ["open", "high", "low", "close", "amount"]] = tail[
        ["open", "high", "low", "close", "amount"]
    ].to_numpy()
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    assert r["primary_anchor_kind"] == "first_bar_open"
    assert r["deployed"]["P0"] == first_bar_open(df.iloc[-90:].reset_index(drop=True))
    assert r["buy_delta"] <= float(r["vol_step_max"]) + 1e-9
    assert r["sell_delta"] <= float(r["vol_step_max"]) + 1e-9
    assert r["selection_rule"] == "max_alpha_in_window_atr_scaled"

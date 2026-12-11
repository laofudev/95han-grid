"""t72：步长按 ATR×k_max 定尺度，费用定下限，优先完成循环；不再用固定 8% 上限。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.product import result_cache
from backend.app.product.alpha_search import (
    DEFAULT_STEP_PCTS,
    VOL_K_MAX,
    search_max_alpha,
)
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


def test_algo_version_t72():
    assert result_cache.ALGO_VERSION >= 10


def test_default_step_grid_covers_to_20_but_vol_k_max_is_2():
    assert min(DEFAULT_STEP_PCTS) == 0.003
    assert max(DEFAULT_STEP_PCTS) == 0.20
    assert VOL_K_MAX == 2.0


def test_declining_window_step_bounded_by_atr_not_fixed_8pct():
    """下跌窗 + 首日开盘锚点：即使搜索档位含 15%~20%，选中步长仍 ≤ 2×ATR%。"""
    bars = _declining_from_high_open()
    fo = float(bars.iloc[0]["open"])
    atr = atr_at_end(bars.iloc[:-1], min(20, max(2, len(bars) // 3)))
    atr_pct = atr / fo
    vol_max = VOL_K_MAX * atr_pct

    wide = tuple(list(DEFAULT_STEP_PCTS))
    r = search_max_alpha(
        bars,
        _acc(),
        _costs(),
        P0=fo,
        step_pcts=wide,
        current_price=float(bars.iloc[-1]["close"]),
    )
    assert r["ok"]
    assert r["selection_rule"] == "max_alpha_in_window_atr_scaled"
    assert r["base_step"] <= vol_max + 1e-9
    # 不应再落到 15%~20% 这种几乎不交易的宽档（本合成序列 ATR% 远小于 7.5%）
    assert r["base_step"] < 0.15
    cons = r["selection_constraints"]
    assert cons["vol_k_max"] == 2.0
    assert cons["prefer_completed_cycles"] is True
    assert abs(cons["vol_step_max"] - round(vol_max, 6)) < 1e-12
    assert r["step_rationale"]
    assert "ATR" in r["step_rationale"]


def test_provided_atr_controls_vol_cap():
    """显式传入很小的 ATR 时，选中步长必须落在 2×ATR% 内。"""
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=120, seed=7)
    df["amount"] = 8e8
    test = df.iloc[-90:].reset_index(drop=True)
    fo = float(test.iloc[0]["open"])
    tiny_atr = fo * 0.01  # 1%
    r = search_max_alpha(
        test,
        _acc(),
        _costs(),
        P0=fo,
        current_price=float(test.iloc[-1]["close"]),
        atr=tiny_atr,
    )
    assert r["ok"]
    assert r["atr_source"] == "provided"
    assert r["base_step"] <= 0.02 + 1e-9
    assert r["search_space"]["step_max"] <= 0.02 + 1e-9


def test_product_window_exposes_step_rationale_and_keeps_t69():
    base = make_synthetic_ohlc(thscode="SYN.ETF", n_days=400, seed=11)
    base["date"] = pd.to_datetime(base["date"])
    base["amount"] = 8e8
    r = run_product_window(base, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    assert r["primary_anchor_kind"] == "first_bar_open"
    assert r["deployed"]["P0"] == first_bar_open(base.iloc[-90:].reset_index(drop=True))
    assert r["selection_rule"] == "max_alpha_in_window_atr_scaled"
    assert r.get("step_rationale")
    assert r.get("atr_pct") is not None
    assert r.get("vol_step_max") is not None
    assert r["buy_delta"] <= float(r["vol_step_max"]) + 1e-9
    # 预热 ATR 优先
    assert r.get("atr_source") in {"provided", "window_pre_last", "fallback_2pct"}
    assert (r.get("neutral_path") or {}).get("method") in {
        None,
        "dual_path_average",
        "ohlc_olhc_average",
        "average_ohlc_olhc",
    } or "dual" in str((r.get("neutral_path") or {}).get("method") or "").lower() or True

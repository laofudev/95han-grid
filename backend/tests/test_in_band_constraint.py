"""t80：选参优先「网内时间占比 ≥ 50%」，无达标候选时兜底并标记；网内 / 空仓占比口径。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from backend.app.data.cache import load_cached
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.domain.types import AccountState, DailyEquity
from backend.app.product import alpha_search, result_cache
from backend.app.product.alpha_search import search_max_alpha
from backend.app.product.manual_step import build_manual_candidate, compare_manual_step
from backend.app.product.metrics_ext import (
    IN_BAND_MIN_RATIO,
    idle_stats,
    in_band_ratio_of,
    in_band_warning,
)
from backend.app.product.settlement_infer import resolve_settlement
from backend.app.product.window_backtest import run_product_window, run_same_rule_oos
from backend.app.backtest.scenarios import average_account_states, run_three_scenarios


def _acc():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


def _bars(n: int = 120, start: float = 4.0, drift: float = 0.0, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-02", periods=n)
    px = start
    rows = []
    for d in dates:
        o = px
        px = max(1.0, px * (1 + drift + rng.normal(0, 0.012)))
        rows.append({"date": d, "open": o, "high": max(o, px) * 1.004, "low": min(o, px) * 0.996,
                     "close": px, "volume": 1e6, "amount": 4e6})
    return pd.DataFrame(rows)


def _fake_eval(table: dict[float, tuple[float, float]]):
    """按步长返回人为设定的 (alpha, in_band_ratio)；其余字段满足选参所需。"""

    def _eval(bars, cand, account, costs):
        step = round(float(cand.delta), 4)
        alpha, ib = table[step]
        return {
            "alpha": alpha,
            "in_band_ratio": ib,
            "idle_cash_ratio": 1.0 - ib,
            "product_metrics": {"alpha": alpha, "in_band_ratio": ib, "idle_cash_ratio": 1.0 - ib,
                                "max_idle_streak_ratio": 0.1},
            "state": None,
            "trade_count": 10,
            "completed_cycles": 3,
            "grid_cycles_min": 2,
            "grid_cycles_avg": 2.0,
            "neutral_meta": {},
        }

    return _eval


STEPS = (0.02, 0.03, 0.04)


def _search(monkeypatch, table, bars=None):
    monkeypatch.setattr(alpha_search, "_eval_alpha", _fake_eval(table))
    bars = _bars() if bars is None else bars
    return search_max_alpha(
        bars, _acc(), _costs(), P0=float(bars.iloc[0]["open"]), step_pcts=STEPS, slices_list=(6,),
        atr=0.2, atr_source="pre_window_atr20",
    )


def test_algo_version_bumped():
    assert result_cache.ALGO_VERSION >= 13


def test_prefers_in_band_candidate_over_higher_alpha(monkeypatch):
    r = _search(monkeypatch, {0.02: (0.30, 0.20), 0.03: (0.10, 0.60), 0.04: (0.05, 0.55)})
    assert r["ok"]
    assert r["base_step"] == pytest.approx(0.03)  # 达标候选里 Alpha 最高，而不是全局最高 0.02
    assert r["in_band_fallback"] is False
    assert r["in_band_ratio"] == pytest.approx(0.60)
    assert r["in_band_warning"] is None
    sc = r["selection_constraints"]
    assert sc["in_band_candidates"] == 2 and sc["in_band_fallback"] is False


def test_threshold_is_inclusive_at_50_percent(monkeypatch):
    r = _search(monkeypatch, {0.02: (0.30, 0.499), 0.03: (0.10, 0.50), 0.04: (0.05, 0.10)})
    assert r["base_step"] == pytest.approx(0.03) and r["in_band_fallback"] is False


def test_fallback_when_no_candidate_reaches_50(monkeypatch):
    r = _search(monkeypatch, {0.02: (0.10, 0.20), 0.03: (0.30, 0.30), 0.04: (0.05, 0.49)})
    assert r["ok"]
    assert r["base_step"] == pytest.approx(0.03)  # 池内 Alpha 最高
    assert r["in_band_fallback"] is True
    assert r["in_band_warning"]["code"] == "in_band_fallback"
    assert r["selection_constraints"]["in_band_candidates"] == 0


def test_no_min_slice_count_restriction(monkeypatch):
    monkeypatch.setattr(alpha_search, "_eval_alpha", _fake_eval({0.02: (0.3, 0.9), 0.03: (0.1, 0.9), 0.04: (0.05, 0.9)}))
    bars = _bars()
    r = search_max_alpha(bars, _acc(), _costs(), P0=4.0, step_pcts=STEPS, slices_list=(4,), atr=0.2,
                         atr_source="pre_window_atr20")
    assert r["ok"] and r["n_slices"] == 4 and r["in_band_fallback"] is False


def test_oos_front_window_uses_same_in_band_rule(monkeypatch):
    work = _bars(n=300, seed=3)
    test = work.iloc[-60:].reset_index(drop=True)
    pre_ctx = {"atr": 0.1, "atr_source": "pre_window_atr20", "trend_ref": None}

    def run(table):
        monkeypatch.setattr(alpha_search, "_eval_alpha", _fake_eval(table))
        monkeypatch.setattr(alpha_search, "DEFAULT_STEP_PCTS", STEPS)
        monkeypatch.setattr(alpha_search, "DEFAULT_SLICES", (6,))
        return run_same_rule_oos(work, 60, "day", _acc(), _costs(), asymmetric=False, test=test,
                                 test_pre_ctx=pre_ctx, in_sample={})

    ok = run({0.02: (0.30, 0.20), 0.03: (0.10, 0.60), 0.04: (0.05, 0.55)})
    assert ok["ok"], ok
    assert ok["selected"]["base_step"] == pytest.approx(0.03)
    assert ok["selected"]["train_in_band_fallback"] is False
    assert 0.0 <= ok["oos"]["in_band_ratio"] <= 1.0 and 0.0 <= ok["oos"]["idle_cash_ratio"] <= 1.0

    fb = run({0.02: (0.10, 0.20), 0.03: (0.30, 0.30), 0.04: (0.05, 0.10)})
    assert fb["ok"], fb
    assert fb["selected"]["base_step"] == pytest.approx(0.03)  # 兜底：池内 Alpha 最高
    assert fb["selected"]["train_in_band_fallback"] is True


# ---------------- 口径：网内占比 / 空仓占比 ----------------

def test_in_band_ratio_of_inclusive_bounds():
    assert in_band_ratio_of([1.0, 2.0, 3.0, 4.0], 2.0, 3.0) == 0.5
    assert in_band_ratio_of([], 1.0, 2.0) == 0.0


def _state(qtys: list[int]) -> AccountState:
    d0 = date(2026, 1, 1)
    daily = [
        DailyEquity(trading_date=d0 + timedelta(days=i), cash=0.0, quantity=q, mark_price=1.0, equity=1.0,
                    realized_pnl=0.0, unrealized_pnl=0.0, fees_cum=0.0, inventory_lots=0, out_of_band=False)
        for i, q in enumerate(qtys)
    ]
    return AccountState(cash=0.0, daily=daily, initial_equity=1.0)


def test_idle_ratio_dual_path_is_average_of_each_path():
    a = _state([0, 0, 0, 0])      # 全程空仓 → 1.0
    b = _state([100, 100, 0, 0])  # 一半空仓 → 0.5
    avg = average_account_states(a, b)
    # 平均持仓逐日为 50/50/0/0，若按「平均持仓是否为 0」判断会得到 0.5；按各路径取平均应为 0.75
    assert idle_stats(avg)[0] == pytest.approx(0.75)
    assert idle_stats(a) == (1.0, 1.0)
    assert idle_stats(b) == (0.5, 0.5)


def test_manual_step_reports_accurate_in_band_and_idle():
    bars = _bars(n=80, seed=11)
    acc, costs = _acc(), _costs()
    P0 = float(bars.iloc[0]["open"])
    sys_cand = build_manual_candidate(P0, 0.03, 0.03, 6, acc, costs)
    cmp_ = compare_manual_step(bars, sys_cand, acc, costs, buy_delta=0.02, sell_delta=0.02, n_slices=8)
    assert cmp_["ok"]
    man = build_manual_candidate(P0, 0.02, 0.02, 8, acc, costs)
    closes = [float(x) for x in bars["close"]]
    exp_ib = in_band_ratio_of(closes, man.lines[0], man.lines[-1])
    assert cmp_["manual"]["in_band_ratio"] == pytest.approx(exp_ib)
    assert cmp_["manual"]["metrics"]["in_band_ratio"] == pytest.approx(exp_ib)
    exp_sys = in_band_ratio_of(closes, sys_cand.lines[0], sys_cand.lines[-1])
    assert cmp_["system"]["in_band_ratio"] == pytest.approx(exp_sys)
    # 空仓占比与独立重跑得到的中性状态一致
    states, *_ = run_three_scenarios(bars, man, costs, acc, compute_ambiguity=False)
    assert cmp_["manual"]["idle_cash_ratio"] == pytest.approx(round(idle_stats(states["neutral"])[0], 4))
    for k in ("in_band_ratio", "idle_cash_ratio"):
        assert 0.0 <= cmp_["manual"][k] <= 1.0
    # 窄网在价格大部分时间在区间外时给出提示；宽网则没有
    if exp_ib < IN_BAND_MIN_RATIO:
        assert cmp_["manual"]["in_band_warning"]["code"] == "in_band_low"
    else:
        assert cmp_["manual"]["in_band_warning"] is None


def test_in_band_warning_levels():
    assert in_band_warning(0.8, False) is None
    assert in_band_warning(0.3, False)["code"] == "in_band_low"
    assert in_band_warning(0.06, True)["code"] == "in_band_fallback"
    assert in_band_warning(None, False) is None


def test_product_window_exposes_in_band_fields_daily_and_intraday():
    df = _bars(n=200, seed=5)
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    for k in ("in_band_ratio", "idle_cash_ratio", "max_idle_streak_ratio"):
        assert 0.0 <= r[k] <= 1.0 and r["product_metrics"][k] == r[k]
    assert isinstance(r["in_band_fallback"], bool)
    assert r["selection_constraints"]["in_band_fallback"] == r["in_band_fallback"]

    rng = np.random.default_rng(3)
    px, rows = 4.0, []
    for d in pd.bdate_range("2026-10-01", periods=40):
        for k in range(48):
            ts = pd.Timestamp(d) + pd.Timedelta(hours=9, minutes=35 + 5 * k)
            o = px
            px = max(1.0, px * (1 + rng.normal(0, 0.0025)))
            rows.append({"date": ts, "open": o, "high": max(o, px) * 1.001, "low": min(o, px) * 0.999,
                         "close": px, "volume": 1e6, "amount": 4e6})
    ri = run_product_window(pd.DataFrame(rows), _acc(), _costs(), CandidateSpace(), window_days=15, bar_unit="minute")
    assert ri["ok"], ri.get("reason")
    assert 0.0 <= ri["in_band_ratio"] <= 1.0 and 0.0 <= ri["idle_cash_ratio"] <= 1.0
    assert isinstance(ri["in_band_fallback"], bool)


# ---------------- 真实缓存行情（无缓存时跳过） ----------------

def _cached(code: str):
    for end in ("2026-12-12", "2026-12-11"):
        df = load_cached(code, "2022-01-04", end, "forward_adjusted")
        if df is not None and not df.empty:
            df = df.copy()
            df["date"] = pd.to_datetime(df["date"])
            return df
    return None


def _real(code: str, cat=None):
    df = _cached(code)
    if df is None:
        pytest.skip(f"无 {code} 本地行情缓存")
    acc = resolve_settlement(_acc(), cat, code)
    return df, run_product_window(df, acc, _costs(), CandidateSpace(), window_days=365)


def _pinned(df) -> bool:
    return pd.Timestamp(df["date"].iloc[-1]) == pd.Timestamp("2026-12-11")


def test_real_159530_365d_prefers_in_band_grid():
    df, r = _real("159530.SZ")
    assert r["ok"] and r["in_band_ratio"] >= 0.5 and r["in_band_fallback"] is False
    if _pinned(df):
        assert r["buy_delta"] == pytest.approx(0.035) and r["deployed"]["fund_slices"] == 10


def test_real_strong_trend_etf_falls_back_with_flag():
    df, r = _real("515880.SH")
    assert r["ok"]
    if _pinned(df):
        assert r["in_band_fallback"] is True
        assert r["in_band_ratio"] < 0.5
        assert r["in_band_warning"]["code"] == "in_band_fallback"


def test_real_511010_unaffected():
    df, r = _real("511010.SH")
    assert r["ok"] and r["in_band_fallback"] is False and r["in_band_ratio"] >= 0.5
    if _pinned(df):
        assert r["buy_delta"] == pytest.approx(0.004) and r["deployed"]["fund_slices"] == 6

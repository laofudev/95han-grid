"""fix5：首日开盘锚点对照超额。

- 主口径（中枢锚点）选参结果不因新增对照而改变；
- 对照锚点确实是回测段第一根 K 线开盘价；
- 对照与独立调用 search_max_alpha(P0=首日开盘) 一致；
- 缓存算法版本升到 3，旧版本（2）缓存失效。
"""
from __future__ import annotations

import pandas as pd

from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.product import result_cache
from backend.app.product.alpha_search import compute_band_center, search_max_alpha
from backend.app.product.detail import run_detail
from backend.app.product.home import run_home
from backend.app.product.window_backtest import first_bar_open, run_product_window


def _acc():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


def _df(n=400, seed=21):
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=n, seed=seed)
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = 8e8
    return df


def test_first_bar_open_is_window_first_bar_open():
    df = _df()
    test = df.reset_index(drop=True).iloc[-90:].reset_index(drop=True)
    assert first_bar_open(test) == float(test.iloc[0]["open"])
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    cmp_ = r["anchor_comparison"]
    fo = cmp_["first_open_anchor"]
    assert fo["ok"]
    assert fo["anchor_price"] == round(float(test.iloc[0]["open"]), 6)
    assert fo["anchor_kind"] == "first_bar_open"
    assert fo["anchor_date"] == r["test_start"]


def test_main_center_anchor_unchanged():
    """主口径仍是窗口中枢锚点，且与直接调用 search_max_alpha 的结果一致。"""
    df = _df()
    test = df.reset_index(drop=True).iloc[-90:].reset_index(drop=True)
    center = compute_band_center(test)
    direct = search_max_alpha(test, _acc(), _costs(), current_price=float(test.iloc[-1]["close"]))
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"] and direct["ok"]
    assert r["deployed"]["P0"] == center["center"] == direct["anchor_price"]
    assert r["buy_delta"] == direct["buy_delta"]
    assert r["sell_delta"] == direct["sell_delta"]
    assert r["train_selected"]["n_slices"] == direct["n_slices"]
    assert r["product_metrics"]["alpha"] == direct["alpha"]
    c = r["anchor_comparison"]["center_anchor"]
    assert c["anchor_price"] == center["center"]
    assert c["alpha"] == r["product_metrics"]["alpha"]
    assert c["buy_delta"] == direct["buy_delta"]
    assert c["fund_slices"] == direct["n_slices"]


def test_comparison_matches_independent_first_open_search():
    df = _df(420, seed=5)
    test = df.reset_index(drop=True).iloc[-90:].reset_index(drop=True)
    fo = float(test.iloc[0]["open"])
    direct = search_max_alpha(test, _acc(), _costs(), P0=fo, current_price=float(test.iloc[-1]["close"]))
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    f = r["anchor_comparison"]["first_open_anchor"]
    assert direct["ok"] and f["ok"]
    assert direct["anchor_price"] == fo
    assert f["alpha"] == direct["alpha"]
    assert f["buy_delta"] == direct["buy_delta"]
    assert f["sell_delta"] == direct["sell_delta"]
    assert f["fund_slices"] == direct["n_slices"]
    gap = r["anchor_comparison"]["alpha_gap_center_minus_first_open"]
    assert abs(gap - (r["anchor_comparison"]["center_anchor"]["alpha"] - f["alpha"])) < 1e-9


def test_comparison_anchor_no_future_data():
    """对照锚点只用回测段首根开盘：改动窗口之后的数据不影响对照。"""
    df = _df(450, seed=22)
    asof = len(df) - 50
    a = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=60, asof_index=asof)
    df2 = df.copy()
    df2.loc[asof + 1 :, ["open", "high", "low", "close"]] *= 1.5
    b = run_product_window(df2, _acc(), _costs(), CandidateSpace(), window_days=60, asof_index=asof)
    fa, fb = a["anchor_comparison"]["first_open_anchor"], b["anchor_comparison"]["first_open_anchor"]
    assert fa["anchor_price"] == fb["anchor_price"]
    assert fa["alpha"] == fb["alpha"]


def test_home_and_detail_expose_comparison():
    h = run_home(_acc(), _costs(), window_days=90, use_synthetic=True, thscodes=["510300.SH"])
    assert h["ok"]
    rows = [x for x in h["ranking"] if x.get("ok")]
    assert rows
    for row in rows:
        cmp_ = row["anchor_comparison"]
        assert cmp_["center_anchor"]["alpha"] == row["alpha"]
        assert row["first_open_anchor_alpha"] == cmp_["first_open_anchor"]["alpha"]
    assert "anchor_comparison" in h["metric_definitions"]

    d = run_detail("510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True)
    assert d["ok"]
    assert d["anchor_comparison"]["first_open_anchor"]["ok"]
    assert d["window_meta"]["anchor_comparison"] == d["anchor_comparison"]


def test_cache_algo_version_bumped_and_old_v2_invalid(tmp_path, monkeypatch):
    assert result_cache.ALGO_VERSION >= 3
    monkeypatch.setattr(result_cache, "RESULT_CACHE_DIR", tmp_path / "product_results")
    monkeypatch.setattr(result_cache, "BARS_CACHE_DIR", tmp_path / "bars")
    (tmp_path / "bars").mkdir()
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"ok": True, "ranking": [{"ok": True}]}

    monkeypatch.setattr(result_cache, "ALGO_VERSION", 2)
    result_cache.cached_call("home", {"window_days": 90}, compute, mode="daily")
    assert calls["n"] == 1
    monkeypatch.undo()
    monkeypatch.setattr(result_cache, "RESULT_CACHE_DIR", tmp_path / "product_results")
    monkeypatch.setattr(result_cache, "BARS_CACHE_DIR", tmp_path / "bars")
    r = result_cache.cached_call("home", {"window_days": 90}, compute, mode="daily")
    assert calls["n"] == 2 and r["from_cache"] is False

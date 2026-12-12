"""t69：主口径首日开盘锚点、中性双路径平均、对照腿边界警告。"""
from __future__ import annotations

import pandas as pd

from backend.app.backtest.execution import ExecRules
from backend.app.backtest.scenarios import (
    average_account_states,
    run_neutral_dual_path_average,
    run_path_backtest,
    run_three_scenarios,
)
from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.product import result_cache
from backend.app.product.alpha_search import search_max_alpha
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


def test_algo_version_bumped():
    assert result_cache.ALGO_VERSION >= 8


def test_main_anchor_is_first_bar_open():
    df = _df()
    test = df.reset_index(drop=True).iloc[-90:].reset_index(drop=True)
    fo = first_bar_open(test)
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    assert r["primary_anchor_kind"] == "first_bar_open"
    assert r["deployed"]["P0"] == fo
    assert r["anchor_comparison"]["first_open_anchor"]["is_primary"] is True
    assert r["anchor_comparison"]["center_anchor"]["is_primary"] is False
    assert r["anchor_comparison"]["first_open_anchor"]["alpha"] == r["product_metrics"]["alpha"]
    assert "主口径" in (r["anchor_comparison"]["note"] or "")
    assert "无前视" in (r["anchor_comparison"]["note"] or "")


def test_main_matches_independent_first_open_search():
    df = _df(420, seed=5)
    test = df.reset_index(drop=True).iloc[-90:].reset_index(drop=True)
    fo = float(test.iloc[0]["open"])
    direct = search_max_alpha(test, _acc(), _costs(), P0=fo, current_price=float(test.iloc[-1]["close"]))
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert direct["ok"] and r["ok"]
    assert r["deployed"]["P0"] == fo
    assert r["buy_delta"] == direct["buy_delta"]
    assert r["sell_delta"] == direct["sell_delta"]
    assert r["train_selected"]["n_slices"] == direct["n_slices"]
    assert abs(r["product_metrics"]["alpha"] - direct["alpha"]) < 1e-9


def test_neutral_is_dual_path_average():
    df = _df(300, seed=9)
    test = df.reset_index(drop=True).iloc[-60:].reset_index(drop=True)
    fo = float(test.iloc[0]["open"])
    search = search_max_alpha(test, _acc(), _costs(), P0=fo, current_price=float(test.iloc[-1]["close"]))
    assert search["ok"]
    cand = search["candidate"]
    states, metrics, _, amb = run_three_scenarios(test, cand, _costs(), _acc(), compute_ambiguity=False)
    meta = amb["neutral_dual_path"]
    assert meta["method"] == "dual_path_average"
    assert metrics["neutral"].path_label.startswith("双路径平均")
    eq_avg = states["neutral"].daily[-1].equity
    assert abs(eq_avg - meta["equity_avg"]) < 0.02
    assert abs(eq_avg - (meta["equity_ohlc"] + meta["equity_olhc"]) / 2) < 0.05
    # 交割展示用单路径，且与平均状态不同对象
    assert "neutral_display" in states
    assert states["neutral_display"] is not states["neutral"]
    assert isinstance(states["neutral_display"].fills, list)


def test_dual_path_average_math():
    df = _df(200, seed=3)
    bars = df.reset_index(drop=True).iloc[-40:].reset_index(drop=True)
    # 简易候选：用 search 拿一个可行网格
    fo = float(bars.iloc[0]["open"])
    s = search_max_alpha(bars, _acc(), _costs(), P0=fo, current_price=float(bars.iloc[-1]["close"]))
    assert s["ok"]
    c = s["candidate"]
    rules = ExecRules(touch_fills=True, tick=0.001)
    avg, meta = run_neutral_dual_path_average(
        bars, c.lines, c.n_down, c.n_up, c.quantity_per_grid, c.P0, _costs(), _acc(), "t", rules
    )
    a = meta["state_ohlc"]
    b = meta["state_olhc"]
    manual = average_account_states(a, b)
    assert abs(avg.daily[-1].equity - manual.daily[-1].equity) < 1e-6
    assert avg.fills == []


def test_comparison_center_includes_boundary_fields():
    df = _df(450, seed=11)
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    c = r["anchor_comparison"]["center_anchor"]
    assert c["ok"]
    assert "search_boundary" in c
    assert "search_boundary_note" in c
    # 主搜索边界也在 first_open 侧
    f = r["anchor_comparison"]["first_open_anchor"]
    assert "search_boundary" in f


def test_config_sheet_uses_first_open_wording():
    d = run_detail("510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True)
    assert d["ok"]
    cs = d["config_sheet"]
    # t75：配置单改按最新收盘价建格；回测锚点（首日开盘）只作历史验证对照
    assert cs["anchor_field"] == "latest_close"
    assert cs["backtest_grid"]["anchor_price"] == d["simulation"]["deployed"]["P0"]
    assert "开盘价" in cs["anchor_note"]
    assert "中枢" not in cs["anchor_note"]
    assert "开盘价" in cs["copy_text"] and "最新收盘价" in cs["copy_text"]
    assert "价格波动中枢" not in cs["copy_text"]
    assert d["window_meta"]["primary_anchor_kind"] == "first_bar_open"
    assert d.get("delivery", {}).get("path_note")


def test_home_ranking_uses_first_open_alpha():
    h = run_home(_acc(), _costs(), window_days=90, use_synthetic=True, thscodes=["510300.SH"])
    assert h["ok"]
    rows = [x for x in h["ranking"] if x.get("ok")]
    assert rows
    for row in rows:
        cmp_ = row["anchor_comparison"]
        assert cmp_["first_open_anchor"]["alpha"] == row["alpha"]
        assert row["first_open_anchor_alpha"] == row["alpha"]
        assert "首日开盘" in h["metric_definitions"]["anchor_comparison"]

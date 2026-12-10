"""扫描：硬门槛原因、不使用未来数据。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.scan.hard_gates import check_hard_gates
from backend.app.scan.plans import build_current_plans
from backend.app.scan.evidence import evaluate_recent_oos
from backend.app.scan.runner import run_scan
from backend.app.scan.score import score_etf
from backend.app.scan.universe import load_universe
from backend.app.data.synthetic import make_synthetic_ohlc


def _account():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


def test_universe_loads_categories():
    uni = load_universe()
    assert uni["count"] >= 10
    cats = {it["category"] for it in uni["items"]}
    assert "宽基" in cats
    assert "行业" in cats


def test_hard_gate_rejects_short_history():
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=80, seed=1)
    df["date"] = pd.to_datetime(df["date"])
    r = check_hard_gates(df, _account(), _costs(), CandidateSpace(), min_trading_days=250)
    assert not r.passed
    assert any("有效交易日" in x for x in r.reasons)


def test_hard_gate_rejects_low_turnover():
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=300, seed=2)
    df["date"] = pd.to_datetime(df["date"])
    # 把成交额压到极低
    df["amount"] = 1000.0
    r = check_hard_gates(
        df,
        _account(),
        _costs(),
        CandidateSpace(),
        min_trading_days=250,
        min_median_amount=5_000_000,
    )
    assert not r.passed
    assert any("成交额中位数不足" in x for x in r.reasons)


def test_hard_gate_rejects_when_no_feasible_grid():
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=300, seed=3)
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = 5e8
    # 极高最低佣金 + 很小预算 → 难出可行格
    account = AccountConfig(budget=3_000, reserve_cash=2_500, fee_buffer=200, max_stress_loss_rate=0.05)
    costs = CostConfig(commission_rate=0.001, min_commission=50.0)
    r = check_hard_gates(df, account, costs, CandidateSpace(), min_trading_days=250, min_median_amount=1.0)
    assert not r.passed
    assert r.reasons
    # 原因应可读
    joined = "；".join(r.reasons)
    assert ("无可行网格" in joined) or ("每格" in joined) or ("压力" in joined) or ("有效交易日" in joined)


def test_scan_no_lookahead_on_future_bars():
    """改动 asof 之后的 K 线，不应改变 asof 时刻的硬门槛/当前方案锚点。"""
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=400, seed=7)
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = 8e8
    asof = len(df) - 40
    base = check_hard_gates(df, _account(), _costs(), CandidateSpace(), asof_index=asof, min_median_amount=1.0)
    plans1 = build_current_plans(df, _account(), _costs(), CandidateSpace(), asof_index=asof)
    ev1 = evaluate_recent_oos(df, _account(), _costs(), CandidateSpace(), oos_days=60, asof_index=asof)

    # 篡改未来
    df2 = df.copy()
    df2.loc[asof + 1 :, "close"] = df2.loc[asof + 1 :, "close"] * 1.5
    df2.loc[asof + 1 :, "high"] = df2.loc[asof + 1 :, "high"] * 1.5
    df2.loc[asof + 1 :, "low"] = df2.loc[asof + 1 :, "low"] * 1.5
    df2.loc[asof + 1 :, "open"] = df2.loc[asof + 1 :, "open"] * 1.5

    base2 = check_hard_gates(df2, _account(), _costs(), CandidateSpace(), asof_index=asof, min_median_amount=1.0)
    plans2 = build_current_plans(df2, _account(), _costs(), CandidateSpace(), asof_index=asof)
    ev2 = evaluate_recent_oos(df2, _account(), _costs(), CandidateSpace(), oos_days=60, asof_index=asof)

    assert base.passed == base2.passed
    assert base.details.get("anchor_price") == base2.details.get("anchor_price")
    assert plans1.get("anchor_price") == plans2.get("anchor_price")
    assert plans1.get("anchor_date") == plans2.get("anchor_date")
    if plans1.get("ok") and plans2.get("ok"):
        assert plans1["plans"][0]["lines"] == plans2["plans"][0]["lines"]
    if ev1.get("ok") and ev2.get("ok"):
        assert ev1["neutral_return"] == ev2["neutral_return"]
        assert ev1["deployed"]["P0"] == ev2["deployed"]["P0"]


def test_score_unsuitable_when_hard_fail():
    s = score_etf(hard_passed=False, hard_reasons=["成交额中位数不足"], recent={}, evidence={})
    assert s["status"] == "unsuitable"
    assert s["score"] is None
    assert "成交额中位数不足" in s["summary"]


def test_run_scan_synthetic_smoke():
    out = run_scan(
        _account(),
        _costs(),
        use_synthetic=True,
        thscodes=["510300.SH", "159915.SZ"],
        min_trading_days=60,
        min_median_amount=1.0,
        oos_days=40,
        recent_short_days=20,
        recent_long_days=40,
        top_n_plans=2,
        enrich_names=False,
        sleep_between_batches=0,
    )
    assert out["ok"]
    assert out["count"] == 2
    assert "weights" in out
    assert abs(sum(out["weights"].values()) - 1.0) < 1e-9

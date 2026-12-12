"""t75：对外公开参考标准——数据正确性、无前视、起点对齐、执行口径、网格净贡献、同口径样本外、配置单解耦。"""
from __future__ import annotations

import json
import os
from datetime import date, datetime

import pandas as pd
import pytest

from backend.app.backtest.benchmark import buy_hold_position
from backend.app.backtest.execution import ExecRules, run_path_backtest
from backend.app.backtest.ledger import initialize_account, try_buy, try_sell
from backend.app.backtest.scenarios import buy_hold_final
from backend.app.data import cache as bar_cache
from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig, SettlementRule
from backend.app.domain.types import LotStatus
from backend.app.product import result_cache
from backend.app.product.alpha_search import search_max_alpha
from backend.app.product.config_sheet import BROKER_NOTE, build_config_sheet
from backend.app.product.manual_step import MIN_STEP_TICKS, build_manual_candidate
from backend.app.product.settlement_infer import resolve_settlement
from backend.app.product.window_backtest import pre_window_context, run_product_window
from backend.app.research.candidates import pair_net, trade_fee
from backend.app.scan.universe import load_universe

CST = bar_cache.CST


def _acc(**kw):
    base = dict(budget=100_000, reserve_cash=10_000, fee_buffer=500)
    base.update(kw)
    return AccountConfig(**base)


def _costs(**kw):
    base = dict(commission_rate=0.00025, min_commission=5.0)
    base.update(kw)
    return CostConfig(**base)


def _df(n=420, seed=7):
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=n, seed=seed)
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = 8e8
    return df.reset_index(drop=True)


# ---------------- 一、日线盘中缓存 ----------------

def _bars_today(d: date) -> pd.DataFrame:
    return pd.DataFrame(
        [{"date": pd.Timestamp(d), "open": 4.0, "high": 4.1, "low": 3.9, "close": 4.03, "volume": 3.3e8, "amount": 1.0}]
    )


def test_intraday_written_cache_expires_after_close(tmp_path, monkeypatch):
    monkeypatch.setattr(bar_cache, "CACHE_DIR", tmp_path)
    d = date(2026, 12, 11)  # 周五，交易日
    morning = datetime(2026, 12, 11, 9, 51, tzinfo=CST)
    bar_cache.save_cached_with_meta(_bars_today(d), "510300.SH", "2022-01-04", "2026-12-11", "forward_adjusted", {}, now=morning)
    meta = json.loads(next(tmp_path.glob("*.meta.json")).read_text(encoding="utf-8"))
    assert meta["fetched_at"].startswith("2026-12-11T09:51")
    assert meta["may_contain_partial_bar"] is True
    # 盘中再访问：仍可命中（当天还没收盘）
    df, _ = bar_cache.load_cached_with_meta("510300.SH", "2022-01-04", "2026-12-11", "forward_adjusted",
                                            now=datetime(2026, 12, 11, 11, 0, tzinfo=CST))
    assert df is not None
    # 15:05 之后：视为过期，返回 None 让上层重拉
    df2, meta2 = bar_cache.load_cached_with_meta("510300.SH", "2022-01-04", "2026-12-11", "forward_adjusted",
                                                 now=datetime(2026, 12, 11, 15, 6, tzinfo=CST))
    assert df2 is None and meta2.get("stale_reason") == "intraday_partial_bar"
    # 次日早上同样过期
    df3, _ = bar_cache.load_cached_with_meta("510300.SH", "2022-01-04", "2026-12-11", "forward_adjusted",
                                             now=datetime(2026, 12, 12, 9, 0, tzinfo=CST))
    assert df3 is None


def test_historical_range_cache_still_hits(tmp_path, monkeypatch):
    monkeypatch.setattr(bar_cache, "CACHE_DIR", tmp_path)
    morning = datetime(2026, 12, 11, 9, 51, tzinfo=CST)
    bar_cache.save_cached_with_meta(_bars_today(date(2026, 11, 30)), "510300.SH", "2022-01-04", "2026-11-30",
                                    "forward_adjusted", {}, now=morning)
    df, _ = bar_cache.load_cached_with_meta("510300.SH", "2022-01-04", "2026-11-30", "forward_adjusted",
                                            now=datetime(2026, 12, 12, 10, 0, tzinfo=CST))
    assert df is not None and len(df) == 1
    # 收盘后写入的当日缓存也照常命中
    evening = datetime(2026, 12, 11, 15, 30, tzinfo=CST)
    bar_cache.save_cached_with_meta(_bars_today(date(2026, 12, 11)), "510300.SH", "2022-01-04", "2026-12-11",
                                    "forward_adjusted", {}, now=evening)
    df2, _ = bar_cache.load_cached_with_meta("510300.SH", "2022-01-04", "2026-12-11", "forward_adjusted",
                                             now=datetime(2026, 12, 12, 10, 0, tzinfo=CST))
    assert df2 is not None


def test_fuyao_refetches_when_intraday_cache_stale(tmp_path, monkeypatch):
    from backend.app.data import fuyao

    monkeypatch.setattr(bar_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("FUYAO_API_KEY", "test-key-not-real")
    d = date(2026, 12, 11)
    bar_cache.save_cached_with_meta(_bars_today(d), "510300.SH", "2026-12-01", "2026-12-11", "forward_adjusted", {},
                                    now=datetime(2026, 12, 11, 9, 51, tzinfo=CST))
    # 让「现在」处在收盘之后：旧缓存应失效并触发真实请求（此处用假 transport）
    monkeypatch.setattr(bar_cache, "now_cst", lambda: datetime(2026, 12, 11, 15, 30, tzinfo=CST))
    calls = []

    def fake_request(code, s, e, key, transport):
        calls.append((code, s, e))
        items = [{"date_ms": fuyao.date_to_ms(d), "open_price": 4.0, "high_price": 4.1, "low_price": 3.9,
                  "close_price": 4.067, "volume": 1.097e9, "turnover": 1.0}]
        return "ok", items, None, None

    monkeypatch.setattr(fuyao, "_request_history", fake_request)
    df, src, warns = fuyao.fetch_daily_bars("510300.SH", "2026-12-01", "2026-12-11", today=d)
    assert calls, "盘中半截缓存在收盘后必须重拉"
    assert any("重新拉取" in w for w in warns)
    assert float(df.iloc[-1]["close"]) == 4.067 and float(df.iloc[-1]["volume"]) == 1.097e9


# ---------------- 二、无前视 / 起点对齐 / 执行口径 ----------------

def test_pre_window_atr_ignores_window_data():
    df = _df()
    W = 90
    r1 = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=W)
    df2 = df.copy()
    # 把回测窗后半段价格大幅扰动：窗前 ATR 不应改变
    idx = df2.index[-40:]
    for c in ("high",):
        df2.loc[idx, c] = df2.loc[idx, c] * 1.3
    r2 = run_product_window(df2, _acc(), _costs(), CandidateSpace(), window_days=W)
    assert r1["ok"] and r2["ok"]
    assert r1["atr_source"] == "pre_window_atr20"
    assert r1["atr20"] == r2["atr20"]
    assert r1["vol_step_max"] == r2["vol_step_max"]


def test_pre_window_context_partial_and_missing():
    df = _df(60)
    ctx = pre_window_context(df.iloc[:8], float(df.iloc[8]["open"]))
    assert ctx["atr"] is not None and "partial" in ctx["atr_source"]
    assert "不足 20 根" in ctx["atr_note"]
    ctx0 = pre_window_context(df.iloc[:1], float(df.iloc[1]["open"]))
    assert ctx0["atr"] is None and "兜底" in ctx0["atr_note"]


def test_asymmetric_trend_uses_pre_window_not_last_close():
    df = _df()
    r1 = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90, asymmetric=True)
    df2 = df.copy()
    last = df2.index[-1]
    # 窗口最后一天收盘暴涨 / 暴跌都不应改变趋势判断
    df2.loc[last, ["close", "high"]] = df2.loc[last, "close"] * 1.25
    r2 = run_product_window(df2, _acc(), _costs(), CandidateSpace(), window_days=90, asymmetric=True)
    assert r1["ok"] and r2["ok"]
    assert r1["trend_ref"]["source"] == "pre_window_close_vs_ma"
    assert r1["trend_ref"] == r2["trend_ref"]
    assert r1["trend"] == r2["trend"]


def test_buy_hold_starts_at_first_open_with_same_costs():
    bars = pd.DataFrame([
        {"date": pd.Timestamp("2026-01-05"), "open": 4.0, "high": 4.3, "low": 3.9, "close": 4.2},
        {"date": pd.Timestamp("2026-01-06"), "open": 4.2, "high": 4.4, "low": 4.1, "close": 4.4},
    ])
    costs = _costs()
    q, cash, px = buy_hold_position(4.0, 100_000, 100, costs)
    assert px == pytest.approx(4.001)
    assert cash >= 0 and q % 100 == 0
    assert cash == pytest.approx(100_000 - q * 4.001 - trade_fee(q * 4.001, costs, "buy"))
    final = buy_hold_final(bars, 100_000, 100, costs)
    assert final == pytest.approx(cash + q * 4.4)
    # 起点是开盘价，不是首日收盘价（4.2）
    assert final > 100_000 * (4.4 / 4.2)


def _simple_lines():
    return [3.8, 3.9, 4.0, 4.1, 4.2]


def test_initial_inventory_respects_t1_and_t0():
    cal = [date(2026, 1, 5), date(2026, 1, 6)]
    costs = _costs(slippage_ticks=0)
    st1 = initialize_account(100_000, _simple_lines(), 2, 2, 1000, 4.0, costs, "e", cal[0], SettlementRule.T1, cal, init_price=4.0)
    held = [l for l in st1.lots if l.status == LotStatus.HOLDING]
    assert held and all(l.eligible_time == cal[1] and l.from_init for l in held)
    assert not try_sell(st1, held[0], 4.1, costs, cal[0], "", "", "path")  # 首日不能卖当天建的底仓
    assert try_sell(st1, held[0], 4.1, costs, cal[1], "", "", "path")
    st0 = initialize_account(100_000, _simple_lines(), 2, 2, 1000, 4.0, costs, "e", cal[0], SettlementRule.T0, cal, init_price=4.0)
    h0 = [l for l in st0.lots if l.status == LotStatus.HOLDING]
    assert all(l.eligible_time == cal[0] for l in h0)
    assert try_sell(st0, h0[0], 4.1, costs, cal[0], "", "", "path")


def test_grid_cycles_exclude_initial_inventory_sells():
    cal = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
    costs = _costs(slippage_ticks=0)
    st = initialize_account(100_000, _simple_lines(), 2, 2, 1000, 4.0, costs, "e", cal[0], SettlementRule.T0, cal, init_price=4.0)
    held = [l for l in st.lots if l.status == LotStatus.HOLDING]
    assert try_sell(st, held[0], 4.1, costs, cal[0], "", "", "path")
    assert st.completed_cycles == 1 and st.init_lot_sells == 1 and st.grid_completed_cycles == 0
    waiting = [l for l in st.lots if l.status == LotStatus.WAITING_BUY]
    lot = waiting[0]
    assert try_buy(st, lot, 3.9, 1000, costs, cal[1], SettlementRule.T0, cal, "", "", "path")
    assert not lot.from_init
    assert try_sell(st, lot, 4.0, costs, cal[2], "", "", "path")
    assert st.grid_completed_cycles == 1 and st.completed_cycles == 2


def test_tick_slippage_applies_to_fill_prices():
    cal = [date(2026, 1, 5), date(2026, 1, 6)]
    costs = _costs()  # 默认 1 跳 × 0.001
    assert costs.slippage_ticks == 1 and costs.tick_size == 0.001
    st = initialize_account(100_000, _simple_lines(), 2, 2, 1000, 4.0, costs, "e", cal[0], SettlementRule.T0, cal, init_price=4.0)
    init_fill = [f for f in st.fills if f.reason == "init"][0]
    assert init_fill.price == pytest.approx(4.001)
    lot = [l for l in st.lots if l.status == LotStatus.WAITING_BUY][0]
    try_buy(st, lot, 3.9, 1000, costs, cal[0], SettlementRule.T0, cal, "", "", "path")
    assert st.fills[-1].price == pytest.approx(3.901)
    try_sell(st, lot, 4.0, costs, cal[1], "", "", "path")
    assert st.fills[-1].price == pytest.approx(3.999)
    # 单格净额计入双边滑点
    pn = pair_net(3.9, 4.0, 1000, costs)
    pn0 = pair_net(3.9, 4.0, 1000, _costs(slippage_ticks=0))
    assert pn["gross"] == pytest.approx(pn0["gross"] - 2.0)


def test_min_step_ticks_gate_rejects_dense_grid():
    acc, costs = _acc(), _costs()
    # 低价 ETF 0.3% 步长：格差约 0.0036 元 < 5 跳
    c = build_manual_candidate(1.2, 0.003, 0.003, 8, acc, costs)
    assert not c.feasible and "最小报价单位" in (c.rejection_reason or "")
    ok = build_manual_candidate(4.0, 0.02, 0.02, 8, acc, costs)
    assert ok.feasible
    gaps = [b - a for a, b in zip(ok.lines, ok.lines[1:])]
    assert min(gaps) >= MIN_STEP_TICKS * 0.001 - 1e-9


def test_selection_prefers_true_grid_cycles():
    df = _df()
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    assert r["ok"]
    sc = r["selection_constraints"]
    assert sc["cycle_definition"] == "grid_buy_then_sell_both_paths"
    if sc["used_completed_cycle_pool"]:
        assert r["grid_cycles_min"] >= 1


def test_settlement_unified_between_daily_and_intraday():
    acc = _acc()
    assert resolve_settlement(acc, "跨境", "513100.SH").settlement == SettlementRule.T0
    assert resolve_settlement(acc, "商品债券", "518880.SH").settlement == SettlementRule.T0
    assert resolve_settlement(acc, None, "511010.SH").settlement == SettlementRule.T0
    assert resolve_settlement(acc, "宽基", "510300.SH").settlement == SettlementRule.T1
    # 用户显式 T+0 保持
    acc0 = _acc(settlement=SettlementRule.T0)
    assert resolve_settlement(acc0, "宽基", "510300.SH").settlement == SettlementRule.T0


def test_intraday_uses_daily_atr_from_aggregated_minutes():
    rows = []
    import numpy as np

    rng = np.random.default_rng(3)
    px = 4.0
    days = pd.bdate_range("2026-10-01", periods=40)
    for d in days:
        for k in range(48):
            ts = pd.Timestamp(d) + pd.Timedelta(hours=9, minutes=35 + 5 * k)
            o = px
            px = max(1.0, px * (1 + rng.normal(0, 0.0025)))
            rows.append({"date": ts, "open": o, "high": max(o, px) * 1.001, "low": min(o, px) * 0.999,
                         "close": px, "volume": 1e6, "amount": 4e6})
    mins = pd.DataFrame(rows)
    r = run_product_window(mins, _acc(), _costs(), CandidateSpace(), window_days=15, bar_unit="minute")
    assert r["ok"], r.get("reason")
    assert str(r["atr_source"]).startswith("daily_pre_window")
    # 日线 ATR 远大于 5 分钟 ATR（约 0.1%~0.3%）
    assert r["atr_pct"] > 0.005


# ---------------- 三、网格净贡献 / 胜率更名 / 同口径样本外 ----------------

def test_alpha_decomposes_into_holding_effect_and_grid_net():
    df = _df()
    r = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90)
    pm = r["product_metrics"]
    for k in ("static_base_return", "grid_net_contribution", "holding_effect", "outperform_days_ratio"):
        assert k in pm
    assert pm["alpha"] == pytest.approx(pm["holding_effect"] + pm["grid_net_contribution"], abs=2e-6)
    assert pm["grid_net_contribution"] == pytest.approx(pm["full_account_return"] - pm["static_base_return"], abs=2e-6)
    assert "不是单笔交易胜率" in pm["definitions"]["win_rate"]


def test_same_rule_oos_params_fixed_before_test_window():
    df = _df(480)
    r1 = run_product_window(df, _acc(), _costs(), CandidateSpace(), window_days=90, with_oos=True)
    o1 = r1["oos"]
    assert o1["ok"], o1.get("reason")
    assert o1["train_end"] < o1["test_start"] == r1["test_start"]
    for k in ("full_account_return", "alpha", "grid_net_contribution", "trade_count"):
        assert k in o1["oos"]
    # 扰动回测窗内价格：前窗选出的参数不变（样本外参数不含本窗信息）
    df2 = df.copy()
    idx = df2.index[-60:]
    df2.loc[idx, ["open", "high", "low", "close"]] = df2.loc[idx, ["open", "high", "low", "close"]] * 1.15
    r2 = run_product_window(df2, _acc(), _costs(), CandidateSpace(), window_days=90, with_oos=True)
    assert r2["oos"]["selected"]["base_step"] == o1["selected"]["base_step"]
    assert r2["oos"]["selected"]["n_slices"] == o1["selected"]["n_slices"]


def test_detail_suitability_uses_same_rule_oos():
    from backend.app.product.detail import run_detail

    d = run_detail("510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True)
    assert d["ok"]
    oos = d["oos_validation"]
    assert oos is not None
    comps = {c["key"]: c for c in d["suitability"]["components"]}
    if oos.get("ok") and "oos_net_return" in comps:
        assert comps["oos_net_return"]["raw"]["raw"] == pytest.approx(oos["oos"]["full_account_return"])
    assert "同口径样本外" in d["suitability"]["framing"]


# ---------------- 四、配置单按最新收盘价建格 ----------------

def test_config_sheet_rebuilt_at_latest_close_and_honest_labels():
    acc, costs = _acc(), _costs()
    c = build_manual_candidate(4.68, 0.026, 0.026, 10, acc, costs)
    sheet = build_config_sheet(
        c, anchor_date="2026-07-31", window_end="2026-12-11", current_price=4.067,
        current_price_date="2026-12-11", account=acc, costs=costs,
    )
    assert sheet["title"] == "网格配置单"
    assert sheet["anchor_price"] == 4.067 and sheet["basis"] == "latest_close"
    assert sheet["next_buy_price"] < 4.067 < sheet["next_sell_price"]
    assert sheet["backtest_grid"]["position"] == "below"
    assert sheet["backtest_grid"]["next_buy_price"] is None
    assert "正常范围内" not in sheet["entry_label"] and "可按建议仓位建仓" not in sheet["entry_label"]
    assert sheet["copy_text"].startswith("【ETF网格罗盘配置单】")
    assert BROKER_NOTE in sheet["copy_text"] and sheet["broker_note"] == BROKER_NOTE
    assert "仅用于历史验证" in sheet["anchor_split_note"]
    assert sheet["suggested_initial_inventory"] == c.n_up * sheet["quantity_per_grid"]
    for bad in ("最优", "稳赚", "保本", "优选"):
        assert bad not in sheet["copy_text"]


def test_config_sheet_keeps_suggestion_and_shows_holdings_gap():
    acc, costs = _acc(), _costs()
    c = build_manual_candidate(4.0, 0.02, 0.02, 8, acc, costs)
    sheet = build_config_sheet(
        c, anchor_date="2026-07-31", current_price=4.0, current_price_date="2026-12-11",
        account=acc, costs=costs, user_holdings=1000, available_cash=50_000,
    )
    sug = sheet["suggested_initial_inventory"]
    assert sug > 0 and sheet["holdings"]["user_holdings"] == 1000
    assert sheet["holdings"]["gap"] == 1000 - sug
    assert ("需补建" in sheet["holdings"]["label"]) or ("多" in sheet["holdings"]["label"]) or ("一致" in sheet["holdings"]["label"])
    cp = sheet["cash_plan"]
    assert cp["available_cash"] == 50_000 and 0 <= cp["affordable_buy_grids"] <= cp["buy_grids"]
    assert "你当前持仓" in sheet["copy_text"]


# ---------------- 五、扫描池 / 版本 ----------------

def test_universe_excludes_low_vol_and_algo_version():
    codes = [it["thscode"] for it in load_universe()["items"]]
    assert len(codes) == 86
    assert "511010.SH" not in codes and "511880.SH" not in codes
    assert result_cache.ALGO_VERSION == 11


def test_broker_form_maps_every_key_field():
    acc, costs = _acc(), _costs()
    c = build_manual_candidate(4.68, 0.026, 0.026, 10, acc, costs)
    sheet = build_config_sheet(
        c, anchor_date="2026-07-31", window_end="2026-12-11", current_price=4.067,
        current_price_date="2026-12-11", account=acc, costs=costs,
        etf_name="沪深300ETF", etf_code="510300.SH", user_holdings=500,
    )
    bf = sheet["broker_form"]
    assert "国元证券" in bf["title"] and "主流券商" in bf["title"]
    keys = {f["key"]: f for f in bf["fields"]}
    for k in ("symbol", "base_price", "price_range", "rise_fall", "qty", "amount", "init_position",
              "order_price", "rebound", "multiple", "validity"):
        assert k in keys, k
    assert "510300" in keys["symbol"]["value"]
    assert "4.067" in keys["base_price"]["value"] and "4.68" in keys["base_price"]["note"]
    assert "每下跌 2.60% 买入" in keys["rise_fall"]["value"] and "每上涨 2.60% 卖出" in keys["rise_fall"]["value"]
    q = sheet["quantity_per_grid"]
    assert str(q) in keys["qty"]["value"] and "元" in keys["amount"]["value"]
    gap = sheet["suggested_initial_inventory"] - 500
    assert f"还差 {gap} 份" in keys["init_position"]["value"]
    assert keys["rebound"]["value"] == "关闭"
    assert "卖一" in keys["order_price"]["value"] and "买一" in keys["order_price"]["value"]
    assert "叫法对照" in bf["aliases"] and "初始基准价" in bf["aliases"]
    assert bf["sources"] and all(s["url"].startswith("http") for s in bf["sources"])
    txt = sheet["copy_text"]
    assert txt.startswith("【ETF网格罗盘配置单】")
    assert "【券商条件单逐项对照（以国元证券 / 主流券商为例）】" in txt
    assert "初始基准价（触发基准价）：4.067" in txt and "叫法对照" in txt


def test_broker_form_asymmetric_and_surplus_holdings():
    acc, costs = _acc(), _costs()
    c = build_manual_candidate(4.0, 0.024, 0.03, 8, acc, costs)
    sheet = build_config_sheet(
        c, anchor_date="2026-07-31", current_price=4.0, current_price_date="2026-12-11",
        buy_delta=0.024, sell_delta=0.03, account=acc, costs=costs, user_holdings=10**6,
    )
    keys = {f["key"]: f for f in sheet["broker_form"]["fields"]}
    assert "每下跌 2.40% 买入" in keys["rise_fall"]["value"] and "每上涨 3.00% 卖出" in keys["rise_fall"]["value"]
    assert "非对称" in (keys["rise_fall"]["copy_note"] or "")
    assert "多出" in keys["init_position"]["value"] and "不用再买" in keys["init_position"]["value"]

"""未来函数测试（报告 4.1 / 10.2）：改动未来区间的数据，不得改变更早时点的锚点、初始建仓与 Walk-forward 选参。"""
from __future__ import annotations

import copy

import pandas as pd

from backend.app.backtest.execution import ExecRules, run_path_backtest
from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import (
    AccountConfig,
    CandidateSpace,
    CostConfig,
    DataRequest,
    ResearchConfig,
)
from backend.app.research.anchor import resolve_anchor
from backend.app.research.candidates import generate_candidates, select_robust_candidate
from backend.app.validation.walkforward import run_walk_forward


def _acct():
    return AccountConfig(
        budget=100_000, reserve_cash=10_000, fee_buffer=500, stress_ratio=0.2, max_stress_loss_rate=0.25
    )


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0, slippage_ticks=0)


def _perturb_future(df: pd.DataFrame, cutoff: str, factor: float = 1.6, inclusive: bool = True) -> pd.DataFrame:
    out = df.copy()
    d = pd.to_datetime(out["date"])
    m = d >= pd.Timestamp(cutoff) if inclusive else d > pd.Timestamp(cutoff)
    for c in ("open", "high", "low", "close"):
        out.loc[m, c] = out.loc[m, c] * factor
    return out


def _select(bars, warmup, account, costs, space):
    ctx = resolve_anchor(bars, warmup, atr_window=space.atr_window)
    trade = bars.iloc[ctx.trading_start_index:].reset_index(drop=True)
    cands = generate_candidates(warmup, ctx.P0, account, costs, space, fixed_atr=ctx.atr)
    return ctx, trade, select_robust_candidate(cands), cands


def test_anchor_and_initial_inventory_ignore_future_data():
    full = make_synthetic_ohlc(n_days=900, start="2021-01-04", seed=11)
    warmup = full.iloc[:30].reset_index(drop=True)
    bars = full.iloc[30:].reset_index(drop=True)
    account, costs, space = _acct(), _costs(), CandidateSpace()

    ctx1, trade1, sel1, c1 = _select(bars, warmup, account, costs, space)
    cutoff = str(bars.iloc[300]["date"])[:10]
    bars2 = _perturb_future(bars, cutoff, inclusive=False)
    ctx2, trade2, sel2, c2 = _select(bars2, warmup, account, costs, space)

    assert ctx1.P0 == ctx2.P0  # 锚点 = 首日开盘
    assert ctx1.P0 == float(bars.iloc[0]["open"])
    assert ctx1.atr == ctx2.atr
    assert sel1.lines == sel2.lines
    assert sel1.quantity_per_grid == sel2.quantity_per_grid
    assert sel1.initial_inventory == sel2.initial_inventory

    def init_fill(trade, sel):
        st = run_path_backtest(
            trade, sel.lines, sel.n_down, sel.n_up, sel.quantity_per_grid, sel.P0, costs, account,
            "t", "O-L-H-C", ExecRules(True, 0.001), "n",
        )
        f = [x for x in st.fills if x.reason == "init"][0]
        return f.trading_date, f.price, f.qty

    assert init_fill(trade1, sel1) == init_fill(trade2, sel2)
    d, px, _ = init_fill(trade1, sel1)
    assert px == float(trade1.iloc[0]["open"])  # 初始底仓按建仓时开盘价成交


def test_changing_future_warmup_not_used_before_anchor():
    # 预热只用锚点之前的数据：改动锚点之后的价格不影响 ATR
    full = make_synthetic_ohlc(n_days=400, start="2021-01-04", seed=12)
    warmup = full.iloc[:25].reset_index(drop=True)
    bars = full.iloc[25:].reset_index(drop=True)
    a = resolve_anchor(bars, warmup)
    b = resolve_anchor(_perturb_future(bars, str(bars.iloc[0]["date"])[:10], 0.7), warmup)
    assert a.P0 != b.P0  # 首日开盘本身被改了，锚点随之改变（它是当时可见价格）
    assert a.atr == b.atr


def test_pipeline_anchor_is_first_open(monkeypatch):
    import backend.app.service.research_runner as rr

    full = make_synthetic_ohlc(n_days=800, start="2021-01-04", seed=13)
    warm = full.iloc[:25].reset_index(drop=True)
    bars = full.iloc[25:].reset_index(drop=True)
    start = str(bars.iloc[0]["date"])[:10]
    end = str(bars.iloc[-1]["date"])[:10]

    def fake_fetch(thscode, s, e, basis="forward_adjusted", use_synthetic=False, **kw):
        return bars.copy(), "synthetic", []

    monkeypatch.setattr(rr, "fetch_daily_bars", fake_fetch)
    monkeypatch.setattr(rr, "_load_warmup", lambda cfg, df, syn, w: warm.copy())
    cfg = ResearchConfig(
        data=DataRequest(thscode="SYN.ETF", start=start, end=end, use_synthetic=True),
        account=_acct(),
        costs=_costs(),
    )
    r = rr.run_research(cfg)
    assert r["ok"], r
    assert r["P0"] == float(bars.iloc[0]["open"])
    assert r["P0"] != float(bars.iloc[-1]["close"])
    assert r["anchor"]["anchor_source"] == "first_open_executable"


def _wf_signature(wf):
    sig = []
    for w in wf["windows"]:
        s = w.get("selected") or {}
        sig.append(
            (
                w["window_id"],
                s.get("k"),
                s.get("width_down"),
                s.get("P0"),
                s.get("quantity_per_grid"),
                tuple(s.get("lines") or []),
            )
        )
    return sig


def test_walkforward_selection_ignores_data_after_test_start():
    df = make_synthetic_ohlc(n_days=1000, start="2021-01-04", seed=14)
    warm = df.iloc[:25].reset_index(drop=True)
    bars = df.iloc[25:].reset_index(drop=True)
    account, costs = _acct(), _costs()
    space = CandidateSpace(k_values=[0.75, 1.0, 1.5], width_multiples=[6.0, 12.0])
    wf1 = run_walk_forward(bars, account, costs, space, warmup=warm)
    assert wf1["window_count"] >= 3
    # 篡改第 2 个窗口测试首日「开盘之后」的全部数据（测试首日开盘是该窗的可执行锚点，保留不变）
    cutoff = wf1["windows"][1]["test_start"]
    bars2 = _perturb_future(bars, cutoff, 1.8)
    first_idx = bars2.index[pd.to_datetime(bars2["date"]) >= pd.Timestamp(cutoff)][0]
    bars2.loc[first_idx, "open"] = bars.loc[first_idx, "open"]
    wf2 = run_walk_forward(bars2, account, costs, space, warmup=warm)
    s1, s2 = _wf_signature(wf1), _wf_signature(wf2)
    # 第 1、2 窗的入选参数与部署锚点只依赖各自测试开始前的数据
    assert s1[:2] == s2[:2]
    # 训练试验评分也应一致
    t1 = [(t["window_id"], t["k"], t["width"], round(t["score"], 9)) for t in wf1["trials"] if t["window_id"] in ("W1", "W2")]
    t2 = [(t["window_id"], t["k"], t["width"], round(t["score"], 9)) for t in wf2["trials"] if t["window_id"] in ("W1", "W2")]
    assert t1 == t2


def test_walkforward_deployed_anchor_is_test_first_open():
    df = make_synthetic_ohlc(n_days=1000, start="2021-01-04", seed=15)
    warm = df.iloc[:25].reset_index(drop=True)
    bars = df.iloc[25:].reset_index(drop=True)
    wf = run_walk_forward(bars, _acct(), _costs(), CandidateSpace(), warmup=warm)
    dates = pd.to_datetime(bars["date"])
    for w in wf["windows"]:
        s = w.get("selected")
        if not s:
            continue
        first = bars[dates >= pd.Timestamp(w["test_start"])].iloc[0]
        assert abs(s["P0"] - float(first["open"])) < 1e-9, w["window_id"]

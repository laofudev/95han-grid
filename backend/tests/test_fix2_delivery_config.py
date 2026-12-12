"""fix2：配置单下一买/卖相对当前价、交割单逐笔持仓、手册口径年化、ROIC 分母。"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from backend.app.domain.types import AccountState, DailyEquity, Fill
from backend.app.product.config_sheet import build_config_sheet
from backend.app.product.delivery import annualized_trading, build_delivery_sheet
from backend.app.product.manual_step import build_manual_candidate
from backend.app.domain.config import AccountConfig, CostConfig


def _acc():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


def test_next_prices_relative_to_current_price_both_sides_of_anchor():
    # 等比 5%：基准 2.805 → 下方 2.672 / 2.545 / 2.423 / 2.308
    c = build_manual_candidate(2.805, 0.05, 0.05, 8, _acc(), _costs())
    sheet = build_config_sheet(
        c, anchor_date="2026-07-30", window_end="2026-12-10", current_price=2.352,
        current_price_date="2026-12-10",
    )
    lines = sorted(c.lines)
    exp_buy = max(p for p in lines if p < 2.352)
    exp_sell = min(p for p in lines if p > 2.352)
    # t75：回测格线（首日开盘锚点）的下一买卖只作历史对照，放在 backtest_grid
    bg = sheet["backtest_grid"]
    assert bg["next_buy_price"] == exp_buy
    assert bg["next_sell_price"] == exp_sell
    assert bg["next_sell_price"] < c.P0
    # 配置单本身按最新收盘价居中建格：上下都有触发价
    assert sheet["anchor_price"] == 2.352
    assert sheet["next_buy_price"] < 2.352 < sheet["next_sell_price"]
    assert "2026-07-30 ~ 2026-12-10" in sheet["anchor_label"]


def _state_daily():
    d0 = date(2026, 7, 30)
    days = [d0 + timedelta(days=i) for i in (0, 1, 4)]
    st = AccountState(cash=0, lots=[], fills=[], initial_equity=100_000)
    # init 底仓 2 份 × 1000 = 2000 @10
    st.fills.append(Fill("i", "init", "e", "buy", 2000, 10.0, 5.0, 0.0, days[0], "init", "", ""))
    st.fills.append(Fill("s1", "a", "e", "sell", 1000, 11.0, 5.0, 0.0, days[0], "gap", "", ""))
    st.fills.append(Fill("s2", "b", "e", "sell", 1000, 11.0, 5.0, 0.0, days[0], "gap", "", ""))
    st.fills.append(Fill("b1", "a", "e", "buy", 1000, 9.0, 5.0, 0.0, days[2], "path", "", ""))
    cash_init = 100_000 - 2000 * 10 - 5
    c1 = cash_init + 1000 * 11 - 5
    c2 = c1 + 1000 * 11 - 5
    c3 = c2 - 1000 * 9 - 5
    for i, (d, q, c, px) in enumerate([
        (days[0], 0, c2, 10.5),
        (days[1], 0, c2, 10.6),
        (days[2], 1000, c3, 9.5),
    ]):
        st.daily.append(DailyEquity(d, c, q, px, c + q * px, 0, 0, 0, 0, False))
    for idx, f in zip([0, 0, 0, 2], st.fills):
        f.bar_index = idx
    return st


def test_delivery_position_is_after_each_fill_and_roic_defined():
    st = _state_daily()
    out = build_delivery_sheet(st, prices_by_date={}, buy_hold_final=100_000, budget=100_000)
    rows = out["rows"]
    # fix3：交割单首行展示初始底仓（手册交割单首行即初始买入），持仓仍按逐笔滚动
    assert rows[0]["reason"] == "init" and rows[0]["side"] == "买入(初始底仓)"
    assert [r["position_qty"] for r in rows] == [2000, 1000, 0, 1000]
    # 清仓后 ROIC 不再除以 1 元
    assert rows[2]["position_qty"] == 0
    assert rows[2]["roic"] is not None and abs(rows[2]["roic"]) < 1
    assert [r["elapsed_trading_days"] for r in rows] == [1, 1, 1, 3]


def test_annualized_manual_formula():
    assert abs(annualized_trading(0.01, 5) - (1.01 ** 50 - 1)) < 1e-12

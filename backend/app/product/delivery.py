"""交割单：逐笔买卖 + 累计 ROIC / 全账户 / 基准 / 年化。

口径（对齐手册「5. 交割单术语」）：
- 持仓股数：该笔成交之后的持仓（逐笔滚动），不是日终快照。
- 年化收益率 = (1 + 全账户收益率) ^ (250 / 已过交易日) − 1，已过交易日按交易日计数（含首日）。
- ROIC = 网格收益金额 / 实际投入资金；实际投入资金取截至该笔的峰值
  max(初始权益 − 成交后现金, 持仓市值)。投入接近 0 时 ROIC 无定义，显示为空。
- 收益类列按该笔所在 K 线收盘价盯市（日线=当日收盘；分时=该根分钟线收盘）。
"""
from __future__ import annotations

from typing import Any, Optional

from backend.app.domain.types import AccountState

TRADING_DAYS_PER_YEAR = 250
MIN_INVESTED_RATIO = 0.01  # 实际投入资金低于初始权益 1% 时，ROIC 视为无定义


def annualized_trading(total_return: float, trading_days: int) -> Optional[float]:
    """手册口径年化：(1+r)^(250/已过交易日) − 1。"""
    if trading_days <= 0 or (1 + total_return) <= 0:
        return None
    try:
        return (1 + total_return) ** (TRADING_DAYS_PER_YEAR / trading_days) - 1
    except OverflowError:
        return float("inf")


def build_delivery_sheet(
    state: AccountState,
    *,
    prices_by_date: dict[str, float],
    buy_hold_final: float,
    budget: float,
    lot: int = 100,
    bar_timestamps: Optional[list[str]] = None,
    bar_unit: str = "day",
    open0: Optional[float] = None,
    costs: Any = None,
) -> dict[str, Any]:
    """生成可复制到 Excel 的交割明细。

    bar_timestamps：与 state.daily 一一对应的 K 线时间戳（分时含时分）。
    """
    v0 = state.initial_equity or budget
    n = len(state.daily)
    if n == 0:
        return {"rows": [], "copy_tsv": "", "definitions": {}}

    ts = list(bar_timestamps) if bar_timestamps and len(bar_timestamps) == n else None
    if ts is None:
        ts = [d.trading_date.isoformat() for d in state.daily]
    day_keys = [t[:10] for t in ts]
    intraday = bar_unit == "minute"

    # 交易日序号（含首日 = 1）
    uniq_days: list[str] = []
    for d in day_keys:
        if not uniq_days or uniq_days[-1] != d:
            if d not in uniq_days:
                uniq_days.append(d)
    day_ordinal = {d: i + 1 for i, d in enumerate(uniq_days)}

    from backend.app.backtest.benchmark import buy_hold_position

    first_px = prices_by_date.get(ts[0]) or prices_by_date.get(day_keys[0]) or state.daily[0].mark_price
    # 基准与卡片同口径：首日开盘价满仓买入，扣同一套佣金与滑点
    bh_open = float(open0) if open0 is not None and open0 > 0 else float(first_px)
    q_bh, cash_bh, _bh_px = buy_hold_position(bh_open, budget, lot, costs)

    # 逐笔滚动：持仓、现金
    run_qty = 0
    run_cash = v0
    peak_invested = 0.0
    fill_after: list[dict[str, Any]] = []
    for f in state.fills:
        notional = f.qty * f.price
        if f.side == "buy":
            run_qty += f.qty
            run_cash -= notional + f.fee + f.slip_cost
        else:
            run_qty -= f.qty
            run_cash += notional - f.fee - f.slip_cost
        fill_after.append({"qty": run_qty, "cash": run_cash})

    # 把每笔成交定位到 K 线：优先用回测内核记录的 bar_index；
    # 缺失时退化为「成交后持仓 + 现金」签名匹配（指针只前进）。
    cursor = 0

    def locate_bar(fill_index: int) -> int:
        nonlocal cursor
        bi = getattr(state.fills[fill_index], "bar_index", None)
        if bi is not None and 0 <= bi < n:
            cursor = max(cursor, bi)
            return bi
        fa = fill_after[fill_index]
        for i in range(cursor, n):
            d = state.daily[i]
            if d.quantity == fa["qty"] and abs(d.cash - fa["cash"]) < 0.05:
                cursor = i
                return i
        dkey = state.fills[fill_index].trading_date.isoformat()[:10]
        idx = cursor
        for i in range(cursor, n):
            if day_keys[i] <= dkey:
                idx = i
        return idx

    rows = []
    for fi, f in enumerate(state.fills):
        bi = locate_bar(fi)
        bar = state.daily[bi]
        mark = bar.mark_price
        after = fill_after[fi]
        pos_qty = after["qty"]
        cash_after = after["cash"]
        equity = cash_after + pos_qty * mark
        invested = max(v0 - cash_after, pos_qty * mark)
        peak_invested = max(peak_invested, invested)

        is_init = f.reason == "init"

        full_ret = equity / v0 - 1.0
        px = prices_by_date.get(ts[bi], prices_by_date.get(day_keys[bi], mark))
        bh_eq = cash_bh + q_bh * px
        bh_ret = bh_eq / budget - 1.0

        roic: Optional[float]
        if peak_invested < MIN_INVESTED_RATIO * v0:
            roic = None
        else:
            roic = (equity - v0) / peak_invested
        util = min(1.0, max(0.0, pos_qty * mark) / v0)

        elapsed = day_ordinal.get(day_keys[bi], 1)
        ann = annualized_trading(full_ret, elapsed)

        label = ts[bi]
        if intraday:
            label = label[:16].replace("T", " ")
        else:
            label = label[:10]
        if is_init:
            # 初始底仓这一行：成交发生在窗口首根 K 线的开盘，此刻按成交价（=开盘价）估值，
            # 收益只有买入费用（≈0），与手册交割单首行「买 … 各项收益 0.00%」一致。
            # 之后的成交仍按所在 K 线收盘价盯市。
            mark_init = f.price
            equity_init = cash_after + pos_qty * mark_init
            full_ret = equity_init / v0 - 1.0
            bh_ret = 0.0
            if peak_invested < MIN_INVESTED_RATIO * v0:
                roic = None
            else:
                roic = (equity_init - v0) / peak_invested
            util = min(1.0, max(0.0, pos_qty * mark_init) / v0)
            ann = annualized_trading(full_ret, elapsed)

        rows.append(
            {
                "date": label,
                "trading_day": day_keys[bi],
                "side": ("买入(初始底仓)" if is_init else "买入") if f.side == "buy" else "卖出",
                "side_key": f.side,
                "price": round(f.price, 6),
                "qty": f.qty,
                "position_qty": pos_qty,
                "capital_utilization": round(util, 6),
                "roic": None if roic is None else round(roic, 6),
                "full_account_return": round(full_ret, 6),
                "benchmark_return": round(bh_ret, 6),
                "annualized_return": None if ann is None else round(ann, 6),
                "elapsed_trading_days": elapsed,
                "fee": round(f.fee, 2),
                "reason": f.reason,
            }
        )

    header = [
        "日期", "方向", "成交价", "交易股数", "持仓股数(成交后)",
        "当期持仓占比", "ROIC", "全账户收益率", "基准收益率", "年化收益率", "已过交易日",
    ]

    def _p(x: Optional[float]) -> str:
        return "" if x is None else f"{x:.2%}"

    tsv_lines = ["\t".join(header)]
    for r in rows:
        tsv_lines.append(
            "\t".join(
                [
                    r["date"],
                    r["side"],
                    str(r["price"]),
                    str(r["qty"]),
                    str(r["position_qty"]),
                    _p(r["capital_utilization"]),
                    _p(r["roic"]),
                    _p(r["full_account_return"]),
                    _p(r["benchmark_return"]),
                    _p(r["annualized_return"]),
                    str(r["elapsed_trading_days"]),
                ]
            )
        )

    return {
        "rows": rows,
        "copy_tsv": "\n".join(tsv_lines),
        "count": len(rows),
        "buy_hold_final": round(buy_hold_final, 2),
        "definitions": {
            "position_qty": "持仓股数 = 该笔成交之后的持仓（逐笔滚动，含初始底仓；不含网格以外的长期底仓）。",
            "roic": "ROIC = 网格累计收益 / 实际投入资金；实际投入资金取截至该笔的峰值 max(初始权益−成交后现金, 持仓市值)。投入接近 0 时不计算。",
            "capital_utilization": "当期持仓占比 = 该笔成交后持仓市值 / 初始权益（逐笔的当期值）；上方卡片的「峰值资金利用率」是整段回测里实际投入资金的峰值 / 初始权益，两者定义不同。",
            "benchmark": "首日开盘价满仓买入（扣同一套佣金与滑点）持有至该笔所在 K 线的收益率。",
            "annualized_return": "年化收益率 = (1 + 全账户收益率) ^ (250 / 已过交易日) − 1；已过交易日含首日。早期交易日很少时该值会非常大，手册也说明其参考意义不大。",
            "mark": "收益类列按该笔所在 K 线收盘价盯市" + ("（分时为该根分钟线收盘，时间列含时分）。" if intraday else "（当日收盘）。"),
        },
    }

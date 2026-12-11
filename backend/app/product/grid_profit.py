"""每格利润：按当前网格参数估算「完成一次低买高卖（一格）」的价差收益，并统计回测中真实完成的网格来回。

估算口径：
- 网格线 lines（含锚点）来自当前配置单所用的候选网格；相邻两条线 lines[j] → lines[j+1] 是一个槽位的
  「在 lines[j] 买入、在 lines[j+1] 卖出」。对称网格各线按同一比例步长排布；非对称网格下方按买入步长、
  上方按卖出步长延拓，因此直接用相邻两条线的实际价差，不另设公式。
- 毛利润 = 每格份额 × (卖出价 − 买入价)。
- 费用沿用回测同一套规则：单边费用 = max(最低佣金, 佣金率 × 成交金额) + 该侧其他费用，另加该侧滑点
  （见 research.candidates.trade_fee / pair_net）。净利润 = 毛利润 − 买入费用 − 卖出费用。
- 「按中枢价估算」取买入线不高于中枢价（波段基准价）的最高一格；若中枢价低于最低买入线，取最低一格。

回测统计口径（真实成交配对）：
- 回测内核里每个网格槽位是一个 Lot，买入和卖出都记在同一个 lot_id 上；同一槽位卖出后回到等待买入，
  下一次买入再卖出是新的一次来回。按 lot_id 顺序配对：网格买入 → 之后同一槽位的卖出 = 一次完成的网格来回。
- 初始底仓的买入是一笔合并成交（lot_id = "init"），底仓槽位第一次卖出时没有对应的网格买入，
  单独计为「初始底仓卖出」，其买入成本按底仓成交价（窗口首根 K 线开盘价）计，买入费按数量比例分摊。
- 单次净利润 = 数量 × (卖出价 − 买入价) − 买入费 − 买入滑点 − 卖出费 − 卖出滑点。
"""
from __future__ import annotations

from typing import Any, Optional

from backend.app.domain.config import CostConfig, GridCandidate
from backend.app.domain.types import AccountState
from backend.app.research.candidates import pair_net, trade_fee


def _r(x: float, n: int = 2) -> float:
    return round(float(x), n)


def estimate_grid_profit(
    cand: GridCandidate,
    costs: CostConfig,
    *,
    buy_delta: Optional[float] = None,
    sell_delta: Optional[float] = None,
) -> dict[str, Any]:
    lines = [float(x) for x in cand.lines]
    q = int(cand.quantity_per_grid)
    if len(lines) < 2 or q <= 0:
        return {"ok": False, "reason": "网格线或每格份额不可用"}
    bd = cand.delta if buy_delta is None else float(buy_delta)
    sd = cand.delta if sell_delta is None else float(sell_delta)
    pairs = []
    for j in range(len(lines) - 1):
        info = pair_net(lines[j], lines[j + 1], q, costs)
        pairs.append(
            {
                "buy_price": lines[j],
                "sell_price": lines[j + 1],
                "gross": _r(info["gross"]),
                "fee_buy": _r(info["fee_buy"] + info["slip_buy"]),
                "fee_sell": _r(info["fee_sell"] + info["slip_sell"]),
                "fees": _r(info["fee_buy"] + info["fee_sell"] + info["slip_buy"] + info["slip_sell"]),
                "net": _r(info["net"]),
            }
        )
    anchor = float(cand.P0)
    # 中枢价所在的一格：买入线 ≤ 中枢价 的最高一格
    idx = 0
    for j, p in enumerate(pairs):
        if p["buy_price"] <= anchor + 1e-9:
            idx = j
    at_anchor = pairs[idx]
    nets = [p["net"] for p in pairs]
    grosses = [p["gross"] for p in pairs]
    return {
        "ok": True,
        "price_type": "按百分比",
        "quantity_per_grid": q,
        "anchor_price": anchor,
        "buy_delta": bd,
        "sell_delta": sd,
        "asymmetric": abs(bd - sd) > 1e-12,
        "commission_rate": costs.commission_rate,
        "min_commission": costs.min_commission,
        "slip_buy": costs.slip_buy,
        "slip_sell": costs.slip_sell,
        "at_anchor": at_anchor,
        "net_min": min(nets),
        "net_max": max(nets),
        "gross_min": min(grosses),
        "gross_max": max(grosses),
        "pairs": pairs,
        "note": (
            "按当前网格参数估算：每格份额 × 一格价差，再扣除买入、卖出两边的佣金"
            f"（佣金率 {costs.commission_rate:.4%}，单边最低 {costs.min_commission:g} 元"
            + ("，含滑点" if (costs.slip_buy or costs.slip_sell) else "")
            + "）。不同价位的一格价差不同，因此同时给出各格范围。历史估算，不代表未来收益。"
        ),
    }


def realized_grid_cycles(state: AccountState) -> dict[str, Any]:
    """按 lot_id 配对回测成交，统计已完成的网格来回与实际净利润。"""
    init_fill = next((f for f in state.fills if f.reason == "init"), None)
    init_fee_per_share = 0.0
    if init_fill is not None and init_fill.qty > 0:
        init_fee_per_share = (init_fill.fee + init_fill.slip_cost) / init_fill.qty

    by_lot: dict[str, list] = {}
    for f in state.fills:
        if f.reason == "init":
            continue
        by_lot.setdefault(f.lot_id, []).append(f)

    cycles: list[dict[str, Any]] = []
    init_sells: list[dict[str, Any]] = []
    open_buys = 0
    for lot_id, fs in by_lot.items():
        pending = None  # 该槽位尚未卖出的网格买入
        seen_any = False
        for f in fs:
            if f.side == "buy":
                if pending is not None:
                    # 理论上同一槽位不会连续两次买入；保守处理：前一笔仍视为未完成
                    open_buys += 1
                pending = f
                seen_any = True
            elif f.side == "sell":
                if pending is None and not seen_any and init_fill is not None:
                    buy_fee = init_fee_per_share * f.qty
                    gross = f.qty * (f.price - init_fill.price)
                    init_sells.append(
                        {
                            "qty": f.qty,
                            "buy_price": init_fill.price,
                            "sell_price": f.price,
                            "gross": gross,
                            "fees": buy_fee + f.fee + f.slip_cost,
                            "net": gross - buy_fee - f.fee - f.slip_cost,
                            "sell_date": f.trading_date.isoformat(),
                        }
                    )
                elif pending is not None:
                    gross = f.qty * (f.price - pending.price)
                    fees = pending.fee + pending.slip_cost + f.fee + f.slip_cost
                    cycles.append(
                        {
                            "qty": f.qty,
                            "buy_price": pending.price,
                            "sell_price": f.price,
                            "gross": gross,
                            "fees": fees,
                            "net": gross - fees,
                            "buy_date": pending.trading_date.isoformat(),
                            "sell_date": f.trading_date.isoformat(),
                        }
                    )
                    pending = None
                seen_any = True
        if pending is not None:
            open_buys += 1

    n = len(cycles)
    net_total = sum(c["net"] for c in cycles)
    gross_total = sum(c["gross"] for c in cycles)
    fees_total = sum(c["fees"] for c in cycles)
    nets = [c["net"] for c in cycles]
    return {
        "completed_cycles": n,
        "net_total": _r(net_total),
        "gross_total": _r(gross_total),
        "fees_total": _r(fees_total),
        "net_avg": _r(net_total / n) if n else None,
        "net_min": _r(min(nets)) if n else None,
        "net_max": _r(max(nets)) if n else None,
        "open_grid_buys": open_buys,
        "initial_inventory_sells": len(init_sells),
        "initial_inventory_net_total": _r(sum(c["net"] for c in init_sells)),
        "engine_completed_cycles": int(state.completed_cycles),
        "note": (
            "来自本次回测的真实成交：同一网格槽位「网格买入 → 之后卖出」记为一次完成的网格来回，"
            "净利润已扣买卖两边费用。初始底仓的卖出没有对应的网格买入，单独列出，不计入网格来回。"
            "尚未卖出的网格买入不计入。"
        ),
    }


def build_grid_profit(
    cand: GridCandidate,
    state: AccountState,
    costs: CostConfig,
    *,
    buy_delta: Optional[float] = None,
    sell_delta: Optional[float] = None,
) -> dict[str, Any]:
    est = estimate_grid_profit(cand, costs, buy_delta=buy_delta, sell_delta=sell_delta)
    est["realized"] = realized_grid_cycles(state)
    return est

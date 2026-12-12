"""筹码中枢近似：用日线成交额加权均价估计近期持仓成本中枢。

日线无法还原真实逐笔筹码分布；此处仅作分仓建议的可解释参考，不是精确筹码峰。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd


def estimate_chip_center(
    df: pd.DataFrame,
    *,
    lookback: int = 60,
    asof_index: Optional[int] = None,
) -> dict[str, Any]:
    work = df.reset_index(drop=True)
    if asof_index is not None:
        work = work.iloc[: asof_index + 1]
    if work.empty:
        return {"ok": False, "reason": "无K线"}

    tail = work.iloc[-lookback:] if len(work) >= lookback else work
    closes = tail["close"].astype(float)
    if "amount" in tail.columns:
        weights = tail["amount"].astype(float).clip(lower=0.0)
    elif "volume" in tail.columns:
        weights = (tail["volume"].astype(float).clip(lower=0.0) * closes)
    else:
        weights = pd.Series([1.0] * len(tail), index=tail.index)

    wsum = float(weights.sum())
    if wsum <= 0:
        center = float(closes.mean())
        method = "等权收盘均价（成交额缺失）"
    else:
        center = float((closes * weights).sum() / wsum)
        method = "近{0}日成交额加权收盘均价".format(len(tail))

    last = work.iloc[-1]
    price = float(last["close"])
    date = str(pd.Timestamp(last["date"]).date())
    rel = (price / center - 1.0) if center > 0 else 0.0

    # 分仓建议：相对筹码中枢的位置
    if rel <= -0.03:
        stance = "偏下"
        position_hint = "偏重"
        position_ratio = 0.65
        advice = (
            f"当前价相对近{len(tail)}日成交额加权中枢偏低约 {abs(rel):.1%}，"
            "可考虑高于五成的初始仓位启动网格（仍需保留下方补仓现金）。"
        )
    elif rel >= 0.03:
        stance = "偏上"
        position_hint = "偏轻"
        position_ratio = 0.35
        advice = (
            f"当前价相对近{len(tail)}日成交额加权中枢偏高约 {rel:.1%}，"
            "建议轻仓启动或暂缓加仓，优先观察是否回落至筹码中枢附近。"
        )
    else:
        stance = "中性"
        position_hint = "半仓"
        position_ratio = 0.50
        advice = (
            f"当前价接近近{len(tail)}日成交额加权中枢（偏离 {rel:+.1%}），"
            "可按约五成底仓启动，其余现金留作下方网格补仓。"
        )

    return {
        "ok": True,
        "method": method,
        "lookback_bars": int(len(tail)),
        "center": round(center, 6),
        "price": round(price, 6),
        "price_date": date,
        "relative": round(rel, 6),
        "stance": stance,
        "position_hint": position_hint,
        "position_ratio": position_ratio,
        "advice": advice,
        "limitation": (
            "日线成交额加权均价只是筹码中枢的粗近似，无法还原真实持仓成本分布；"
            "仅用于解释分仓倾向，不是买卖信号。"
        ),
    }

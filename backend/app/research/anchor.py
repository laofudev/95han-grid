"""回测锚点与初始底仓定价（研究报告 4.1）。

原则：历史回测的锚点和初始底仓只能用回测开始时当时可见的价格。
本版采用「可执行锚点」：锚点 P0 = 该段回测第一根 K 线的开盘价；
初始底仓在同一时刻按同一开盘价成交（建仓成交价 = 锚点 = 首日开盘）。
ATR 尺度只用该段第一根 K 线**之前**的 K 线（预热数据），不读首日及之后的高低收。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class AnchorContext:
    P0: float
    anchor_date: str
    anchor_source: str  # first_open_executable
    atr: float
    atr_bars_used: int
    atr_window: int
    atr_history_start: Optional[str]
    atr_history_end: Optional[str]
    warmup_bars_available: int
    trading_start_index: int  # 在传入 bars 中，正式回测从哪一行开始
    notes: list[str] = field(default_factory=list)


def _true_ranges(df: pd.DataFrame) -> np.ndarray:
    highs = df["high"].astype(float).values
    lows = df["low"].astype(float).values
    closes = df["close"].astype(float).values
    tr = np.zeros(len(df))
    if len(df) == 0:
        return tr
    tr[0] = highs[0] - lows[0]
    for i in range(1, len(df)):
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
    return tr


def _d(x) -> str:
    return pd.Timestamp(x).strftime("%Y-%m-%d")


def resolve_anchor(
    bars: pd.DataFrame,
    warmup: Optional[pd.DataFrame] = None,
    atr_window: int = 20,
    min_atr_bars: int = 5,
) -> AnchorContext:
    """确定一段回测的锚点。

    bars: 该段回测的 K 线（按日期升序）。
    warmup: 该段开始之前的 K 线（仅用于 ATR 预热，可为空）。
    若预热不足 atr_window 根，则把 bars 开头的若干根划为预热（不参与回测成交），
    直到预热达到 atr_window 根；仍不足 min_atr_bars 根则报错。
    """
    bars = bars.reset_index(drop=True)
    warm = (
        warmup.reset_index(drop=True)
        if warmup is not None and len(warmup)
        else pd.DataFrame(columns=bars.columns)
    )
    notes: list[str] = []
    start_idx = 0
    if len(warm) < atr_window:
        # 预热略少于窗口：直接用锚点前全部可见 K 线估算 ATR（仍只用过去数据），不推迟回测起点。
        # 预热严重不足（< min_atr_bars）：把段内开头若干根划为预热（不参与回测成交），直到达到 min_atr_bars。
        if len(warm) < min_atr_bars:
            need = min_atr_bars - len(warm)
            shift = min(need, max(0, len(bars) - 1))
            if shift > 0:
                start_idx = shift
                notes.append(
                    f"回测开始前可用预热仅 {len(warm)} 根，少于最少 {min_atr_bars} 根；"
                    f"已把区间开头 {shift} 根 K 线（{_d(bars.iloc[0]['date'])} 至 {_d(bars.iloc[shift-1]['date'])}）"
                    f"划为指标预热，正式回测与建仓从 {_d(bars.iloc[shift]['date'])} 开盘开始。"
                )
    hist = pd.concat([warm, bars.iloc[:start_idx]], ignore_index=True)
    if len(hist) < min_atr_bars:
        raise ValueError(
            f"锚点之前可见 K 线仅 {len(hist)} 根，少于最少 {min_atr_bars} 根，无法确定 ATR 尺度"
        )
    tr = _true_ranges(hist)
    used = tr[-atr_window:] if len(tr) >= atr_window else tr
    atr = float(np.mean(used))
    if len(used) < atr_window:
        notes.append(
            f"ATR 预热不足：仅用锚点之前 {len(used)} 根 K 线的真实波幅均值（目标 {atr_window} 根）。"
        )
    first = bars.iloc[start_idx]
    return AnchorContext(
        P0=float(first["open"]),
        anchor_date=_d(first["date"]),
        anchor_source="first_open_executable",
        atr=atr,
        atr_bars_used=int(len(used)),
        atr_window=int(atr_window),
        atr_history_start=_d(hist.iloc[0]["date"]) if len(hist) else None,
        atr_history_end=_d(hist.iloc[-1]["date"]) if len(hist) else None,
        warmup_bars_available=int(len(warm)),
        trading_start_index=int(start_idx),
        notes=notes,
    )

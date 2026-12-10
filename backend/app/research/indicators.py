"""ATR20 与诊断指标；只用研究时点之前的数据。"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np
import pandas as pd


def true_range(high: float, low: float, prev_close: float) -> float:
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr_series(df: pd.DataFrame, window: int = 20) -> pd.Series:
    """简单均值 ATR（非 Wilder 平滑），按报告固定定义。"""
    if df.empty:
        return pd.Series(dtype=float)
    highs = df["high"].astype(float).values
    lows = df["low"].astype(float).values
    closes = df["close"].astype(float).values
    tr = np.zeros(len(df))
    tr[0] = highs[0] - lows[0]
    for i in range(1, len(df)):
        tr[i] = true_range(highs[i], lows[i], closes[i - 1])
    s = pd.Series(tr, index=df.index)
    return s.rolling(window=window, min_periods=window).mean()


def atr_at_end(df: pd.DataFrame, window: int = 20) -> float:
    series = atr_series(df, window)
    if series.empty or pd.isna(series.iloc[-1]):
        raise ValueError(f"ATR{window} 不足：需要至少 {window} 根有效 K 线")
    return float(series.iloc[-1])


def trend_efficiency(closes: Sequence[float], horizon: int) -> float:
    if len(closes) <= horizon:
        return float("nan")
    c = np.asarray(closes, dtype=float)
    net = abs(c[-1] - c[-1 - horizon])
    path = np.sum(np.abs(np.diff(c[-horizon - 1 :])))
    if path <= 0:
        return float("nan")
    return float(net / path)


def log1p_safe(x: float) -> float:
    return math.log1p(x)

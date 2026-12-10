"""最近市场状态诊断：趋势效率、波动、近期涨跌（软评分输入）。"""
from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd

from backend.app.research.indicators import atr_at_end, trend_efficiency


def compute_recent_state(
    df: pd.DataFrame,
    *,
    short_days: int = 63,
    long_days: int = 126,
    atr_window: int = 20,
    asof_index: Optional[int] = None,
) -> dict[str, Any]:
    work = df.reset_index(drop=True)
    if asof_index is not None:
        work = work.iloc[: asof_index + 1]
    closes = work["close"].astype(float).tolist()
    n = len(closes)
    out: dict[str, Any] = {
        "bars": n,
        "short_days": short_days,
        "long_days": long_days,
        "last_date": str(pd.Timestamp(work.iloc[-1]["date"]).date()) if n else None,
        "last_close": float(closes[-1]) if n else None,
    }
    if n <= short_days:
        out["er_short"] = None
        out["return_short"] = None
    else:
        out["er_short"] = _round(trend_efficiency(closes, short_days))
        out["return_short"] = _round(closes[-1] / closes[-1 - short_days] - 1)

    if n <= long_days:
        out["er_long"] = None
        out["return_long"] = None
    else:
        out["er_long"] = _round(trend_efficiency(closes, long_days))
        out["return_long"] = _round(closes[-1] / closes[-1 - long_days] - 1)

    if n > atr_window:
        try:
            atr = atr_at_end(work.iloc[:-1] if n > atr_window else work, atr_window)
            out["atr"] = _round(atr)
            out["atr_pct"] = _round(atr / closes[-1]) if closes[-1] else None
        except ValueError:
            out["atr"] = None
            out["atr_pct"] = None
    else:
        out["atr"] = None
        out["atr_pct"] = None

    # 近窗实现波动（日收益标准差年化）
    if n > short_days + 1:
        r = np.diff(np.log(np.asarray(closes[-(short_days + 1) :], dtype=float)))
        out["vol_short_ann"] = _round(float(np.std(r, ddof=1) * np.sqrt(252))) if len(r) > 1 else None
    else:
        out["vol_short_ann"] = None

    return out


def _round(x: float | None, nd: int = 6) -> float | None:
    if x is None or (isinstance(x, float) and (x != x)):
        return None
    return round(float(x), nd)

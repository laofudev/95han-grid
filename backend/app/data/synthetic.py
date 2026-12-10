"""内置合成/示例日线：无扶摇 Key 时跑通全流程。"""
from __future__ import annotations

import hashlib
from datetime import date, timedelta

import numpy as np
import pandas as pd


def _trading_days(start: date, n: int) -> list[date]:
    out = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def make_synthetic_ohlc(
    n_days: int = 1300,
    start: str = "2021-01-04",
    seed: int = 42,
    start_price: float = 4.0,
    thscode: str = "SYN.ETF",
) -> pd.DataFrame:
    """均值回归 + 噪声的合成 ETF 日线，便于网格演示。"""
    rng = np.random.default_rng(seed)
    days = _trading_days(date.fromisoformat(start), n_days)
    prices = [start_price]
    for i in range(1, n_days):
        # OU-like mean reversion around start_price
        prev = prices[-1]
        shock = rng.normal(0, 0.015)
        mr = 0.05 * (start_price - prev)
        nxt = max(0.5, prev * (1 + mr + shock))
        prices.append(nxt)

    rows = []
    for i, d in enumerate(days):
        c = prices[i]
        o = c * (1 + rng.normal(0, 0.003))
        h = max(o, c) * (1 + abs(rng.normal(0, 0.006)))
        l = min(o, c) * (1 - abs(rng.normal(0, 0.006)))
        vol = float(rng.integers(5_000_000, 50_000_000))
        rows.append(
            {
                "date": d,
                "open": round(o, 3),
                "high": round(h, 3),
                "low": round(l, 3),
                "close": round(c, 3),
                "volume": vol,
                "amount": round(vol * c, 2),
            }
        )
    df = pd.DataFrame(rows)
    df.attrs["thscode"] = thscode
    df.attrs["source"] = "synthetic"
    df.attrs["price_basis"] = "forward_adjusted"
    return df


def make_handcrafted_t1_path() -> pd.DataFrame:
    """手工可算：先下穿买入再上冲卖出，用于 T+1 测试。
    P0≈4.0，买入线 3.94，卖出线 4.00。
    Day1: 开 4.00，低 3.90，高 4.05，收 4.02 → 买入后当日不可卖
    Day2: 开 4.02，低 3.95，高 4.10，收 4.08 → 可卖
    """
    rows = [
        {"date": date(2024, 1, 2), "open": 4.0, "high": 4.05, "low": 3.90, "close": 4.02, "volume": 1e7, "amount": 4e7},
        {"date": date(2024, 1, 3), "open": 4.02, "high": 4.10, "low": 3.95, "close": 4.08, "volume": 1e7, "amount": 4e7},
        {"date": date(2024, 1, 4), "open": 4.08, "high": 4.12, "low": 4.00, "close": 4.05, "volume": 1e7, "amount": 4e7},
    ]
    df = pd.DataFrame(rows)
    df.attrs["source"] = "synthetic_handcrafted"
    return df


def dataframe_sha256(df: pd.DataFrame) -> str:
    payload = df.to_csv(index=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()

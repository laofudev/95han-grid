"""数据质量门：缺口、零成交、重复日期。"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


REQUIRED = ["date", "open", "high", "low", "close", "volume"]


@dataclass
class QualityReport:
    ok: bool
    rows: int
    issues: list[str]
    warnings: list[str]


def validate_bars(df: pd.DataFrame, min_rows: int = 60) -> QualityReport:
    issues: list[str] = []
    warnings: list[str] = []
    if df is None or df.empty:
        return QualityReport(False, 0, ["空数据"], [])
    for col in REQUIRED:
        if col not in df.columns:
            issues.append(f"缺少列 {col}")
    if issues:
        return QualityReport(False, len(df), issues, warnings)

    if df["date"].duplicated().any():
        issues.append("存在重复交易日")
    if not df["date"].is_monotonic_increasing:
        warnings.append("日期未严格递增，已建议排序")

    bad_ohlc = (
        (df["high"] < df["low"])
        | (df["high"] < df["open"])
        | (df["high"] < df["close"])
        | (df["low"] > df["open"])
        | (df["low"] > df["close"])
    )
    if bad_ohlc.any():
        issues.append(f"OHLC 逻辑错误行数: {int(bad_ohlc.sum())}")

    zero_vol = (df["volume"] <= 0).sum()
    if zero_vol:
        warnings.append(f"成交量≤0 的交易日: {int(zero_vol)}")

    if len(df) < min_rows:
        issues.append(f"有效交易日 {len(df)} < 最低要求 {min_rows}")

    return QualityReport(ok=len(issues) == 0, rows=len(df), issues=issues, warnings=warnings)

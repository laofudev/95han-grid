"""本地 Parquet 缓存；不含 API Key。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

CACHE_DIR = Path(__file__).resolve().parents[3] / ".cache" / "bars"


def cache_key(thscode: str, start: str, end: str, price_basis: str) -> str:
    raw = f"fuyao-v2|{thscode}|{start}|{end}|{price_basis}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _paths(thscode: str, start: str, end: str, price_basis: str) -> tuple[Path, Path]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    k = cache_key(thscode, start, end, price_basis)
    return CACHE_DIR / f"{k}.parquet", CACHE_DIR / f"{k}.meta.json"


def load_cached(thscode: str, start: str, end: str, price_basis: str) -> pd.DataFrame | None:
    df, _ = load_cached_with_meta(thscode, start, end, price_basis)
    return df


def load_cached_with_meta(
    thscode: str, start: str, end: str, price_basis: str
) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    path, meta_path = _paths(thscode, start, end, price_basis)
    if not path.exists():
        return None, {}
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    return pd.read_parquet(path), meta


def save_cached(df: pd.DataFrame, thscode: str, start: str, end: str, price_basis: str) -> Path:
    return save_cached_with_meta(df, thscode, start, end, price_basis, {})


def save_cached_with_meta(
    df: pd.DataFrame, thscode: str, start: str, end: str, price_basis: str, meta: dict[str, Any]
) -> Path:
    path, meta_path = _paths(thscode, start, end, price_basis)
    df.to_parquet(path, index=False)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

"""新浪免费分钟 K 线（非官方）。本地缓存；失败不伪造。

接口示例：
https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData?symbol=sz159915&scale=5&ma=no&datalen=1970

单次最多约 1970 根。scale=1/5/15/30/60（分钟）。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import pandas as pd

CACHE_DIR = Path(__file__).resolve().parents[3] / ".cache" / "sina_mins"
SINA_URL = (
    "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
    "?symbol={symbol}&scale={scale}&ma=no&datalen={datalen}"
)
DEFAULT_DATALEN = 1970
# 缓存新鲜度：盘中 5 分钟，收盘后可更长；统一用 300 秒
CACHE_TTL_SEC = 300


class SinaMinsError(Exception):
    def __init__(self, message: str, *, category: str = "sina"):
        super().__init__(message)
        self.message = message
        self.category = category


def to_sina_symbol(thscode: str) -> str:
    code = thscode.strip().upper()
    if code.endswith(".SH"):
        return "sh" + code[:6]
    if code.endswith(".SZ"):
        return "sz" + code[:6]
    if code.endswith(".BJ"):
        return "bj" + code[:6]
    # bare 6-digit: infer exchange by leading digit
    if len(code) == 6 and code.isdigit():
        if code.startswith(("5", "6", "9")):
            return "sh" + code
        return "sz" + code
    raise SinaMinsError(f"无法识别代码: {thscode}", category="symbol")


def _cache_paths(symbol: str, scale: int) -> tuple[Path, Path]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    raw = f"sina-mins-v1|{symbol}|{scale}|{DEFAULT_DATALEN}"
    key = hashlib.sha256(raw.encode()).hexdigest()[:24]
    return CACHE_DIR / f"{key}.parquet", CACHE_DIR / f"{key}.meta.json"


def _load_cache(symbol: str, scale: int) -> tuple[Optional[pd.DataFrame], dict[str, Any]]:
    path, meta_path = _cache_paths(symbol, scale)
    if not path.exists():
        return None, {}
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    fetched_at = float(meta.get("fetched_at") or 0)
    if fetched_at and (time.time() - fetched_at) > CACHE_TTL_SEC:
        return None, meta  # stale
    try:
        return pd.read_parquet(path), meta
    except Exception:
        return None, meta


def _save_cache(df: pd.DataFrame, symbol: str, scale: int, meta: dict[str, Any]) -> None:
    path, meta_path = _cache_paths(symbol, scale)
    df.to_parquet(path, index=False)
    meta = {**meta, "fetched_at": time.time()}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_sina_mins(
    thscode: str,
    *,
    scale: int = 5,
    datalen: int = DEFAULT_DATALEN,
    use_cache: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any], list[str]]:
    """拉取分钟 K 线，返回 (df, meta, warnings)。

    df 列：date(datetime64), open, high, low, close, volume, amount
    与日线回测引擎兼容（按根 K 线迭代）。
    """
    if scale not in (1, 5, 15, 30, 60):
        raise SinaMinsError(f"scale 仅支持 1/5/15/30/60，收到 {scale}", category="param")
    symbol = to_sina_symbol(thscode)
    warnings: list[str] = []

    if use_cache:
        cached, cmeta = _load_cache(symbol, scale)
        if cached is not None and not cached.empty:
            meta = {
                **cmeta,
                "source": "sina_mins_cache",
                "symbol": symbol,
                "scale": scale,
                "thscode": thscode.strip().upper(),
                "rows": len(cached),
            }
            return cached.copy(), meta, warnings

    url = SINA_URL.format(symbol=symbol, scale=scale, datalen=datalen)
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 etf-grid-dashboard/1.0"})
    try:
        with urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except HTTPError as e:
        raise SinaMinsError(f"新浪分钟线 HTTP {e.code}", category="http") from e
    except URLError as e:
        raise SinaMinsError(f"新浪分钟线网络错误: {e.reason}", category="network") from e
    except Exception as e:  # noqa: BLE001
        raise SinaMinsError(f"新浪分钟线请求失败: {e}", category="network") from e

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SinaMinsError("新浪分钟线返回非 JSON", category="parse") from e
    if not isinstance(data, list) or not data:
        raise SinaMinsError("新浪分钟线无数据（空列表或格式异常）", category="empty")

    rows = []
    for item in data:
        try:
            rows.append(
                {
                    "date": pd.Timestamp(item["day"]),
                    "open": float(item["open"]),
                    "high": float(item["high"]),
                    "low": float(item["low"]),
                    "close": float(item["close"]),
                    "volume": float(item.get("volume") or 0),
                    "amount": float(item.get("amount") or 0),
                }
            )
        except Exception:
            continue
    if not rows:
        raise SinaMinsError("新浪分钟线解析后无有效行", category="parse")

    df = pd.DataFrame(rows).sort_values("date").drop_duplicates("date").reset_index(drop=True)
    meta = {
        "source": "sina_mins",
        "symbol": symbol,
        "scale": scale,
        "thscode": thscode.strip().upper(),
        "rows": len(df),
        "start": str(df.iloc[0]["date"]),
        "end": str(df.iloc[-1]["date"]),
        "url_host": "quotes.sina.cn",
        "note": "非官方接口，深度受 datalen≈1970 限制；失败时不会伪造数据。",
    }
    if use_cache:
        _save_cache(df, symbol, scale, meta)
    return df, meta, warnings


def trading_day_count(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    days = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    return int(days.nunique())


def slice_last_trading_days(df: pd.DataFrame, n_days: int) -> pd.DataFrame:
    """截取最近 n 个交易日的全部分钟 K 线。"""
    work = df.reset_index(drop=True).copy()
    if work.empty or n_days <= 0:
        return work
    work["_day"] = pd.to_datetime(work["date"]).dt.strftime("%Y-%m-%d")
    uniq = sorted(work["_day"].unique())
    keep = set(uniq[-n_days:])
    out = work[work["_day"].isin(keep)].drop(columns=["_day"]).reset_index(drop=True)
    return out

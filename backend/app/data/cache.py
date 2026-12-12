"""本地 Parquet 缓存；不含 API Key。

日线盘中保护（北京时间）：交易日 15:05 前拉取、且请求终点 >= 当天的日线，当天那根 K 线可能还没收盘
（半截成交量 / 收盘价）。这类缓存在当天 15:05 之后（或之后任意时刻）访问时视为过期，自动重拉。
写入时间记在 meta 的 fetched_at；旧缓存没有该字段时退回用文件修改时间判断。
历史区间（请求终点早于写入当天）不受影响，照常命中。
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pandas as pd

CACHE_DIR = Path(__file__).resolve().parents[3] / ".cache" / "bars"
CST = ZoneInfo("Asia/Shanghai")
DAILY_CLOSE_HHMM = (15, 5)  # 15:00 收盘后留 5 分钟给数据源落地


def now_cst() -> datetime:
    return datetime.now(CST)


def cache_key(thscode: str, start: str, end: str, price_basis: str) -> str:
    raw = f"fuyao-v2|{thscode}|{start}|{end}|{price_basis}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _paths(thscode: str, start: str, end: str, price_basis: str) -> tuple[Path, Path]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    k = cache_key(thscode, start, end, price_basis)
    return CACHE_DIR / f"{k}.parquet", CACHE_DIR / f"{k}.meta.json"


def _parse_fetched_at(meta: dict[str, Any], fallback_mtime: Optional[float]) -> Optional[datetime]:
    raw = meta.get("fetched_at") if isinstance(meta, dict) else None
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=CST)
            return dt.astimezone(CST)
        except ValueError:
            pass
    if fallback_mtime is not None:
        return datetime.fromtimestamp(float(fallback_mtime), CST)
    return None


def is_partial_daily_stale(
    end: str,
    fetched_at: Optional[datetime],
    now: Optional[datetime] = None,
) -> bool:
    """缓存是否可能含盘中未收盘的当日 K 线、且现在已经收盘（需重拉）。

    条件：写入时刻是工作日 15:05 前；请求终点 >= 写入当天；现在 >= 写入当天 15:05。
    """
    if fetched_at is None:
        return False
    f = fetched_at.astimezone(CST)
    fd = f.date()
    if fd.weekday() >= 5:
        return False  # 周末没有盘中 K 线
    if (f.hour, f.minute) >= DAILY_CLOSE_HHMM:
        return False  # 收盘后写入，当天 K 线已完整
    try:
        end_d = date.fromisoformat(str(end)[:10])
    except ValueError:
        return False
    if end_d < fd:
        return False  # 历史区间，不含写入当天
    close_dt = datetime(fd.year, fd.month, fd.day, DAILY_CLOSE_HHMM[0], DAILY_CLOSE_HHMM[1], tzinfo=CST)
    cur = (now or now_cst()).astimezone(CST)
    return cur >= close_dt


def load_cached(thscode: str, start: str, end: str, price_basis: str) -> pd.DataFrame | None:
    df, _ = load_cached_with_meta(thscode, start, end, price_basis)
    return df


def load_cached_with_meta(
    thscode: str,
    start: str,
    end: str,
    price_basis: str,
    *,
    now: Optional[datetime] = None,
) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    """命中且未过期时返回 (df, meta)；不存在或盘中半截缓存已过期时返回 (None, meta)。"""
    path, meta_path = _paths(thscode, start, end, price_basis)
    if not path.exists():
        return None, {}
    meta: dict[str, Any] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = None
    fetched = _parse_fetched_at(meta, mtime)
    if is_partial_daily_stale(end, fetched, now):
        return None, {**meta, "stale_reason": "intraday_partial_bar"}
    return pd.read_parquet(path), meta


def save_cached(df: pd.DataFrame, thscode: str, start: str, end: str, price_basis: str) -> Path:
    return save_cached_with_meta(df, thscode, start, end, price_basis, {})


def save_cached_with_meta(
    df: pd.DataFrame,
    thscode: str,
    start: str,
    end: str,
    price_basis: str,
    meta: dict[str, Any],
    *,
    now: Optional[datetime] = None,
) -> Path:
    path, meta_path = _paths(thscode, start, end, price_basis)
    cur = (now or now_cst()).astimezone(CST)
    out_meta = dict(meta or {})
    out_meta.setdefault("fetched_at", cur.isoformat())
    try:
        end_d = date.fromisoformat(str(end)[:10])
        out_meta["may_contain_partial_bar"] = bool(
            end_d >= cur.date() and cur.weekday() < 5 and (cur.hour, cur.minute) < DAILY_CLOSE_HHMM
        )
    except ValueError:
        pass
    df.to_parquet(path, index=False)
    meta_path.write_text(json.dumps(out_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

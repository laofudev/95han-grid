"""首页 / 详情页回测结果的磁盘缓存（JSON）。

缓存键 = 所有影响结果的请求参数 + 算法版本号（ALGO_VERSION，改算法时 +1）。
失效判断（按北京时间）：
- 日线：给结果打上「数据时段」标记 = (最近一个已收盘的工作日, 生成时是否已过当日收盘)。
  请求时若当前时段标记与缓存不同（跨过 15:05 收盘、或到了下一个交易日）就重算。
  另外比较底层日线缓存文件的修改时间：若底层行情在结果生成之后被重新写入，也重算。
- 分时：分钟线盘中会变，结果最多保留 INTRADAY_TTL_SEC（300 秒，与新浪分钟线缓存 TTL 一致）。
- 失败结果（ok=false，或首页全部标的失败）：最多保留 FAILURE_TTL_SEC（60 秒），避免把一次数据源故障固化。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parents[3]
RESULT_CACHE_DIR = ROOT / ".cache" / "product_results"
BARS_CACHE_DIR = ROOT / ".cache" / "bars"

# 改动回测 / 选参 / 榜单排序算法时 +1，让旧缓存全部失效
# v3：新增「首日开盘锚点」对照超额（anchor_comparison），旧缓存缺该字段
# v4：修复每日交易信号日期匹配（旧缓存里信号全是「观望」）；扫描清单 20 → 42 只
# v10（t72）：步长按回测窗 ATR×k_max(2) 定尺度
ALGO_VERSION = 13  # t80: 选参优先网内时间占比 ≥ 50%（无达标候选则兜底并标记），新增网内 / 空仓占比字段；t79: 配置单 / 每格利润 / 极端测算同一套份数、持仓超底仓最大持仓自洽、小资金提醒、手动步长交易次数、ATR 费用下限文案

INTRADAY_TTL_SEC = 300
FAILURE_TTL_SEC = 60
# 公开接口防刷：同一缓存键在冷却期内再次 force_refresh=true 时直接复用刚算好的结果，不重复重算
FORCE_REFRESH_COOLDOWN_SEC = int(os.getenv("FORCE_REFRESH_COOLDOWN_SEC", "180"))
DAILY_CLOSE_HHMM = (15, 5)  # 15:00 收盘后留 5 分钟给数据源落地

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def now_beijing() -> datetime:
    return datetime.now(CST)


def daily_data_period(now: Optional[datetime] = None) -> str:
    """日线数据时段 = 最近一个已收盘的工作日（北京时间，15:05 视为收盘）。

    工作日 15:05 前 → 上一工作日；15:05 后 → 当天；周末 → 周五。
    不区分节假日：节假日收盘后会多算一次，但结果不变。
    """
    now = (now or now_beijing()).astimezone(CST)
    d = now.date()
    closed_today = (now.hour, now.minute) >= DAILY_CLOSE_HHMM
    if not (d.weekday() < 5 and closed_today):
        d = d - timedelta(days=1)
        while d.weekday() >= 5:
            d = d - timedelta(days=1)
    return d.isoformat()


def _canonical(params: dict[str, Any]) -> str:
    return json.dumps(params, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def make_key(kind: str, params: dict[str, Any]) -> str:
    raw = f"product-result-v{ALGO_VERSION}|{kind}|{_canonical(params)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        lk = _locks.get(key)
        if lk is None:
            lk = threading.Lock()
            _locks[key] = lk
        return lk


def _latest_bars_cache_mtime() -> float:
    try:
        return max((p.stat().st_mtime for p in BARS_CACHE_DIR.glob("*.parquet")), default=0.0)
    except OSError:
        return 0.0


def _is_failure(result: dict[str, Any]) -> bool:
    if not result.get("ok", False):
        return True
    ranking = result.get("ranking")
    if isinstance(ranking, list) and ranking and not any(r.get("ok") for r in ranking):
        return True
    return False


def _read(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _write(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _entry_valid(entry: dict[str, Any], mode: str, now_ts: float, now: datetime) -> tuple[bool, str]:
    if entry.get("algo_version") != ALGO_VERSION:
        return False, "algo_version_changed"
    gen_ts = float(entry.get("generated_ts") or 0)
    age = now_ts - gen_ts
    if entry.get("is_failure"):
        return (age <= FAILURE_TTL_SEC), ("failure_fresh" if age <= FAILURE_TTL_SEC else "failure_expired")
    if mode == "intraday":
        return (age <= INTRADAY_TTL_SEC), ("intraday_fresh" if age <= INTRADAY_TTL_SEC else "intraday_expired")
    if entry.get("data_period") != daily_data_period(now):
        return False, "daily_period_changed"
    if _latest_bars_cache_mtime() > gen_ts + 1.0:
        return False, "bars_cache_updated"
    return True, "daily_fresh"


# ---------- 过期先返（stale-while-revalidate） ----------
# 当前时段没有新鲜结果时，若磁盘上有「同算法版本、同逻辑参数（忽略 end 日期与数据时段）」的旧结果，
# 先把旧结果秒返（stale=true, refreshing=true），同时在后台线程里重算并写回缓存。
# 绝不返回其它 ALGO_VERSION 的旧结果（字段 / 口径可能已变）。
STALE_IGNORE_PARAMS = ("end",)  # 默认 end = 当天日期，每天都不同；不影响「是不是同一份请求」
STALE_MAX_AGE_DAILY_SEC = int(os.getenv("STALE_MAX_AGE_DAILY_SEC", str(7 * 86400)))
STALE_MAX_AGE_INTRADAY_SEC = int(os.getenv("STALE_MAX_AGE_INTRADAY_SEC", "1800"))
STALE_SCAN_LIMIT = 60  # 只看最近修改的这么多个同类文件

_inflight: set[str] = set()  # 正在后台刷新的缓存键
_last_fail: dict[str, float] = {}  # 缓存键 -> 最近一次后台刷新失败的时间戳（失败后 FAILURE_TTL_SEC 内不再重试）
_inflight_guard = threading.Lock()


def _logical_params(params: dict[str, Any]) -> str:
    return _canonical({k: v for k, v in params.items() if k not in STALE_IGNORE_PARAMS})


def _find_stale(kind: str, params: dict[str, Any], mode: str, now_ts: float) -> Optional[dict[str, Any]]:
    """找同算法版本、同逻辑参数、非失败的最新旧结果；没有则 None。"""
    want = _logical_params(params)
    max_age = STALE_MAX_AGE_INTRADAY_SEC if mode == "intraday" else STALE_MAX_AGE_DAILY_SEC
    try:
        files = sorted(
            RESULT_CACHE_DIR.glob(f"{kind}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )[:STALE_SCAN_LIMIT]
    except OSError:
        return None
    best: Optional[dict[str, Any]] = None
    for f in files:
        entry = _read(f)
        if not entry:
            continue
        if entry.get("algo_version") != ALGO_VERSION or entry.get("kind") != kind:
            continue
        if entry.get("mode") != mode or entry.get("is_failure"):
            continue
        res = entry.get("result")
        if not isinstance(res, dict) or _is_failure(res):
            continue
        gen_ts = float(entry.get("generated_ts") or 0)
        if now_ts - gen_ts > max_age:
            continue
        if _logical_params(entry.get("params") or {}) != want:
            continue
        if best is None or gen_ts > float(best.get("generated_ts") or 0):
            best = entry
    return best


def _from_entry(entry: dict[str, Any], mode: str, why: str, *, stale: bool = False, refreshing: bool = False) -> dict[str, Any]:
    result = dict(entry.get("result") or {})
    result["generated_at"] = entry.get("generated_at")
    result["cache_slot"] = entry.get("data_period")
    result["from_cache"] = True
    result["stale"] = stale
    result["refreshing"] = refreshing
    result["cache_note"] = _note(mode, True)
    result["cache_reason"] = why
    return result


def _compute_and_store(
    kind: str,
    params: dict[str, Any],
    compute: Callable[[], dict[str, Any]],
    mode: str,
    path: Path,
    *,
    keep_old_on_failure: bool = False,
) -> dict[str, Any]:
    t0 = time.time()
    result = compute()
    elapsed = time.time() - t0
    now = now_beijing()
    generated_at = now.strftime("%Y-%m-%d %H:%M:%S")
    slot = daily_data_period(now)
    failure = _is_failure(result)
    # 参数非法之类的即时错误不落盘；后台刷新失败时也不用失败结果覆盖旧的好结果
    skip_write = (not result.get("ok", False) and result.get("error") and "仅支持" in str(result.get("error"))) or (
        keep_old_on_failure and failure
    )
    if not skip_write:
        _write(
            path,
            {
                "algo_version": ALGO_VERSION,
                "kind": kind,
                "mode": mode,
                "params": params,
                "generated_at": generated_at,
                "generated_ts": time.time(),
                "data_period": slot,
                "is_failure": failure,
                "compute_seconds": round(elapsed, 3),
                "result": result,
            },
        )
    out = dict(result)
    out["generated_at"] = generated_at
    out["cache_slot"] = slot
    out["from_cache"] = False
    out["stale"] = False
    out["refreshing"] = False
    out["cache_note"] = _note(mode, False)
    out["compute_seconds"] = round(elapsed, 3)
    return out


def _refresh_worker(
    key: str,
    kind: str,
    params: dict[str, Any],
    compute: Callable[[], dict[str, Any]],
    mode: str,
    path: Path,
) -> None:
    ok = False
    try:
        with _lock_for(key):
            entry = _read(path)
            if entry is not None and _entry_valid(entry, mode, time.time(), now_beijing())[0]:
                ok = True  # 别的线程（预热 / 另一次请求）已经算好了
                return
            out = _compute_and_store(kind, params, compute, mode, path, keep_old_on_failure=True)
            ok = not _is_failure(out)
    except Exception:  # noqa: BLE001
        ok = False
    finally:
        with _inflight_guard:
            _inflight.discard(key)
            if ok:
                _last_fail.pop(key, None)
            else:
                _last_fail[key] = time.time()


def _spawn_refresh(
    key: str,
    kind: str,
    params: dict[str, Any],
    compute: Callable[[], dict[str, Any]],
    mode: str,
    path: Path,
) -> bool:
    """确保该缓存键有且仅有一个后台刷新线程。返回「现在是否有刷新在进行」。"""
    with _inflight_guard:
        if key in _inflight:
            return True
        if time.time() - _last_fail.get(key, 0.0) < FAILURE_TTL_SEC:
            return False  # 刚失败过，退避一会儿，别被访客连续触发
        _inflight.add(key)
    try:
        threading.Thread(
            target=_refresh_worker,
            args=(key, kind, params, compute, mode, path),
            name=f"swr-{kind}",
            daemon=True,
        ).start()
    except Exception:  # noqa: BLE001
        with _inflight_guard:
            _inflight.discard(key)
        return False
    return True


def cached_call(
    kind: str,
    params: dict[str, Any],
    compute: Callable[[], dict[str, Any]],
    *,
    mode: str = "daily",
    force_refresh: bool = False,
    allow_stale: bool = False,
) -> dict[str, Any]:
    """返回结果 dict，附带 generated_at（北京时间）、cache_slot、from_cache、stale、refreshing、cache_note。

    allow_stale=True（且非 force_refresh）：没有新鲜结果时先返同版本旧结果并后台刷新；没有旧结果就同步计算，
    同一缓存键的并发冷启动请求共用一把锁，只算一次。
    """
    mode = "intraday" if mode == "intraday" else "daily"
    key = make_key(kind, {**params, "_mode": mode})
    path = RESULT_CACHE_DIR / f"{kind}_{key}.json"

    if not force_refresh:
        # 快路径：不拿锁，别让访客排在正在跑的重算后面
        entry = _read(path)
        if entry is not None:
            ok, why = _entry_valid(entry, mode, time.time(), now_beijing())
            if ok:
                return _from_entry(entry, mode, why)
        if allow_stale:
            stale = _find_stale(kind, params, mode, time.time())
            if stale is not None:
                refreshing = _spawn_refresh(key, kind, params, compute, mode, path)
                out = _from_entry(stale, mode, "stale_while_revalidate", stale=True, refreshing=refreshing)
                out["cache_note"] = (
                    f"先显示 {stale.get('generated_at')} 生成的快照，后台正在更新，稍后刷新可看到最新结果"
                    if refreshing
                    else f"先显示 {stale.get('generated_at')} 生成的快照；最近一次后台更新未成功，可点刷新重试"
                )
                return out

    with _lock_for(key):
        if force_refresh and FORCE_REFRESH_COOLDOWN_SEC > 0:
            entry = _read(path)
            if (
                entry is not None
                and entry.get("algo_version") == ALGO_VERSION
                and not entry.get("is_failure")
                and time.time() - float(entry.get("generated_ts") or 0) < FORCE_REFRESH_COOLDOWN_SEC
            ):
                result = _from_entry(entry, mode, "force_refresh_cooldown")
                result["cache_note"] = (
                    f"{FORCE_REFRESH_COOLDOWN_SEC // 60} 分钟内刚重新计算过，直接复用该结果（防止重复重算）"
                )
                return result
        if not force_refresh:
            # 等锁期间别的线程可能已经算好了
            entry = _read(path)
            if entry is not None:
                ok, why = _entry_valid(entry, mode, time.time(), now_beijing())
                if ok:
                    return _from_entry(entry, mode, why)

        return _compute_and_store(kind, params, compute, mode, path)


def _note(mode: str, from_cache: bool) -> str:
    src = "上次算好的结果" if from_cache else "本次重新计算"
    if mode == "intraday":
        return f"{src}；分时结果最多缓存 {INTRADAY_TTL_SEC // 60} 分钟"
    return f"{src}；日线结果在收盘后或新交易日有新日线时重算"

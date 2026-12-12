"""首页榜单后台预热：让访客打开时基本都是秒开。

- 服务启动后稍等几秒（让 uvicorn 先绑定端口），把日线 90 -> 30 -> 365 天榜单依次算好；
- 之后每 ~30 秒看一次北京时间，工作日 15:06 之后每个自然日再预热一次（收盘后数据时段切换）。
预热走与 POST /api/product/home 完全相同的请求默认值与 cached_call，所以缓存键一致；
预热不允许返回过期结果（allow_stale=False），一定会算出当前时段的新结果。

开关：ENABLE_CACHE_WARMUP=0 关闭（默认 1）；pytest 环境（PYTEST_CURRENT_TEST / 已导入 pytest）自动关闭；
未配置 FUYAO_API_KEY 时跳过（不会去拉行情）。日志只记窗口与耗时，不含任何密钥。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime
from typing import Any, Callable, Mapping, Optional
from zoneinfo import ZoneInfo

CST = ZoneInfo("Asia/Shanghai")
WARM_WINDOWS = (90, 30, 365)  # 优先级：默认窗口先算
STARTUP_DELAY_SEC = 3.0
CHECK_INTERVAL_SEC = 30.0
DAILY_WARM_HHMM = (15, 6)  # 15:05 收盘 + 1 分钟
RETRY_AFTER_ALL_FAILED_SEC = 600.0
MAX_ATTEMPTS_PER_DAY = 3


def _log(msg: str) -> None:
    print(f"[warmup] {msg}", flush=True)


def warmup_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """默认开启；ENABLE_CACHE_WARMUP=0、PRODUCT_PREWARM=0 或 pytest 环境下关闭。"""
    e = os.environ if env is None else env
    if "PYTEST_CURRENT_TEST" in e:
        return False
    if env is None and "pytest" in sys.modules:
        return False
    if str(e.get("ENABLE_CACHE_WARMUP", "1")).strip() == "0":
        return False
    if str(e.get("PRODUCT_PREWARM", "1")).strip() == "0":  # 兼容旧开关
        return False
    return True


def default_home_request(window_days: int, *, use_synthetic: bool = False):
    """与前端首页默认请求等价：POST /api/product/home {window_days, use_synthetic, mode:'daily', minute_scale:5}。"""
    from backend.app.api.routes import ProductHomeRequest

    return ProductHomeRequest(window_days=window_days, use_synthetic=use_synthetic, mode="daily", minute_scale=5)


def due_for_daily_warm(now: datetime, last_done_date: Optional[str]) -> bool:
    """工作日（周一至周五）15:06 之后，且今天还没预热成功过。"""
    now = now.astimezone(CST)
    if now.weekday() >= 5 or (now.hour, now.minute) < DAILY_WARM_HHMM:
        return False
    return last_done_date != now.date().isoformat()


def warm_daily_windows(
    *,
    windows: tuple[int, ...] = WARM_WINDOWS,
    should_stop: Callable[[], bool] = lambda: False,
) -> dict[int, bool]:
    """按优先级依次预热日线榜单；返回 {窗口: 是否成功}。没配 Key 时直接跳过。"""
    from backend.app.api.routes import product_home_cached, settings_defaults

    d = settings_defaults()
    if not d.get("fuyao_key_configured"):
        _log("未配置 FUYAO_API_KEY，跳过日线预热")
        return {}
    synthetic = bool(d.get("default_use_synthetic"))
    done: dict[int, bool] = {}
    for w in windows:
        if should_stop():
            break
        t0 = time.time()
        _log(f"开始预热 日线 {w} 天")
        try:
            out = product_home_cached(default_home_request(w, use_synthetic=synthetic), allow_stale=False)
            ok = bool(out.get("ok")) and any(r.get("ok") for r in (out.get("ranking") or []))
            src = "命中缓存" if out.get("from_cache") else "重新计算"
            _log(f"完成 日线 {w} 天（{src}，{'成功' if ok else '无可用结果'}），耗时 {time.time() - t0:.1f} 秒")
            done[w] = ok
        except Exception as e:  # noqa: BLE001
            _log(f"失败 日线 {w} 天：{type(e).__name__}，耗时 {time.time() - t0:.1f} 秒")
            done[w] = False
    return done


class CacheWarmup:
    """后台守护线程：启动预热一次 + 每个工作日收盘后预热一次。"""

    def __init__(
        self,
        warm: Callable[..., dict[int, bool]] = warm_daily_windows,
        *,
        startup_delay: float = STARTUP_DELAY_SEC,
        check_interval: float = CHECK_INTERVAL_SEC,
        clock: Callable[[], datetime] = lambda: datetime.now(CST),
    ) -> None:
        self._warm = warm
        self._startup_delay = startup_delay
        self._check_interval = check_interval
        self._clock = clock
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_done_date: Optional[str] = None
        self._attempts: dict[str, int] = {}

    def start(self) -> bool:
        if self._thread is not None:
            return False
        self._thread = threading.Thread(target=self._run, name="cache-warmup", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)

    def _warm_safely(self) -> Optional[dict[int, bool]]:
        try:
            return self._warm(should_stop=self._stop.is_set) or {}
        except Exception as e:  # noqa: BLE001
            _log(f"预热异常：{type(e).__name__}")
            return None

    def tick(self) -> None:
        """检查一次是否到了每日预热时间（供循环与测试调用）。"""
        now = self._clock()
        if not due_for_daily_warm(now, self._last_done_date):
            return
        today = now.astimezone(CST).date().isoformat()
        n = self._attempts.get(today, 0)
        if n >= MAX_ATTEMPTS_PER_DAY:
            self._last_done_date = today
            return
        self._attempts[today] = n + 1
        _log("收盘后每日预热开始")
        res = self._warm_safely()
        if res is not None and (any(res.values()) or not res):
            # 有成功，或没配 Key（res 为空）：今天不再重复；全部失败 / 异常则下个检查周期重试（每天最多 3 次）
            self._last_done_date = today
        _log("收盘后每日预热结束")

    def _run(self) -> None:
        if self._stop.wait(self._startup_delay):
            return
        _log("启动预热开始")
        t0 = time.time()
        self._warm_safely()
        _log(f"启动预热结束，共 {time.time() - t0:.1f} 秒")
        while not self._stop.wait(self._check_interval):
            self.tick()


_instance: Optional[CacheWarmup] = None


def start_warmup() -> Optional[CacheWarmup]:
    """lifespan 启动时调用；未启用则返回 None。"""
    global _instance
    if not warmup_enabled():
        return None
    _instance = CacheWarmup()
    _instance.start()
    return _instance


def stop_warmup() -> None:
    global _instance
    if _instance is not None:
        _instance.stop()
        _instance = None

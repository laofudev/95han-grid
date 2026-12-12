"""t88：首页榜单并行回测、过期先返（SWR）、后台预热开关与缓存键一致性。"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from backend.app.api import routes
from backend.app.domain.config import AccountConfig, CostConfig
from backend.app.product import home as home_mod
from backend.app.product import result_cache, warmup

CST = ZoneInfo("Asia/Shanghai")

def _acct():
    return AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)


def _costs():
    return CostConfig(commission_rate=0.00025, min_commission=5.0)


SYN_CODES = [
    "510300.SH", "510500.SH", "159915.SZ", "512100.SH", "159949.SZ",
    "512880.SH", "513100.SH", "518880.SH",
]


# ---------------- 并行回测 ----------------

def _run(workers: int):
    return home_mod.run_home(
        _acct(),
        _costs(),
        window_days=90,
        start="2024-01-02",
        end="2026-12-10",
        thscodes=SYN_CODES,
        use_synthetic=True,
        workers=workers,
    )


@pytest.fixture()
def varied_bars(monkeypatch):
    """合成行情对每只代码都一样；这里按代码叠加不同的平滑波动，让各只的排名 / 参数互不相同。"""
    import numpy as np

    real_fetch = home_mod.fetch_daily_bars

    def fetch(code, start, end, use_synthetic=False, **kw):
        df, src, w = real_fetch(code, start, end, use_synthetic=use_synthetic, **kw)
        k = SYN_CODES.index(code) + 1 if code in SYN_CODES else 0
        n = np.arange(len(df))
        factor = 1.0 + 0.12 * np.sin(n / (5.0 + 3 * k) + k) + 0.0004 * k * n
        df = df.copy()
        for col in ("open", "high", "low", "close"):
            df[col] = df[col].astype(float) * factor
        return df, src, w

    monkeypatch.setattr(home_mod, "fetch_daily_bars", fetch)


def test_parallel_run_home_identical_to_serial(varied_bars):
    serial = _run(1)
    parallel = _run(2)
    assert serial["ok"] and parallel["ok"]
    oks = [r for r in serial["ranking"] if r["ok"]]
    assert len(oks) >= 5
    assert len({round(r["alpha"], 6) for r in oks}) >= 4  # 各只结果确实不同，排序比较才有意义
    assert [r["thscode"] for r in parallel["ranking"]] == [r["thscode"] for r in serial["ranking"]]
    assert [s["thscode"] for s in parallel["signals"]] == [s["thscode"] for s in serial["signals"]]
    assert parallel["signal_date"] == serial["signal_date"]
    assert parallel["ranking"] == serial["ranking"]
    assert parallel["signals"] == serial["signals"]
    assert parallel == serial


def test_worker_resolution(monkeypatch):
    monkeypatch.delenv("GRID_HOME_WORKERS", raising=False)
    assert home_mod.resolve_home_workers() == max(1, min(4, __import__("os").cpu_count() or 2))
    monkeypatch.setenv("GRID_HOME_WORKERS", "3")
    assert home_mod.resolve_home_workers() == 3
    monkeypatch.setenv("GRID_HOME_WORKERS", "abc")
    assert home_mod.resolve_home_workers() >= 1
    assert home_mod.resolve_home_workers(1) == 1


def test_small_batch_stays_in_process(monkeypatch):
    def boom(*a, **k):  # 不应该开进程池
        raise AssertionError("pool used for small batch")

    monkeypatch.setattr(home_mod, "ProcessPoolExecutor", boom)
    out = home_mod.run_home(
        _acct(), _costs(), window_days=90, start="2024-01-02", end="2026-12-10",
        thscodes=SYN_CODES[:3], use_synthetic=True, workers=4,
    )
    assert out["ok"]


def test_single_etf_failure_does_not_crash_batch(monkeypatch, varied_bars):
    real = home_mod.run_product_window

    def flaky(df, acc, costs, space, **kw):
        if float(df["close"].iloc[0]) == FLAKY["first_close"]:
            raise RuntimeError("secret-looking-detail")
        return real(df, acc, costs, space, **kw)

    first = home_mod.run_home(
        _acct(), _costs(), window_days=90, start="2024-01-02", end="2026-12-10",
        thscodes=SYN_CODES[:3], use_synthetic=True, workers=1,
    )
    assert all(r["ok"] for r in first["ranking"])
    df, _, _ = home_mod.fetch_daily_bars(SYN_CODES[0], "2024-01-02", "2026-12-10", use_synthetic=True)
    FLAKY["first_close"] = float(df["close"].iloc[0])
    monkeypatch.setattr(home_mod, "run_product_window", flaky)
    out = home_mod.run_home(
        _acct(), _costs(), window_days=90, start="2024-01-02", end="2026-12-10",
        thscodes=SYN_CODES[:3], use_synthetic=True, workers=1,
    )
    bad = [r for r in out["ranking"] if not r["ok"]]
    assert len(bad) == 1 and bad[0]["thscode"] == SYN_CODES[0]
    assert "secret-looking-detail" not in str(bad[0])
    assert len(out["ranking"]) == 3 and sum(1 for r in out["ranking"] if r["ok"]) == 2


FLAKY: dict = {}


# ---------------- SWR ----------------

@pytest.fixture()
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(result_cache, "RESULT_CACHE_DIR", tmp_path / "product_results")
    monkeypatch.setattr(result_cache, "BARS_CACHE_DIR", tmp_path / "bars")
    (tmp_path / "bars").mkdir()
    result_cache._inflight.clear()
    result_cache._last_fail.clear()
    return tmp_path


def _clock(monkeypatch, dt: datetime):
    monkeypatch.setattr(result_cache, "now_beijing", lambda: dt)


def _wait_idle(timeout=10.0):
    t0 = time.time()
    while result_cache._inflight and time.time() - t0 < timeout:
        time.sleep(0.02)
    assert not result_cache._inflight


def _params(end: str, w: int = 90):
    return {"window_days": w, "end": end, "use_synthetic": False, "mode": "daily", "budget": 100000}


def test_swr_serves_same_version_stale_and_dedups_refresh(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    calls = {"n": 0}
    gate = threading.Event()

    def compute1():
        calls["n"] += 1
        return {"ok": True, "ranking": [{"ok": True}], "v": 1}

    def compute2():
        calls["n"] += 1
        gate.wait(10)
        return {"ok": True, "ranking": [{"ok": True}], "v": 2}

    first = result_cache.cached_call("home", _params("2026-12-10"), compute1, allow_stale=True)
    assert first["from_cache"] is False and first["stale"] is False and first["refreshing"] is False
    gen1 = first["generated_at"]

    # 次日早上：新的 end 日期 → 新键；没有新鲜结果，但有同版本旧结果
    _clock(monkeypatch, datetime(2026, 12, 11, 16, 0, tzinfo=CST))
    outs = []

    def visit():
        outs.append(result_cache.cached_call("home", _params("2026-12-11"), compute2, allow_stale=True))

    ths = [threading.Thread(target=visit) for _ in range(6)]
    t0 = time.time()
    for t in ths:
        t.start()
    for t in ths:
        t.join(3)
    assert time.time() - t0 < 3  # 没有被后台重算拖住
    assert len(outs) == 6
    for o in outs:
        assert o["from_cache"] is True and o["stale"] is True and o["refreshing"] is True
        assert o["v"] == 1 and o["generated_at"] == gen1 and o["cache_slot"] == "2026-12-10"
    gate.set()
    _wait_idle()
    assert calls["n"] == 2  # compute1 一次 + 后台 compute2 恰好一次

    fresh = result_cache.cached_call("home", _params("2026-12-11"), compute2, allow_stale=True)
    assert fresh["from_cache"] is True and fresh["stale"] is False and fresh["refreshing"] is False
    assert fresh["v"] == 2 and fresh["cache_slot"] == "2026-12-11"
    assert calls["n"] == 2


def test_swr_same_key_slot_change(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 14, 0, tzinfo=CST))
    p = _params("2026-12-10")
    result_cache.cached_call("home", p, lambda: {"ok": True, "ranking": [{"ok": True}], "v": 1}, allow_stale=True)
    _clock(monkeypatch, datetime(2026, 12, 10, 15, 30, tzinfo=CST))  # 收盘后：同键、时段变化
    out = result_cache.cached_call("home", p, lambda: {"ok": True, "ranking": [{"ok": True}], "v": 2}, allow_stale=True)
    assert out["stale"] is True and out["v"] == 1
    _wait_idle()
    out2 = result_cache.cached_call("home", p, lambda: {"ok": True, "v": 3}, allow_stale=True)
    assert out2["stale"] is False and out2["v"] == 2


def test_swr_never_serves_other_algo_version(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    monkeypatch.setattr(result_cache, "ALGO_VERSION", result_cache.ALGO_VERSION - 1)
    result_cache.cached_call("home", _params("2026-12-10"), lambda: {"ok": True, "ranking": [{"ok": True}], "v": "old"})
    monkeypatch.undo()
    _clock(monkeypatch, datetime(2026, 12, 11, 16, 0, tzinfo=CST))
    monkeypatch.setattr(result_cache, "RESULT_CACHE_DIR", cache_dir / "product_results")
    monkeypatch.setattr(result_cache, "BARS_CACHE_DIR", cache_dir / "bars")
    out = result_cache.cached_call(
        "home", _params("2026-12-11"), lambda: {"ok": True, "ranking": [{"ok": True}], "v": "new"}, allow_stale=True
    )
    assert out["v"] == "new" and out["from_cache"] is False and out["stale"] is False


def test_swr_param_mismatch_not_served(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    result_cache.cached_call("home", _params("2026-12-10", 90), lambda: {"ok": True, "ranking": [{"ok": True}], "v": 90})
    _clock(monkeypatch, datetime(2026, 12, 11, 16, 0, tzinfo=CST))
    out = result_cache.cached_call(
        "home", _params("2026-12-11", 30), lambda: {"ok": True, "ranking": [{"ok": True}], "v": 30}, allow_stale=True
    )
    assert out["v"] == 30 and out["stale"] is False


def test_cold_miss_concurrent_calls_compute_once(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        time.sleep(0.4)
        return {"ok": True, "ranking": [{"ok": True}]}

    outs = []
    ths = [
        threading.Thread(
            target=lambda: outs.append(result_cache.cached_call("home", _params("2026-12-10"), compute, allow_stale=True))
        )
        for _ in range(4)
    ]
    for t in ths:
        t.start()
    for t in ths:
        t.join(10)
    assert calls["n"] == 1 and len(outs) == 4
    assert sum(1 for o in outs if o["from_cache"] is False) == 1
    assert all(o["stale"] is False for o in outs)


def test_failed_background_refresh_keeps_stale_and_backs_off(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    result_cache.cached_call("home", _params("2026-12-10"), lambda: {"ok": True, "ranking": [{"ok": True}], "v": 1})
    _clock(monkeypatch, datetime(2026, 12, 11, 16, 0, tzinfo=CST))
    calls = {"n": 0}

    def bad():
        calls["n"] += 1
        return {"ok": False, "error": "数据源故障", "ranking": []}

    a = result_cache.cached_call("home", _params("2026-12-11"), bad, allow_stale=True)
    assert a["stale"] is True and a["refreshing"] is True
    _wait_idle()
    b = result_cache.cached_call("home", _params("2026-12-11"), bad, allow_stale=True)
    assert b["stale"] is True and b["refreshing"] is False and b["v"] == 1  # 退避期内不再重试，仍给旧快照
    time.sleep(0.2)
    assert calls["n"] == 1


def test_force_refresh_is_synchronous_and_never_stale(cache_dir, monkeypatch):
    _clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    monkeypatch.setattr(result_cache, "FORCE_REFRESH_COOLDOWN_SEC", 0)
    result_cache.cached_call("home", _params("2026-12-10"), lambda: {"ok": True, "ranking": [{"ok": True}], "v": 1})
    out = result_cache.cached_call(
        "home", _params("2026-12-10"), lambda: {"ok": True, "ranking": [{"ok": True}], "v": 2},
        force_refresh=True, allow_stale=True,
    )
    assert out["v"] == 2 and out["from_cache"] is False and out["stale"] is False and out["refreshing"] is False


# ---------------- 预热：缓存键一致 / 开关 ----------------

FRONTEND_BODY = {"window_days": 90, "use_synthetic": False, "mode": "daily", "minute_scale": 5, "force_refresh": False}


@pytest.fixture()
def fake_home(cache_dir, monkeypatch):
    seen: list[int] = []

    def fake_run_home(account, costs, *, window_days, **kw):
        seen.append(window_days)
        return {"ok": True, "ranking": [{"ok": True, "thscode": "X"}], "window_days": window_days}

    monkeypatch.setattr(home_mod, "run_home", fake_run_home)
    monkeypatch.setattr(routes, "get_api_key", lambda: "dummy-not-a-real-key")
    return seen


def test_warmup_cache_key_matches_frontend_default_request(fake_home):
    client = TestClient(__import__("backend.app.main", fromlist=["app"]).app)
    req = warmup.default_home_request(90)
    warm_key = result_cache.make_key("home", {**routes._cache_params(req), "_mode": "daily"})
    http_key = result_cache.make_key(
        "home", {**routes._cache_params(routes.ProductHomeRequest(**FRONTEND_BODY)), "_mode": "daily"}
    )
    assert warm_key == http_key

    done = warmup.warm_daily_windows()
    assert fake_home == [90, 30, 365]  # 优先级顺序
    assert done == {90: True, 30: True, 365: True}
    assert (result_cache.RESULT_CACHE_DIR / f"home_{warm_key}.json").exists()

    r = client.post("/api/product/home", json=FRONTEND_BODY)
    assert r.status_code == 200
    body = r.json()
    assert body["from_cache"] is True and body["stale"] is False and body["refreshing"] is False
    assert fake_home == [90, 30, 365]  # 预热之后，HTTP 请求不再重算


def test_warmup_skips_without_api_key(fake_home, monkeypatch):
    monkeypatch.setattr(routes, "get_api_key", lambda: None)
    assert warmup.warm_daily_windows() == {}
    assert fake_home == []


def test_warmup_disabled_by_env_and_pytest(monkeypatch):
    assert warmup.warmup_enabled({}) is True
    assert warmup.warmup_enabled({"ENABLE_CACHE_WARMUP": "1"}) is True
    assert warmup.warmup_enabled({"ENABLE_CACHE_WARMUP": "0"}) is False
    assert warmup.warmup_enabled({"PRODUCT_PREWARM": "0"}) is False
    assert warmup.warmup_enabled({"PYTEST_CURRENT_TEST": "x::y"}) is False
    # 真实环境（本测试就在 pytest 里）：不会启动
    assert warmup.warmup_enabled() is False


def test_lifespan_does_not_start_warmup_under_pytest(monkeypatch):
    from backend.app.main import app

    def boom(*a, **k):
        raise AssertionError("warmup ran under pytest")

    monkeypatch.setattr(warmup, "warm_daily_windows", boom)
    monkeypatch.setenv("ENABLE_CACHE_WARMUP", "1")
    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200
        time.sleep(0.2)
        assert warmup._instance is None
        assert not any(t.name == "cache-warmup" for t in threading.enumerate())


def test_daily_schedule_weekday_after_1506_once_per_day():
    mon = datetime(2026, 12, 14, 15, 5, tzinfo=CST)
    assert warmup.due_for_daily_warm(mon, None) is False
    mon = datetime(2026, 12, 14, 15, 6, tzinfo=CST)
    assert warmup.due_for_daily_warm(mon, None) is True
    assert warmup.due_for_daily_warm(mon, "2026-12-14") is False
    assert warmup.due_for_daily_warm(datetime(2026, 12, 13, 16, 0, tzinfo=CST), None) is False  # 周日
    assert warmup.due_for_daily_warm(datetime(2026, 12, 14, 9, 0, tzinfo=CST), None) is False

    calls = []
    clock = {"now": datetime(2026, 12, 14, 15, 7, tzinfo=CST)}
    w = warmup.CacheWarmup(
        warm=lambda **k: calls.append(1) or {90: True}, clock=lambda: clock["now"], startup_delay=0
    )
    w.tick()
    w.tick()
    assert len(calls) == 1
    clock["now"] = datetime(2026, 12, 15, 15, 30, tzinfo=CST)
    w.tick()
    assert len(calls) == 2

"""fix4：榜单分段排序 + 首页/详情结果缓存。"""
from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from backend.app.product import result_cache
from backend.app.product.ranking_tiers import (
    TIER_FAILED,
    TIER_LOSS_REDUCED,
    TIER_POSITIVE,
    reorder_signals_like_ranking,
    sort_ranking_by_tiers,
)

CST = ZoneInfo("Asia/Shanghai")


def _row(code, alpha, far, ok=True):
    return {"thscode": code, "name": code, "ok": ok, "alpha": alpha, "full_account_return": far}


def test_segmented_ranking_positive_first_then_loss_reduced_then_failed():
    rows = [
        _row("A", 0.229, -0.050),  # 超额最高但整体亏
        _row("B", 0.189, -0.040),
        _row("C", 0.176, 0.059),
        _row("D", 0.131, 0.163),
        _row("E", -0.002, 0.002),  # 整体正、超额负
        _row("F", None, None, ok=False),
        _row("G", 0.0, 0.0),  # 整体 = 0 → 后段
    ]
    out = sort_ranking_by_tiers(rows)
    assert [r["thscode"] for r in out] == ["C", "D", "E", "A", "B", "G", "F"]
    tiers = [r["tier"] for r in out]
    assert tiers == [TIER_POSITIVE] * 3 + [TIER_LOSS_REDUCED] * 3 + [TIER_FAILED]
    # 各段序号分别从 1 开始
    assert [r["rank_in_tier"] for r in out] == [1, 2, 3, 1, 2, 3, None]
    assert out[3]["tier_label"] == "减少亏损"


def test_signals_follow_new_ranking_order():
    ranking = sort_ranking_by_tiers([_row("A", 0.2, -0.05), _row("B", 0.1, 0.05)])
    signals = [{"thscode": "A"}, {"thscode": "B"}]
    assert [s["thscode"] for s in reorder_signals_like_ranking(signals, ranking)] == ["B", "A"]


# ---------------- 缓存 ----------------

@pytest.fixture()
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(result_cache, "RESULT_CACHE_DIR", tmp_path / "product_results")
    monkeypatch.setattr(result_cache, "BARS_CACHE_DIR", tmp_path / "bars")
    (tmp_path / "bars").mkdir()
    return tmp_path


def _fake_clock(monkeypatch, dt: datetime):
    ts = dt.timestamp()
    monkeypatch.setattr(result_cache, "now_beijing", lambda: dt)
    monkeypatch.setattr(result_cache.time, "time", lambda: ts)


def test_cache_hit_same_params_and_miss_on_param_change(cache_dir, monkeypatch):
    _fake_clock(monkeypatch, datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"ok": True, "ranking": [{"ok": True}], "n": calls["n"]}

    r1 = result_cache.cached_call("home", {"window_days": 90}, compute, mode="daily")
    r2 = result_cache.cached_call("home", {"window_days": 90}, compute, mode="daily")
    assert calls["n"] == 1
    assert r1["from_cache"] is False and r2["from_cache"] is True
    assert r2["n"] == 1
    assert r2["generated_at"] == "2026-12-10 18:00:00"
    # 参数不同 → 不命中
    result_cache.cached_call("home", {"window_days": 30}, compute, mode="daily")
    assert calls["n"] == 2
    # 强制刷新 → 重算（关闭 t79 的防刷冷却；冷却行为见 test_t79_security_and_fixes）
    monkeypatch.setattr(result_cache, "FORCE_REFRESH_COOLDOWN_SEC", 0)
    r3 = result_cache.cached_call("home", {"window_days": 90}, compute, mode="daily", force_refresh=True)
    assert calls["n"] == 3 and r3["from_cache"] is False


def test_daily_cache_invalidated_after_close(cache_dir, monkeypatch):
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"ok": True}

    _fake_clock(monkeypatch, datetime(2026, 12, 10, 14, 0, tzinfo=CST))
    result_cache.cached_call("home", {"w": 90}, compute, mode="daily")
    _fake_clock(monkeypatch, datetime(2026, 12, 10, 14, 30, tzinfo=CST))
    assert result_cache.cached_call("home", {"w": 90}, compute, mode="daily")["from_cache"] is True
    # 收盘后 → 重算
    _fake_clock(monkeypatch, datetime(2026, 12, 10, 15, 10, tzinfo=CST))
    assert result_cache.cached_call("home", {"w": 90}, compute, mode="daily")["from_cache"] is False
    # 当晚、次日开盘前仍命中
    _fake_clock(monkeypatch, datetime(2026, 12, 11, 9, 0, tzinfo=CST))
    assert result_cache.cached_call("home", {"w": 90}, compute, mode="daily")["from_cache"] is True
    # 次日收盘后 → 重算
    _fake_clock(monkeypatch, datetime(2026, 12, 11, 16, 0, tzinfo=CST))
    assert result_cache.cached_call("home", {"w": 90}, compute, mode="daily")["from_cache"] is False
    assert calls["n"] == 3


def test_daily_cache_invalidated_when_bars_cache_updated(cache_dir, monkeypatch):
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"ok": True}

    result_cache.cached_call("detail", {"thscode": "X"}, compute, mode="daily")
    assert result_cache.cached_call("detail", {"thscode": "X"}, compute, mode="daily")["from_cache"] is True
    p = cache_dir / "bars" / "abc.parquet"
    p.write_bytes(b"x")
    import os

    future = time.time() + 60
    os.utime(p, (future, future))
    assert result_cache.cached_call("detail", {"thscode": "X"}, compute, mode="daily")["from_cache"] is False


def test_intraday_ttl_and_failure_short_ttl(cache_dir, monkeypatch):
    calls = {"n": 0}

    def compute_ok():
        calls["n"] += 1
        return {"ok": True}

    base = time.time()
    monkeypatch.setattr(result_cache.time, "time", lambda: base)
    result_cache.cached_call("home", {"m": "i"}, compute_ok, mode="intraday")
    monkeypatch.setattr(result_cache.time, "time", lambda: base + 200)
    assert result_cache.cached_call("home", {"m": "i"}, compute_ok, mode="intraday")["from_cache"] is True
    monkeypatch.setattr(result_cache.time, "time", lambda: base + 301)
    assert result_cache.cached_call("home", {"m": "i"}, compute_ok, mode="intraday")["from_cache"] is False

    # 失败结果：60 秒后失效
    def compute_fail():
        return {"ok": False, "error": "数据源故障"}

    monkeypatch.setattr(result_cache.time, "time", lambda: base)
    result_cache.cached_call("detail", {"f": 1}, compute_fail, mode="daily")
    monkeypatch.setattr(result_cache.time, "time", lambda: base + 30)
    assert result_cache.cached_call("detail", {"f": 1}, compute_fail, mode="daily")["from_cache"] is True
    monkeypatch.setattr(result_cache.time, "time", lambda: base + 61)
    assert result_cache.cached_call("detail", {"f": 1}, compute_fail, mode="daily")["from_cache"] is False


def test_algo_version_bump_invalidates(cache_dir, monkeypatch):
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"ok": True}

    result_cache.cached_call("home", {"a": 1}, compute, mode="daily")
    monkeypatch.setattr(result_cache, "ALGO_VERSION", result_cache.ALGO_VERSION + 1)
    result_cache.cached_call("home", {"a": 1}, compute, mode="daily")
    assert calls["n"] == 2

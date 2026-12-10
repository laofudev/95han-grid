"""扶摇适配器：毫秒时间戳、业务 code/HTTP 双检查、错误分类、空数据自动收窄、不回退示例数据。"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend.app.data import fuyao
from backend.app.data.fuyao import CST, FuyaoDataError, date_to_ms, fetch_daily_bars, ms_to_date

TODAY = date(2026, 12, 10)
FLOOR = date(2021, 12, 10)  # 实测可用起点 ≈ 今天 - 5 年


def _bar(d: date, px: float = 4.0) -> dict:
    return {
        "date_ms": date_to_ms(d),
        "open_price": px,
        "high_price": px + 0.02,
        "low_price": px - 0.02,
        "close_price": px + 0.01,
        "volume": 1_000_000,
        "turnover": 4_000_000,
    }


class FakeFuyao:
    """模拟实测行为：起点早于 floor → 空 item；窗口 > 5 年 → code 1003。"""

    def __init__(self, key_ok: bool = True, floor: date = FLOOR):
        self.key_ok = key_ok
        self.floor = floor
        self.calls: list[tuple[date, date]] = []

    def __call__(self, url, params, headers):
        assert url == "https://fuyao.aicubes.cn/api/fund/market/historical"
        assert headers.get("X-api-key")
        assert "access_token" not in headers
        assert isinstance(params["start"], int) and isinstance(params["end"], int)
        s, e = ms_to_date(params["start"]), ms_to_date(params["end"])
        self.calls.append((s, e))
        if not self.key_ok:
            return 200, {"code": 2003, "message": "Invalid or revoked API key", "data": None}
        if (e - s).days > 365 * 5 + 1:
            return 200, {"code": 1003, "message": "Parameter value out of range: [start, end] must span at most 5 years", "data": None}
        if s < self.floor:
            return 200, {"code": 0, "message": "success", "data": {"item": [], "adjust": None}}
        days = []
        d = s
        while d <= min(e, TODAY):
            if d.weekday() < 5:
                days.append(_bar(d))
            d += timedelta(days=1)
        return 200, {"code": 0, "message": "success", "data": {"item": days, "adjust": None}}


@pytest.fixture(autouse=True)
def _key(monkeypatch, tmp_path):
    monkeypatch.setenv("FUYAO_API_KEY", "unit-test-placeholder-key-000")
    monkeypatch.delenv("FUYAO_BASE_URL", raising=False)
    monkeypatch.setattr(fuyao, "load_cached_with_meta", lambda *a, **k: (None, {}))
    monkeypatch.setattr(fuyao, "save_cached_with_meta", lambda *a, **k: None)


def test_ms_roundtrip_beijing():
    assert ms_to_date(date_to_ms(date(2022, 1, 4))) == date(2022, 1, 4)
    # 2022-01-04 00:00 北京时间 = 2022-01-03 16:00 UTC
    assert date_to_ms(date(2022, 1, 4)) == 1641225600000


def test_real_range_ok():
    fake = FakeFuyao()
    df, src, w = fetch_daily_bars("510300.SH", "2022-01-04", "2026-12-10", transport=fake, today=TODAY)
    assert src == "fuyao"
    assert df["date"].iloc[0].date() == date(2022, 1, 4)
    assert df["date"].iloc[-1].date() == date(2026, 12, 10)
    assert any("前复权研究口径" in x for x in w)


def test_start_before_available_is_narrowed_with_warning():
    fake = FakeFuyao()
    df, src, w = fetch_daily_bars("510300.SH", "2021-01-04", "2025-12-31", transport=fake, today=TODAY)
    assert src == "fuyao"
    assert df["date"].iloc[0].date() >= FLOOR
    assert any("收窄" in x for x in w)


def test_probe_when_floor_later_than_estimate():
    fake = FakeFuyao(floor=date(2022, 1, 3))
    df, src, w = fetch_daily_bars("510300.SH", "2021-06-01", "2025-12-31", transport=fake, today=TODAY)
    assert src == "fuyao"
    assert df["date"].iloc[0].date() >= date(2022, 1, 3)
    assert any("收窄" in x for x in w)


def test_entirely_before_range_raises_out_of_range():
    with pytest.raises(FuyaoDataError) as ei:
        fetch_daily_bars("510300.SH", "2018-01-01", "2019-01-01", transport=FakeFuyao(), today=TODAY)
    assert ei.value.category == "out_of_range"
    assert "未使用示例数据" in ei.value.message


def test_invalid_key():
    with pytest.raises(FuyaoDataError) as ei:
        fetch_daily_bars("510300.SH", "2022-01-04", "2025-12-31", transport=FakeFuyao(key_ok=False), today=TODAY)
    assert ei.value.category == "invalid_key"
    assert "Key 无效" in ei.value.message


def test_http_error_checked_even_if_code_zero():
    def t(url, params, headers):
        return 502, {"code": 0, "message": "bad gateway", "data": {"item": [_bar(date(2023, 1, 3))]}}

    with pytest.raises(FuyaoDataError) as ei:
        fetch_daily_bars("510300.SH", "2022-01-04", "2025-12-31", transport=t, today=TODAY)
    assert ei.value.http_status == 502


def test_param_error_code_1002():
    def t(url, params, headers):
        return 200, {"code": 1002, "message": "Invalid parameter format: start", "data": None}

    with pytest.raises(FuyaoDataError) as ei:
        fetch_daily_bars("510300.SH", "2022-01-04", "2025-12-31", transport=t, today=TODAY)
    assert ei.value.category == "invalid_parameter"


def test_missing_key_does_not_fall_back(monkeypatch):
    monkeypatch.delenv("FUYAO_API_KEY", raising=False)
    with pytest.raises(FuyaoDataError) as ei:
        fetch_daily_bars("510300.SH", "2022-01-04", "2025-12-31", transport=FakeFuyao(), today=TODAY)
    assert ei.value.category == "missing_key"


def test_explicit_synthetic_still_works():
    df, src, w = fetch_daily_bars("510300.SH", "2022-01-04", "2025-12-31", use_synthetic=True)
    assert src == "synthetic"
    assert not df.empty


def test_out_of_range_bars_are_clipped():
    def t(url, params, headers):
        return 200, {"code": 0, "message": "success", "data": {"item": [_bar(date(2026, 12, 10))]}}

    with pytest.raises(FuyaoDataError) as ei:
        fetch_daily_bars("510300.SH", "2026-12-15", "2026-12-31", transport=t, today=date(2026, 12, 31))
    assert ei.value.category in ("empty_data", "out_of_range")

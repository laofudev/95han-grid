from backend.app.data.sina_mins import to_sina_symbol, SinaMinsError, fetch_sina_mins, trading_day_count
import pytest


def test_to_sina_symbol():
    assert to_sina_symbol("159915.SZ") == "sz159915"
    assert to_sina_symbol("510300.SH") == "sh510300"
    assert to_sina_symbol("159915") == "sz159915"


def test_fetch_sina_mins_live_or_skip():
    try:
        df, meta, _ = fetch_sina_mins("159915.SZ", scale=5, use_cache=True)
    except SinaMinsError as e:
        pytest.skip(f"sina unavailable: {e.message}")
    assert len(df) > 100
    assert trading_day_count(df) >= 5
    assert meta["scale"] == 5
    assert "open" in df.columns and "close" in df.columns

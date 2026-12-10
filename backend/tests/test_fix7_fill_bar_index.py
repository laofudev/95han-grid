from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from backend.app.product.window_backtest import _fill_bar_index

EQ = [{"date": f"2026-12-0{i}T09:35:00"} for i in range(1, 6)]


def test_uses_engine_bar_index():
    f = SimpleNamespace(bar_index=3, reason="path")
    assert _fill_bar_index(f, EQ) == 3


def test_init_without_bar_index_is_first_bar():
    f = SimpleNamespace(bar_index=None, reason="init")
    assert _fill_bar_index(f, EQ) == 0


def test_missing_or_out_of_range_is_none():
    assert _fill_bar_index(SimpleNamespace(bar_index=None, reason="path"), EQ) is None
    assert _fill_bar_index(SimpleNamespace(bar_index=9, reason="path"), EQ) is None

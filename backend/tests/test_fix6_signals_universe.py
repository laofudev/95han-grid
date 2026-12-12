"""fix6：每日交易信号日期匹配、扫描清单扩充到 42 只、缓存算法版本。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from backend.app.product import result_cache
from backend.app.product.signals import build_signal_card, day_key
from backend.app.scan.universe import load_universe

ORIGINAL_20 = [
    "510050.SH", "510300.SH", "510500.SH", "512100.SH", "159915.SZ", "159919.SZ", "588000.SH",
    "512010.SH", "512480.SH", "512690.SH", "512800.SH", "512880.SH", "515790.SH",
    "513050.SH", "513100.SH", "159941.SZ",
    "518880.SH", "159985.SZ", "511010.SH", "511880.SH",
]
NEW_22 = [
    "563300.SH", "159338.SZ", "510880.SH", "515880.SH", "515220.SH", "561910.SH", "512400.SH",
    "516150.SH", "512660.SH", "159819.SZ", "562500.SH", "159869.SZ", "159611.SZ", "512200.SH",
    "159865.SZ", "159870.SZ", "159928.SZ", "159206.SZ", "513180.SH", "513120.SH", "513500.SH",
    "159981.SZ",
]
PREV_25 = [
    "159516.SZ", "512760.SH", "513310.SH", "159502.SZ", "159892.SZ", "159530.SZ", "515050.SH",
    "159992.SZ", "159967.SZ", "159707.SZ", "159531.SZ", "516780.SH", "159326.SZ", "159859.SZ",
    "159307.SZ", "513520.SH", "159227.SZ", "512980.SH", "159201.SZ", "513090.SH", "513350.SH",
    "159605.SZ", "159740.SZ", "159792.SZ", "159509.SZ",
]
NEW_21 = [
    "159949.SZ", "588220.SH", "517520.SH", "159852.SZ", "513400.SH", "159901.SZ", "512170.SH",
    "159920.SZ", "159766.SZ", "159851.SZ", "515170.SH", "562800.SH", "513030.SH", "159732.SZ",
    "159667.SZ", "516510.SH", "515030.SH", "159825.SZ", "560080.SH", "513080.SH", "515210.SH",
]


def _card(fills, equity, signal_date=None):
    return build_signal_card(
        thscode="588000.SH",
        name="科创50ETF华夏",
        fills=fills,
        equity_series=equity,
        deployed={"P0": 1.0, "n_down": 3, "n_up": 3, "quantity_per_grid": 1000},
        product_metrics={"alpha": 0.1},
        signal_date=signal_date,
    )


def test_day_key_strips_time():
    assert day_key("2026-12-10T00:00:00") == "2026-12-10"
    assert day_key("2026-12-10") == "2026-12-10"
    assert day_key("2026-12-10 14:55:00") == "2026-12-10"
    assert day_key(None) == ""


def test_signal_matches_daily_fill_when_equity_has_midnight_timestamp():
    equity = [{"date": "2026-12-09T00:00:00", "price": 1.0, "quantity": 3000},
              {"date": "2026-12-10T00:00:00", "price": 1.05, "quantity": 2000}]
    fills = [{"date": "2026-12-10", "side": "sell", "price": 1.05, "qty": 1000, "reason": "path"}]
    c = _card(fills, equity)
    assert c["tag"] == "高抛"
    assert c["tag_key"] == "sell"
    assert c["date"] == "2026-12-10"  # 标题只显示日期，不带 T00:00:00


def test_signal_intraday_equity_timestamp_matches_date_only_fill():
    equity = [{"date": "2026-12-10T14:55:00", "price": 1.0, "quantity": 3000},
              {"date": "2026-12-10T15:00:00", "price": 0.98, "quantity": 4000}]
    fills = [{"date": "2026-12-10", "side": "buy", "price": 0.98, "qty": 1000}]
    c = _card(fills, equity)
    assert c["tag"] == "低吸"
    assert c["date"] == "2026-12-10"


def test_signal_ignores_other_days_and_keeps_sell_priority():
    equity = [{"date": "2026-12-10T00:00:00", "price": 1.0, "quantity": 3000}]
    fills = [
        {"date": "2026-12-09", "side": "sell", "price": 1.1, "qty": 1000},
        {"date": "2026-12-10", "side": "buy", "price": 0.97, "qty": 1000},
        {"date": "2026-12-10", "side": "sell", "price": 1.03, "qty": 1000},
    ]
    c = _card(fills, equity)
    assert c["tag"] == "高抛"  # 同一天既买又卖：仍优先展示卖出（原逻辑）

    c2 = _card([{"date": "2026-12-09", "side": "sell", "price": 1.1, "qty": 1000}], equity)
    assert c2["tag"] == "观望"


def test_universe_has_42_including_original_20():
    uni = load_universe()
    codes = [it["thscode"] for it in uni["items"]]
    # t75：国债 511010、货币 511880 波动过小，移出默认扫描池（88 → 86）
    removed = {"511010.SH", "511880.SH"}
    assert len(codes) == 86
    assert len(set(codes)) == 86
    assert not (removed & set(codes))
    assert codes[:18] == [c for c in ORIGINAL_20 if c not in removed]  # 其余原始标的顺序不变
    for c in NEW_22:
        assert c in codes
    assert len(PREV_25) == 25 and len(NEW_21) == 21
    for c in PREV_25 + NEW_21:
        assert c in codes
    assert set(codes) == (set(ORIGINAL_20) | set(NEW_22) | set(PREV_25) | set(NEW_21)) - removed
    for c in codes:
        assert re.fullmatch(r"\d{6}\.(SH|SZ)", c), c
        bare, exch = c.split(".")
        # 交易所规则：51/56/58 开头上交所；15/16 开头深交所
        if bare.startswith(("51", "56", "58")):
            assert exch == "SH", c
        if bare.startswith(("15", "16")):
            assert exch == "SZ", c


def test_algo_version_bumped_for_fix6():
    assert result_cache.ALGO_VERSION >= 4

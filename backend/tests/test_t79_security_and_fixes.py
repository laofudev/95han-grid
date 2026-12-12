"""t79：P0 安全修复 + P1 口径 / 边界 / 交互修复的回归测试。"""
from __future__ import annotations

import importlib
import time

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.app.data.synthetic import make_synthetic_ohlc
from backend.app.domain.config import AccountConfig, CostConfig
from backend.app.product import result_cache
from backend.app.product.alpha_search import search_max_alpha
from backend.app.product.config_sheet import build_config_sheet
from backend.app.product.detail import public_error, run_detail, validate_user_capital
from backend.app.product.manual_step import (
    build_manual_candidate,
    humanize_reason,
    validate_manual_inputs,
)


def _acc(**kw):
    base = dict(budget=100_000, reserve_cash=10_000, fee_buffer=500)
    base.update(kw)
    return AccountConfig(**base)


def _costs(**kw):
    base = dict(commission_rate=0.00025, min_commission=5.0)
    base.update(kw)
    return CostConfig(**base)


def _client(monkeypatch, **env):
    for k in ("ENABLE_API_DOCS", "ENABLE_INTERNAL_ENDPOINTS", "CORS_ALLOW_ORIGINS"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PRODUCT_PREWARM", "0")
    import backend.app.main as main_mod

    main_mod = importlib.reload(main_mod)
    return TestClient(main_mod.app), main_mod


# ---------------- P0：静态路径穿越 / 文档 / CORS / gzip ----------------

def test_safe_static_file_blocks_traversal(tmp_path):
    from backend.app.main import safe_static_file

    static = tmp_path / "dist"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>spa</html>")
    (static / "assets" / "a.js").write_text("x")
    (static / ".env").write_text("SECRET=1")
    (tmp_path / "secret.txt").write_text("top secret")
    assert safe_static_file(static, "assets/a.js") == (static / "assets" / "a.js").resolve()
    for bad in ("../secret.txt", "assets/../../secret.txt", "..", ".env", "assets/.hidden", "a\\..\\secret.txt", "", "/"):
        assert safe_static_file(static, bad) is None, bad
    # 符号链接指向目录外也拒绝
    (static / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert safe_static_file(static, "link.txt") is None


def test_spa_fallback_never_serves_files_outside_dist(monkeypatch):
    client, main_mod = _client(monkeypatch)
    if not main_mod.STATIC.exists():
        pytest.skip("frontend/dist 未构建")
    for p in ("/../../../../../etc/hostname", "/..%2f..%2f..%2fetc%2fhostname", "/%2e%2e/%2e%2e/etc/passwd", "/.env", "/..%2f.env"):
        r = client.get(p)
        assert r.status_code in (200, 404), p
        if r.status_code == 200:
            assert "text/html" in r.headers.get("content-type", ""), p
            assert "<html" in r.text.lower() or "<!doctype" in r.text.lower(), p
    r = client.get("/api/not-exist")
    assert r.status_code == 404


def test_docs_disabled_by_default_and_enable_switch(monkeypatch):
    client, _ = _client(monkeypatch)
    for p in ("/docs", "/redoc", "/openapi.json"):
        r = client.get(p)
        assert r.status_code == 404, p
        assert "swagger" not in r.text.lower() and "openapi" not in r.text.lower(), p
    client2, _ = _client(monkeypatch, ENABLE_API_DOCS="1")
    assert client2.get("/openapi.json").status_code == 200


def test_cors_not_wildcard_by_default(monkeypatch):
    client, _ = _client(monkeypatch)
    r = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert r.headers.get("access-control-allow-origin") is None
    client2, _ = _client(monkeypatch, CORS_ALLOW_ORIGINS="https://ok.example")
    r2 = client2.get("/api/health", headers={"Origin": "https://ok.example"})
    assert r2.headers.get("access-control-allow-origin") == "https://ok.example"


def test_gzip_enabled(monkeypatch):
    client, main_mod = _client(monkeypatch)
    if not main_mod.STATIC.exists():
        pytest.skip("frontend/dist 未构建")
    r = client.get("/", headers={"Accept-Encoding": "gzip"})
    # index.html 很小；改测一个大 JS 资源
    js = sorted((main_mod.STATIC / "assets").glob("*.js"), key=lambda p: p.stat().st_size)
    if js:
        r = client.get(f"/assets/{js[-1].name}", headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200
        assert r.headers.get("content-encoding") == "gzip"


# ---------------- P0：内部接口与 dirname 穿越 ----------------

def test_internal_endpoints_hidden_by_default(monkeypatch):
    client, _ = _client(monkeypatch)
    assert client.get("/api/results").status_code == 404
    assert client.get("/api/results/abc").status_code == 404
    assert client.get("/api/results/abc/download/zip").status_code == 404
    assert client.get("/api/results/abc/download/json").status_code == 404
    assert client.post("/api/research/run", json={}).status_code == 404
    assert client.post("/api/scan/run", json={}).status_code == 404
    assert client.get("/api/scan/universe").status_code == 404
    # 公开接口仍可用
    assert client.get("/api/health").status_code == 200
    d = client.get("/api/settings/defaults").json()
    assert "fuyao_key_configured" in d and not any("key" == k.lower() for k in d)


def test_dirname_traversal_rejected(monkeypatch, tmp_path):
    from backend.app.api import routes

    client, _ = _client(monkeypatch, ENABLE_INTERNAL_ENDPOINTS="1")
    monkeypatch.setattr(routes, "RESULTS_ROOT", tmp_path / "results")
    (tmp_path / "results" / "ok_dir").mkdir(parents=True)
    (tmp_path / "results" / "ok_dir" / "research_result.json").write_text('{"research_id": "x"}')
    (tmp_path / "secret.json").write_text("{}")
    assert client.get("/api/results/ok_dir").json()["research_id"] == "x"
    for bad in ("..", "...", "a.b", "..%2f..%2fetc", "%2e%2e"):
        for suffix in ("", "/download/json", "/download/zip"):
            r = client.get(f"/api/results/{bad}{suffix}")
            assert r.status_code in (400, 404), (bad, suffix, r.status_code)
    with pytest.raises(Exception):
        routes.safe_result_dir("../secret")


# ---------------- P0：force_refresh 冷却 ----------------

def test_force_refresh_cooldown(tmp_path, monkeypatch):
    monkeypatch.setattr(result_cache, "RESULT_CACHE_DIR", tmp_path)
    monkeypatch.setattr(result_cache, "FORCE_REFRESH_COOLDOWN_SEC", 180)
    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"ok": True, "n": calls["n"]}

    r1 = result_cache.cached_call("detail", {"x": 1}, compute, force_refresh=True)
    r2 = result_cache.cached_call("detail", {"x": 1}, compute, force_refresh=True)
    assert calls["n"] == 1 and r1["from_cache"] is False
    assert r2["from_cache"] is True and r2["cache_reason"] == "force_refresh_cooldown"
    # 冷却过后才真正重算
    real = time.time
    monkeypatch.setattr(result_cache.time, "time", lambda: real() + 181)
    r3 = result_cache.cached_call("detail", {"x": 1}, compute, force_refresh=True)
    assert calls["n"] == 2 and r3["from_cache"] is False


# ---------------- P1：配置单 / 每格利润 / 极端测算份数一致 ----------------

@pytest.fixture(scope="module")
def detail_default():
    d = run_detail("510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True)
    assert d["ok"]
    return d


def test_config_profit_extreme_same_quantities(detail_default):
    d = detail_default
    cs, gp, ex = d["config_sheet"], d["grid_profit"], d["extreme"]
    assert cs and gp and ex
    q = cs["quantity_per_grid"]
    assert gp["quantity_per_grid"] == q
    assert gp["anchor_price"] == cs["anchor_price"]
    assert ex["anchor_price"] == cs["anchor_price"]
    assert ex["initial_inventory"] == cs["suggested_initial_inventory"]
    assert str(q) in ex["assumption"] and "最新收盘价" in ex["assumption"]
    assert d["allocation"]["quantity_per_grid"] == q
    assert f"{q} 份" in d["allocation"]["note"]
    # 回测实际来回仍来自回测成交，且注明口径
    assert "basis_note" in gp["realized"]
    assert gp["backtest_quantity_per_grid"] == cs["backtest_quantity_per_grid"]


def test_copy_text_has_mode_and_settlement(detail_default):
    txt = detail_default["config_sheet"]["copy_text"]
    assert "模式：日线稳健版" in txt
    assert "交收规则：T+1" in txt or "交收规则：T+0" in txt


# ---------------- P1：持仓超过建议底仓 ----------------

def test_holdings_above_suggested_max_position_consistent():
    d0 = run_detail("510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True)
    sug = d0["config_sheet"]["suggested_initial_inventory"]
    held = sug + 9000
    d = run_detail(
        "510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True,
        current_holdings=held, available_cash=100_000,
    )
    cs = d["config_sheet"]
    n_down = sum(1 for ln in cs["lines"] if ln["role"] == "buy_level")
    expect = held + n_down * cs["quantity_per_grid"]
    assert cs["max_position"] == expect
    pos = next(f for f in cs["broker_form"]["fields"] if f["key"] == "position_limits")
    assert f"最大持仓 {expect} 份" in pos["value"]
    assert str(held) in pos["note"] and "减仓" in pos["note"]
    assert cs["cash_plan"]["max_position"] == expect
    assert f"{expect} 份" in cs["cash_plan"]["note"]
    assert cs["holdings"]["max_position"] == expect


def test_holdings_below_suggested_keeps_default_max():
    d = run_detail("510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True, current_holdings=0)
    cs = d["config_sheet"]
    n_down = sum(1 for ln in cs["lines"] if ln["role"] == "buy_level")
    assert cs["max_position"] == cs["suggested_initial_inventory"] + n_down * cs["quantity_per_grid"]


# ---------------- P1：输入校验与大白话 ----------------

def test_capital_validation():
    assert validate_user_capital(0, 0)
    assert validate_user_capital(-5, None)
    assert validate_user_capital(None, -1)
    assert validate_user_capital(1000, 1.5)
    assert validate_user_capital(None, None) is None
    assert validate_user_capital(10000, 0) is None
    d = run_detail("510300.SH", _acc(), _costs(), use_synthetic=True, available_cash=0)
    assert d["ok"] is False and "大于 0" in d["error"]
    d = run_detail("510300.SH", _acc(), _costs(), use_synthetic=True, current_holdings=-100)
    assert d["ok"] is False and "负数" in d["error"]


def test_infeasible_reason_is_plain_language():
    msg = humanize_reason("每格份额不足 100（连续上限约 -7.82）", _acc())
    assert "可用资金偏小" in msg and "连续上限" not in msg and "-7.82" not in msg
    assert "可用资金" in humanize_reason("无可行网格参数（尝试 312，拒绝 312）", _acc())
    d = run_detail("510300.SH", _acc(), _costs(), use_synthetic=True, available_cash=1000)
    assert d["ok"]
    blurb = d["backtest_blurb"] or ""
    assert "连续上限" not in blurb and "拒绝" not in blurb


def test_small_capital_warning():
    from backend.app.product.config_sheet import small_capital_warning

    costs = _costs()
    lines = [3.80, 3.90, 4.00, 4.10, 4.20]
    w = small_capital_warning(lines, 2, 100, costs)
    assert w and "小资金提醒" in w["text"] and "最低 5 元佣金" in w["text"]
    assert small_capital_warning(lines, 2, 5000, costs) is None
    d = run_detail("510300.SH", _acc(), _costs(), use_synthetic=True, available_cash=10000)
    cs = d.get("config_sheet")
    if cs and cs.get("live_feasible") and cs.get("small_capital_warning"):
        assert "小资金提醒" in cs["copy_text"]
        assert d["grid_profit"].get("small_capital_warning")


def test_public_error_hides_vendor():
    e = public_error("扶摇不支持该标的或找不到该基金（业务 code 3001：Fund not found）。")
    assert "扶摇" not in e and "3001" not in e and "510300.SH" in e
    assert "扶摇" not in public_error("扶摇返回错误（HTTP 500，业务 code 9：x）。未使用示例数据替代。")


# ---------------- P1：手动步长 ----------------

def test_manual_inputs_validation():
    assert validate_manual_inputs(3, 3, None) is None
    assert validate_manual_inputs(3, 3, 10) is None
    assert "0.2%" in validate_manual_inputs(0.1, 3, None)
    assert "30%" in validate_manual_inputs(3, 500, None)
    assert validate_manual_inputs(-1, 3, None)
    assert "切分笔数" in validate_manual_inputs(3, 3, 0)
    assert "切分笔数" in validate_manual_inputs(3, 3, -4)
    assert "切分笔数" in validate_manual_inputs(3, 3, 2.5)


def test_manual_step_trade_count_nonzero_and_invalid_reported():
    d = run_detail(
        "510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True,
        manual_buy_pct=2.0, manual_sell_pct=2.0, manual_slices=10,
    )
    m = d["manual_step"]
    assert m["ok"], m
    assert m["system"]["trade_count"] == d["simulation"]["trade_count"]
    assert m["system"]["trade_count"] > 0
    assert m["manual"]["trade_count"] > 0
    bad = run_detail(
        "510300.SH", _acc(), _costs(), window_days=90, use_synthetic=True,
        manual_buy_pct=3.0, manual_sell_pct=3.0, manual_slices=0,
    )
    assert bad["ok"] and bad["manual_step"]["ok"] is False
    assert "切分笔数" in bad["manual_step"]["reason"]


# ---------------- P1：ATR 费用下限文案 ----------------

def test_atr_floor_rationale_not_contradictory():
    df = make_synthetic_ohlc(thscode="SYN.ETF", n_days=120, seed=3)
    df["date"] = pd.to_datetime(df["date"])
    bars = df.tail(90).reset_index(drop=True)
    P0 = float(bars["open"].iloc[0])
    r = search_max_alpha(bars, _acc(), _costs(), P0=P0, atr=P0 * 0.0005)
    assert r["ok"]
    assert r["step_floor_override"] is True
    txt = r["step_rationale"]
    assert "波动极低" in txt and "手续费" in txt
    assert "约合" not in txt  # 不再写「选中 X%（约 27×ATR）」
    r2 = search_max_alpha(bars, _acc(), _costs(), P0=P0, atr=P0 * 0.03)
    assert r2["ok"] and not r2["step_floor_override"]
    assert "约合" in r2["step_rationale"]


def test_intraday_requested_window_kept(monkeypatch):
    import numpy as np
    from backend.app.data import sina_mins

    days = pd.bdate_range("2026-11-02", periods=25)
    rows = []
    rng = np.random.default_rng(1)
    px = 4.0
    for d in days:
        for i in range(48):
            px = max(3.0, px * (1 + rng.normal(0, 0.003)))
            ts = pd.Timestamp(d) + pd.Timedelta(hours=9, minutes=35 + 5 * i)
            rows.append({"date": ts, "open": px, "high": px * 1.002, "low": px * 0.998, "close": px, "volume": 1e6, "amount": 4e6})
    mins = pd.DataFrame(rows)
    monkeypatch.setattr(
        sina_mins, "fetch_sina_mins",
        lambda code, scale=5: (mins.copy(), {"rows": len(mins), "start": str(mins.date.iloc[0]), "end": str(mins.date.iloc[-1]), "source": "test"}, []),
    )
    d = run_detail("510300.SH", _acc(), _costs(), window_days=90, mode="intraday")
    if not d.get("ok"):
        pytest.skip(d.get("error"))
    assert d["requested_window_days"] == 90
    assert d["actual_window_days"] == 15

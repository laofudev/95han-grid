"""本地基准：用 .cache/bars 里已有的日线跑全部 ETF 的首页榜单，比较 GRID_HOME_WORKERS=1 与 4 的耗时。

不联网（目录名与行情都改读本地缓存）、不读密钥。用法：
  GRID_HOME_WORKERS=1 .venv/bin/python scripts/bench_home.py 90
  GRID_HOME_WORKERS=4 .venv/bin/python scripts/bench_home.py 90
输出一行 JSON：窗口、进程数、耗时、成功只数、结果哈希（两种进程数哈希应一致）。
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, ".")

from backend.app.data.cache import load_cached_with_meta  # noqa: E402
from backend.app.domain.config import AccountConfig, CostConfig  # noqa: E402
from backend.app.product import home as H  # noqa: E402
from backend.app.scan.universe import load_universe  # noqa: E402


def _pick_end(codes: list[str], start: str) -> str:
    d = date.today()
    for _ in range(10):
        e = d.isoformat()
        if all(load_cached_with_meta(c, start, e, "forward_adjusted")[0] is not None for c in codes):
            return e
        d -= timedelta(days=1)
    raise SystemExit("本地 .cache/bars 里找不到覆盖全部标的的同一终点日期")


def main() -> None:
    window = int(sys.argv[1]) if len(sys.argv) > 1 else 90
    start = "2022-01-04"
    codes = [it["thscode"] for it in load_universe()["items"]]
    end = _pick_end(codes, start)

    def offline_batch(chunk, s, e, **kw):
        return {c: load_cached_with_meta(c, s, e, "forward_adjusted")[0] for c in chunk}, []

    H.fetch_daily_bars_batch = offline_batch  # type: ignore[assignment]
    H.fetch_etf_ticker_map = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))  # type: ignore[assignment]

    acct = AccountConfig(budget=100_000, reserve_cash=10_000, fee_buffer=500)
    costs = CostConfig(commission_rate=0.00025, min_commission=5.0, slippage_ticks=1)
    t0 = time.perf_counter()
    out = H.run_home(acct, costs, window_days=window, start=start, end=end, sleep_between_batches=0)
    dt = time.perf_counter() - t0
    ok = sum(1 for r in out["ranking"] if r["ok"])
    h = hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()[:16]
    print(json.dumps({"window": window, "workers": H.resolve_home_workers(), "etfs": len(codes), "end": end,
                      "ok": ok, "seconds": round(dt, 2), "hash": h}, ensure_ascii=False))


if __name__ == "__main__":
    main()

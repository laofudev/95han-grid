"""扫描编排：拉数 → 硬门槛 → 最近状态 → 样本外证据 → 打分 → 当前方案。"""
from __future__ import annotations

import time
from datetime import date
from typing import Any, Optional

import pandas as pd

from backend.app.data.fuyao import (
    FuyaoDataError,
    beijing_today,
    fetch_daily_bars,
    fetch_daily_bars_batch,
    fetch_etf_ticker_map,
)
from backend.app.data.quality import validate_bars
from backend.app.domain.config import AccountConfig, CandidateSpace, CostConfig
from backend.app.scan.evidence import evaluate_recent_oos
from backend.app.scan.hard_gates import check_hard_gates
from backend.app.scan.plans import build_current_plans
from backend.app.scan.recent_state import compute_recent_state
from backend.app.scan.score import score_etf
from backend.app.scan.universe import enrich_names_from_ticker_map, load_universe
from backend.app.scan.weights import SCORE_WEIGHTS


def run_scan(
    account: AccountConfig,
    costs: CostConfig,
    *,
    space: Optional[CandidateSpace] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    oos_days: int = 126,
    recent_short_days: int = 63,
    recent_long_days: int = 126,
    min_trading_days: int = 250,
    min_median_amount: float = 5_000_000.0,
    top_n_plans: int = 5,
    thscodes: Optional[list[str]] = None,
    use_synthetic: bool = False,
    enrich_names: bool = True,
    sleep_between_batches: float = 0.6,
) -> dict[str, Any]:
    space = space or CandidateSpace()
    today = beijing_today()
    end = end or today.isoformat()
    start = start or "2022-01-04"

    uni = load_universe()
    items = uni["items"]
    if thscodes:
        want = {c.strip().upper() for c in thscodes}
        items = [it for it in items if it["thscode"] in want]
        # 允许传入清单外代码
        known = {it["thscode"] for it in items}
        for c in want:
            if c not in known:
                items.append({"thscode": c, "name": c, "category": "自定义"})

    ticker_map: dict[str, dict[str, Any]] = {}
    list_api_ok = False
    list_api_note = ""
    if enrich_names and not use_synthetic:
        try:
            ticker_map = fetch_etf_ticker_map()
            list_api_ok = True
            items = enrich_names_from_ticker_map(items, ticker_map)
            list_api_note = f"已用扶摇 /api/meta/tickers/list?asset_type=fund-etf 补全名称（目录约 {len(ticker_map)} 只）。"
        except FuyaoDataError as e:
            list_api_note = f"扶摇标的列表不可用（{e.category}），沿用本地清单名称。"
        except Exception as e:  # noqa: BLE001
            list_api_note = f"扶摇标的列表调用异常：{type(e).__name__}，沿用本地清单名称。"

    codes = [it["thscode"] for it in items]
    meta_by_code = {it["thscode"]: it for it in items}

    bars_by_code: dict[str, pd.DataFrame] = {}
    fetch_warnings: list[str] = []
    fetch_errors: dict[str, str] = {}

    if use_synthetic:
        for code in codes:
            try:
                df, _, w = fetch_daily_bars(code, start, end, use_synthetic=True)
                bars_by_code[code] = df
                fetch_warnings.extend(w)
            except Exception as e:  # noqa: BLE001
                fetch_errors[code] = str(e)
    else:
        # 批量：每次最多 10 只
        for i in range(0, len(codes), 10):
            chunk = codes[i : i + 10]
            try:
                got, w = fetch_daily_bars_batch(chunk, start, end)
                bars_by_code.update(got)
                fetch_warnings.extend(w)
            except FuyaoDataError as e:
                # 整批失败则逐只回退
                fetch_warnings.append(f"批量拉取失败（{e.category}），改逐只请求：{','.join(chunk)}")
                for code in chunk:
                    try:
                        df, _, w = fetch_daily_bars(code, start, end, use_synthetic=False)
                        bars_by_code[code] = df
                        fetch_warnings.extend(w)
                    except FuyaoDataError as e2:
                        fetch_errors[code] = e2.message
            if i + 10 < len(codes) and sleep_between_batches > 0:
                time.sleep(sleep_between_batches)

    rows: list[dict[str, Any]] = []
    for code in codes:
        meta = meta_by_code[code]
        base = {
            "thscode": code,
            "name": meta.get("name") or code,
            "category": meta.get("category") or "未分类",
        }
        if code in fetch_errors:
            rows.append(
                {
                    **base,
                    "status": "data_insufficient",
                    "score": None,
                    "hard_passed": False,
                    "hard_reasons": [fetch_errors[code]],
                    "summary": fetch_errors[code],
                    "reasons": [fetch_errors[code]],
                    "recent": {},
                    "evidence": {"ok": False, "reason": fetch_errors[code]},
                    "components": {},
                    "plans": None,
                }
            )
            continue

        df = bars_by_code.get(code)
        if df is None or df.empty:
            rows.append(
                {
                    **base,
                    "status": "data_insufficient",
                    "score": None,
                    "hard_passed": False,
                    "hard_reasons": ["无历史日线"],
                    "summary": "无历史日线",
                    "reasons": ["无历史日线"],
                    "recent": {},
                    "evidence": {"ok": False, "reason": "无历史日线"},
                    "components": {},
                    "plans": None,
                }
            )
            continue

        qr = validate_bars(df, min_rows=min(min_trading_days, 60))
        if not qr.ok:
            rows.append(
                {
                    **base,
                    "status": "data_insufficient",
                    "score": None,
                    "hard_passed": False,
                    "hard_reasons": qr.issues,
                    "summary": "；".join(qr.issues[:2]),
                    "reasons": qr.issues,
                    "recent": {},
                    "evidence": {"ok": False, "reason": "质量门未通过"},
                    "components": {},
                    "plans": None,
                    "data_range": {
                        "first": str(pd.Timestamp(df.iloc[0]["date"]).date()),
                        "last": str(pd.Timestamp(df.iloc[-1]["date"]).date()),
                        "rows": len(df),
                    },
                }
            )
            continue

        hard = check_hard_gates(
            df,
            account,
            costs,
            space,
            min_trading_days=min_trading_days,
            min_median_amount=min_median_amount,
        )
        recent = compute_recent_state(
            df, short_days=recent_short_days, long_days=recent_long_days, atr_window=space.atr_window
        )
        evidence: dict[str, Any]
        if hard.passed:
            evidence = evaluate_recent_oos(df, account, costs, space, oos_days=oos_days)
        else:
            evidence = {"ok": False, "reason": "硬门槛未通过，跳过样本外回测"}

        scored = score_etf(hard_passed=hard.passed, hard_reasons=hard.reasons, recent=recent, evidence=evidence)

        rows.append(
            {
                **base,
                "status": scored["status"],
                "score": scored["score"],
                "hard_passed": hard.passed,
                "hard_reasons": hard.reasons,
                "hard_details": hard.details,
                "summary": scored["summary"],
                "reasons": scored["reasons"],
                "recent": recent,
                "evidence": {
                    k: v
                    for k, v in evidence.items()
                    if k not in {"ambiguity", "scenarios"}  # 列表页精简；详情再带
                },
                "evidence_full": evidence if evidence.get("ok") else evidence,
                "components": scored["components"],
                "data_range": {
                    "first": str(pd.Timestamp(df.iloc[0]["date"]).date()),
                    "last": str(pd.Timestamp(df.iloc[-1]["date"]).date()),
                    "rows": len(df),
                },
                "plans": None,
            }
        )

    # 排序：有分数的在前（高→低）；其后按状态；同分按代码
    status_rank = {
        "ranked": 0,
        "high_ambiguity": 1,
        "evidence_conflict": 2,
        "data_insufficient": 3,
        "unsuitable": 4,
    }

    def sort_key(r: dict[str, Any]):
        sc = r["score"]
        return (
            0 if sc is not None else 1,
            -(sc or 0.0),
            status_rank.get(r["status"], 9),
            r["thscode"],
        )

    rows.sort(key=sort_key)
    for i, r in enumerate(rows):
        r["rank"] = i + 1

    # 给排序靠前且硬门槛通过的生成当前方案
    made = 0
    for r in rows:
        if made >= top_n_plans:
            break
        if not r.get("hard_passed"):
            continue
        code = r["thscode"]
        df = bars_by_code.get(code)
        if df is None:
            continue
        plans = build_current_plans(df, account, costs, space)
        # 附上样本外表现摘要到每套方案
        ev = r.get("evidence_full") or {}
        if plans.get("ok") and ev.get("ok"):
            for p in plans["plans"]:
                p["past_oos"] = {
                    "test_start": ev.get("test_start"),
                    "test_end": ev.get("test_end"),
                    "neutral_return": ev.get("neutral_return"),
                    "neutral_mdd": ev.get("neutral_mdd"),
                    "oob_ratio": ev.get("oob_ratio"),
                    "ambiguous_bar_ratio": ev.get("ambiguous_bar_ratio"),
                    "scenario_spread": ev.get("scenario_spread"),
                    "note": "样本外数字来自「训练选参→最近窗口部署」的中性情景，不是该套当前方案的实盘承诺。",
                }
                p["failure_modes"] = [
                    "单边上涨：上方格线很快卖完，之后无法再吃波动",
                    "单边下跌：库存堆积，触及压力价时浮亏放大",
                    "波动突然放大或缩小：原间距过密/过疏，净收益与破网风险变化",
                    "费用上升或成交路径与日线假设不符",
                ]
        r["plans"] = plans
        made += 1

    # 清理列表体积
    for r in rows:
        r.pop("evidence_full", None)

    return {
        "ok": True,
        "scanned_at": today.isoformat(),
        "data_end": end,
        "data_start": start,
        "universe": {
            "source": "config_file",
            "path": uni["path"],
            "count": len(codes),
            "categories": sorted({it.get("category") or "未分类" for it in items}),
            "list_api_available": list_api_ok,
            "list_api_note": list_api_note,
            "description": uni.get("description"),
        },
        "weights": SCORE_WEIGHTS,
        "params": {
            "oos_days": oos_days,
            "recent_short_days": recent_short_days,
            "recent_long_days": recent_long_days,
            "min_trading_days": min_trading_days,
            "min_median_amount": min_median_amount,
            "top_n_plans": top_n_plans,
            "budget": account.budget,
            "reserve_cash": account.reserve_cash,
            "fee_buffer": account.fee_buffer,
            "commission_rate": costs.commission_rate,
            "min_commission": costs.min_commission,
            "use_synthetic": use_synthetic,
        },
        "warnings": list(dict.fromkeys(fetch_warnings)),
        "fetch_errors": fetch_errors,
        "count": len(rows),
        "passed_hard": sum(1 for r in rows if r.get("hard_passed")),
        "items": rows,
        "framing": "排序仅用于同批 ETF 比较；称为「当前约束下的稳健候选」，不是最优或稳赚。",
    }

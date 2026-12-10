"""首页榜单分段：整体收益为正的在前，整体收益 ≤0 的在后（标「减少亏损」），失败的最后。

每段内部仍按超额 Alpha 从高到低；每只 ETF 内部的选参逻辑（按超额 Alpha 最高）不受影响。
"""
from __future__ import annotations

from typing import Any

TIER_POSITIVE = "positive"
TIER_LOSS_REDUCED = "loss_reduced"
TIER_FAILED = "failed"

_TIER_ORDER = {TIER_POSITIVE: 0, TIER_LOSS_REDUCED: 1, TIER_FAILED: 2}

TIER_LABELS = {
    TIER_POSITIVE: "整体收益为正",
    TIER_LOSS_REDUCED: "减少亏损",
    TIER_FAILED: "回测失败",
}

LOSS_REDUCED_SECTION_TITLE = "以下整体收益为负（超额只表示比满仓持有少亏，网格本身仍是亏损）"


def classify_tier(row: dict[str, Any]) -> str:
    if not row.get("ok"):
        return TIER_FAILED
    far = row.get("full_account_return")
    try:
        if far is not None and float(far) > 0:
            return TIER_POSITIVE
    except (TypeError, ValueError):
        pass
    return TIER_LOSS_REDUCED


def sort_ranking_by_tiers(ranking: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """原地分段排序，并写入 tier / tier_label / rank_in_tier（各段从 1 开始）。"""
    for r in ranking:
        r["tier"] = classify_tier(r)
        r["tier_label"] = TIER_LABELS[r["tier"]]
    ranking.sort(key=lambda r: (_TIER_ORDER[r["tier"]], -(r.get("alpha") if r.get("alpha") is not None else -999)))
    counters: dict[str, int] = {}
    for r in ranking:
        t = r["tier"]
        if t == TIER_FAILED:
            r["rank_in_tier"] = None
            continue
        counters[t] = counters.get(t, 0) + 1
        r["rank_in_tier"] = counters[t]
    return ranking


def reorder_signals_like_ranking(
    signals: list[dict[str, Any]], ranking: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    pos = {r.get("thscode"): i for i, r in enumerate(ranking)}
    return sorted(signals, key=lambda s: pos.get(s.get("thscode"), len(pos)))

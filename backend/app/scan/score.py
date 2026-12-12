"""综合排序：预先公开权重；输出各子项与非数值状态。"""
from __future__ import annotations

from typing import Any, Optional

from backend.app.scan.weights import (
    CONFLICT_OOS_POS_AND_HIGH_ER,
    HIGH_AMBIGUITY_THRESHOLD,
    HIGH_TREND_ER,
    SCORE_WEIGHTS,
    STATUS_DATA_INSUFFICIENT,
    STATUS_EVIDENCE_CONFLICT,
    STATUS_HIGH_AMBIGUITY,
    STATUS_RANKED,
    STATUS_UNSUITABLE,
)


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _norm_return(r: Optional[float]) -> Optional[float]:
    """把样本外收益映射到 0~1：-20%→0，+20%→1。"""
    if r is None:
        return None
    return _clip01((r + 0.20) / 0.40)


def score_etf(
    *,
    hard_passed: bool,
    hard_reasons: list[str],
    recent: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    reasons: list[str] = []
    components: dict[str, Any] = {}

    if not hard_passed:
        return {
            "status": STATUS_UNSUITABLE,
            "score": None,
            "components": {},
            "weights": SCORE_WEIGHTS,
            "reasons": hard_reasons or ["硬门槛未通过"],
            "summary": "；".join(hard_reasons[:2]) if hard_reasons else "不适合按当前规模研究",
        }

    if not evidence.get("ok"):
        msg = evidence.get("reason") or "样本外证据不足"
        return {
            "status": STATUS_DATA_INSUFFICIENT,
            "score": None,
            "components": {},
            "weights": SCORE_WEIGHTS,
            "reasons": [msg],
            "summary": msg,
        }

    er_s = recent.get("er_short")
    er_l = recent.get("er_long")
    ers = [e for e in (er_s, er_l) if e is not None]
    mean_er = sum(ers) / len(ers) if ers else None
    range_fit = None if mean_er is None else _clip01(1.0 - mean_er)
    components["recent_range_fit"] = {
        "raw_er_mean": mean_er,
        "er_short": er_s,
        "er_long": er_l,
        "score": range_fit,
        "weight": SCORE_WEIGHTS["recent_range_fit"],
    }

    oos_ret = evidence.get("neutral_return")
    oos_ret_s = _norm_return(oos_ret)
    components["oos_net_return"] = {
        "raw": oos_ret,
        "score": oos_ret_s,
        "weight": SCORE_WEIGHTS["oos_net_return"],
    }

    mdd = evidence.get("neutral_mdd")
    mdd_s = None if mdd is None else _clip01(1.0 - float(mdd))
    components["oos_drawdown"] = {
        "raw": mdd,
        "score": mdd_s,
        "weight": SCORE_WEIGHTS["oos_drawdown"],
    }

    oob = evidence.get("oob_ratio")
    in_band_s = None if oob is None else _clip01(1.0 - float(oob))
    components["in_band"] = {
        "raw_oob_ratio": oob,
        "score": in_band_s,
        "weight": SCORE_WEIGHTS["in_band"],
    }

    amb = evidence.get("ambiguous_bar_ratio")
    path_s = None if amb is None else _clip01(1.0 - float(amb))
    components["path_clarity"] = {
        "raw_ambiguity": amb,
        "score": path_s,
        "weight": SCORE_WEIGHTS["path_clarity"],
    }

    spread = evidence.get("scenario_spread")
    # spread 相对预算；0→1，0.1→0
    agree_s = None if spread is None else _clip01(1.0 - float(spread) / 0.10)
    components["scenario_agreement"] = {
        "raw_spread": spread,
        "score": agree_s,
        "weight": SCORE_WEIGHTS["scenario_agreement"],
    }

    # 组装解释原因
    if mean_er is not None and mean_er >= HIGH_TREND_ER:
        reasons.append(f"最近趋势效率偏高（均值 ER≈{mean_er:.2f}），偏单边、破网/堆库存风险较大")
    elif mean_er is not None and mean_er <= 0.25:
        reasons.append(f"最近路径更像震荡（均值 ER≈{mean_er:.2f}）")

    if oos_ret is not None:
        if evidence.get("oos_source") == "same_rule_prev_window":
            reasons.append(f"同口径样本外（前窗选参 → 本窗验证）全账户收益 {oos_ret:+.2%}")
        else:
            reasons.append(f"最近样本外中性情景净收益 {oos_ret:+.2%}")
    if mdd is not None:
        reasons.append(f"样本外最大回撤 {mdd:.2%}")
    if oob is not None and oob >= 0.4:
        reasons.append(f"样本外区间外时间占比 {oob:.1%} 偏高")
    if amb is not None and amb >= HIGH_AMBIGUITY_THRESHOLD:
        reasons.append(f"歧义 K 线占比 {amb:.1%} 偏高，日线成交路径敏感")

    # 非数值状态
    if amb is not None and amb >= HIGH_AMBIGUITY_THRESHOLD:
        status = STATUS_HIGH_AMBIGUITY
    elif (
        CONFLICT_OOS_POS_AND_HIGH_ER
        and mean_er is not None
        and mean_er >= HIGH_TREND_ER
        and oos_ret is not None
        and oos_ret > 0
    ):
        status = STATUS_EVIDENCE_CONFLICT
        reasons.append("证据冲突：最近偏单边，但样本外网格仍录得正收益，需谨慎解读")
    else:
        status = STATUS_RANKED

    # 缺子项则降权重归一
    usable = []
    for key, w in SCORE_WEIGHTS.items():
        s = components[key]["score"]
        if s is None:
            continue
        usable.append((key, w, s))
    if not usable:
        return {
            "status": STATUS_DATA_INSUFFICIENT,
            "score": None,
            "components": components,
            "weights": SCORE_WEIGHTS,
            "reasons": reasons or ["可评分子项为空"],
            "summary": "可评分子项为空",
        }

    wsum = sum(w for _, w, _ in usable)
    total = sum(w * s for _, w, s in usable) / wsum
    for key, w, s in usable:
        components[key]["weighted"] = round(w * s / wsum, 6)

    summary = "；".join(reasons[:3]) if reasons else "已完成排序"
    return {
        "status": status,
        "score": round(total, 4),
        "components": components,
        "weights": SCORE_WEIGHTS,
        "reasons": reasons,
        "summary": summary,
    }

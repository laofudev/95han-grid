"""扫描综合排序权重（预先公开，不得用全历史收益反向学习）。"""

from __future__ import annotations

# 仅用于同批 ETF 比较。权重之和 = 1.0
SCORE_WEIGHTS: dict[str, float] = {
    "recent_range_fit": 0.25,  # 最近趋势效率越低（更像震荡）越好
    "oos_net_return": 0.30,  # 最近样本外中性情景净收益
    "oos_drawdown": 0.20,  # 样本外最大回撤越小越好
    "in_band": 0.10,  # 样本外区间内时间占比
    "path_clarity": 0.10,  # 1 - 歧义 K 线占比
    "scenario_agreement": 0.05,  # 三情景终值差异越小越好
}

assert abs(sum(SCORE_WEIGHTS.values()) - 1.0) < 1e-9

# 非数值状态
STATUS_UNSUITABLE = "unsuitable"  # 硬门槛未过
STATUS_DATA_INSUFFICIENT = "data_insufficient"
STATUS_EVIDENCE_CONFLICT = "evidence_conflict"
STATUS_HIGH_AMBIGUITY = "high_ambiguity"
STATUS_RANKED = "ranked"

HIGH_AMBIGUITY_THRESHOLD = 0.30
HIGH_TREND_ER = 0.45  # 近窗 ER 高于此视为偏单边
CONFLICT_OOS_POS_AND_HIGH_ER = True

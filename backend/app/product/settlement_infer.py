"""按 ETF 类别推断交收：股票型 T+1；跨境/债券/黄金/货币等通常 T+0。"""
from __future__ import annotations

from backend.app.domain.config import SettlementRule

# 清单 category → 交收；未识别默认 T+1（更保守，避免误当作日回转）
T0_CATEGORIES = {"跨境", "商品债券"}


def infer_settlement(category: str | None, thscode: str | None = None) -> SettlementRule:
    cat = (category or "").strip()
    if cat in T0_CATEGORIES:
        return SettlementRule.T0
    code = (thscode or "").upper()
    # 兜底：常见 T+0 代码前缀/段
    bare = code.split(".")[0]
    if bare.startswith(("511", "518")):  # 货币/黄金等
        return SettlementRule.T0
    if bare.startswith(("513", "1599")) and "纳" in (cat or ""):
        return SettlementRule.T0
    if bare.startswith("513"):
        return SettlementRule.T0
    return SettlementRule.T1

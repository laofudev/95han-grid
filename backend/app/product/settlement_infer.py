"""按 ETF 类别推断交收：股票型 T+1；跨境/债券/黄金/货币等通常 T+0。

日线模式与分时模式共用 resolve_settlement，不再「日线全按 T+1、分时才按 T+0」。
"""
from __future__ import annotations

from backend.app.domain.config import AccountConfig, SettlementRule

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


def resolve_settlement(account: AccountConfig, category: str | None, thscode: str | None) -> AccountConfig:
    """账户交收规则：请求为默认 T+1 时按品种推断（跨境 / 商品 / 债券 / 货币等识别为 T+0）；
    用户显式传 T+0 时保持。日线、分时两种模式统一调用。"""
    if account.settlement != SettlementRule.T1:
        return account
    inferred = infer_settlement(category, thscode)
    if inferred != account.settlement:
        return account.model_copy(update={"settlement": inferred})
    return account

"""端到端：示例数据跑通研究。"""
from __future__ import annotations

from backend.app.domain.config import AccountConfig, CostConfig, DataRequest, ResearchConfig
from backend.app.service.research_runner import run_research


def test_synthetic_research_ok():
    cfg = ResearchConfig(
        data=DataRequest(
            thscode="SYN.ETF",
            start="2021-01-04",
            end="2025-12-31",
            use_synthetic=True,
        ),
        account=AccountConfig(
            budget=100_000,
            reserve_cash=10_000,
            fee_buffer=500,
            stress_ratio=0.2,
            max_stress_loss_rate=0.25,
        ),
        costs=CostConfig(commission_rate=0.00025, min_commission=5.0),
    )
    result = run_research(cfg)
    assert result["ok"] is True
    assert result["is_synthetic"] is True
    assert result["selected"]["quantity_per_grid"] >= 100
    assert "conservative" in result["scenarios"]
    assert "neutral" in result["scenarios"]
    assert "optimistic" in result["scenarios"]
    assert result["result_dir"]
    from pathlib import Path
    assert (Path(result["result_dir"]) / "research_result.json").exists()
    assert result.get("walkforward")
    assert result["walkforward"].get("window_count", 0) >= 1
    assert (Path(result["result_dir"]) / "walkforward.json").exists()

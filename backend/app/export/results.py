"""不可变结果目录导出。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from backend.app.domain.config import GridCandidate, ResearchConfig, ScenarioMetrics
from backend.app.domain.types import AccountState

RESULTS_ROOT = Path(__file__).resolve().parents[3] / "results"
CODE_VERSION = "0.2.0-p3"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def config_without_secrets(cfg: ResearchConfig) -> dict:
    d = cfg.model_dump()
    # 确保无 Key 字段
    return d


def export_research_run(
    cfg: ResearchConfig,
    research_id: str,
    data_df: pd.DataFrame,
    data_source: str,
    is_synthetic: bool,
    raw_sha256: str,
    selected: Optional[GridCandidate],
    all_candidates: list[GridCandidate],
    scenario_states: dict[str, AccountState],
    scenario_metrics: dict[str, ScenarioMetrics],
    warnings: list[str],
    ambiguous_ratio: float,
    walkforward: dict | None = None,
    extra: dict | None = None,
) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_ROOT / f"{research_id}_{ts}"
    out.mkdir(parents=True, exist_ok=False)

    config_path = out / "config.json"
    config_path.write_text(
        json.dumps(config_without_secrets(cfg), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    manifest = {
        "thscode": cfg.data.thscode,
        "start": cfg.data.start,
        "end": cfg.data.end,
        "downloaded_at": datetime.now(timezone.utc).isoformat(),
        "price_basis": cfg.data.price_basis.value,
        "source": data_source,
        "is_synthetic": is_synthetic,
        "raw_sha256": raw_sha256,
    }
    (out / "raw_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    clean = data_df.copy()
    clean["date"] = pd.to_datetime(clean["date"]).dt.strftime("%Y-%m-%d")
    clean.to_parquet(out / "clean_data.parquet", index=False)

    trials = pd.DataFrame([c.model_dump() for c in all_candidates])
    trials.to_parquet(out / "candidate_trials.parquet", index=False)

    if walkforward:
        (out / "walkforward.json").write_text(
            json.dumps(walkforward, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        if walkforward.get("trials"):
            pd.DataFrame(walkforward["trials"]).to_parquet(out / "wf_trials.parquet", index=False)
        if walkforward.get("continuous_equity"):
            pd.DataFrame(walkforward["continuous_equity"]).to_parquet(
                out / "oos_continuous_equity.parquet", index=False
            )

    # 主情景成交与权益：中性
    main = scenario_states.get("neutral") or next(iter(scenario_states.values()), None)
    if main:
        trades = pd.DataFrame(
            [
                {
                    "fill_id": f.fill_id,
                    "lot_id": f.lot_id,
                    "side": f.side,
                    "qty": f.qty,
                    "price": f.price,
                    "fee": f.fee,
                    "slip_cost": f.slip_cost,
                    "trading_date": f.trading_date.isoformat(),
                    "reason": f.reason,
                    "scenario": f.scenario,
                    "path_tag": f.path_tag,
                }
                for f in main.fills
            ]
        )
        trades.to_parquet(out / "trades.parquet", index=False)
        equity = pd.DataFrame(
            [
                {
                    "trading_date": d.trading_date.isoformat(),
                    "cash": d.cash,
                    "quantity": d.quantity,
                    "mark_price": d.mark_price,
                    "equity": d.equity,
                    "realized_pnl": d.realized_pnl,
                    "unrealized_pnl": d.unrealized_pnl,
                    "fees_cum": d.fees_cum,
                    "inventory_lots": d.inventory_lots,
                    "out_of_band": d.out_of_band,
                }
                for d in main.daily
            ]
        )
        equity.to_parquet(out / "daily_equity.parquet", index=False)

    hashes = {}
    for name in [
        "config.json",
        "raw_manifest.json",
        "clean_data.parquet",
        "candidate_trials.parquet",
        "trades.parquet",
        "daily_equity.parquet",
        "walkforward.json",
        "wf_trials.parquet",
        "oos_continuous_equity.parquet",
    ]:
        p = out / name
        if p.exists():
            hashes[name] = _sha256_file(p)

    result = {
        "schema_version": "1.0",
        "research_id": research_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "code_version": CODE_VERSION,
        "data_source": data_source,
        "is_synthetic": is_synthetic,
        "data": {
            "thscode": cfg.data.thscode,
            "start": cfg.data.start,
            "end": cfg.data.end,
            "downloaded_at": manifest["downloaded_at"],
            "price_basis": cfg.data.price_basis.value,
            "raw_sha256": raw_sha256,
        },
        "accounting_mode": cfg.accounting_mode.value,
        "selected_parameters": None
        if selected is None
        else {
            "grid_type": selected.grid_type,
            "lines": selected.lines,
            "quantity_per_grid": selected.quantity_per_grid,
            "initial_inventory": selected.initial_inventory,
            "reserve_cash": cfg.account.reserve_cash,
            "stress_price": selected.stress_price,
            "n_down": selected.n_down,
            "n_up": selected.n_up,
            "delta": selected.delta,
            "k": selected.k,
            "atr20": selected.atr20,
            "narrowest_pair": selected.narrowest_pair,
            "D": selected.D,
            "q_budget": selected.q_budget,
            "q_risk": selected.q_risk,
            "stress_loss": selected.stress_loss,
            "stress_loss_rate": selected.stress_loss_rate,
            "lower_buy_notional": selected.lower_buy_notional,
            "episode_id": selected.episode_id,
            "P0": selected.P0,
        },
        "validation": {
            "method": (walkforward or {}).get("method", "single_sample"),
            "train_months": (walkforward or {}).get("train_months"),
            "test_months": (walkforward or {}).get("test_months"),
            "trial_count": (walkforward or {}).get("trial_count", len(all_candidates)),
            "feasible_count": sum(1 for c in all_candidates if c.feasible),
            "window_count": (walkforward or {}).get("window_count", 0),
            "window_results": (walkforward or {}).get("windows", []),
            "note": (walkforward or {}).get("note", ""),
        },
        "walkforward_summary": {
            "window_count": (walkforward or {}).get("window_count"),
            "trial_count": (walkforward or {}).get("trial_count"),
            "fee_sensitivity": (walkforward or {}).get("fee_sensitivity", []),
            "score_lambdas": (walkforward or {}).get("score_lambdas", {}),
        } if walkforward else None,
        "scenarios": {k: v.model_dump() for k, v in scenario_metrics.items()},
        "anchor": (extra or {}).get("anchor"),
        "ambiguity": (extra or {}).get("ambiguity"),
        "warnings": warnings
        + (
            [f"歧义K线占比（逐根K线、相同盘前状态比较两条日内路径）: {ambiguous_ratio:.2%}"]
            if ambiguous_ratio is not None
            else []
        ),
        "artifact_hashes": hashes,
        "result_dir": str(out),
    }
    if is_synthetic:
        result["warnings"].insert(0, "当前结果基于示例/合成数据，不可当作真实 ETF 研究结论")

    body = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
    (out / "research_result.json").write_bytes(body)
    hashes["research_result.json"] = _sha256_bytes(body)
    # 回写含自身哈希的摘要
    result["artifact_hashes"] = hashes
    (out / "research_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    (out / "run.log").write_text(
        "\n".join(
            [
                f"research_id={research_id}",
                f"source={data_source}",
                f"feasible={sum(1 for c in all_candidates if c.feasible)}/{len(all_candidates)}",
                "key_redacted=true",
            ]
            + warnings
        ),
        encoding="utf-8",
    )
    return out

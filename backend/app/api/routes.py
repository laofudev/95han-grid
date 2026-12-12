"""HTTP API。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import io
import os
import re
import zipfile
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from backend.app.domain.config import (
    AccountConfig,
    CandidateSpace,
    CostConfig,
    DataRequest,
    ResearchConfig,
)
from backend.app.domain.symbols import normalize_thscode
from backend.app.export.results import RESULTS_ROOT
from backend.app.service.research_runner import run_research
from backend.app.data.fuyao import (
    DEFAULT_RESEARCH_START,
    available_floor,
    beijing_today,
    get_api_key,
)

router = APIRouter(prefix="/api")

# 内部研究 / 扫描 / 结果下载接口：公开看板只暴露 /api/product/*、/api/health 与只读的 /api/settings/defaults。
# 本地研究时设 ENABLE_INTERNAL_ENDPOINTS=1 才开放；默认对外一律 404。
_DIRNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def internal_endpoints_enabled() -> bool:
    return os.getenv("ENABLE_INTERNAL_ENDPOINTS", "0") == "1"


def require_internal() -> None:
    if not internal_endpoints_enabled():
        raise HTTPException(404, "Not Found")


def safe_result_dir(dirname: str) -> Path:
    """校验结果目录名：仅字母数字下划线连字符，且解析后必须仍在 RESULTS_ROOT 内。"""
    if not isinstance(dirname, str) or not _DIRNAME_RE.fullmatch(dirname):
        raise HTTPException(400, "结果目录名不合法")
    root = RESULTS_ROOT.resolve()
    folder = (root / dirname).resolve()
    if not folder.is_relative_to(root) or folder == root:
        raise HTTPException(400, "结果目录名不合法")
    return folder

_internal = [Depends(require_internal)]


class ResearchRequest(BaseModel):
    thscode: str = Field("510300.SH")
    start: str = Field("2022-01-04")
    end: str = Field(default_factory=lambda: beijing_today().isoformat())
    use_synthetic: bool = False
    budget: float = 100_000
    reserve_cash: float = 10_000
    fee_buffer: float = 500
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stress_ratio: float = 0.2
    max_stress_loss_rate: float = 0.2
    settlement: str = "T+1"
    net_margin_lambda: float = 0.0
    slippage_ticks: int = Field(1, ge=0, le=20, description="每笔成交价滑点跳数（0.001 元/跳）")
    # 可选：报告 4.6 固定参数演示
    demo_example_46: bool = False


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "etf-grid-dashboard"}


@router.post("/research/run", dependencies=_internal)
def api_run_research(req: ResearchRequest) -> dict[str, Any]:
    from backend.app.domain.config import SettlementRule

    costs = CostConfig(
        commission_rate=req.commission_rate,
        min_commission=req.min_commission,
        net_margin_lambda=req.net_margin_lambda,
        slippage_ticks=getattr(req, "slippage_ticks", 1),
    )
    account = AccountConfig(
        budget=req.budget,
        reserve_cash=req.reserve_cash,
        fee_buffer=req.fee_buffer,
        stress_ratio=req.stress_ratio,
        max_stress_loss_rate=req.max_stress_loss_rate,
        settlement=SettlementRule(req.settlement),
    )
    data = DataRequest(
        thscode=normalize_thscode(req.thscode),
        start=req.start,
        end=req.end,
        use_synthetic=req.use_synthetic,
    )
    kwargs: dict[str, Any] = {}
    if req.demo_example_46:
        # 固定 ATR=0.08, δ=1.5%, 宽度 8×a —— 用于参数页演示反推
        kwargs["fixed_atr"] = 0.08
        kwargs["fixed_delta"] = 0.015
        kwargs["fixed_width_multiple"] = 8.0
        # 算例费率
        costs = CostConfig(
            commission_rate=0.00025,
            min_commission=5.0,
            net_margin_lambda=0.0,
            slippage_ticks=0,  # 报告 4.6 算例不含滑点，保持可复算
        )
        account = AccountConfig(
            budget=100_000,
            reserve_cash=10_000,
            fee_buffer=500,
            stress_ratio=0.2,
            max_stress_loss_rate=0.2,
        )

    cfg = ResearchConfig(data=data, account=account, costs=costs, **kwargs)
    result = run_research(cfg)
    return result


@router.get("/results", dependencies=_internal)
def list_results() -> dict[str, Any]:
    RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(RESULTS_ROOT.iterdir(), reverse=True):
        if not p.is_dir():
            continue
        summary = p / "research_result.json"
        if summary.exists():
            data = json.loads(summary.read_text(encoding="utf-8"))
            items.append(
                {
                    "dir": p.name,
                    "research_id": data.get("research_id"),
                    "created_at": data.get("created_at"),
                    "is_synthetic": data.get("is_synthetic"),
                    "thscode": data.get("data", {}).get("thscode"),
                }
            )
    return {"items": items}


@router.get("/results/{dirname}", dependencies=_internal)
def get_result(dirname: str) -> dict[str, Any]:
    path = safe_result_dir(dirname) / "research_result.json"
    if not path.exists():
        raise HTTPException(404, "结果不存在")
    return json.loads(path.read_text(encoding="utf-8"))


@router.get("/results/{dirname}/download/json", dependencies=_internal)
def download_result_json(dirname: str):
    path = safe_result_dir(dirname) / "research_result.json"
    if not path.exists():
        raise HTTPException(404, "结果不存在")
    return FileResponse(
        path,
        filename=f"{dirname}_research_result.json",
        media_type="application/json",
    )


@router.get("/results/{dirname}/download/zip", dependencies=_internal)
def download_result_zip(dirname: str):
    folder = safe_result_dir(dirname)
    if not folder.exists() or not folder.is_dir():
        raise HTTPException(404, "结果目录不存在")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in folder.rglob("*"):
            if f.is_file() and not f.is_symlink() and f.resolve().is_relative_to(folder):
                zf.write(f, arcname=str(f.relative_to(folder)))
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{dirname}.zip"'},
    )


@router.get("/settings/defaults")
def settings_defaults() -> dict[str, Any]:
    """前端默认值。只返回 Key 是否已配置的布尔值，绝不返回 Key 本身。"""
    configured = get_api_key() is not None
    today = beijing_today()
    return {
        "fuyao_key_configured": configured,
        "default_use_synthetic": not configured,
        "default_start": DEFAULT_RESEARCH_START,
        "default_end": today.isoformat(),
        "fuyao_available_from_estimate": available_floor(today).isoformat(),
        "price_basis": "forward_adjusted",
        "price_basis_label": "前复权研究口径",
    }


class ScanRequest(BaseModel):
    start: str = Field("2022-01-04")
    end: str = Field(default_factory=lambda: beijing_today().isoformat())
    use_synthetic: bool = False
    budget: float = 100_000
    reserve_cash: float = 10_000
    fee_buffer: float = 500
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stress_ratio: float = 0.2
    max_stress_loss_rate: float = 0.2
    settlement: str = "T+1"
    net_margin_lambda: float = 0.0
    slippage_ticks: int = Field(1, ge=0, le=20, description="每笔成交价滑点跳数（0.001 元/跳）")
    oos_days: int = 126
    recent_short_days: int = 63
    recent_long_days: int = 126
    min_trading_days: int = 250
    min_median_amount: float = 5_000_000.0
    top_n_plans: int = 5
    thscodes: list[str] | None = None


@router.get("/scan/universe", dependencies=_internal)
def api_scan_universe() -> dict[str, Any]:
    from backend.app.scan.universe import load_universe
    from backend.app.scan.weights import SCORE_WEIGHTS

    uni = load_universe()
    return {
        **uni,
        "weights": SCORE_WEIGHTS,
        "fuyao_list_endpoint": "/api/meta/tickers/list?asset_type=fund-etf",
        "note": "默认扫描本地可编辑清单；扶摇另有 ETF 全目录接口可供补全名称，但全市场逐只回测成本过高，不默认全扫。",
    }


@router.post("/scan/run", dependencies=_internal)
def api_run_scan(req: ScanRequest) -> dict[str, Any]:
    from backend.app.domain.config import SettlementRule
    from backend.app.scan.runner import run_scan

    costs = CostConfig(
        commission_rate=req.commission_rate,
        min_commission=req.min_commission,
        net_margin_lambda=req.net_margin_lambda,
        slippage_ticks=getattr(req, "slippage_ticks", 1),
    )
    account = AccountConfig(
        budget=req.budget,
        reserve_cash=req.reserve_cash,
        fee_buffer=req.fee_buffer,
        stress_ratio=req.stress_ratio,
        max_stress_loss_rate=req.max_stress_loss_rate,
        settlement=SettlementRule(req.settlement),
    )
    return run_scan(
        account,
        costs,
        start=req.start,
        end=req.end,
        oos_days=req.oos_days,
        recent_short_days=req.recent_short_days,
        recent_long_days=req.recent_long_days,
        min_trading_days=req.min_trading_days,
        min_median_amount=req.min_median_amount,
        top_n_plans=req.top_n_plans,
        thscodes=[normalize_thscode(c) for c in req.thscodes] if req.thscodes else req.thscodes,
        use_synthetic=req.use_synthetic,
    )


# ---------- 产品形态：首页超额榜 / 单只详情 / 手动步长 ----------

class ProductHomeRequest(BaseModel):
    window_days: int = Field(90, description="日线 30/90/365；分时 7/15/20")
    start: str = Field("2022-01-04")
    end: str = Field(default_factory=lambda: beijing_today().isoformat())
    use_synthetic: bool = False
    budget: float = 100_000
    reserve_cash: float = 10_000
    fee_buffer: float = 500
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stress_ratio: float = 0.2
    max_stress_loss_rate: float = 0.2
    settlement: str = "T+1"
    net_margin_lambda: float = 0.0
    slippage_ticks: int = Field(1, ge=0, le=20, description="每笔成交价滑点跳数（0.001 元/跳）")
    thscodes: list[str] | None = Field(None, max_length=200)
    mode: str = Field("daily", description="daily | intraday")
    asymmetric: bool = False
    minute_scale: int = Field(5, description="分时 K 线分钟周期，默认 5")
    force_refresh: bool = Field(False, description="true 时跳过结果缓存，强制重算")


class ProductDetailRequest(BaseModel):
    thscode: str = Field("510300.SH")
    window_days: int = Field(90)
    start: str = Field("2022-01-04")
    end: str = Field(default_factory=lambda: beijing_today().isoformat())
    use_synthetic: bool = False
    budget: float = 100_000
    reserve_cash: float = 10_000
    fee_buffer: float = 500
    commission_rate: float = 0.00025
    min_commission: float = 5.0
    stress_ratio: float = 0.2
    max_stress_loss_rate: float = 0.2
    settlement: str = "T+1"
    net_margin_lambda: float = 0.0
    slippage_ticks: int = Field(1, ge=0, le=20, description="每笔成交价滑点跳数（0.001 元/跳）")
    manual_buy_pct: float | None = None
    manual_sell_pct: float | None = None
    manual_slices: int | None = None
    mode: str = Field("daily", description="daily | intraday")
    asymmetric: bool = False
    minute_scale: int = 5
    available_cash: float | None = None
    current_holdings: int | None = None
    force_refresh: bool = Field(False, description="true 时跳过结果缓存，强制重算")


def _account_costs(req):
    from backend.app.domain.config import SettlementRule

    costs = CostConfig(
        commission_rate=req.commission_rate,
        min_commission=req.min_commission,
        net_margin_lambda=req.net_margin_lambda,
        slippage_ticks=getattr(req, "slippage_ticks", 1),
    )
    account = AccountConfig(
        budget=req.budget,
        reserve_cash=req.reserve_cash,
        fee_buffer=req.fee_buffer,
        stress_ratio=req.stress_ratio,
        max_stress_loss_rate=req.max_stress_loss_rate,
        settlement=SettlementRule(req.settlement),
    )
    return account, costs


def _cache_params(req, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    data = req.model_dump()
    data.pop("force_refresh", None)
    if data.get("thscodes"):
        data["thscodes"] = sorted({normalize_thscode(str(c)) for c in data["thscodes"]})
    if data.get("thscode"):
        data["thscode"] = normalize_thscode(str(data["thscode"]))
    for k in exclude:
        data.pop(k, None)
    return data


@router.post("/product/home")
def api_product_home(req: ProductHomeRequest) -> dict[str, Any]:
    # 非强制刷新时允许「过期先返」：当前时段没有新结果就先给同版本旧快照并后台更新
    return product_home_cached(req, allow_stale=not req.force_refresh)


def product_home_cached(req: ProductHomeRequest, *, allow_stale: bool = False) -> dict[str, Any]:
    """首页榜单（带结果缓存）。HTTP 接口与后台预热共用，保证缓存键完全一致。"""
    from backend.app.product.home import run_home
    from backend.app.product.result_cache import cached_call

    account, costs = _account_costs(req)

    def compute() -> dict[str, Any]:
        return run_home(
            account,
            costs,
            window_days=req.window_days,
            start=req.start,
            end=req.end,
            thscodes=[normalize_thscode(c) for c in req.thscodes] if req.thscodes else req.thscodes,
            use_synthetic=req.use_synthetic,
            mode=req.mode,
            asymmetric=req.asymmetric,
            minute_scale=req.minute_scale,
        )

    return cached_call(
        "home",
        _cache_params(req),
        compute,
        mode=req.mode,
        force_refresh=req.force_refresh,
        allow_stale=allow_stale,
    )


@router.post("/product/detail")
def api_product_detail(req: ProductDetailRequest) -> dict[str, Any]:
    from backend.app.product.detail import run_detail
    from backend.app.product.result_cache import cached_call

    account, costs = _account_costs(req)

    def compute() -> dict[str, Any]:
        return run_detail(
            normalize_thscode(req.thscode),
            account,
            costs,
            window_days=req.window_days,
            start=req.start,
            end=req.end,
            use_synthetic=req.use_synthetic,
            manual_buy_pct=req.manual_buy_pct,
            manual_sell_pct=req.manual_sell_pct,
            manual_slices=req.manual_slices,
            mode=req.mode,
            asymmetric=req.asymmetric,
            minute_scale=req.minute_scale,
            available_cash=req.available_cash,
            current_holdings=req.current_holdings,
        )

    return cached_call(
        "detail",
        _cache_params(req),
        compute,
        mode=req.mode,
        force_refresh=req.force_refresh,
    )

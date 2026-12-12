"""FastAPI 入口：API + 托管前端静态文件。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.routes import router

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

# 公开文档（/docs、/redoc、/openapi.json）默认关闭；本地调试时设 ENABLE_API_DOCS=1 开启。
_DOCS_ON = os.getenv("ENABLE_API_DOCS", "0") == "1"
app = FastAPI(
    title="ETF网格罗盘",
    version="0.1.0",
    docs_url="/docs" if _DOCS_ON else None,
    redoc_url="/redoc" if _DOCS_ON else None,
    openapi_url="/openapi.json" if _DOCS_ON else None,
)

# CORS：前端与 API 同源部署，默认不开放跨域；确需跨域时用 CORS_ALLOW_ORIGINS（逗号分隔）显式列出。
_cors_origins = [o.strip() for o in os.getenv("CORS_ALLOW_ORIGINS", "").split(",") if o.strip() and o.strip() != "*"]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
# 压缩 JSON 与前端静态资源（JS 包约 1.4 MB）
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.include_router(router)

STATIC = ROOT / "frontend" / "dist"


def safe_static_file(static_dir: Path, full_path: str) -> Path | None:
    """只返回确实位于 static_dir 内的普通文件；拒绝 ..、隐藏段（.env 等）、绝对路径与反斜杠。"""
    raw = str(full_path or "")
    if not raw or "\\" in raw or "\x00" in raw:
        return None
    parts = [p for p in raw.split("/") if p]
    if not parts or any(p == ".." or p.startswith(".") for p in parts):
        return None
    try:
        static_root = static_dir.resolve()
        candidate = (static_root / "/".join(parts)).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_relative_to(static_root) or not candidate.is_file():
        return None
    return candidate


@app.get("/")
def index():
    index_file = STATIC / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return {
        "message": "前端尚未构建。请在 frontend/ 执行 npm install && npm run build，或使用开发模式。",
        "api": "/api/health",
    }


if STATIC.exists():
    assets = STATIC / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        # API 已由 router 处理；未匹配的 /api/* 一律 404
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # 文档入口关闭时明确 404，不回落成 SPA 首页
        if full_path.strip("/") in ("docs", "redoc", "openapi.json", "docs/oauth2-redirect"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        file = safe_static_file(STATIC, full_path)
        if file is not None:
            return FileResponse(file)
        return FileResponse(STATIC / "index.html")


def run():
    import uvicorn

    port = int(os.getenv("PORT", "8765"))
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    run()


# 可选：后台预热首页默认窗口（日线 90 天）的结果缓存，让第一个访客也秒开。
# 启动时预热一次；之后每 PRODUCT_PREWARM_INTERVAL 秒（默认 120）检查一次「日线数据时段」
# （15:05 收盘、换日），时段变化就再预热一次。结果缓存按键加锁，访客与预热不会并发重复计算。
# 设置 PRODUCT_PREWARM=0 可关闭。
def _prewarm_home() -> None:
    import threading
    import time

    def warm_once() -> None:
        try:
            from backend.app.api.routes import ProductHomeRequest, api_product_home

            api_product_home(ProductHomeRequest(window_days=90, mode="daily"))
        except Exception:  # noqa: BLE001
            pass

    def loop() -> None:
        from backend.app.product.result_cache import daily_data_period

        interval = max(30, int(os.getenv("PRODUCT_PREWARM_INTERVAL", "120")))
        last_period = None
        while True:
            period = daily_data_period()
            if period != last_period:
                warm_once()
                last_period = period
            time.sleep(interval)

    threading.Thread(target=loop, name="prewarm-home", daemon=True).start()


import sys

if os.getenv("PRODUCT_PREWARM", "1") != "0" and "pytest" not in sys.modules:
    _prewarm_home()

"""FastAPI 入口：API + 托管前端静态文件。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.routes import router

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

app = FastAPI(title="ETF网格罗盘", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)

STATIC = ROOT / "frontend" / "dist"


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
        # API 已由 router 处理；其余走 SPA
        if full_path.startswith("api/"):
            return {"detail": "Not Found"}
        candidate = STATIC / full_path
        if candidate.exists() and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(STATIC / "index.html")


def run():
    import uvicorn

    port = int(os.getenv("PORT", "8765"))
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    run()


# 可选：启动后后台预热首页默认窗口（日线 90 天）的结果缓存，让第一个访客也秒开。
# 设置 PRODUCT_PREWARM=0 可关闭。
def _prewarm_home() -> None:
    import threading

    def work() -> None:
        try:
            from backend.app.api.routes import ProductHomeRequest, api_product_home

            api_product_home(ProductHomeRequest(window_days=90, mode="daily"))
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=work, name="prewarm-home", daemon=True).start()


import sys

if os.getenv("PRODUCT_PREWARM", "1") != "0" and "pytest" not in sys.modules:
    _prewarm_home()

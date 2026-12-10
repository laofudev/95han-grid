"""扫描宇宙：可编辑配置清单 + 可选扶摇标的列表补全名称。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

UNIVERSE_PATH = Path(__file__).resolve().parents[1] / "config" / "scan_universe.json"


def load_universe(path: Optional[Path] = None) -> dict[str, Any]:
    p = path or UNIVERSE_PATH
    data = json.loads(p.read_text(encoding="utf-8"))
    items = data.get("items") or []
    # 去重保序
    seen: set[str] = set()
    cleaned = []
    for it in items:
        code = str(it.get("thscode") or "").strip().upper()
        if not code or code in seen:
            continue
        seen.add(code)
        cleaned.append(
            {
                "thscode": code,
                "name": str(it.get("name") or code),
                "category": str(it.get("category") or "未分类"),
            }
        )
    return {
        "version": data.get("version", 1),
        "description": data.get("description", ""),
        "path": str(p),
        "count": len(cleaned),
        "items": cleaned,
    }


def enrich_names_from_ticker_map(
    items: list[dict[str, Any]], ticker_map: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    out = []
    for it in items:
        code = it["thscode"]
        meta = ticker_map.get(code) or {}
        name = meta.get("name") or it.get("name") or code
        out.append({**it, "name": name, "list_date": meta.get("list_date")})
    return out

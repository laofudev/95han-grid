#!/usr/bin/env python3
"""发布前安全扫描：仓库/日志/结果/前端产物是否泄露真实 Key。"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE_KEY = re.compile(
    r"""(?:FUYAO_API_KEY|access_token|api[_-]?key)\s*[=:]\s*['"]?([A-Za-z0-9_\-]{20,})['"]?""",
    re.I,
)
SKIP = {".venv", "node_modules", ".git", "__pycache__", ".pytest_cache", ".cache"}


def main() -> int:
    hits = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        if any(s in p.parts for s in SKIP):
            continue
        if p.suffix.lower() in {".png", ".jpg", ".parquet", ".pyc", ".woff", ".woff2", ".js", ".css", ".map"}:
            # JS bundles scanned only for explicit FUYAO long literals via src; skip minified noise
            if p.suffix.lower() in {".js", ".css", ".map"} and "frontend/dist" in str(p):
                continue
            if p.suffix.lower() != ".js":
                continue
        if p.name == ".env":
            print(f"NOTE: local .env present (gitignored): {p}")
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for m in LIVE_KEY.finditer(text):
            val = m.group(1)
            if "getenv" in text[max(0, m.start() - 40) : m.start()]:
                continue
            hits.append(f"{p}: looks like live key ({val[:8]}…)")
    # also specifically scan frontend/dist for FUYAO_API_KEY with long value
    dist = ROOT / "frontend" / "dist"
    if dist.exists():
        for p in dist.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in {".js", ".html", ".css"}:
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for m in LIVE_KEY.finditer(text):
                hits.append(f"{p}: dist contains key-like literal")
    if hits:
        print("FAIL")
        for h in hits:
            print(h)
        return 1
    print("PASS: no live API keys found in scanned artifacts")
    return 0


if __name__ == "__main__":
    sys.exit(main())

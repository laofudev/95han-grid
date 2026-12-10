"""安全扫描：仓库、结果、前端产物不得含真实 Key。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 仅匹配「看起来像真实密钥」的赋值：较长字母数字串
LIVE_KEY = re.compile(
    r"""(?:FUYAO_API_KEY|access_token|api[_-]?key)\s*[=:]\s*['"]?([A-Za-z0-9_\-]{20,})['"]?""",
    re.I,
)


def test_gitignore_has_env():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gi


def test_env_example_has_no_secret_value():
    ex = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "FUYAO_API_KEY=" in ex
    for line in ex.splitlines():
        if line.startswith("FUYAO_API_KEY="):
            val = line.split("=", 1)[1].strip()
            assert val == ""


def test_results_and_source_have_no_live_keys():
    offenders = []
    scan_roots = [
        ROOT / "backend" / "app",
        ROOT / "frontend" / "src",
        ROOT / "results",
        ROOT / "README.md",
        ROOT / ".env.example",
        ROOT / "scripts",
    ]
    files: list[Path] = []
    for r in scan_roots:
        if r.is_file():
            files.append(r)
        elif r.is_dir():
            files.extend([p for p in r.rglob("*") if p.is_file()])
    for p in files:
        if p.suffix.lower() in {".png", ".parquet", ".pyc"}:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for m in LIVE_KEY.finditer(text):
            val = m.group(1)
            if val.startswith("...") or "getenv" in text[max(0, m.start() - 40) : m.start()]:
                continue
            offenders.append((str(p), val[:12]))
    assert not offenders, offenders

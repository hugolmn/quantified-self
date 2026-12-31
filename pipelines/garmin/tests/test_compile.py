"""Syntax smoke tests for every tracked Python source file."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {".venv", "tests", "__pycache__", ".git"}


def test_all_sources_compile() -> None:
    """Every project .py file parses (legacy scripts included)."""
    sources = [
        p
        for p in ROOT.rglob("*.py")
        if not SKIP.intersection(p.relative_to(ROOT).parts)
    ]
    assert sources, "no Python sources found"
    for path in sources:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")

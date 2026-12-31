"""Bundled Markdown guides shipped with Duet."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent


def read_guide(name: str) -> str:
    return (_ROOT / "guides" / f"{name}.md").read_text(encoding="utf-8").strip()

"""PyInstaller-safe resource path resolution for bundled YAML configs and skills."""

from __future__ import annotations

import sys
from pathlib import Path


def resolve_bundled_path(rel_path: str) -> Path:
    """Resolve a repository asset path across PyInstaller _MEIPASS, frozen app dir, repo root, and package _bundled."""
    cleaned = str(rel_path or "").strip().lstrip("/\\")
    rel = Path(cleaned)

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(str(meipass)) / rel
        if cand.exists():
            return cand

    if getattr(sys, "frozen", False):
        cand = Path(sys.executable).resolve().parent / rel
        if cand.exists():
            return cand

    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "pyproject.toml").is_file():
        repo_cand = repo_root / rel
        if repo_cand.exists():
            return repo_cand

    bundled_cand = Path(__file__).resolve().parent / "_bundled" / rel
    if bundled_cand.exists():
        return bundled_cand

    cwd_cand = Path.cwd() / rel
    if cwd_cand.exists():
        return cwd_cand

    return bundled_cand

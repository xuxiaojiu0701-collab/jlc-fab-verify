"""Overlay SVG/PNG rendering, crop evidence generation, and HTML/Markdown reports (Phase 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def render_verification_outputs(
    out_dir: Path,
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
    verify_findings: dict[str, Any],
    *,
    report_format: str = "all",
    overlay_format: str = "both",
) -> list[Path]:
    """Render verification reports, overlay highlights, and evidence crops into out_dir."""
    raise NotImplementedError("Overlay & report rendering will be implemented in Phase 2.")

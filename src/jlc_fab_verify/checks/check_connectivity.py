"""Two-stage 1-bit no-AA raster connectivity engine (Phase 3: 2L, Phase 4: 4L)."""

from __future__ import annotations

from typing import Any


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect net_open and net_short via 1-bit raster connected components and PTH union-find."""
    raise NotImplementedError("Raster connectivity check will be implemented in Phase 3/4.")

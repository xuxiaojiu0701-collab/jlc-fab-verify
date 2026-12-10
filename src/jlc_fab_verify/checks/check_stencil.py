"""SMD stencil aperture position and area-ratio check (Phase 2)."""

from __future__ import annotations

from typing import Any


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify paste layer apertures against in_bom SMD pads (with grid aggregation)."""
    raise NotImplementedError("Stencil aperture check will be implemented in Phase 2.")

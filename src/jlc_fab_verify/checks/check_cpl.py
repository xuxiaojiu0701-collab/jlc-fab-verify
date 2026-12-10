"""CPL pick-and-place position, side, and calibrated rotation check (Phase 2)."""

from __future__ import annotations

from typing import Any


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify CPL component placement coordinates, side, and rotation angle."""
    raise NotImplementedError("CPL check will be implemented in Phase 2.")

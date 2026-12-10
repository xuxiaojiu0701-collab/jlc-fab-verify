"""Board outline segments, cutouts, scale anti-cheat, and copper layer count check (Phase 2)."""

from __future__ import annotations

from typing import Any


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify Gerber outline geometry and copper layer count against design truth."""
    raise NotImplementedError("Outline & layer count check will be implemented in Phase 2.")

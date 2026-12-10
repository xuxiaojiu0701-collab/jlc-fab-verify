"""Excellon PTH/NPTH drill, slot (G85), diameter, and annular ring check (Phase 2)."""

from __future__ import annotations

from typing import Any


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify drill hits, hole sizes, PTH/NPTH split, annular rings, and G85 slots."""
    raise NotImplementedError("Drill check will be implemented in Phase 2.")

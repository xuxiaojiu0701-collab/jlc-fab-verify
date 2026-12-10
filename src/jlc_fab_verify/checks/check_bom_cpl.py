"""BOM / CPL / .evar DNP three-way reconciliation check (Phase 2)."""

from __future__ import annotations

from typing import Any


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Reconcile variant-aware .eprj3 components, expanded BOM, and CPL."""
    raise NotImplementedError("BOM/CPL/DNP three-way check will be implemented in Phase 2.")

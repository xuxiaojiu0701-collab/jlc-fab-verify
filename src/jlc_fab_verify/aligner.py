"""Rigid-body alignment and dynamic error budget computation (Phase 2)."""

from __future__ import annotations

from typing import Any


def compute_dynamic_thresholds(max_residual_mm: float) -> dict[str, float]:
    """Compute verification thresholds dynamically from rigid registration residual."""
    if max_residual_mm <= 0.02:
        geom_tol = 0.05
    elif max_residual_mm <= 0.05:
        geom_tol = max(0.10, 2.0 * max_residual_mm)
    else:
        geom_tol = max(0.10, 2.0 * max_residual_mm)

    return {
        "pad_mask_mm": geom_tol,
        "stencil_mm": geom_tol,
        "drill_mm": geom_tol,
        "cpl_mm": 0.12,
        "cpl_deg": 2.0,
    }


def align_package_to_truth(
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
) -> dict[str, Any]:
    """Compute rigid-body alignment (translation + small rotation, no scale > 0.1%)."""
    raise NotImplementedError("Rigid-body alignment will be implemented in Phase 2.")

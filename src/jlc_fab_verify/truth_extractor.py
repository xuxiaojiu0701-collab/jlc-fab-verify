"""Read-only design truth extraction from .eprj3 projects (Phase 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def extract_design_truth(
    project_path: Path,
    *,
    variant: str = "default",
    truth_mode: str = "direct",
    cli_path: Path | None = None,
) -> dict[str, Any]:
    """Extract Schema v1.0 design_truth payload from an .eprj3 project without modifying it."""
    raise NotImplementedError(
        "Design truth extraction will be implemented in Phase 2 after Phase 0 Spike verification."
    )

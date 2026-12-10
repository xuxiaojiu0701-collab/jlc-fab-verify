"""Phase 0 Spike runner: executes env + connectivity benchmark and optional real-board probes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SPIKE_DIR = Path(__file__).resolve().parent
if str(SPIKE_DIR) not in sys.path:
    sys.path.insert(0, str(SPIKE_DIR))

from spike_00_env_check import run_env_check
from spike_01_inspect_eprj3 import inspect_eprj3_project
from spike_02_inspect_fab_package import inspect_fab_package
from spike_03_raster_connectivity_bench import run_benchmark


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run all applicable Phase 0 Spike checks.")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for spike reports.")
    parser.add_argument("--project", type=Path, default=None, help="Optional .eprj3 path for Spike 01.")
    parser.add_argument("--package", type=Path, default=None, help="Optional fab package for Spike 02.")
    parser.add_argument("--board-mm", type=float, default=100.0, help="Board size for Spike 03.")
    args = parser.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "spike_00_env": run_env_check(args.out),
        "spike_01_eprj3": (
            inspect_eprj3_project(args.project, args.out) if args.project else "skipped"
        ),
        "spike_02_fab": (
            inspect_fab_package(args.package, args.out) if args.package else "skipped"
        ),
        "spike_03_connectivity": run_benchmark(args.out, board_mm=args.board_mm),
    }

    summary_path = args.out / "spike_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    ok = bool(summary["spike_03_connectivity"]["all_assertions_passed"])
    print(f"Spike summary written to {summary_path} (connectivity_passed={ok})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

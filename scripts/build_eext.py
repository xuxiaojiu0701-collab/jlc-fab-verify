#!/usr/bin/env python
"""Build deterministic EasyEDA Pro .eext package for jlc-fab-verify Inspector."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.eda_bridge import build_eext_package


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build jlc-fab-verify Inspector .eext package.")
    parser.add_argument(
        "--ext-dir",
        type=Path,
        default=ROOT_DIR / "extensions" / "easyeda-pro",
        help="Extension source directory containing extension.json, src/index.js, iframe/index.html.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT_DIR / "extensions" / "easyeda-pro" / "jlc-fab-verify-inspector.eext",
        help="Output .eext archive path.",
    )
    args = parser.parse_args(argv)
    out_file = build_eext_package(args.ext_dir, args.out)
    print(f"[build_eext] built {out_file} ({out_file.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Standalone PyInstaller entrypoint for jlc-verify-bridge."""

from __future__ import annotations

from jlc_fab_verify.eda_bridge import main

if __name__ == "__main__":
    raise SystemExit(main())

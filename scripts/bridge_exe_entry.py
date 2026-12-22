"""Standalone PyInstaller entrypoint for jlc-verify-bridge."""

from __future__ import annotations

import os
import sys


def _ensure_stdio() -> None:
    """Ensure stdout/stderr work safely under PyInstaller --noconsole on Windows."""
    if sys.platform == "win32" and len(sys.argv) > 1 and (sys.stdout is None or sys.stderr is None):
        try:
            import ctypes

            attach_parent_process = -1
            if ctypes.windll.kernel32.AttachConsole(attach_parent_process):
                if sys.stdout is None:
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                if sys.stderr is None:
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


if __name__ == "__main__":
    _ensure_stdio()
    from jlc_fab_verify.eda_bridge import main

    raise SystemExit(main())

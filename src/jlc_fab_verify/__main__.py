"""Module execution entrypoint for `python -m jlc_fab_verify`."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())

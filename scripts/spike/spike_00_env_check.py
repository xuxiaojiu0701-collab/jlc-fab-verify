"""Phase 0 Spike 00: Environment, CLI, and Python package availability probe."""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PACKAGES = [
    ("jsonschema", "jsonschema", True),
    ("openpyxl", "openpyxl", True),
    ("numpy", "numpy", True),
    ("Pillow", "PIL", True),
    ("PyYAML", "yaml", True),
    ("opencv-python-headless", "cv2", False),
    ("pygerber", "pygerber", False),
    ("gerbonara", "gerbonara", False),
    ("pytest", "pytest", False),
]


def _probe_git_version() -> str | None:
    git_exe = shutil.which("git")
    if not git_exe:
        return None
    try:
        proc = subprocess.run(
            [git_exe, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
        return proc.stdout.strip() or None
    except Exception:
        return None


def run_env_check(out_dir: Path | None = None) -> dict[str, Any]:
    """Collect runtime, tool, and dependency availability report."""
    package_status: list[dict[str, Any]] = []
    missing_core: list[str] = []
    missing_optional: list[str] = []

    for dist_name, import_name, required_core in PACKAGES:
        installed = False
        version: str | None = None
        try:
            importlib.import_module(import_name)
            installed = True
            try:
                version = importlib.metadata.version(dist_name)
            except importlib.metadata.PackageNotFoundError:
                version = "unknown"
        except Exception:
            if required_core:
                missing_core.append(dist_name)
            else:
                missing_optional.append(dist_name)

        package_status.append(
            {
                "distribution": dist_name,
                "import_name": import_name,
                "required_core": required_core,
                "installed": installed,
                "version": version,
            }
        )

    lceda_path = shutil.which("lceda-pro")
    report: dict[str, Any] = {
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "git_version": _probe_git_version(),
        "lceda_pro_path": lceda_path,
        "packages": package_status,
        "missing_core": missing_core,
        "missing_optional": missing_optional,
        "recommended_pip_install": (
            f"pip install {' '.join(missing_core + missing_optional)}"
            if (missing_core or missing_optional)
            else None
        ),
    }

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "spike_00_env_report.json"
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 0 Spike 00: Environment check.")
    parser.add_argument("--out", type=Path, default=None, help="Optional output directory.")
    args = parser.parse_args(argv)

    report = run_env_check(args.out)
    print(f"Python: {report['python_version']} ({report['python_executable']})")
    print(f"Git: {report['git_version']}")
    print(f"lceda-pro: {report['lceda_pro_path'] or 'not found'}")
    for pkg in report["packages"]:
        tag = "CORE" if pkg["required_core"] else "OPT "
        state = f"OK ({pkg['version']})" if pkg["installed"] else "MISSING"
        print(f"  [{tag}] {pkg['distribution']:24s} -> {state}")
    if report["recommended_pip_install"]:
        print(f"Suggested install: {report['recommended_pip_install']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

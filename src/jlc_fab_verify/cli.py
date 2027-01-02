"""Command-line entrypoint for jlc-fab-verify."""

from __future__ import annotations

import argparse
import importlib.util
import json
import socket
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .eda_bridge import BRIDGE_CANDIDATE_PORTS, DEFAULT_BRIDGE_PORT, probe_bridge_health
from .fab_diff import diff_fabrication_packages
from .fab_parser import FabParseError
from .exit_codes import (
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from .runner import run_verification
from .safety import OutputPathConflictError, assert_output_dir_isolated

LEGACY_PROJECT_SUFFIXES = {".eprj", ".eprj2"}


def run_doctor(*, host: str = "127.0.0.1", timeout: float = 0.25) -> dict[str, Any]:
    """Run strictly read-only environment, raster backend, and loopback bridge self-diagnosis."""
    deps = {
        "cv2": importlib.util.find_spec("cv2") is not None,
        "PIL": importlib.util.find_spec("PIL") is not None,
        "numpy": importlib.util.find_spec("numpy") is not None,
        "openpyxl": importlib.util.find_spec("openpyxl") is not None,
        "yaml": importlib.util.find_spec("yaml") is not None,
    }
    raster_backend = "opencv-python (fast)" if deps["cv2"] else "Pillow (pure-python fallback)"

    port_checks: list[dict[str, Any]] = []
    running_bridge_url: str | None = None
    running_health: dict[str, Any] | None = None

    for port in BRIDGE_CANDIDATE_PORTS:
        url = f"http://{host}:{port}"
        health = probe_bridge_health(url, timeout=timeout)
        if health is not None:
            status = "bridge_running"
            if running_bridge_url is None:
                running_bridge_url = url
                running_health = health
        else:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                try:
                    sock.bind((host, int(port)))
                    status = "free"
                except OSError as exc:
                    winerr = getattr(exc, "winerror", None)
                    status = f"unavailable(winerr={winerr})" if winerr else f"unavailable(errno={exc.errno})"
        port_checks.append({"port": int(port), "status": status})

    mcp_target_url = f"{running_bridge_url or f'http://{host}:{DEFAULT_BRIDGE_PORT}'}/mcp"
    mcp_http_snippet = {
        "mcpServers": {
            "jlc-fab-verify": {
                "url": mcp_target_url,
            }
        }
    }
    return {
        "ok": True,
        "readOnly": True,
        "tool_version": __version__,
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "raster_backend": raster_backend,
        "dependencies": deps,
        "bridge_running": running_bridge_url is not None,
        "bridge_url": running_bridge_url,
        "mcp_url": mcp_target_url,
        "extension_connected": bool(running_health.get("extension_connected")) if running_health else False,
        "bridge_version": running_health.get("version") if running_health else None,
        "candidate_ports": port_checks,
        "mcp_http_config": mcp_http_snippet,
    }


def _main_doctor(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="jlc-verify doctor",
        description="Read-only self-diagnosis for Python, raster backend, loopback bridge ports, and MCP config.",
    )
    p.add_argument("--json", action="store_true", help="Print JSON diagnostic report.")
    args = p.parse_args(argv)
    diag = run_doctor()
    if args.json:
        print(json.dumps(diag, indent=2, ensure_ascii=False))
        return EXIT_PASS

    print(f"jlc-fab-verify doctor v{diag['tool_version']} (Python {diag['python_version']} on {diag['platform']})")
    print(f"- Raster backend : {diag['raster_backend']}")
    dep_summary = ", ".join(f"{k}={'ok' if v else 'missing'}" for k, v in diag["dependencies"].items())
    print(f"- Dependencies   : {dep_summary}")
    if diag["bridge_running"]:
        ext_state = "CONNECTED" if diag["extension_connected"] else "waiting for EasyEDA Pro"
        print(
            f"- Local bridge   : RUNNING at {diag['bridge_url']} "
            f"(v{diag['bridge_version']}, extension: {ext_state})"
        )
    else:
        print("- Local bridge   : OFFLINE (start jlc-verify-bridge.exe or `jlc-verify-bridge serve`)")
    ports_line = ", ".join(f"{pc['port']}:{pc['status']}" for pc in diag["candidate_ports"])
    print(f"- Loopback ports : {ports_line}")
    print(f"- Zero-Python MCP: {diag['mcp_url']}")
    print("- Copyable MCP JSON (Cursor / Antigravity / Claude Code / Codex / Cherry Studio):")
    print(json.dumps(diag["mcp_http_config"], indent=2, ensure_ascii=False))
    return EXIT_PASS


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser matching the project specification."""
    parser = argparse.ArgumentParser(
        prog="jlc-verify",
        description=(
            "Read-only cross-source manufacturing package verification engine "
            "using EasyEDA Pro .eprj3 as design intent truth."
        ),
    )
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument(
        "--project",
        type=Path,
        help="Path to .eprj3 project root directory or .eprj3 index file.",
    )
    source_group.add_argument(
        "--truth",
        type=Path,
        help="Path to pre-extracted design_truth.json (Schema v1.0).",
    )
    parser.add_argument(
        "--truth-mode",
        choices=("direct", "cli"),
        default="direct",
        help="Design truth extraction mode (default: direct).",
    )
    parser.add_argument(
        "--cli-path",
        type=Path,
        default=None,
        help="Optional path to lceda-pro executable when --truth-mode cli is used.",
    )
    parser.add_argument(
        "--variant",
        default="default",
        help="Assembly variant name for .evar DNP evaluation (default: default).",
    )
    parser.add_argument(
        "--package",
        type=Path,
        required=True,
        help="Path to fabrication package directory or .zip archive.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for verification reports and overlays (must be outside inputs).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Promote warn findings to blocking errors (exit code 1).",
    )
    parser.add_argument(
        "--report-format",
        choices=("json", "md", "html", "agent", "all"),
        default="all",
        help="Verification report format (default: all).",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print agent_report.json directly to stdout (requires --report-format agent or all).",
    )
    parser.add_argument(
        "--overlay-format",
        choices=("svg", "png", "both", "none"),
        default="both",
        help="Overlay visualization output format (default: both).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"jlc-fab-verify {__version__}",
    )
    return parser


def validate_cli_inputs(args: argparse.Namespace) -> int | None:
    """Validate input paths, legacy format guardrails, and output isolation."""
    input_paths: list[Path] = []

    if args.project is not None:
        if not args.project.exists():
            print(f"[ERROR] Project path does not exist: {args.project}", file=sys.stderr)
            return EXIT_INPUT_ERROR
        if args.project.is_file() and args.project.suffix.lower() in LEGACY_PROJECT_SUFFIXES:
            if args.truth_mode == "direct":
                print(
                    f"[ERROR] Legacy project file '{args.project.name}' is not supported in "
                    "direct mode. Please convert to .eprj3 or pass --truth-mode cli.",
                    file=sys.stderr,
                )
                return EXIT_PARSE_OR_ALIGN_ERROR
        input_paths.append(args.project)

    if args.truth is not None:
        if not args.truth.is_file():
            print(f"[ERROR] Precomputed truth file not found: {args.truth}", file=sys.stderr)
            return EXIT_INPUT_ERROR
        input_paths.append(args.truth)

    if not args.package.exists():
        print(f"[ERROR] Fabrication package does not exist: {args.package}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    input_paths.append(args.package)

    if getattr(args, "stdout", False) and args.report_format not in {"agent", "all"}:
        print(
            "[ERROR] --stdout requires --report-format agent or --report-format all.",
            file=sys.stderr,
        )
        return EXIT_INPUT_ERROR

    try:
        assert_output_dir_isolated(args.out, input_paths)
    except OutputPathConflictError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    return None


def _main_diff(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="jlc-verify diff",
        description="Read-only 1-bit pixel copper diff and structured ECO review between two fabrication packages.",
    )
    p.add_argument("--before", type=Path, required=True, help="Previous fabrication package directory or .zip.")
    p.add_argument("--after", type=Path, required=True, help="New fabrication package directory or .zip.")
    p.add_argument("--out", type=Path, required=True, help="Isolated output directory for diff_report.html and JSON/MD.")
    p.add_argument("--resolution-um", type=float, default=25.0, help="Raster pixel size in microns (default: 25.0).")
    p.add_argument("--stdout", action="store_true", help="Print fab_diff.json to stdout.")
    args = p.parse_args(argv)
    if not args.before.exists() or not args.after.exists():
        print("[ERROR] Both --before and --after package paths must exist.", file=sys.stderr)
        return EXIT_INPUT_ERROR
    try:
        res = diff_fabrication_packages(
            args.before,
            args.after,
            args.out,
            resolution_um=args.resolution_um,
        )
    except OutputPathConflictError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    except FabParseError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_PARSE_OR_ALIGN_ERROR
    if args.stdout:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(
            f"[jlc-verify diff] layers={len(res['layer_diffs'])} risks={len(res['risk_flags'])} "
            f"runtime={res['runtime_ms']}ms out='{args.out}'"
        )
    return EXIT_PASS


def main(argv: list[str] | None = None) -> int:
    """CLI main entry."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "doctor":
        return _main_doctor(raw_argv[1:])
    if raw_argv and raw_argv[0] == "diff":
        return _main_diff(raw_argv[1:])

    parser = build_parser()
    args = parser.parse_args(raw_argv)

    validation_error_code = validate_cli_inputs(args)
    if validation_error_code is not None:
        return validation_error_code

    exit_code, verify_findings, _written = run_verification(
        project_path=args.project,
        truth_path=args.truth,
        package_path=args.package,
        out_dir=args.out,
        truth_mode=args.truth_mode,
        cli_path=args.cli_path,
        variant=args.variant,
        strict=args.strict,
        report_format=args.report_format,
        overlay_format=args.overlay_format,
    )
    if verify_findings is not None:
        if getattr(args, "stdout", False):
            agent_json_path = args.out / "agent_report.json"
            if agent_json_path.is_file():
                print(agent_json_path.read_text(encoding="utf-8"))
        summary = verify_findings["summary"]
        counts = summary["counts_by_severity"]
        status_stream = sys.stderr if getattr(args, "stdout", False) else sys.stdout
        print(
            f"[jlc-verify] status={summary['status']} "
            f"fatal={counts['fatal']} error={counts['error']} warn={counts['warn']} "
            f"runtime={summary['runtime_ms']}ms out='{args.out}'",
            file=status_stream,
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

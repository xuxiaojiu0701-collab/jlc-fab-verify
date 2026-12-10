"""Command-line entrypoint for jlc-fab-verify."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .exit_codes import (
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from .runner import run_verification
from .safety import OutputPathConflictError, assert_output_dir_isolated

LEGACY_PROJECT_SUFFIXES = {".eprj", ".eprj2"}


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


def main(argv: list[str] | None = None) -> int:
    """CLI main entry."""
    parser = build_parser()
    args = parser.parse_args(argv)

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

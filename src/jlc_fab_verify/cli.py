"""Command-line entrypoint for jlc-fab-verify."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import socket
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

from . import __version__
from .eda_bridge import BRIDGE_CANDIDATE_PORTS, DEFAULT_BRIDGE_PORT, probe_bridge_health
from .fab_diff import diff_fabrication_packages
from .fab_parser import FabParseError
from .exit_codes import (
    EXIT_DEFECT,
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from .runner import run_verification
from .safety import (
    OutputPathConflictError,
    UnsafeArchiveError,
    assert_output_dir_isolated,
    verify_evidence_pack,
)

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
        epilog=(
            "Subcommands:\n"
            "  jlc-verify doctor       Self-check Python, raster backend, loopback bridge & MCP JSON\n"
            "  jlc-verify diff         1-bit pixel copper revision diff + structured ECO (supports --ignore-risk / --fail-on-risk)\n"
            "  jlc-verify verify-pack  Independently verify SHA-256 evidence_manifest.json integrity\n"
            "  jlc-verify watch        Read-only watch mode on an EasyEDA Pro export folder"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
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
    except (OutputPathConflictError, UnsafeArchiveError, ValueError) as exc:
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
    p.add_argument(
        "--ignore-risk",
        action="append",
        default=[],
        help="Waive an expected risk code with audit trail (repeatable, e.g. --ignore-risk BOM_COMPONENT_REMOVED).",
    )
    p.add_argument(
        "--fail-on-risk",
        action="store_true",
        help="Return exit code 1 if any unwaived error/fatal risk flag is triggered.",
    )
    p.add_argument(
        "--fail-on-warn",
        action="store_true",
        help="Return exit code 1 if any unwaived risk flag (including warn) is triggered.",
    )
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
            ignore_risk_codes=args.ignore_risk,
        )
    except (OutputPathConflictError, UnsafeArchiveError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    except FabParseError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_PARSE_OR_ALIGN_ERROR
    if args.stdout:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        waived_cnt = len(res.get("waived_risk_flags") or [])
        print(
            f"[jlc-verify diff] layers={len(res['layer_diffs'])} risks={len(res['risk_flags'])} "
            f"waived={waived_cnt} runtime={res['runtime_ms']}ms out='{args.out}'"
        )
    active_risks = list(res.get("risk_flags") or [])
    if args.fail_on_warn and active_risks:
        return EXIT_DEFECT
    if args.fail_on_risk and any(str(r.get("severity") or "").lower() in {"error", "fatal"} for r in active_risks):
        return EXIT_DEFECT
    return EXIT_PASS


def _main_verify_pack(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="jlc-verify verify-pack",
        description="Independently verify SHA-256 tamper-evident integrity of a jlc-fab-verify report directory.",
    )
    p.add_argument("pack_dir", type=Path, help="Report output directory containing evidence_manifest.json.")
    p.add_argument("--stdout", action="store_true", help="Emit JSON verification result to stdout.")
    args = p.parse_args(argv)
    res = verify_evidence_pack(args.pack_dir)
    if args.stdout:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if res["ok"]:
            print(
                f"[jlc-verify verify-pack] VERIFIED verdict={res['verdict']} "
                f"files={res['verified_files']}/{res['expected_files']} dir='{res['pack_dir']}'"
            )
        else:
            print(
                f"[jlc-verify verify-pack] FAILED code={res['code']} "
                f"missing={len(res.get('missing') or [])} mismatched={len(res.get('mismatched') or [])} "
                f"unexpected={len(res.get('unexpected') or [])} dir='{res['pack_dir']}'",
                file=sys.stderr,
            )
    if res["ok"]:
        return EXIT_PASS
    if res.get("code") in {"MANIFEST_MISSING", "MANIFEST_CORRUPT", "MANIFEST_INVALID"}:
        return EXIT_INPUT_ERROR
    return EXIT_DEFECT


def _main_watch(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="jlc-verify watch",
        description="Read-only watch mode: poll an export directory for new/updated .zip packages and auto-verify.",
    )
    p.add_argument("--project", type=Path, required=True, help="Path to .eprj3 project directory or .eprj3 file.")
    p.add_argument("--watch-dir", type=Path, required=True, help="Directory where EasyEDA Pro exports .zip packages.")
    p.add_argument("--out", type=Path, required=True, help="Isolated output root for watch runs.")
    p.add_argument("--variant", default="default", help="Assembly variant name (default: default).")
    p.add_argument("--strict", action="store_true", help="Promote warnings to blocking errors.")
    p.add_argument("--interval", type=float, default=1.5, help="Polling interval in seconds (default: 1.5).")
    p.add_argument("--max-runs", type=int, default=0, help="Stop automatically after N verification runs (0 = forever).")
    args = p.parse_args(argv)

    if not args.project.exists():
        print(f"[ERROR] Project path does not exist: '{args.project}'", file=sys.stderr)
        return EXIT_INPUT_ERROR
    if args.project.is_file() and args.project.suffix.lower() in LEGACY_PROJECT_SUFFIXES:
        print(
            f"[ERROR] Legacy project file '{args.project.name}' is not supported in watch mode. "
            "Please convert to .eprj3.",
            file=sys.stderr,
        )
        return EXIT_PARSE_OR_ALIGN_ERROR
    if not args.watch_dir.is_dir():
        print(f"[ERROR] Watch directory does not exist: '{args.watch_dir}'", file=sys.stderr)
        return EXIT_INPUT_ERROR
    if not math.isfinite(args.interval) or args.interval <= 0.0:
        print(f"[ERROR] Invalid --interval={args.interval!r}: must be a positive finite number.", file=sys.stderr)
        return EXIT_INPUT_ERROR
    try:
        assert_output_dir_isolated(args.out, [args.project, args.watch_dir])
    except OutputPathConflictError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    seen_sig: dict[Path, tuple[int, int]] = {}
    pending_unstable: dict[Path, tuple[tuple[int, int], int]] = {}
    run_idx = 0
    dir_seq = 0
    last_code = EXIT_PASS
    interval = max(0.2, min(3600.0, float(args.interval)))
    print(f"[jlc-verify watch] watching '{args.watch_dir}' against '{args.project}' (Ctrl+C to stop)...")
    try:
        while True:
            candidates: list[tuple[int, int, Path]] = []
            try:
                raw_zips = list(args.watch_dir.glob("*.zip"))
            except OSError:
                raw_zips = []
            for zp in raw_zips:
                try:
                    if not zp.is_file():
                        continue
                    st = zp.stat()
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                candidates.append((st.st_mtime_ns, st.st_size, zp))
            candidates.sort(key=lambda item: (item[0], item[2].name))

            triggered = False
            for mtime_ns, size_bytes, zp in candidates:
                sig = (mtime_ns, size_bytes)
                if seen_sig.get(zp) == sig:
                    continue
                # Partial-write debounce: if archive is not yet a valid zip, wait until stable across >=2 polls
                try:
                    zip_ready = zipfile.is_zipfile(zp)
                except OSError:
                    zip_ready = False
                if not zip_ready:
                    prev_pend = pending_unstable.get(zp)
                    if prev_pend is None or prev_pend[0] != sig:
                        pending_unstable[zp] = (sig, 1)
                        continue
                    stable_polls = prev_pend[1] + 1
                    if stable_polls < 2:
                        pending_unstable[zp] = (sig, stable_polls)
                        continue
                pending_unstable.pop(zp, None)
                seen_sig[zp] = sig
                run_idx += 1
                dir_seq += 1
                triggered = True
                run_out = args.out / f"run_{dir_seq:03d}_{zp.stem}"
                while run_out.exists():
                    dir_seq += 1
                    run_out = args.out / f"run_{dir_seq:03d}_{zp.stem}"
                code, vf, _written = run_verification(
                    project_path=args.project,
                    truth_path=None,
                    package_path=zp,
                    out_dir=run_out,
                    variant=args.variant,
                    strict=args.strict,
                    report_format="all",
                    overlay_format="both",
                )
                last_code = int(code)
                status = str(((vf or {}).get("summary") or {}).get("status") or "fail").upper()
                cnts = ((vf or {}).get("summary") or {}).get("counts_by_severity") or {}
                print(
                    f"[jlc-verify watch #{run_idx}] pkg='{zp.name}' verdict={status} exit={code} "
                    f"fatal={cnts.get('fatal', 0)} error={cnts.get('error', 0)} warn={cnts.get('warn', 0)} out='{run_out}'"
                )
                if args.max_runs > 0 and run_idx >= args.max_runs:
                    return last_code
            if args.max_runs > 0 and run_idx >= args.max_runs:
                return last_code
            if not triggered:
                time.sleep(interval)
    except KeyboardInterrupt:
        print(f"\n[jlc-verify watch] stopped cleanly after {run_idx} run(s).")
        return EXIT_PASS


def main(argv: list[str] | None = None) -> int:
    """CLI main entry."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "doctor":
        return _main_doctor(raw_argv[1:])
    if raw_argv and raw_argv[0] == "diff":
        return _main_diff(raw_argv[1:])
    if raw_argv and raw_argv[0] == "verify-pack":
        return _main_verify_pack(raw_argv[1:])
    if raw_argv and raw_argv[0] == "watch":
        return _main_watch(raw_argv[1:])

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

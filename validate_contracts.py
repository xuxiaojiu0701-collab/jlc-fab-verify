"""Contract validator for jlc-fab-verify Schema v1.0 JSON artifacts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

ROOT_DIR = Path(__file__).resolve().parent
SCHEMA_DIR = ROOT_DIR / "schema" / "v1.0"
GOLDEN_DIR = SCHEMA_DIR / "golden"

SCHEMA_MAP: dict[str, Path] = {
    "design_truth": SCHEMA_DIR / "design_truth.schema.json",
    "fab_package_index": SCHEMA_DIR / "fab_package_index.schema.json",
    "verify_findings": SCHEMA_DIR / "verify_findings.schema.json",
    "agent_report": SCHEMA_DIR / "agent_report.schema.json",
}

GOLDEN_MAP: dict[str, Path] = {
    "design_truth": GOLDEN_DIR / "design_truth.golden.json",
    "fab_package_index": GOLDEN_DIR / "fab_package_index.golden.json",
    "verify_findings": GOLDEN_DIR / "verify_findings.golden.json",
    "agent_report": GOLDEN_DIR / "agent_report.golden.json",
}


def load_json(path: Path) -> Any:
    """Load UTF-8 JSON from path."""
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def validate_schema_file(schema_path: Path) -> dict[str, Any]:
    """Validate that a JSON Schema file is a valid Draft 2020-12 schema."""
    schema = load_json(schema_path)
    Draft202012Validator.check_schema(schema)
    return schema


def check_semantic_invariants(schema_name: str, data: dict[str, Any]) -> list[str]:
    """Enforce cross-field semantic invariants beyond JSON Schema syntax."""
    errors: list[str] = []

    if schema_name == "design_truth":
        comp_keys = [c["component_key"] for c in data["components"]]
        if len(comp_keys) != len(set(comp_keys)):
            errors.append("Duplicate component_key found in components[]")

        pad_ids = [p["pad_id"] for p in data["pads"]]
        if len(pad_ids) != len(set(pad_ids)):
            errors.append("Duplicate pad_id found in pads[]")
        pad_id_set = set(pad_ids)

        via_ids = [v["via_id"] for v in data["vias"]]
        if len(via_ids) != len(set(via_ids)):
            errors.append("Duplicate via_id found in vias[]")
        via_id_set = set(via_ids)

        for net in data["nets"]:
            net_name = net["net_name"]
            for pid in net["pad_ids"]:
                if pid not in pad_id_set:
                    errors.append(f"Net '{net_name}' references unknown pad_id '{pid}'")
            for vid in net["via_ids"]:
                if vid not in via_id_set:
                    errors.append(f"Net '{net_name}' references unknown via_id '{vid}'")

    elif schema_name == "fab_package_index":
        align = data["alignment"]
        scale_delta = abs(align["scale_factor"] - 1.0)
        if (scale_delta > 0.001 or align["max_residual_mm"] > 0.05) and align["passed"]:
            errors.append(
                "alignment.passed must be false when |scale_factor - 1.0| > 0.001 "
                "or max_residual_mm > 0.05"
            )

    elif schema_name == "verify_findings":
        findings = data["findings"]
        expected_counts = {"fatal": 0, "error": 0, "warn": 0}
        for item in findings:
            expected_counts[item["severity"]] += 1
            bbox = item["location_mm"]["bbox_mm"]
            if bbox[0] > bbox[2] or bbox[1] > bbox[3]:
                errors.append(
                    f"Finding '{item['finding_id']}' has inverted bbox_mm: {bbox}"
                )

        actual_counts = data["summary"]["counts_by_severity"]
        if actual_counts != expected_counts:
            errors.append(
                f"summary.counts_by_severity {actual_counts} does not match "
                f"findings tally {expected_counts}"
            )

        expected_status = (
            "fail" if (expected_counts["fatal"] + expected_counts["error"]) > 0 else "pass"
        )
        if data["summary"]["status"] != expected_status:
            errors.append(
                f"summary.status '{data['summary']['status']}' inconsistent with "
                f"counts {expected_counts} (expected '{expected_status}')"
            )

    elif schema_name == "agent_report":
        counts = data["counts"]
        expected_total = counts["fatal"] + counts["error"] + counts["warn"]
        if counts["total"] != expected_total:
            errors.append(
                f"counts.total ({counts['total']}) != fatal+error+warn ({expected_total})"
            )

        expected_verdict = "FAIL" if (counts["fatal"] + counts["error"]) > 0 else "PASS"
        if data["verdict"] != expected_verdict:
            errors.append(
                f"verdict '{data['verdict']}' inconsistent with counts {counts} "
                f"(expected '{expected_verdict}')"
            )

        expected_exit = (
            4
            if not data["board"]["alignment_passed"]
            else (0 if expected_verdict == "PASS" else 1)
        )
        if data["exit_code_hint"] != expected_exit:
            errors.append(
                f"exit_code_hint ({data['exit_code_hint']}) inconsistent with verdict/alignment "
                f"(expected {expected_exit})"
            )

        group_sum = 0
        for grp in data["root_cause_groups"]:
            group_sum += grp["count"]
            loc_plus_trunc = len(grp["affected_locations_mm"]) + grp["truncated_count"]
            if loc_plus_trunc != grp["count"]:
                errors.append(
                    f"Group '{grp['group_id']}' affected_locations_mm+truncated_count "
                    f"({loc_plus_trunc}) != count ({grp['count']})"
                )
            if len(grp["finding_ids"]) != grp["count"]:
                errors.append(
                    f"Group '{grp['group_id']}' len(finding_ids) ({len(grp['finding_ids'])}) "
                    f"!= count ({grp['count']})"
                )
        if group_sum != counts["total"]:
            errors.append(
                f"Sum of root_cause_groups[].count ({group_sum}) != counts.total ({counts['total']})"
            )

        tstats = data["token_budget_stats"]
        if tstats["finding_count"] != counts["total"]:
            errors.append(
                f"token_budget_stats.finding_count ({tstats['finding_count']}) != counts.total ({counts['total']})"
            )
        if tstats["group_count"] != len(data["root_cause_groups"]):
            errors.append(
                f"token_budget_stats.group_count ({tstats['group_count']}) != "
                f"len(root_cause_groups) ({len(data['root_cause_groups'])})"
            )

    return errors


def validate_instance(schema_name: str, instance_path: Path) -> list[str]:
    """Validate a JSON instance file against its named Schema v1.0 contract."""
    if schema_name not in SCHEMA_MAP:
        return [f"Unknown schema name: {schema_name}"]

    schema = validate_schema_file(SCHEMA_MAP[schema_name])
    data = load_json(instance_path)

    validator = Draft202012Validator(schema)
    schema_errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    errors = [
        f"Schema error at {list(err.path) or '<root>'}: {err.message}"
        for err in schema_errors
    ]
    if not errors and isinstance(data, dict):
        errors.extend(check_semantic_invariants(schema_name, data))
    return errors


def validate_all_builtin() -> tuple[bool, list[str]]:
    """Validate all built-in Schema v1.0 files and golden fixtures."""
    messages: list[str] = []
    all_ok = True

    for name, schema_path in SCHEMA_MAP.items():
        try:
            validate_schema_file(schema_path)
            messages.append(f"[PASS] Schema Draft 2020-12: {schema_path.relative_to(ROOT_DIR)}")
        except Exception as exc:
            all_ok = False
            messages.append(f"[FAIL] Schema {name}: {exc}")
            continue

        golden_path = GOLDEN_MAP[name]
        errs = validate_instance(name, golden_path)
        if errs:
            all_ok = False
            for err in errs:
                messages.append(f"[FAIL] Golden {golden_path.relative_to(ROOT_DIR)}: {err}")
        else:
            messages.append(f"[PASS] Golden + invariants: {golden_path.relative_to(ROOT_DIR)}")

    return all_ok, messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Schema v1.0 JSON schemas, golden samples, and instance files."
    )
    parser.add_argument(
        "--schema",
        choices=sorted(SCHEMA_MAP.keys()),
        help="Validate a specific JSON instance against the named schema.",
    )
    parser.add_argument(
        "json_path",
        nargs="?",
        help="Path to the JSON instance file (required when --schema is set).",
    )
    args = parser.parse_args(argv)

    if args.schema:
        if not args.json_path:
            parser.error("json_path is required when --schema is specified")
        target = Path(args.json_path)
        if not target.is_file():
            print(f"[FAIL] File not found: {target}", file=sys.stderr)
            return 1
        try:
            errs = validate_instance(args.schema, target)
        except (json.JSONDecodeError, ValidationError, OSError) as exc:
            print(f"[FAIL] {exc}", file=sys.stderr)
            return 1
        if errs:
            for err in errs:
                print(f"[FAIL] {err}", file=sys.stderr)
            return 1
        print(f"[PASS] {target} conforms to {args.schema} Schema v1.0")
        return 0

    ok, messages = validate_all_builtin()
    for line in messages:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

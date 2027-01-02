"""v0.7.0 regression tests: pixel copper diff + ECO, GitHub Action, iBOM reverse/Pin-1/1:1 print, silk/fiducial advisories."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

from jlc_fab_verify.cli import main as cli_main
from jlc_fab_verify.cost_optimizer import analyze_order_cost_tips, build_interactive_bom_groups
from jlc_fab_verify.fab_diff import diff_fabrication_packages
from jlc_fab_verify.fab_parser import GerberDrawOp, ParsedFabPackage
from jlc_fab_verify.html_report import write_interactive_html_report
from jlc_fab_verify.mcp_server import handle_jsonrpc_message
from jlc_fab_verify.safety import compute_path_sha256

REPO_ROOT = Path(__file__).resolve().parent.parent
BOARD_B_PROJ = REPO_ROOT / "examples" / "board_b_4layer" / "project"
BOARD_B_ZIP = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"


class TestV070DiffActionIbomAndAdvisories(unittest.TestCase):
    def _make_mutated_board_b_zip(self, dst_zip: Path) -> Path:
        """Create a revised copy of Board-B clean zip with copper, BOM, CPL, and drill edits."""
        with tempfile.TemporaryDirectory() as tmp:
            ext = Path(tmp) / "rev2"
            with zipfile.ZipFile(BOARD_B_ZIP, "r") as zf:
                zf.extractall(ext)
            # Extract nested Gerber zip if present
            for nzip in list(ext.rglob("*.zip")):
                sub = ext / (nzip.stem + "_unpacked")
                with zipfile.ZipFile(nzip, "r") as nzf:
                    nzf.extractall(sub)
                nzip.unlink()
            # 1. Inject a small copper trace addition on top copper
            top_gtl = next(
                p for p in ext.rglob("*") if p.is_file() and p.name.lower().endswith((".gtl", "toplayer.ger"))
            )
            gtl_txt = top_gtl.read_text(encoding="utf-8", errors="replace")
            patch_trace = "G04 v070 test added trace*\nD10*\nX1000000Y1000000D02*\nX2000000Y1000000D01*\n"
            if "M02*" in gtl_txt:
                gtl_txt = gtl_txt.replace("M02*", patch_trace + "M02*", 1)
            else:
                gtl_txt += "\n" + patch_trace
            top_gtl.write_text(gtl_txt, encoding="utf-8")

            # 2. Mutate CPL rotation on first component
            cpl_path = next(
                p for p in ext.rglob("*") if p.is_file() and ("pickandplace" in p.name.lower() or "cpl" in p.name.lower() or "pos" in p.name.lower())
            )
            raw_bytes = cpl_path.read_bytes()
            enc = "utf-16" if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
            cpl_lines = raw_bytes.decode(enc, errors="replace").splitlines()
            mutated_cpl = False
            for idx, ln in enumerate(cpl_lines):
                if idx > 0 and "\t" in ln:
                    parts = ln.split("\t")
                    if len(parts) >= 6:
                        try:
                            ang = float(parts[-1].strip().replace('"', ""))
                            parts[-1] = str((ang + 90.0) % 360.0)
                            cpl_lines[idx] = "\t".join(parts)
                            mutated_cpl = True
                            break
                        except ValueError:
                            pass
                elif idx > 0 and "," in ln:
                    parts = ln.split(",")
                    if len(parts) >= 5:
                        try:
                            ang = float(parts[-1].strip().replace('"', ""))
                            parts[-1] = str((ang + 90.0) % 360.0)
                            cpl_lines[idx] = ",".join(parts)
                            mutated_cpl = True
                            break
                        except ValueError:
                            pass
            if mutated_cpl:
                cpl_path.write_bytes("\n".join(cpl_lines).encode(enc))

            with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for fp in sorted(ext.rglob("*")):
                    if fp.is_file():
                        zout.write(fp, fp.relative_to(ext).as_posix())
        return dst_zip

    def test_fab_diff_cli_and_mcp_readonly_and_zero_innerhtml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            rev2 = self._make_mutated_board_b_zip(tmp_p / "board_b_rev2.zip")
            out_diff = tmp_p / "diff_out"
            sha_b_pre = compute_path_sha256(BOARD_B_ZIP)
            sha_a_pre = compute_path_sha256(rev2)

            res = diff_fabrication_packages(BOARD_B_ZIP, rev2, out_diff, resolution_um=30.0)
            self.assertTrue(res["inputs_unchanged"])
            self.assertEqual(sha_b_pre, compute_path_sha256(BOARD_B_ZIP))
            self.assertEqual(sha_a_pre, compute_path_sha256(rev2))
            self.assertGreaterEqual(len(res["layer_diffs"]), 2)
            top_ld = next(ld for ld in res["layer_diffs"] if ld["layer"] == "top")
            self.assertGreater(top_ld["added_area_mm2"], 0.0)
            self.assertTrue((out_diff / "diff_top.png").is_file())
            self.assertTrue((out_diff / "fab_diff.json").is_file())
            self.assertTrue((out_diff / "fab_diff.md").is_file())
            html_txt = (out_diff / "diff_report.html").read_text(encoding="utf-8")
            self.assertIn('id="diff-zoom-in"', html_txt)
            self.assertIn('id="diff-zoom-reset"', html_txt)
            self.assertIn("alignment_method", res)
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
                self.assertNotIn(banned, html_txt)

            # CLI subcommand
            cli_out = tmp_p / "diff_cli"
            rc = cli_main(["diff", "--before", str(BOARD_B_ZIP), "--after", str(rev2), "--out", str(cli_out)])
            self.assertEqual(rc, 0)
            self.assertTrue((cli_out / "fab_diff.json").is_file())

            # MCP tool end-to-end
            rpc_resp = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 70,
                    "method": "tools/call",
                    "params": {
                        "name": "diff_fab_revisions",
                        "arguments": {
                            "before_package": str(BOARD_B_ZIP),
                            "after_package": str(rev2),
                            "out_dir": str(tmp_p / "diff_mcp"),
                            "resolution_um": 40.0,
                        },
                    },
                }
            )
            self.assertIsNotNone(rpc_resp)
            self.assertFalse(rpc_resp["result"].get("isError", False))
            payload = json.loads(rpc_resp["result"]["content"][0]["text"])
            self.assertTrue(payload["inputs_unchanged"])

    def test_reusable_github_action_yaml_and_runner(self) -> None:
        action_path = REPO_ROOT / "action.yml"
        raw_action = action_path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_action)
        self.assertEqual(data["runs"]["using"], "composite")
        self.assertIn("project", data["inputs"])
        self.assertIn("package", data["inputs"])
        self.assertIn("before-package", data["inputs"])
        self.assertIn("verdict", data["outputs"])

        # P0 #1: zero ${{ inputs.* }} or ${{ github.action_path }} interpolated inside any run: block
        for step in data["runs"]["steps"]:
            run_script = str(step.get("run") or "")
            self.assertNotIn("${{ inputs.", run_script)
            self.assertNotIn("${{ github.", run_script)
        verify_step = next(s for s in data["runs"]["steps"] if s.get("id") == "verify")
        self.assertIn("INPUT_PROJECT", verify_step.get("env", {}))
        self.assertIn("INPUT_PACKAGE", verify_step.get("env", {}))
        self.assertIn("INPUT_BEFORE_PACKAGE", verify_step.get("env", {}))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # P0 #2: output dir inside project MUST fail with exit 2 without creating any directory/file
            proj_copy = tmp_p / "proj_ro"
            shutil.copytree(BOARD_B_PROJ, proj_copy)
            sha_before = compute_path_sha256(proj_copy)
            bad_out = proj_copy / "illegal_out"
            step_bad = tmp_p / "step_bad.md"
            gh_bad = tmp_p / "gh_bad.txt"
            env_bad = dict(os.environ)
            env_bad["GITHUB_STEP_SUMMARY"] = str(step_bad)
            env_bad["GITHUB_OUTPUT"] = str(gh_bad)
            proc_bad = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "github_action_run.py"),
                    "--project", str(proj_copy),
                    "--package", str(BOARD_B_ZIP),
                    "--out-dir", str(bad_out),
                    "--post-pr-comment", "false",
                ],
                env=env_bad,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 2, proc_bad.stderr)
            self.assertFalse(bad_out.exists())
            self.assertEqual(sha_before, compute_path_sha256(proj_copy))
            self.assertIn("exit_code=2", gh_bad.read_text(encoding="utf-8"))

            out_dir = tmp_p / "action_report"
            step_sum = tmp_p / "step_summary.md"
            gh_out = tmp_p / "gh_output.txt"
            env = dict(os.environ)
            env["GITHUB_STEP_SUMMARY"] = str(step_sum)
            env["GITHUB_OUTPUT"] = str(gh_out)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "github_action_run.py"),
                    "--project", str(BOARD_B_PROJ),
                    "--package", str(BOARD_B_ZIP),
                    "--before-package", str(tmp_p / "missing_prev.zip"),
                    "--out-dir", str(out_dir),
                    "--post-pr-comment", "false",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            comment_md = (out_dir / "pr_comment.md").read_text(encoding="utf-8")
            self.assertIn("<!-- jlc-fab-verify-pr-comment -->", comment_md)
            self.assertIn("PASS", comment_md)
            self.assertIn("missing_prev.zip", comment_md)
            self.assertIn("verdict=PASS", gh_out.read_text(encoding="utf-8"))
            self.assertIn("PASS", step_sum.read_text(encoding="utf-8"))

    def test_fab_diff_asymmetric_expansion_and_slot_change(self) -> None:
        from jlc_fab_verify.fab_diff import _diff_drills
        from jlc_fab_verify.fab_parser import DrillHole

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            ext = tmp_p / "expanded"
            with zipfile.ZipFile(BOARD_B_ZIP, "r") as zf:
                zf.extractall(ext)
            for nzip in list(ext.rglob("*.zip")):
                sub = ext / (nzip.stem + "_unpacked")
                with zipfile.ZipFile(nzip, "r") as nzf:
                    nzf.extractall(sub)
                nzip.unlink()
            # Expand BoardOutline right edge by +10 mm while copper/drills/CPL stay untouched
            out_file = next(
                p for p in ext.rglob("*") if p.is_file() and (p.name.lower().endswith(".gko") or "outline" in p.name.lower())
            )
            raw_txt = out_file.read_text(encoding="utf-8", errors="replace")
            import re
            xs = [int(m) for m in re.findall(r"X(-?\d+)Y-?\d+", raw_txt)]
            self.assertTrue(xs)
            max_x = max(xs)
            # Determine scale (mm vs inch) from header
            is_inch = "%MOIN*%" in raw_txt
            dec_m = re.search(r"%FS[LT]AX\d(\d)Y\d\d\*%", raw_txt)
            dec = int(dec_m.group(1)) if dec_m else 4
            delta_raw = int(round((10.0 / 25.4 if is_inch else 10.0) * (10 ** dec)))
            def _bump(match: re.Match[str]) -> str:
                x_val = int(match.group(1))
                return f"X{x_val + delta_raw}Y{match.group(2)}" if x_val == max_x else match.group(0)
            patched = re.sub(r"X(-?\d+)Y(-?\d+)", _bump, raw_txt)
            out_file.write_text(patched, encoding="utf-8")

            expanded_zip = tmp_p / "board_b_expanded.zip"
            with zipfile.ZipFile(expanded_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for fp in sorted(ext.rglob("*")):
                    if fp.is_file():
                        zout.write(fp, fp.relative_to(ext).as_posix())

            diff_out = tmp_p / "diff_expanded"
            res = diff_fabrication_packages(BOARD_B_ZIP, expanded_zip, diff_out, resolution_um=30.0)
            self.assertEqual(res["alignment_method"], "zero_origin")
            self.assertEqual(res["translation_mm"], [0.0, 0.0])
            top_ld = next(ld for ld in res["layer_diffs"] if ld["layer"] == "top")
            self.assertEqual(top_ld["changed_ratio"], 0.0)
            self.assertEqual(res["eco"]["cpl"]["moved"], [])

        # G85 slot length change detection in _diff_drills
        b_holes = [DrillHole(x_mm=10.0, y_mm=10.0, diameter_mm=1.0, is_plated=True, is_slot=True, slot_length_mm=2.0)]
        a_holes = [DrillHole(x_mm=10.0, y_mm=10.0, diameter_mm=1.0, is_plated=True, is_slot=True, slot_length_mm=3.5)]
        dres = _diff_drills(b_holes, a_holes, 0.0, 0.0)
        self.assertEqual(dres["slot_changed_count"], 1)
        self.assertEqual(dres["resized_count"], 1)
        self.assertEqual(dres["resized_sample"][0]["before_slot_mm"], 2.0)
        self.assertEqual(dres["resized_sample"][0]["after_slot_mm"], 3.5)

    def test_silkscreen_on_pad_and_smt_fiducial_advisories(self) -> None:
        pads = [
            {
                "pad_id": f"qfn_{i}",
                "component_key": "u1",
                "designator": "U1",
                "pad_number": str(i + 1),
                "net_name": f"NET{i}",
                "layer": "top",
                "x_mm": 10.0 + (i % 4) * 0.5,
                "y_mm": 10.0 + (i // 4) * 0.5,
                "width_mm": 0.30,
                "height_mm": 0.30,
                "hole_diameter_mm": 0.0,
                "rotation_deg": 0.0,
            }
            for i in range(16)
        ]
        truth = {
            "meta": {"project_id": "adv_test", "layer_count": 4},
            "board_outline_mm": [[0, 0], [50, 0], [50, 50], [0, 50]],
            "components": [
                {
                    "component_key": "u1",
                    "designator": "U1",
                    "side": "top",
                    "bom_status": "in_bom",
                    "footprint_norm": "QFN-16",
                    "lcsc_code": "C12345",
                    "value": "MCU",
                    "x_mm": 10.75,
                    "y_mm": 10.75,
                    "rotation_deg": 90.0,
                }
            ],
            "pads": pads,
            "vias": [],
        }
        silk_ops = [
            GerberDrawOp(kind="flash", polarity="DARK", x0_mm=pads[i]["x_mm"], y0_mm=pads[i]["y_mm"], width_mm=0.2, height_mm=0.2)
            for i in range(4)
        ]
        parsed = ParsedFabPackage(
            package_path="mem.zip",
            package_sha256="0" * 64,
            unit_detected="MM",
            files={},
            silkscreen_ops_by_layer={"top": silk_ops},
        )
        tips = analyze_order_cost_tips(truth, parsed_fab=parsed)
        codes = {t["code"] for t in tips["tips"]}
        self.assertIn("SILKSCREEN_ON_PAD_ADVISORY", codes)
        self.assertIn("SMT_FIDUCIAL_MISSING_ADVISORY", codes)
        self.assertEqual(tips["silk_on_pad_count"], 4)
        self.assertTrue(tips["smt_fiducial_missing"])
        for t in tips["tips"]:
            if t["code"] in {"SILKSCREEN_ON_PAD_ADVISORY", "SMT_FIDUCIAL_MISSING_ADVISORY"}:
                self.assertEqual(t["severity"], "info")

        groups = build_interactive_bom_groups(truth)
        part = groups[0]["parts"][0]
        self.assertTrue(part["is_polarized"])
        self.assertEqual(part["pin1_mm"], [10.0, 10.0])

        verify_findings = {
            "schema_version": "1.0",
            "tool_version": "0.7.0",
            "truth_mode": "direct",
            "variant": "default",
            "layer_count": 4,
            "summary": {
                "status": "pass",
                "counts_by_severity": {"fatal": 0, "error": 0, "warn": 0},
                "runtime_ms": 12.0,
                "peak_memory_mb": 40.0,
                "degraded_checks": [],
                "threshold_used": {"pad_mask_mm": 0.05, "stencil_mm": 0.05, "drill_mm": 0.05, "cpl_mm": 0.12, "cpl_deg": 2.0},
            },
            "coverage": ["outline_layers", "bom_cpl"],
            "limitations": [],
            "findings": [],
        }
        fab_index = {
            "files": {},
            "alignment": {"passed": True, "max_residual_mm": 0.0, "scale_factor": 1.0, "rotation_deg": 0.0, "translation_mm": [0.0, 0.0], "mirror_x": False},
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_html = Path(tmp) / "report.html"
            write_interactive_html_report(out_html, truth, fab_index, verify_findings, overlay_format="none", parsed_fab=parsed, out_dir=Path(tmp))
            html_txt = out_html.read_text(encoding="utf-8")
        self.assertIn('data-layer="polarity"', html_txt)
        self.assertIn('id="btn-ibom-print-1to1"', html_txt)
        self.assertIn('sheet.id = "print-1to1-sheet"', html_txt)
        self.assertIn("50.0 mm", html_txt)
        self.assertIn("function reverseLookupIbomPoint", html_txt)
        self.assertIn("function renderPolarityArrows", html_txt)
        self.assertIn("function clientToSvgPoint", html_txt)
        self.assertIn("getScreenCTM", html_txt)
        self.assertIn("REPORT.print_pads", html_txt)
        self.assertIn('matchMedia("print")', html_txt)
        self.assertNotIn("setTimeout(cleanup, 1200)", html_txt)
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(banned, html_txt)

    def test_silkscreen_long_line_aabb_and_diode_pin1_priority(self) -> None:
        truth = {
            "meta": {"project_id": "aabb_pin1", "layer_count": 2},
            "board_outline_mm": [[0, 0], [50, 0], [50, 50], [0, 50]],
            "components": [
                {
                    "component_key": "d1",
                    "designator": "D1",
                    "side": "top",
                    "bom_status": "in_bom",
                    "footprint_norm": "SOD-123",
                    "lcsc_code": "C11111",
                    "value": "SS14",
                    "x_mm": 12.0,
                    "y_mm": 10.0,
                    "rotation_deg": 0.0,
                }
            ],
            "pads": [
                {
                    "pad_id": "d1_a",
                    "component_key": "d1",
                    "designator": "D1",
                    "pad_number": "A",
                    "net_name": "N1",
                    "layer": "top",
                    "x_mm": 10.0,
                    "y_mm": 10.0,
                    "width_mm": 0.5,
                    "height_mm": 0.5,
                    "hole_diameter_mm": 0.0,
                    "rotation_deg": 0.0,
                },
                {
                    "pad_id": "d1_k",
                    "component_key": "d1",
                    "designator": "D1",
                    "pad_number": "K",
                    "net_name": "N2",
                    "layer": "top",
                    "x_mm": 14.0,
                    "y_mm": 10.0,
                    "width_mm": 0.5,
                    "height_mm": 0.5,
                    "hole_diameter_mm": 0.0,
                    "rotation_deg": 0.0,
                },
            ],
            "vias": [],
        }
        # Long 20mm horizontal silkscreen line crossing D1:A at x=10.0 (endpoints 0 & 20, midpoint 10 -> shift x0=2, x1=22 so midpoint is 12, endpoints & midpoint all outside pad!)
        silk_ops = [
            GerberDrawOp(kind="line", polarity="DARK", x0_mm=2.0, y0_mm=10.0, x1_mm=22.0, y1_mm=10.0, width_mm=0.15)
        ]
        # Wait: line crosses BOTH D1:A (10,10) and D1:K (14,10), neither at endpoints (2, 22) nor midpoint (12)!
        parsed = ParsedFabPackage(
            package_path="mem.zip",
            package_sha256="0" * 64,
            unit_detected="MM",
            files={},
            silkscreen_ops_by_layer={"top": silk_ops},
        )
        tips = analyze_order_cost_tips(truth, parsed_fab=parsed)
        self.assertEqual(tips["silk_on_pad_count"], 2)

        groups = build_interactive_bom_groups(truth)
        part = groups[0]["parts"][0]
        self.assertEqual(part["pin1_mm"], [14.0, 10.0])
        self.assertEqual(part["pin1_label"], "K (Cathode)")


if __name__ == "__main__":
    unittest.main()

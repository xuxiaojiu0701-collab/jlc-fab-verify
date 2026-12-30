"""End-to-end and fault-injection tests for Milestone 2B checks, visualizer, and CLI."""

from __future__ import annotations

import copy
import json
import math
import re
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for path_entry in (ROOT_DIR, SRC_DIR):
    if str(path_entry) not in sys.path:
        sys.path.insert(0, str(path_entry))

import validate_contracts
from jlc_fab_verify.aligner import align_package_to_truth
from jlc_fab_verify.checks import (
    check_bom_cpl,
    check_cpl,
    check_drill,
    check_outline,
    check_pad_mask,
    check_stencil,
)
from jlc_fab_verify.checks._common import pad_rotated_bbox, transform_flash_bbox
from jlc_fab_verify.cli import main as cli_main
from jlc_fab_verify.exit_codes import (
    EXIT_DEFECT,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from jlc_fab_verify.fab_parser import (
    BomRow,
    CplRow,
    DrillHole,
    GerberFlash,
    OutlineSegment,
    load_fabrication_package,
)
from jlc_fab_verify.safety import compute_path_sha256
from jlc_fab_verify.truth_extractor import extract_design_truth

BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
BOARD_B_PROJECT = BOARD_B_DIR / "project"
BOARD_B_PACKAGE = BOARD_B_DIR / "fab_clean.zip"


def _make_bundle(truth: dict, pkg) -> dict:
    fab_index = align_package_to_truth(truth, pkg)
    return {
        "parsed_fab": pkg,
        "fab_index": fab_index,
        "alignment": fab_index["alignment"],
        "thresholds": fab_index["alignment"]["threshold_used"],
    }


def _mutate_board_b_zip(
    dest_zip: Path,
    *,
    mutate_nested=None,
    mutate_cpl=None,
) -> None:
    """Create a modified copy of Board-B fab_clean.zip inside temp storage."""
    with zipfile.ZipFile(BOARD_B_PACKAGE, "r") as zin, zipfile.ZipFile(dest_zip, "w") as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename.lower().endswith(".zip") and mutate_nested is not None:
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_in = Path(tmp) / "in.zip"
                    tmp_out = Path(tmp) / "out.zip"
                    tmp_in.write_bytes(raw)
                    with zipfile.ZipFile(tmp_in, "r") as nzin, zipfile.ZipFile(tmp_out, "w") as nzout:
                        for ninfo in nzin.infolist():
                            nraw = nzin.read(ninfo.filename)
                            nraw = mutate_nested(ninfo.filename, nraw)
                            nzout.writestr(ninfo.filename, nraw)
                    raw = tmp_out.read_bytes()
            elif info.filename.lower().startswith("pick") and mutate_cpl is not None:
                raw = mutate_cpl(raw)
            zout.writestr(info.filename, raw)


class TestMilestone2BChecksAndCLI(unittest.TestCase):
    def test_board_b_clean_end_to_end_cli_and_contracts(self) -> None:
        sha_proj_before = compute_path_sha256(BOARD_B_PROJECT)
        sha_pkg_before = compute_path_sha256(BOARD_B_PACKAGE)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "report_clean"
            code = cli_main(
                [
                    "--project",
                    str(BOARD_B_PROJECT),
                    "--package",
                    str(BOARD_B_PACKAGE),
                    "--out",
                    str(out_dir),
                ]
            )
            self.assertEqual(code, EXIT_PASS)

            self.assertEqual(sha_proj_before, compute_path_sha256(BOARD_B_PROJECT))
            self.assertEqual(sha_pkg_before, compute_path_sha256(BOARD_B_PACKAGE))

            for schema_name, fname in (
                ("design_truth", "design_truth.json"),
                ("fab_package_index", "fab_package_index.json"),
                ("verify_findings", "verify_findings.json"),
            ):
                jp = out_dir / fname
                self.assertTrue(jp.is_file(), f"Missing {fname}")
                self.assertEqual(validate_contracts.validate_instance(schema_name, jp), [])

            vf = json.loads((out_dir / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(vf["summary"]["status"], "pass")
            self.assertEqual(vf["summary"]["counts_by_severity"], {"fatal": 0, "error": 0, "warn": 0})
            self.assertEqual(vf["findings"], [])

            for artifact in (
                "report.md",
                "report.html",
                "overlay_top.svg",
                "overlay_bottom.svg",
                "overlay_top.png",
                "overlay_bottom.png",
            ):
                ap = out_dir / artifact
                self.assertTrue(ap.is_file(), f"Missing {artifact}")
                self.assertGreater(ap.stat().st_size, 0)

            html_text = (out_dir / "report.html").read_text(encoding="utf-8")
            self.assertIn(vf["tool_version"], html_text)
            self.assertIn("peak_mem=", html_text)
            self.assertIn("pad_mask=", html_text)
            self.assertIn("Coverage", html_text)
            self.assertIn("outline_layers", html_text)

            svg_text = (out_dir / "overlay_top.svg").read_text(encoding="utf-8")
            self.assertIn("<circle ", svg_text)

            # Verify --truth precomputed workflow
            out_pre = Path(tmp) / "report_precomputed"
            code_pre = cli_main(
                [
                    "--truth",
                    str(out_dir / "design_truth.json"),
                    "--package",
                    str(BOARD_B_PACKAGE),
                    "--out",
                    str(out_pre),
                ]
            )
            self.assertEqual(code_pre, EXIT_PASS)
            vf_pre = json.loads((out_pre / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(vf_pre["truth_mode"], "precomputed")
            self.assertEqual(vf_pre["summary"]["counts_by_severity"], {"fatal": 0, "error": 0, "warn": 0})

    def test_check_outline_layer_loss_and_edge_trim(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        pkg_layer_loss = copy.deepcopy(pkg)
        pkg_layer_loss.files["inner_coppers"] = pkg_layer_loss.files["inner_coppers"][:1]
        findings_layer = check_outline.run_check(truth, _make_bundle(truth, pkg_layer_loss))
        self.assertTrue(any(f["severity"] == "fatal" and f["check_type"] == "outline_layers" for f in findings_layer))

        pkg_trim = copy.deepcopy(pkg)
        max_x_ol = max(pt[0] for pt in pkg_trim.outline_points)
        pkg_trim.outline_points = [
            (x - 0.5 if abs(x - max_x_ol) < 3.5 else x, y) for x, y in pkg_trim.outline_points
        ]
        pkg_trim.outline_segments = [
            replace(
                seg,
                start_mm=(
                    seg.start_mm[0] - 0.5 if abs(seg.start_mm[0] - max_x_ol) < 3.5 else seg.start_mm[0],
                    seg.start_mm[1],
                ),
                end_mm=(
                    seg.end_mm[0] - 0.5 if abs(seg.end_mm[0] - max_x_ol) < 3.5 else seg.end_mm[0],
                    seg.end_mm[1],
                ),
                center_mm=(
                    (
                        seg.center_mm[0] - 0.5 if abs(seg.center_mm[0] - max_x_ol) < 3.5 else seg.center_mm[0],
                        seg.center_mm[1],
                    )
                    if seg.center_mm is not None
                    else None
                ),
            )
            for seg in pkg_trim.outline_segments
        ]
        xs = [p[0] for p in pkg_trim.outline_points]
        ys = [p[1] for p in pkg_trim.outline_points]
        pkg_trim.outline_bbox_mm = (min(xs), min(ys), max(xs), max(ys))
        findings_trim = check_outline.run_check(truth, _make_bundle(truth, pkg_trim))
        self.assertTrue(
            any(f["severity"] == "error" and f["delta_unit"] == "mm" for f in findings_trim)
        )

    def test_check_drill_mutations(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        clean_bundle = _make_bundle(truth, pkg)
        self.assertEqual(check_drill.run_check(truth, clean_bundle), [])

        # 1. Deleted PTH via
        pkg_del = copy.deepcopy(pkg)
        pkg_del.drills_pth.pop(0)
        f_del = check_drill.run_check(truth, _make_bundle(truth, pkg_del))
        self.assertTrue(any(f["severity"] == "fatal" and "Missing PTH" in f["actual"] for f in f_del))

        # 2. Enlarged via diameter +0.15 mm (triggers dia error & non-blocking annular ring advisory)
        pkg_dia = copy.deepcopy(pkg)
        pkg_dia.drills_pth[0] = replace(pkg_dia.drills_pth[0], diameter_mm=pkg_dia.drills_pth[0].diameter_mm + 0.15)
        f_dia = check_drill.run_check(truth, _make_bundle(truth, pkg_dia))
        self.assertTrue(any(f["severity"] == "error" and "diameter" in f["actual"] for f in f_dia))
        self.assertTrue(any(f["severity"] == "warn" and "Annular ring" in f["actual"] for f in f_dia))

        # 3. Shifted drill +0.20 mm
        pkg_shift = copy.deepcopy(pkg)
        pkg_shift.drills_pth[0] = replace(pkg_shift.drills_pth[0], x_mm=pkg_shift.drills_pth[0].x_mm + 0.20)
        f_shift = check_drill.run_check(truth, _make_bundle(truth, pkg_shift))
        self.assertTrue(any(f["severity"] == "error" and "offset" in f["actual"] for f in f_shift))

        # 4. NPTH moved into PTH
        pkg_mix = copy.deepcopy(pkg)
        npth0 = pkg_mix.drills_npth.pop(0)
        pkg_mix.drills_pth.append(replace(npth0, is_plated=True))
        f_mix = check_drill.run_check(truth, _make_bundle(truth, pkg_mix))
        self.assertTrue(any(f["severity"] == "fatal" and "NPTH hole exported as PTH" in f["actual"] for f in f_mix))

        # 5. Shortened G85 slot
        pkg_slot = copy.deepcopy(pkg)
        slot_idx = next(i for i, h in enumerate(pkg_slot.drills_pth) if h.is_slot)
        pkg_slot.drills_pth[slot_idx] = replace(
            pkg_slot.drills_pth[slot_idx],
            slot_length_mm=pkg_slot.drills_pth[slot_idx].slot_length_mm - 0.30,
        )
        f_slot = check_drill.run_check(truth, _make_bundle(truth, pkg_slot))
        self.assertTrue(any(f["severity"] == "error" and "slot length" in f["actual"] for f in f_slot))

    def test_check_pad_mask_mutations(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        self.assertEqual(check_pad_mask.run_check(truth, _make_bundle(truth, pkg)), [])

        # 1. Deleted mask flash -> fatal
        pkg_del = copy.deepcopy(pkg)
        pkg_del.flashes_by_layer["top_mask"].pop(0)
        f_del = check_pad_mask.run_check(truth, _make_bundle(truth, pkg_del))
        self.assertTrue(any(f["severity"] == "fatal" and "completely covers pad" in f["actual"] for f in f_del))

        # 2. Shifted mask flash +0.15 mm -> error
        pkg_shift = copy.deepcopy(pkg)
        fl0 = pkg_shift.flashes_by_layer["top_mask"][0]
        pkg_shift.flashes_by_layer["top_mask"][0] = replace(fl0, x_mm=fl0.x_mm + 0.15)
        f_shift = check_pad_mask.run_check(truth, _make_bundle(truth, pkg_shift))
        self.assertTrue(any(f["severity"] == "error" and "offset" in f["actual"] for f in f_shift))

        # 3. Over-expanded mask flash bridging different-net neighbor -> error
        pkg_bridge = copy.deepcopy(pkg)
        target_pad = next(p for p in truth["pads"] if p["designator"] == "J1" and p["pad_number"] == "A5")
        b_idx = min(
            range(len(pkg_bridge.flashes_by_layer["top_mask"])),
            key=lambda i: (
                (pkg_bridge.flashes_by_layer["top_mask"][i].x_mm - target_pad["x_mm"]) ** 2
                + (pkg_bridge.flashes_by_layer["top_mask"][i].y_mm - target_pad["y_mm"]) ** 2
            ),
        )
        fl_b = pkg_bridge.flashes_by_layer["top_mask"][b_idx]
        pkg_bridge.flashes_by_layer["top_mask"][b_idx] = replace(fl_b, width_mm=fl_b.width_mm + 2.0)
        f_bridge = check_pad_mask.run_check(truth, _make_bundle(truth, pkg_bridge))
        self.assertTrue(any(f["severity"] == "error" and "bridges" in f["actual"] for f in f_bridge))

    def test_check_stencil_mutations_and_grid_aggregation(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        self.assertEqual(check_stencil.run_check(truth, _make_bundle(truth, pkg)), [])

        # 1. Deleted paste flash -> error
        pkg_del = copy.deepcopy(pkg)
        pkg_del.flashes_by_layer["top_paste"].pop(0)
        f_del = check_stencil.run_check(truth, _make_bundle(truth, pkg_del))
        self.assertTrue(any(f["severity"] == "error" and "Missing stencil" in f["actual"] for f in f_del))

        # 2. Shrunk paste flash to ~40% area -> warn
        pkg_small = copy.deepcopy(pkg)
        fl0 = pkg_small.flashes_by_layer["top_paste"][0]
        pkg_small.flashes_by_layer["top_paste"][0] = replace(
            fl0,
            width_mm=fl0.width_mm * 0.63,
            height_mm=fl0.height_mm * 0.63,
            area_mm2=(fl0.area_mm2 or fl0.width_mm * fl0.height_mm) * 0.40,
        )
        f_small = check_stencil.run_check(truth, _make_bundle(truth, pkg_small))
        self.assertTrue(any(f["severity"] == "warn" and "area ratio" in f["actual"] for f in f_small))

        # 3. Shifted paste flash +0.20 mm -> error overhang
        pkg_shift = copy.deepcopy(pkg)
        pkg_shift.flashes_by_layer["top_paste"][0] = replace(fl0, x_mm=fl0.x_mm + 0.20)
        f_shift = check_stencil.run_check(truth, _make_bundle(truth, pkg_shift))
        self.assertTrue(any(f["severity"] == "error" and "overhangs" in f["actual"] for f in f_shift))

        # 4. Synthetic 2x2 grid stencil (75% total inside 1 thermal pad) -> 0 findings
        synth_truth = {
            "meta": {"layer_count": 2},
            "components": [{"component_key": "cmp_u1", "bom_status": "in_bom"}],
            "pads": [
                {
                    "pad_id": "pad_ep",
                    "component_key": "cmp_u1",
                    "designator": "U1",
                    "pad_number": "EP",
                    "layer": "top",
                    "net_name": "GND",
                    "shape": "rect",
                    "shape_params": {},
                    "x_mm": 10.0,
                    "y_mm": 10.0,
                    "width_mm": 4.0,
                    "height_mm": 4.0,
                    "rotation_deg": 0.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                }
            ],
        }
        pkg_grid = copy.deepcopy(pkg)
        pkg_grid.files = dict(pkg.files)
        pkg_grid.files["top_paste"] = "Gerber_TopPasteMaskLayer.GTP"
        pkg_grid.flashes_by_layer = {
            "top_mask": [],
            "bottom_mask": [],
            "bottom_paste": [],
            "top_paste": [
                GerberFlash(x_mm=9.1, y_mm=9.1, width_mm=1.732, height_mm=1.732, shape="rect", area_mm2=3.0),
                GerberFlash(x_mm=10.9, y_mm=9.1, width_mm=1.732, height_mm=1.732, shape="rect", area_mm2=3.0),
                GerberFlash(x_mm=9.1, y_mm=10.9, width_mm=1.732, height_mm=1.732, shape="rect", area_mm2=3.0),
                GerberFlash(x_mm=10.9, y_mm=10.9, width_mm=1.732, height_mm=1.732, shape="rect", area_mm2=3.0),
            ],
        }
        grid_bundle = {
            "parsed_fab": pkg_grid,
            "fab_index": pkg_grid.to_index_dict(),
            "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0},
            "thresholds": {"stencil_mm": 0.05},
        }
        self.assertEqual(check_stencil.run_check(synth_truth, grid_bundle), [])

    def test_check_cpl_and_bom_dnp_mutations(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        clean_bundle = _make_bundle(truth, pkg)
        self.assertEqual(check_cpl.run_check(truth, clean_bundle), [])
        self.assertEqual(check_bom_cpl.run_check(truth, clean_bundle), [])

        # CPL +90 deg, wrong side, position +0.30 mm
        pkg_cpl = copy.deepcopy(pkg)
        pkg_cpl.cpl_rows[0] = replace(
            pkg_cpl.cpl_rows[0],
            rotation_deg=(pkg_cpl.cpl_rows[0].rotation_deg + 90.0) % 360.0,
        )
        pkg_cpl.cpl_rows[1] = replace(
            pkg_cpl.cpl_rows[1],
            side="bottom" if pkg_cpl.cpl_rows[1].side == "top" else "top",
        )
        pkg_cpl.cpl_rows[2] = replace(
            pkg_cpl.cpl_rows[2],
            mid_x_mm=pkg_cpl.cpl_rows[2].mid_x_mm + 0.30,
            ref_x_mm=(pkg_cpl.cpl_rows[2].ref_x_mm + 0.30) if pkg_cpl.cpl_rows[2].ref_x_mm is not None else None,
        )
        f_cpl = check_cpl.run_check(truth, _make_bundle(truth, pkg_cpl))
        self.assertTrue(any(f["severity"] == "fatal" and f["delta_unit"] == "deg" for f in f_cpl))
        self.assertTrue(any(f["severity"] == "fatal" and "wrong side" in f["actual"] for f in f_cpl))
        self.assertTrue(any(f["severity"] == "error" and f["delta_unit"] == "mm" for f in f_cpl))

        # BOM missing item, LCSC mismatch, and DNP component leaked into CPL
        truth_dnp = copy.deepcopy(truth)
        dnp_des = truth_dnp["components"][0]["designator"]
        truth_dnp["components"][0]["bom_status"] = "dnp"
        pkg_bom = copy.deepcopy(pkg)
        # Drop BOM row #1 and mutate BOM row #2 LCSC code while leaving dnp_des in CPL & BOM
        missing_des = pkg_bom.bom_rows[1].designator
        pkg_bom.bom_rows.pop(1)
        pkg_bom.bom_rows[2] = replace(pkg_bom.bom_rows[2], lcsc_code="C999999")
        f_bc = check_bom_cpl.run_check(truth_dnp, _make_bundle(truth_dnp, pkg_bom))
        self.assertTrue(any(f["severity"] == "fatal" and "DNP" in f["actual"] and dnp_des in f["designators"] for f in f_bc))
        self.assertTrue(any(f["severity"] == "error" and "missing from BOM" in f["actual"] and missing_des in f["designators"] for f in f_bc))
        self.assertTrue(any(f["severity"] == "error" and "LCSC" in f["actual"] for f in f_bc))

    def test_cli_defect_zip_crops_strict_and_alignment_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Defect package: delete 1 PTH pad hole (1.10002 mm in Drill_PTH_Through.DRL) + rotate 1st CPL row +90 deg
            defect_zip = base / "fab_defect.zip"

            def _drop_1_drill(name: str, data: bytes) -> bytes:
                if name.endswith("Drill_PTH_Through.DRL"):
                    lines = data.decode("utf-8").splitlines()
                    out_lines = []
                    dropped = False
                    in_t03 = False
                    for ln in lines:
                        if ln.strip() == "T03":
                            in_t03 = True
                            out_lines.append(ln)
                            continue
                        if in_t03 and ln.strip().startswith("X") and not dropped:
                            dropped = True
                            continue
                        out_lines.append(ln)
                    return ("\n".join(out_lines) + "\n").encode("utf-8")
                return data

            def _rot_1_cpl(data: bytes) -> bytes:
                text = data.decode("utf-16")
                lines = text.splitlines()
                headers = [h.strip().strip('"') for h in lines[0].split("\t")]
                rot_idx = headers.index("Rotation")
                parts = lines[1].split("\t")
                cur_rot = float(parts[rot_idx].strip().strip('"'))
                parts[rot_idx] = str((cur_rot + 90.0) % 360.0)
                lines[1] = "\t".join(parts)
                return ("\n".join(lines) + "\n").encode("utf-16")

            _mutate_board_b_zip(defect_zip, mutate_nested=_drop_1_drill, mutate_cpl=_rot_1_cpl)

            out_defect = base / "out_defect"
            code = cli_main(
                [
                    "--project",
                    str(BOARD_B_PROJECT),
                    "--package",
                    str(defect_zip),
                    "--out",
                    str(out_defect),
                ]
            )
            self.assertEqual(code, EXIT_DEFECT)
            vf_path = out_defect / "verify_findings.json"
            self.assertEqual(validate_contracts.validate_instance("verify_findings", vf_path), [])
            vf = json.loads(vf_path.read_text(encoding="utf-8"))
            self.assertEqual(vf["summary"]["status"], "fail")
            self.assertGreaterEqual(vf["summary"]["counts_by_severity"]["fatal"], 2)
            crop_rel = vf["findings"][0]["evidence_crop_path"]
            self.assertIsNotNone(crop_rel)
            self.assertTrue((out_defect / crop_rel).is_file())
            self.assertGreater((out_defect / crop_rel).stat().st_size, 0)

            # 2. --strict promotes warn -> error
            warn_zip = base / "fab_warn.zip"

            def _shrink_one_paste(name: str, data: bytes) -> bytes:
                if name.endswith("Gerber_TopPasteMaskLayer.GTP"):
                    txt = data.decode("utf-8")
                    txt = txt.replace("%ADD11R,0.3X1.1*%", "%ADD11R,0.12X0.50*%", 1)
                    return txt.encode("utf-8")
                return data

            _mutate_board_b_zip(warn_zip, mutate_nested=_shrink_one_paste)

            out_nonstrict = base / "out_nonstrict"
            code_ns = cli_main(
                [
                    "--project",
                    str(BOARD_B_PROJECT),
                    "--package",
                    str(warn_zip),
                    "--out",
                    str(out_nonstrict),
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(code_ns, EXIT_PASS)
            vf_ns = json.loads((out_nonstrict / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertGreater(vf_ns["summary"]["counts_by_severity"]["warn"], 0)

            out_strict = base / "out_strict"
            code_st = cli_main(
                [
                    "--project",
                    str(BOARD_B_PROJECT),
                    "--package",
                    str(warn_zip),
                    "--out",
                    str(out_strict),
                    "--strict",
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(code_st, EXIT_DEFECT)
            vf_st = json.loads((out_strict / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(vf_st["summary"]["counts_by_severity"]["warn"], 0)
            self.assertGreater(vf_st["summary"]["counts_by_severity"]["error"], 0)

            # 3. Alignment failure (1.01x scaled .GKO) -> EXIT_PARSE_OR_ALIGN_ERROR (4) & schema-valid report
            scaled_zip = base / "fab_scaled.zip"

            def _scale_outline_101(name: str, data: bytes) -> bytes:
                if name.endswith("Gerber_BoardOutlineLayer.GKO"):
                    txt = data.decode("utf-8")

                    def _scale_tok(m: re.Match[str]) -> str:
                        return f"{m.group(1)}{int(round(int(m.group(2)) * 1.01))}"

                    return re.sub(r"([XYIJ])([-+]?\d+)", _scale_tok, txt).encode("utf-8")
                return data

            _mutate_board_b_zip(scaled_zip, mutate_nested=_scale_outline_101)

            out_align = base / "out_align"
            code_al = cli_main(
                [
                    "--project",
                    str(BOARD_B_PROJECT),
                    "--package",
                    str(scaled_zip),
                    "--out",
                    str(out_align),
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(code_al, EXIT_PARSE_OR_ALIGN_ERROR)
            vf_al_path = out_align / "verify_findings.json"
            self.assertEqual(validate_contracts.validate_instance("verify_findings", vf_al_path), [])
            vf_al = json.loads(vf_al_path.read_text(encoding="utf-8"))
            self.assertEqual(vf_al["coverage"], ["alignment"])
            self.assertEqual(len(vf_al["summary"]["degraded_checks"]), 7)
            self.assertEqual(vf_al["findings"][0]["check_type"], "alignment")
            self.assertEqual(vf_al["findings"][0]["severity"], "fatal")

            # 4. Malformed precomputed --truth missing meta.layer_count -> EXIT_PARSE_OR_ALIGN_ERROR
            bad_truth = base / "bad_truth.json"
            bad_truth.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "meta": {"project_id": "bad"},
                        "board_outline_mm": [[0, 0], [10, 0], [10, 10]],
                        "outline_segments": [],
                        "cutouts": [],
                        "components": [],
                        "pads": [],
                        "vias": [],
                        "nets": [],
                    }
                ),
                encoding="utf-8",
            )
            code_bad = cli_main(
                [
                    "--truth",
                    str(bad_truth),
                    "--package",
                    str(BOARD_B_PACKAGE),
                    "--out",
                    str(base / "out_bad"),
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(code_bad, EXIT_PARSE_OR_ALIGN_ERROR)

    def test_common_rotated_shape_aabb_and_stencil_rotation(self) -> None:
        # 1. Circle rotated 45 deg remains (d, d) instead of 1.414 * d
        c_bbox = pad_rotated_bbox(
            {
                "x_mm": 10.0,
                "y_mm": 20.0,
                "width_mm": 2.0,
                "height_mm": 2.0,
                "rotation_deg": 45.0,
                "shape": "circle",
                "shape_params": {},
            }
        )
        self.assertAlmostEqual(c_bbox[2] - c_bbox[0], 2.0, places=6)
        self.assertAlmostEqual(c_bbox[3] - c_bbox[1], 2.0, places=6)

        # 2. Oval rotated 45 deg: 4x2 capsule -> segment=2, d=2 => extent = 2/sqrt(2) + 2
        o_bbox = pad_rotated_bbox(
            {
                "x_mm": 0.0,
                "y_mm": 0.0,
                "width_mm": 4.0,
                "height_mm": 2.0,
                "rotation_deg": 45.0,
                "shape": "oval",
                "shape_params": {},
            }
        )
        expected_oval_ext = 2.0 * math.cos(math.radians(45.0)) + 2.0
        self.assertAlmostEqual(o_bbox[2] - o_bbox[0], expected_oval_ext, places=6)
        self.assertAlmostEqual(o_bbox[3] - o_bbox[1], expected_oval_ext, places=6)

        # 3. Roundrect rotated 45 deg: 4x2 with r=0.5 -> inner 3x1 + 1.0
        rr_bbox = pad_rotated_bbox(
            {
                "x_mm": 0.0,
                "y_mm": 0.0,
                "width_mm": 4.0,
                "height_mm": 2.0,
                "rotation_deg": 45.0,
                "shape": "roundrect",
                "shape_params": {"corner_radius_mm": 0.5},
            }
        )
        s2 = math.sqrt(0.5)
        self.assertAlmostEqual(rr_bbox[2] - rr_bbox[0], 4.0 * s2 + 1.0, places=6)

        # 4. Chamfered rotated 45 deg
        ch_bbox = pad_rotated_bbox(
            {
                "x_mm": 0.0,
                "y_mm": 0.0,
                "width_mm": 4.0,
                "height_mm": 2.0,
                "rotation_deg": 45.0,
                "shape": "chamfered",
                "shape_params": {"chamfer_mm": 0.25},
            }
        )
        self.assertAlmostEqual(ch_bbox[2] - ch_bbox[0], 6.0 * s2 - 0.5 * s2, places=6)

        # 5. transform_flash_bbox at 45 deg for circle stays (d, d)
        _, _, fx0, fy0, fx1, fy1 = transform_flash_bbox(
            GerberFlash(x_mm=1.0, y_mm=2.0, width_mm=1.6, height_mm=1.6, shape="circle", area_mm2=2.0),
            {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 45.0},
        )
        self.assertAlmostEqual(fx1 - fx0, 1.6, places=6)
        self.assertAlmostEqual(fy1 - fy0, 1.6, places=6)

        # 6. Rotated circle pad + mask + rotated stencil fallback area (area_mm2=None)
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        pkg_rot = copy.deepcopy(pkg)
        pkg_rot.flashes_by_layer = {
            "top_mask": [GerberFlash(x_mm=5.0, y_mm=5.0, width_mm=2.1, height_mm=2.1, shape="circle")],
            "bottom_mask": [],
            "top_paste": [GerberFlash(x_mm=5.0, y_mm=5.0, width_mm=1.8, height_mm=1.8, shape="rect", area_mm2=None)],
            "bottom_paste": [],
        }
        synth_truth = {
            "meta": {"layer_count": 2},
            "components": [{"component_key": "cmp_c1", "bom_status": "in_bom"}],
            "pads": [
                {
                    "pad_id": "pad_circ",
                    "component_key": "cmp_c1",
                    "designator": "J2",
                    "pad_number": "1",
                    "layer": "top",
                    "net_name": "VCC",
                    "shape": "circle",
                    "shape_params": {},
                    "x_mm": 5.0,
                    "y_mm": 5.0,
                    "width_mm": 2.0,
                    "height_mm": 2.0,
                    "rotation_deg": 45.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                },
                {
                    "pad_id": "pad_rot_sq",
                    "component_key": "cmp_c1",
                    "designator": "J2",
                    "pad_number": "2",
                    "layer": "top",
                    "net_name": "GND",
                    "shape": "rect",
                    "shape_params": {},
                    "x_mm": 0.0,
                    "y_mm": 0.0,
                    "width_mm": 2.0,
                    "height_mm": 2.0,
                    "rotation_deg": 45.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                },
            ],
        }
        # Test circle pad mask (pad 1) cleanly matches 2.1 circle mask without encroachment
        circ_only_truth = copy.deepcopy(synth_truth)
        circ_only_truth["pads"] = [synth_truth["pads"][0]]
        circ_bundle = {
            "parsed_fab": pkg_rot,
            "fab_index": pkg_rot.to_index_dict(),
            "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0},
            "thresholds": {"pad_mask_mm": 0.05, "stencil_mm": 0.05},
        }
        self.assertEqual(check_pad_mask.run_check(circ_only_truth, circ_bundle), [])

        # Test stencil fallback area (1.8x1.8=3.24 over 2.0x2.0=4.0 -> 81%, inside [60%,115%]) under 45 deg alignment
        stencil_bundle = {
            "parsed_fab": pkg_rot,
            "fab_index": pkg_rot.to_index_dict(),
            "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 45.0},
            "thresholds": {"stencil_mm": 0.05},
        }
        # Flash center rotated 45 deg around origin lands on pad_rot_sq at (0, 0) if fl is at (0, 0)
        pkg_rot.flashes_by_layer["top_paste"] = [
            GerberFlash(x_mm=0.0, y_mm=0.0, width_mm=1.8, height_mm=1.8, shape="rect", area_mm2=None)
        ]
        sq_only_truth = copy.deepcopy(synth_truth)
        sq_only_truth["pads"] = [synth_truth["pads"][1]]
        self.assertEqual(check_stencil.run_check(sq_only_truth, stencil_bundle), [])

    def test_check_pad_mask_fine_pitch_gang_and_mixed_net_bridge(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        # 1. Delete J1:A5 (0.5 mm pitch) top_mask opening -> must report fatal (not neighbor offset/encroach)
        pkg_a5 = copy.deepcopy(pkg)
        target_pad = next(p for p in truth["pads"] if p["designator"] == "J1" and p["pad_number"] == "A5")
        a5_idx = min(
            range(len(pkg_a5.flashes_by_layer["top_mask"])),
            key=lambda i: (
                (pkg_a5.flashes_by_layer["top_mask"][i].x_mm - target_pad["x_mm"]) ** 2
                + (pkg_a5.flashes_by_layer["top_mask"][i].y_mm - target_pad["y_mm"]) ** 2
            ),
        )
        pkg_a5.flashes_by_layer["top_mask"].pop(a5_idx)
        f_a5 = check_pad_mask.run_check(truth, _make_bundle(truth, pkg_a5))
        j1_findings = [f for f in f_a5 if "J1" in f["designators"] and target_pad["pad_id"] in f["pcb_primitive_ids"]]
        self.assertEqual(len(j1_findings), 1)
        self.assertEqual(j1_findings[0]["severity"], "fatal")
        self.assertIn("completely covers pad", j1_findings[0]["actual"])

        # 2. Same-net gang mask opening -> 0 findings; same-designator net vs no-net bridge -> error
        pkg_syn = copy.deepcopy(pkg)
        pkg_syn.files = dict(pkg.files)
        pkg_syn.files["top_mask"] = "Gerber_TopSolderMaskLayer.GTS"
        pkg_syn.flashes_by_layer = {
            "top_mask": [
                GerberFlash(x_mm=1.0, y_mm=0.0, width_mm=3.2, height_mm=1.2, shape="rect"),
                GerberFlash(x_mm=10.0, y_mm=0.0, width_mm=2.5, height_mm=1.2, shape="rect"),
                GerberFlash(x_mm=11.1, y_mm=0.0, width_mm=1.1, height_mm=1.1, shape="rect"),
            ],
            "bottom_mask": [],
            "top_paste": [],
            "bottom_paste": [],
        }
        syn_truth = {
            "pads": [
                {
                    "pad_id": "p_g1",
                    "component_key": "cmp_j1",
                    "designator": "J1",
                    "pad_number": "1",
                    "layer": "top",
                    "net_name": "GND",
                    "shape": "rect",
                    "shape_params": {},
                    "x_mm": 0.0,
                    "y_mm": 0.0,
                    "width_mm": 1.0,
                    "height_mm": 1.0,
                    "rotation_deg": 0.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                },
                {
                    "pad_id": "p_g2",
                    "component_key": "cmp_j1",
                    "designator": "J1",
                    "pad_number": "2",
                    "layer": "top",
                    "net_name": "GND",
                    "shape": "rect",
                    "shape_params": {},
                    "x_mm": 2.0,
                    "y_mm": 0.0,
                    "width_mm": 1.0,
                    "height_mm": 1.0,
                    "rotation_deg": 0.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                },
                {
                    "pad_id": "p_n1",
                    "component_key": "cmp_j1",
                    "designator": "J1",
                    "pad_number": "3",
                    "layer": "top",
                    "net_name": "VBUS",
                    "shape": "rect",
                    "shape_params": {},
                    "x_mm": 10.0,
                    "y_mm": 0.0,
                    "width_mm": 1.0,
                    "height_mm": 1.0,
                    "rotation_deg": 0.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                },
                {
                    "pad_id": "p_nonet",
                    "component_key": "cmp_j1",
                    "designator": "J1",
                    "pad_number": "MH",
                    "layer": "top",
                    "net_name": None,
                    "shape": "rect",
                    "shape_params": {},
                    "x_mm": 11.1,
                    "y_mm": 0.0,
                    "width_mm": 1.0,
                    "height_mm": 1.0,
                    "rotation_deg": 0.0,
                    "hole_diameter_mm": 0.0,
                    "slot_length_mm": 0.0,
                    "is_plated": False,
                },
            ]
        }
        syn_bundle = {
            "parsed_fab": pkg_syn,
            "fab_index": pkg_syn.to_index_dict(),
            "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0},
            "thresholds": {"pad_mask_mm": 0.05},
        }
        f_syn = check_pad_mask.run_check(syn_truth, syn_bundle)
        # No center-offset false positive on same-net gang pads p_g1/p_g2; bridge VBUS->MH is caught
        self.assertFalse(any(pid in {"p_g1", "p_g2"} for f in f_syn for pid in f["pcb_primitive_ids"]))
        self.assertTrue(any("bridges to J1:MH" in f["actual"] for f in f_syn))

    def test_check_cpl_mid_only_shift_and_alignment_rotation(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        # 1. Shift ONLY mid_x_mm (leave ref_x_mm unchanged) -> must emit error
        pkg_mid = copy.deepcopy(pkg)
        row0 = pkg_mid.cpl_rows[0]
        pkg_mid.cpl_rows[0] = replace(row0, mid_x_mm=row0.mid_x_mm + 0.30)
        f_mid = check_cpl.run_check(truth, _make_bundle(truth, pkg_mid))
        self.assertTrue(
            any(
                f["severity"] == "error"
                and f["delta_unit"] == "mm"
                and row0.designator in f["designators"]
                for f in f_mid
            )
        )

        # 2. Alignment rotation_deg = 90 deg must be compensated in angle comparison
        pkg_rot = copy.deepcopy(pkg)
        pkg_rot.files = {"cpl_file": "PickAndPlace.csv"}
        pkg_rot.cpl_rows = [
            CplRow(designator="C1", footprint="C0603", mid_x_mm=0.0, mid_y_mm=-10.0, side="top", rotation_deg=0.0),
            CplRow(designator="C2", footprint="C0603", mid_x_mm=0.0, mid_y_mm=-20.0, side="top", rotation_deg=0.0),
        ]
        rot_truth = {
            "components": [
                {
                    "component_key": "c1",
                    "pcb_primitive_id": "e1",
                    "designator": "C1",
                    "footprint_norm": "C0603",
                    "side": "top",
                    "x_mm": 10.0,
                    "y_mm": 0.0,
                    "rotation_deg": 90.0,
                    "bom_status": "in_bom",
                },
                {
                    "component_key": "c2",
                    "pcb_primitive_id": "e2",
                    "designator": "C2",
                    "footprint_norm": "C0603",
                    "side": "top",
                    "x_mm": 20.0,
                    "y_mm": 0.0,
                    "rotation_deg": 180.0,
                    "bom_status": "in_bom",
                },
            ]
        }
        rot_bundle = {
            "parsed_fab": pkg_rot,
            "fab_index": pkg_rot.to_index_dict(),
            "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 90.0},
            "thresholds": {"cpl_mm": 0.12, "cpl_deg": 2.0},
        }
        f_rot = check_cpl.run_check(rot_truth, rot_bundle)
        # C1 aligned rot = (0 + 90) % 360 == 90 (PASS); C2 aligned rot = 90 vs 180 (FAIL)
        self.assertEqual(len(f_rot), 1)
        self.assertEqual(f_rot[0]["designators"], ["C2"])
        self.assertEqual(f_rot[0]["severity"], "fatal")

    def test_check_bom_cpl_no_double_report_empty_lcsc_dup_and_mixed_smd(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        pkg_mut = copy.deepcopy(pkg)

        # 1. Remove C3 from BOM -> must produce exactly 1 finding for C3 (not 2)
        c3_idx = next(i for i, r in enumerate(pkg_mut.bom_rows) if r.designator == "C3")
        pkg_mut.bom_rows.pop(c3_idx)

        # 2. Clear LCSC code on another BOM row that has truth lcsc_code
        truth_lcsc = {c["designator"]: c.get("lcsc_code") for c in truth["components"]}
        empty_row_idx = next(i for i, r in enumerate(pkg_mut.bom_rows) if truth_lcsc.get(r.designator))
        empty_des = pkg_mut.bom_rows[empty_row_idx].designator
        pkg_mut.bom_rows[empty_row_idx] = replace(pkg_mut.bom_rows[empty_row_idx], lcsc_code="")

        # 3. Duplicate BOM row
        dup_des = pkg_mut.bom_rows[0].designator
        pkg_mut.bom_rows.append(pkg_mut.bom_rows[0])

        # 4. Remove mixed SMD+TH connector J1 from CPL -> must report severity="error" (not warn)
        j1_idx = next(i for i, r in enumerate(pkg_mut.cpl_rows) if r.designator == "J1")
        pkg_mut.cpl_rows.pop(j1_idx)

        f_bc = check_bom_cpl.run_check(truth, _make_bundle(truth, pkg_mut))
        c3_findings = [f for f in f_bc if "C3" in f["designators"]]
        self.assertEqual(len(c3_findings), 1)
        self.assertIn("missing from BOM", c3_findings[0]["actual"])
        self.assertTrue(
            any(empty_des in f["designators"] and "missing/empty" in f["actual"] for f in f_bc)
        )
        self.assertTrue(
            any(dup_des in f["designators"] and "Duplicate BOM rows" in f["actual"] for f in f_bc)
        )
        self.assertTrue(
            any("J1" in f["designators"] and f["severity"] == "error" and "missing from CPL" in f["actual"] for f in f_bc)
        )

    def test_check_outline_multiloop_cutouts_and_shuffled_segments(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        # Build synthetic board with outer rectangle (0..20 x 0..10) + 1 internal circular cutout (2 arcs)
        outer_segs = [
            OutlineSegment(type="line", start_mm=(0.0, 0.0), end_mm=(20.0, 0.0)),
            OutlineSegment(type="line", start_mm=(20.0, 0.0), end_mm=(20.0, 10.0)),
            OutlineSegment(type="line", start_mm=(20.0, 10.0), end_mm=(0.0, 10.0)),
            OutlineSegment(type="line", start_mm=(0.0, 10.0), end_mm=(0.0, 0.0)),
        ]
        cutout_segs = [
            OutlineSegment(type="arc", start_mm=(12.0, 5.0), end_mm=(8.0, 5.0), center_mm=(10.0, 5.0), radius_mm=2.0, direction="ccw"),
            OutlineSegment(type="arc", start_mm=(8.0, 5.0), end_mm=(12.0, 5.0), center_mm=(10.0, 5.0), radius_mm=2.0, direction="ccw"),
        ]
        cutout_poly = [
            [10.0 + 2.0 * math.cos(2.0 * math.pi * k / 24), 5.0 + 2.0 * math.sin(2.0 * math.pi * k / 24)]
            for k in range(24)
        ]
        syn_truth = {
            "meta": {"layer_count": 2},
            "board_outline_mm": [[0.0, 0.0], [20.0, 0.0], [20.0, 10.0], [0.0, 10.0]],
            "outline_segments": [
                {"type": "line", "start_mm": [0.0, 0.0], "end_mm": [20.0, 0.0]},
                {"type": "line", "start_mm": [20.0, 0.0], "end_mm": [20.0, 10.0]},
                {"type": "line", "start_mm": [20.0, 10.0], "end_mm": [0.0, 10.0]},
                {"type": "line", "start_mm": [0.0, 10.0], "end_mm": [0.0, 0.0]},
            ],
            "cutouts": [
                {
                    "cutout_id": "cutout_1",
                    "polygon_mm": cutout_poly,
                    "segments": [
                        {"type": "arc", "start_mm": [12.0, 5.0], "end_mm": [8.0, 5.0], "center_mm": [10.0, 5.0], "radius_mm": 2.0, "direction": "ccw"},
                        {"type": "arc", "start_mm": [8.0, 5.0], "end_mm": [12.0, 5.0], "center_mm": [10.0, 5.0], "radius_mm": 2.0, "direction": "ccw"},
                    ],
                }
            ],
        }
        pkg_clean = copy.deepcopy(pkg)
        pkg_clean.files = {
            "top_copper": "GTL",
            "bottom_copper": "GBL",
            "inner_coppers": [],
            "outline": "GKO",
        }
        # Shuffled segment order + flipped line segment direction + cutout arcs mixed in
        pkg_clean.outline_segments = [
            cutout_segs[0],
            outer_segs[2],
            OutlineSegment(type="line", start_mm=(20.0, 0.0), end_mm=(0.0, 0.0)),
            cutout_segs[1],
            outer_segs[1],
            outer_segs[3],
        ]
        pkg_clean.outline_points = []
        base_align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0}
        thresh = {"drill_mm": 0.05}
        self.assertEqual(
            check_outline.run_check(
                syn_truth,
                {"parsed_fab": pkg_clean, "fab_index": pkg_clean.to_index_dict(), "alignment": base_align, "thresholds": thresh},
            ),
            [],
        )

        # Missing cutout -> error
        pkg_no_cut = copy.deepcopy(pkg_clean)
        pkg_no_cut.outline_segments = list(outer_segs)
        f_no_cut = check_outline.run_check(
            syn_truth,
            {"parsed_fab": pkg_no_cut, "fab_index": pkg_no_cut.to_index_dict(), "alignment": base_align, "thresholds": thresh},
        )
        self.assertTrue(any(f["severity"] == "error" and "Missing board cutout" in f["actual"] for f in f_no_cut))

        # Extra cutout -> error
        pkg_extra = copy.deepcopy(pkg_clean)
        pkg_extra.outline_segments = outer_segs + cutout_segs + [
            OutlineSegment(type="line", start_mm=(2.0, 2.0), end_mm=(4.0, 2.0)),
            OutlineSegment(type="line", start_mm=(4.0, 2.0), end_mm=(4.0, 4.0)),
            OutlineSegment(type="line", start_mm=(4.0, 4.0), end_mm=(2.0, 4.0)),
            OutlineSegment(type="line", start_mm=(2.0, 4.0), end_mm=(2.0, 2.0)),
        ]
        f_extra = check_outline.run_check(
            syn_truth,
            {"parsed_fab": pkg_extra, "fab_index": pkg_extra.to_index_dict(), "alignment": base_align, "thresholds": thresh},
        )
        self.assertTrue(any(f["severity"] == "error" and "Extra unexpected board cutout" in f["actual"] for f in f_extra))

        # Shrunk cutout -> error
        pkg_shrunk = copy.deepcopy(pkg_clean)
        pkg_shrunk.outline_segments = outer_segs + [
            OutlineSegment(type="arc", start_mm=(11.0, 5.0), end_mm=(9.0, 5.0), center_mm=(10.0, 5.0), radius_mm=1.0, direction="ccw"),
            OutlineSegment(type="arc", start_mm=(9.0, 5.0), end_mm=(11.0, 5.0), center_mm=(10.0, 5.0), radius_mm=1.0, direction="ccw"),
        ]
        f_shrunk = check_outline.run_check(
            syn_truth,
            {"parsed_fab": pkg_shrunk, "fab_index": pkg_shrunk.to_index_dict(), "alignment": base_align, "thresholds": thresh},
        )
        self.assertTrue(any(f["severity"] == "error" and "cutout_1" in f["actual"] for f in f_shrunk))

    def test_check_drill_slot_ring_orientation_missing_files_and_npth_via(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        # 1. Rotate Board-B vertical G85 slot by 90 deg into horizontal slot (same length) -> misoriented error
        pkg_rot_slot = copy.deepcopy(pkg)
        slot_idx = next(i for i, h in enumerate(pkg_rot_slot.drills_pth) if h.is_slot)
        sh = pkg_rot_slot.drills_pth[slot_idx]
        half_travel = max(0.1, (sh.slot_length_mm - sh.diameter_mm) * 0.5)
        pkg_rot_slot.drills_pth[slot_idx] = replace(
            sh,
            start_mm=(sh.x_mm - half_travel, sh.y_mm),
            end_mm=(sh.x_mm + half_travel, sh.y_mm),
        )
        f_rot_slot = check_drill.run_check(truth, _make_bundle(truth, pkg_rot_slot))
        self.assertTrue(
            any(
                f["severity"] == "error"
                and f["delta_unit"] == "deg"
                and "misoriented" in f["actual"]
                for f in f_rot_slot
            )
        )

        # 2. Plated slot major-axis annular ring breakout -> error
        pkg_major = copy.deepcopy(pkg)
        pkg_major.files = {"drill_pth": "PTH.DRL", "drill_npth": "NPTH.DRL"}
        pkg_major.drills_pth = [
            DrillHole(
                x_mm=10.0,
                y_mm=10.0,
                diameter_mm=0.6,
                is_plated=True,
                is_slot=True,
                slot_length_mm=1.30,
                start_mm=(10.0, 9.65),
                end_mm=(10.0, 10.35),
            )
        ]
        pkg_major.drills_npth = []
        major_truth = {
            "vias": [],
            "pads": [
                {
                    "pad_id": "pad_slot_tight",
                    "component_key": "cmp_j1",
                    "designator": "J1",
                    "pad_number": "13",
                    "layer": "multi",
                    "net_name": "GND",
                    "shape": "oval",
                    "shape_params": {},
                    "x_mm": 10.0,
                    "y_mm": 10.0,
                    "width_mm": 1.10,
                    "height_mm": 1.35,  # major ring = (1.35 - 1.30)/2 = 0.025 < 0.075 mm
                    "rotation_deg": 0.0,
                    "hole_diameter_mm": 0.60,
                    "slot_length_mm": 1.30,
                    "is_plated": True,
                }
            ],
        }
        f_major = check_drill.run_check(
            major_truth,
            {
                "parsed_fab": pkg_major,
                "fab_index": pkg_major.to_index_dict(),
                "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0},
                "thresholds": {"drill_mm": 0.05},
            },
        )
        self.assertTrue(
            any(
                f["severity"] == "warn"
                and "Slot major-axis annular ring" in f["actual"]
                for f in f_major
            )
        )

        # 3. Missing drill_pth must NOT skip NPTH extra hit, nor spam per-hole missing PTH hits
        pkg_no_pth = copy.deepcopy(pkg)
        pkg_no_pth.files = dict(pkg.files)
        pkg_no_pth.files["drill_pth"] = None
        pkg_no_pth.drills_pth = []
        pkg_no_pth.drills_npth.append(DrillHole(x_mm=99.0, y_mm=-99.0, diameter_mm=2.0, is_plated=False))
        f_no_pth = check_drill.run_check(
            truth,
            {
                "parsed_fab": pkg_no_pth,
                "fab_index": pkg_no_pth.to_index_dict(),
                "alignment": _make_bundle(truth, pkg)["alignment"],
                "thresholds": {"drill_mm": 0.05},
            },
        )
        self.assertEqual(sum(1 for f in f_no_pth if "Missing PTH" in f["actual"]), 1)
        self.assertTrue(any("Extra unexpected NPTH drill hit" in f["actual"] for f in f_no_pth))

        # 4. Missing drill_npth emits 1 file-level fatal without per-hole Missing NPTH spam
        pkg_no_npth = copy.deepcopy(pkg)
        pkg_no_npth.files = dict(pkg.files)
        pkg_no_npth.files["drill_npth"] = None
        pkg_no_npth.drills_npth = []
        f_no_npth = check_drill.run_check(
            truth,
            {
                "parsed_fab": pkg_no_npth,
                "fab_index": pkg_no_npth.to_index_dict(),
                "alignment": _make_bundle(truth, pkg)["alignment"],
                "thresholds": {"drill_mm": 0.05},
            },
        )
        self.assertEqual(sum(1 for f in f_no_npth if "Missing NPTH" in f["actual"]), 1)

        # 5. Non-plated via (is_plated=False) must route to truth_npth
        pkg_npth_via = copy.deepcopy(pkg_major)
        pkg_npth_via.drills_pth = []
        pkg_npth_via.drills_npth = [DrillHole(x_mm=5.0, y_mm=5.0, diameter_mm=0.8, is_plated=False)]
        npth_via_truth = {
            "vias": [
                {
                    "via_id": "v_npth",
                    "via_type": "through",
                    "layer_from": 1,
                    "layer_to": 2,
                    "net_name": None,
                    "x_mm": 5.0,
                    "y_mm": 5.0,
                    "outer_diameter_mm": 0.8,
                    "hole_diameter_mm": 0.8,
                    "is_plated": False,
                }
            ],
            "pads": [],
        }
        self.assertEqual(
            check_drill.run_check(
                npth_via_truth,
                {
                    "parsed_fab": pkg_npth_via,
                    "fab_index": pkg_npth_via.to_index_dict(),
                    "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0},
                    "thresholds": {"drill_mm": 0.05},
                },
            ),
            [],
        )

    def test_designed_paste_truth_and_custom_inner_layer_classification(self) -> None:
        from jlc_fab_verify.agent_report import classify_finding_root_cause
        from jlc_fab_verify.explain_zh import explain_finding_zh
        from jlc_fab_verify.fab_parser import _classify_fab_file, _load_layer_patterns
        from jlc_fab_verify.truth_extractor import extract_design_truth_with_aux

        # 1. Layer patterns config parity & custom inner copper layer classification
        cfg_root = (ROOT_DIR / "config" / "layer_patterns.yaml").read_bytes()
        cfg_bundled = (SRC_DIR / "jlc_fab_verify" / "_bundled" / "config" / "layer_patterns.yaml").read_bytes()
        self.assertEqual(cfg_root, cfg_bundled)

        patterns_cfg = _load_layer_patterns(None)
        self.assertEqual(
            _classify_fab_file("Gerber_Inner1_GND.G1", "G04 Layer: Inner1_GND*\n", patterns_cfg),
            "inner_copper",
        )
        self.assertEqual(
            _classify_fab_file("Gerber_Inner2_PWR.G2", "G04 Layer: Inner2_PWR*\n", patterns_cfg),
            "inner_copper",
        )
        self.assertEqual(
            _classify_fab_file("Gerber_GND.G1", "G04 Layer: GND*\n", patterns_cfg),
            "inner_copper",
        )
        self.assertEqual(
            _classify_fab_file("Gerber_MechanicalLayer1.GM1", "G04 Layer: MechanicalLayer1*\n", patterns_cfg),
            "other",
        )
        self.assertEqual(
            _classify_fab_file("Gerber_TopSilkscreenLayer.GTO", "G04 Layer: TopSilkscreenLayer*\n", patterns_cfg),
            "top_silkscreen",
        )

        # 2. Synthetic .eprj3 with LCSC-style custom paste FILL, positive expansion, and disabled paste
        mm_to_mil = 1.0 / 0.0254
        w_mil = round(0.50 * mm_to_mil, 4)
        h_mil = round(0.60 * mm_to_mil, 4)
        # Pad 1 at local (0, 0), world (10, 10): copper x in [9.75, 10.25], y in [9.70, 10.30]
        # Custom Layer 7 FILL extends +0.14 mm past right edge -> x in [-0.25, +0.39], y in [-0.30, +0.30]
        fx0_m = round(-0.25 * mm_to_mil, 4)
        fx1_m = round(0.39 * mm_to_mil, 4)
        fy0_m = round(-0.30 * mm_to_mil, 4)
        fy1_m = round(0.30 * mm_to_mil, 4)
        comp1_x_m = round(10.0 * mm_to_mil, 4)
        comp1_y_m = round(10.0 * mm_to_mil, 4)
        comp2_x_m = round(20.0 * mm_to_mil, 4)
        comp2_y_m = round(10.0 * mm_to_mil, 4)
        comp3_x_m = round(30.0 * mm_to_mil, 4)
        comp3_y_m = round(10.0 * mm_to_mil, 4)
        comp4_x_m = round(35.0 * mm_to_mil, 4)
        comp4_y_m = round(10.0 * mm_to_mil, 4)
        board_w_m = round(40.0 * mm_to_mil, 4)
        board_h_m = round(20.0 * mm_to_mil, 4)

        def _rec(head: dict, body: dict) -> str:
            return f"{json.dumps(head, separators=(',', ':'))}||{json.dumps(body, separators=(',', ':'))}|"

        lines = [
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "FOOTPRINT", "uuid": "fp_custom"}),
            _rec({"type": "META", "ticket": 2}, {"title": "R_CUSTOM_PASTE"}),
            _rec(
                {"type": "PAD", "id": "p1", "ticket": 3},
                {
                    "layerId": 1,
                    "num": "1",
                    "centerX": 0,
                    "centerY": 0,
                    "defaultPad": {"padType": "RECT", "width": w_mil, "height": h_mil},
                    "topPasteExpansion": -3937.008,
                },
            ),
            _rec(
                {"type": "FILL", "id": "f1", "ticket": 4},
                {
                    "layerId": 7,
                    "fillStyle": "SOLID",
                    "width": 0.2,
                    "path": [[fx0_m, fy0_m, "L", fx1_m, fy0_m, fx1_m, fy1_m, fx0_m, fy1_m, fx0_m, fy0_m]],
                },
            ),
            _rec({"type": "DOCHEAD", "ticket": 5}, {"docType": "FOOTPRINT", "uuid": "fp_exp"}),
            _rec({"type": "META", "ticket": 6}, {"title": "R_POS_EXP"}),
            _rec(
                {"type": "PAD", "id": "p1", "ticket": 7},
                {
                    "layerId": 1,
                    "num": "1",
                    "centerX": 0,
                    "centerY": 0,
                    "defaultPad": {"padType": "RECT", "width": w_mil, "height": h_mil},
                    "topPasteExpansion": 5.0,
                },
            ),
            _rec({"type": "DOCHEAD", "ticket": 8}, {"docType": "FOOTPRINT", "uuid": "fp_nopaste"}),
            _rec({"type": "META", "ticket": 9}, {"title": "TP_NO_PASTE"}),
            _rec(
                {"type": "PAD", "id": "p1", "ticket": 10},
                {
                    "layerId": 1,
                    "num": "1",
                    "centerX": 0,
                    "centerY": 0,
                    "defaultPad": {"padType": "RECT", "width": w_mil, "height": h_mil},
                    "topPasteExpansion": -3937.008,
                },
            ),
            _rec({"type": "DOCHEAD", "ticket": 11}, {"docType": "FOOTPRINT", "uuid": "fp_default_smd"}),
            _rec({"type": "META", "ticket": 12}, {"title": "R_DEFAULT_SMD"}),
            _rec(
                {"type": "PAD", "id": "p1", "ticket": 13},
                {
                    "layerId": 1,
                    "num": "1",
                    "centerX": 0,
                    "centerY": 0,
                    "defaultPad": {"padType": "RECT", "width": w_mil, "height": h_mil},
                },
            ),
            _rec({"type": "DOCHEAD", "ticket": 14}, {"docType": "PCB", "uuid": "pcb_paste"}),
            _rec({"type": "CANVAS", "id": "CANVAS", "ticket": 15}, {"originX": 0, "originY": 0}),
            _rec({"type": "LAYER", "id": "L1", "ticket": 16}, {"layerId": 1, "layerType": "TOP", "use": True}),
            _rec({"type": "LAYER", "id": "L2", "ticket": 17}, {"layerId": 2, "layerType": "BOTTOM", "use": True}),
            _rec(
                {"type": "RULE", "id": "rule_pasteMaskExpansion", "ticket": 18},
                {"ruleState": "DEFAULT", "ruleContext": {"unit": "mm", "padTopExpan": 0.0, "padBotExpan": 0.15 / 0.0254}},
            ),
            _rec(
                {"type": "POLY", "id": "ol1", "ticket": 19},
                {"layerId": 11, "path": [0, 0, "L", board_w_m, 0, board_w_m, board_h_m, 0, board_h_m, 0, 0]},
            ),
            _rec({"type": "COMPONENT", "id": "c1", "ticket": 20}, {"layerId": 1, "x": comp1_x_m, "y": comp1_y_m, "angle": 0}),
            _rec({"type": "ATTR", "id": "a1d", "ticket": 21}, {"parentId": "c1", "key": "Designator", "value": "R41"}),
            _rec({"type": "ATTR", "id": "a1f", "ticket": 22}, {"parentId": "c1", "key": "Footprint", "value": "fp_custom"}),
            _rec({"type": "COMPONENT", "id": "c2", "ticket": 23}, {"layerId": 1, "x": comp2_x_m, "y": comp2_y_m, "angle": 0}),
            _rec({"type": "ATTR", "id": "a2d", "ticket": 24}, {"parentId": "c2", "key": "Designator", "value": "R42"}),
            _rec({"type": "ATTR", "id": "a2f", "ticket": 25}, {"parentId": "c2", "key": "Footprint", "value": "fp_exp"}),
            _rec({"type": "COMPONENT", "id": "c3", "ticket": 26}, {"layerId": 1, "x": comp3_x_m, "y": comp3_y_m, "angle": 0}),
            _rec({"type": "ATTR", "id": "a3d", "ticket": 27}, {"parentId": "c3", "key": "Designator", "value": "TP1"}),
            _rec({"type": "ATTR", "id": "a3f", "ticket": 28}, {"parentId": "c3", "key": "Footprint", "value": "fp_nopaste"}),
            _rec({"type": "COMPONENT", "id": "c4", "ticket": 29}, {"layerId": 2, "x": comp4_x_m, "y": comp4_y_m, "angle": 0}),
            _rec({"type": "ATTR", "id": "a4d", "ticket": 30}, {"parentId": "c4", "key": "Designator", "value": "R43"}),
            _rec({"type": "ATTR", "id": "a4f", "ticket": 31}, {"parentId": "c4", "key": "Footprint", "value": "fp_default_smd"}),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            (proj / "pcb").mkdir(parents=True)
            (proj / "demo.eprj3").write_text(json.dumps({"name": "paste_test"}), encoding="utf-8")
            (proj / "pcb" / "PCB1.epcb2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            truth, aux = extract_design_truth_with_aux(proj)
            truth_file = Path(tmp) / "design_truth.json"
            truth_file.write_text(json.dumps(truth), encoding="utf-8")
            self.assertEqual(validate_contracts.validate_instance("design_truth", truth_file), [])

            pkg = load_fabrication_package(BOARD_B_PACKAGE)
            pkg_clean = copy.deepcopy(pkg)
            pkg_clean.files = dict(pkg.files)
            pkg_clean.files["top_paste"] = "Gerber_TopPasteMaskLayer.GTP"
            pkg_clean.files["bottom_paste"] = "Gerber_BottomPasteMaskLayer.GBP"
            # Bottom-mounted R43 inherits global bottom paste expansion (+0.15 mm) instead of top (0.0 mm)
            r43_pad_id = next(p["pad_id"] for p in truth["pads"] if p["designator"] == "R43")
            self.assertEqual(aux["paste_truth"]["pads_by_id"][r43_pad_id]["paste_expansion_mm"], 0.15)
            # Flash 1 matches custom FILL: x in [9.75, 10.39] -> center 10.07, w=0.64, h=0.60, area=0.384
            # Flash 2 matches +5mil (+0.127mm) expanded pad: w=0.754, h=0.854
            # Pad 3 (TP1) has intentionally NO flash
            # Flash bot matches R43 with global bottom expansion +0.15 mm: w=0.80, h=0.90, area=0.72
            f1_clean = GerberFlash(x_mm=10.07, y_mm=10.0, width_mm=0.64, height_mm=0.60, shape="rect", area_mm2=0.384)
            f2_clean = GerberFlash(x_mm=20.0, y_mm=10.0, width_mm=0.754, height_mm=0.854, shape="rect", area_mm2=0.754 * 0.854)
            f_bot_clean = GerberFlash(x_mm=35.0, y_mm=10.0, width_mm=0.80, height_mm=0.90, shape="rect", area_mm2=0.72)
            pkg_clean.flashes_by_layer = {
                "top_mask": [],
                "bottom_mask": [],
                "bottom_paste": [f_bot_clean],
                "top_paste": [f1_clean, f2_clean],
            }
            bundle_clean = {
                "parsed_fab": pkg_clean,
                "fab_index": pkg_clean.to_index_dict(),
                "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0},
                "thresholds": {"stencil_mm": 0.05},
                "designed_paste_truth": aux["paste_truth"],
            }
            self.assertEqual(check_stencil.run_check(truth, bundle_clean), [])

            # Shifted R41 flash (+0.15 mm past custom fill) still triggers STENCIL_OVERHANG error
            pkg_over = copy.deepcopy(pkg_clean)
            pkg_over.flashes_by_layer["top_paste"] = [replace(f1_clean, x_mm=f1_clean.x_mm + 0.15), f2_clean]
            bundle_over = dict(bundle_clean, parsed_fab=pkg_over, fab_index=pkg_over.to_index_dict())
            f_over = check_stencil.run_check(truth, bundle_over)
            self.assertTrue(any(f["severity"] == "error" and classify_finding_root_cause(f) == "STENCIL_OVERHANG" for f in f_over))

            # Deleted R41 flash still triggers MISSING_STENCIL_OPENING error
            pkg_miss = copy.deepcopy(pkg_clean)
            pkg_miss.flashes_by_layer["top_paste"] = [f2_clean]
            bundle_miss = dict(bundle_clean, parsed_fab=pkg_miss, fab_index=pkg_miss.to_index_dict())
            f_miss = check_stencil.run_check(truth, bundle_miss)
            self.assertTrue(any(f["severity"] == "error" and classify_finding_root_cause(f) == "MISSING_STENCIL_OPENING" and "R41" in f["designators"] for f in f_miss))

            # Shrunk R41 flash (~40% of custom fill area) still triggers STENCIL_AREA_RATIO warn
            pkg_shrunk = copy.deepcopy(pkg_clean)
            pkg_shrunk.flashes_by_layer["top_paste"] = [
                replace(f1_clean, width_mm=0.40, height_mm=0.384, area_mm2=0.384 * 0.40),
                f2_clean,
            ]
            bundle_shrunk = dict(bundle_clean, parsed_fab=pkg_shrunk, fab_index=pkg_shrunk.to_index_dict())
            f_shrunk = check_stencil.run_check(truth, bundle_shrunk)
            self.assertTrue(any(f["severity"] == "warn" and classify_finding_root_cause(f) == "STENCIL_AREA_RATIO" and "R41" in f["designators"] for f in f_shrunk))

            # Unexpected flash over paste-disabled TP1 triggers UNEXPECTED_STENCIL_OPENING error + Chinese explanation
            pkg_unexp = copy.deepcopy(pkg_clean)
            f_tp1 = GerberFlash(x_mm=30.0, y_mm=10.0, width_mm=0.50, height_mm=0.60, shape="rect", area_mm2=0.30)
            pkg_unexp.flashes_by_layer["top_paste"] = [f1_clean, f2_clean, f_tp1]
            bundle_unexp = dict(bundle_clean, parsed_fab=pkg_unexp, fab_index=pkg_unexp.to_index_dict())
            f_unexp = check_stencil.run_check(truth, bundle_unexp)
            tp1_findings = [f for f in f_unexp if "TP1" in f["designators"]]
            self.assertEqual(len(tp1_findings), 1)
            self.assertEqual(tp1_findings[0]["severity"], "error")
            rcc_unexp = classify_finding_root_cause(tp1_findings[0])
            self.assertEqual(rcc_unexp, "UNEXPECTED_STENCIL_OPENING")
            self.assertEqual(
                explain_finding_zh(tp1_findings[0], rcc_unexp)["zh_title"],
                "禁用钢网的焊盘意外开了钢网孔",
            )

            # Shifted R43 bottom_paste flash (+0.15 mm past bottom global expansion) triggers STENCIL_OVERHANG on bottom
            pkg_bot_over = copy.deepcopy(pkg_clean)
            pkg_bot_over.flashes_by_layer["bottom_paste"] = [replace(f_bot_clean, x_mm=f_bot_clean.x_mm + 0.15)]
            bundle_bot_over = dict(bundle_clean, parsed_fab=pkg_bot_over, fab_index=pkg_bot_over.to_index_dict())
            f_bot_over = check_stencil.run_check(truth, bundle_bot_over)
            self.assertTrue(
                any(
                    f["severity"] == "error"
                    and f["layer"] == "bottom"
                    and "R43" in f["designators"]
                    and classify_finding_root_cause(f) == "STENCIL_OVERHANG"
                    for f in f_bot_over
                )
            )

    def test_p0_p1_engine_accuracy_regressions(self) -> None:
        from jlc_fab_verify.checks import check_drill
        from jlc_fab_verify.fab_parser import (
            DrillHole,
            _classify_fab_file,
            _detect_gerber_image_polarity,
            _load_layer_patterns,
            parse_gerber_full,
        )
        from jlc_fab_verify.truth_extractor import (
            _extract_global_paste_expansion_mm,
            extract_design_truth_with_aux,
        )

        # 1. P0-2: RULE pasteMaskExpansion always uses mil even when unit=='mm', ignoring CUSTOM/disabled rules
        recs = {
            ("RULE", "pasteMaskExpansion_default"): {
                "ruleState": "DEFAULT",
                "enable": True,
                "ruleContext": {"unit": "mm", "padTopExpan": 0.0, "padBotExpan": 5.9055},
            },
            ("RULE", "pasteMaskExpansion_custom"): {
                "ruleState": "CUSTOM",
                "enable": True,
                "ruleContext": {"unit": "mm", "padTopExpan": 99.0, "padBotExpan": 99.0},
            },
            ("RULE", "pasteMaskExpansion_off"): {
                "ruleState": "DEFAULT",
                "enable": False,
                "ruleContext": {"unit": "mm", "padTopExpan": 50.0, "padBotExpan": 50.0},
            },
        }
        top_e, bot_e = _extract_global_paste_expansion_mm(recs)
        self.assertAlmostEqual(top_e, 0.0, places=3)
        self.assertAlmostEqual(bot_e, 0.15, places=3)

        # 2. P0-4: Non-target Gerber X2 %TF.FileFunction returns 'other' instead of hijacking filename rules
        patterns = _load_layer_patterns(None)
        self.assertEqual(
            _classify_fab_file("board.GM1", "%TF.FileFunction,Mechanical,1*%", patterns),
            "other",
        )
        self.assertEqual(
            _classify_fab_file("board.G1", "%TF.FileFunction,Other,Drawing*%", patterns),
            "other",
        )
        self.assertEqual(
            _classify_fab_file("board.GTL", "%TF.FileFunction,Legend,Top*%", patterns),
            "top_silkscreen",
        )

        # 3. P1-6: %TF.FilePolarity,Negative* not clobbered by subsequent %IPPOS*
        neg_gerber = "%TF.FilePolarity,Negative*%\n%IPPOS*%\nM02*\n"
        self.assertEqual(_detect_gerber_image_polarity(neg_gerber), "NEG")

        # 4. P1-5: Gerber %AM macro true area & centroid offset
        macro_gerber = (
            "%FSLAX45Y45*%\n%MOMM*%\n"
            "%AMROT45*21,1,1.0,1.0,0,0,45*%\n"
            "%AMOFFCTR*22,1,2.0,1.0,0.5,0.25,0*%\n"
            "%AMRR*21,1,1.6,1.6,0,0,0*1,1,0.4,-0.8,-0.8*1,0,0.2,0,0*%\n"
            "%ADD10ROT45*%\n%ADD11OFFCTR*%\n%ADD12RR*%\n"
            "D10*\nX1000000Y1000000D03*\n"
            "D11*\nX2000000Y2000000D03*\n"
            "D12*\nX3000000Y3000000D03*\nM02*\n"
        )
        _unit, _segs, flashes, _bbox, _ops = parse_gerber_full(macro_gerber, collect_draw_ops=True)
        self.assertEqual(len(flashes), 3)
        # 45-deg rotated 1x1 square has area 1.0 (NOT bbox sqrt(2)^2 = 2.0)
        self.assertAlmostEqual(flashes[0].area_mm2, 1.0, places=2)
        # Off-center Primitive 22: ll=(0.5, 0.25), w=2.0, h=1.0 -> center offset (+1.5, +0.75)
        self.assertAlmostEqual(flashes[1].x_mm, 21.5, places=3)
        self.assertAlmostEqual(flashes[1].y_mm, 20.75, places=3)
        self.assertAlmostEqual(flashes[1].area_mm2, 2.0, places=2)
        # Multi-primitive macro area is smaller than full bbox area (2.0 * 2.0 = 4.0)
        self.assertIsNotNone(flashes[2].area_mm2)
        self.assertLess(flashes[2].area_mm2, 3.0)
        self.assertGreater(flashes[2].area_mm2, 2.0)

        # 5. P1-7 / P1-8a / P1-8b / P1-8c / P1-9: synthetic .epcb2 check
        def _rec(head: dict, body: dict | list) -> str:
            return f"{json.dumps(head, separators=(',', ':'))}||{json.dumps(body, separators=(',', ':'))}|"

        bw, bh = 1000.0, 1000.0
        lines = [
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "DEVICE", "uuid": "dev_r"}),
            _rec({"type": "META", "ticket": 2}, {"attributes": {"Add into BOM": "Yes", "Supplier Part": "C11111"}}),
            _rec({"type": "DOCHEAD", "ticket": 3}, {"docType": "FOOTPRINT", "uuid": "fp_mix"}),
            _rec({"type": "META", "ticket": 4}, {"title": "FP_MIX"}),
            _rec(
                {"type": "PAD", "id": "p_copper", "ticket": 5},
                {"layerId": 1, "num": "1", "centerX": 0, "centerY": 0, "defaultPad": {"padType": "RECT", "width": 40, "height": 40}, "topPasteExpansion": -3937.008},
            ),
            _rec(
                {"type": "PAD", "id": "p_silk", "ticket": 6},
                {"layerId": 3, "num": "S", "centerX": 100, "centerY": 0, "defaultPad": {"padType": "RECT", "width": 20, "height": 20}},
            ),
            _rec({"type": "DOCHEAD", "ticket": 7}, {"docType": "FOOTPRINT", "uuid": "fp_slot"}),
            _rec({"type": "META", "ticket": 8}, {"title": "FP_SLOT"}),
            _rec(
                {"type": "PAD", "id": "p_sq_slot", "ticket": 9},
                {
                    "layerId": 12,
                    "num": "1",
                    "centerX": 0,
                    "centerY": 0,
                    "relativeAngle": 90,
                    "defaultPad": {"padType": "RECT", "width": 120, "height": 120},
                    "hole": {"holeType": "SLOT", "width": 80, "height": 40},
                    "plated": True,
                },
            ),
            _rec({"type": "DOCHEAD", "ticket": 10}, {"docType": "PCB", "uuid": "pcb_p0p1"}),
            _rec({"type": "CANVAS", "id": "CANVAS", "ticket": 11}, {"originX": 0, "originY": 0}),
            _rec({"type": "LAYER", "id": "L1", "ticket": 12}, {"layerId": 1, "layerType": "TOP", "use": True}),
            _rec({"type": "LAYER", "id": "L2", "ticket": 13}, {"layerId": 2, "layerType": "BOTTOM", "use": True}),
            # Open 2-segment POLY outline stitched into closed rectangle
            _rec({"type": "POLY", "id": "ol_a", "ticket": 14}, {"layerId": 11, "path": [0, 0, "L", bw, 0, bw, bh]}),
            _rec({"type": "POLY", "id": "ol_b", "ticket": 15}, {"layerId": 11, "path": [bw, bh, "L", 0, bh, 0, 0]}),
            # Component overriding DEVICE Add into BOM=No and Supplier Part
            _rec({"type": "COMPONENT", "id": "c_ovr", "ticket": 16}, {"layerId": 1, "x": 300, "y": 300, "angle": 0}),
            _rec({"type": "ATTR", "id": "a1", "ticket": 17}, {"parentId": "c_ovr", "key": "Designator", "value": "R9"}),
            _rec({"type": "ATTR", "id": "a2", "ticket": 18}, {"parentId": "c_ovr", "key": "Footprint", "value": "fp_mix"}),
            _rec({"type": "ATTR", "id": "a3", "ticket": 19}, {"parentId": "c_ovr", "key": "Device", "value": "dev_r"}),
            _rec({"type": "ATTR", "id": "a4", "ticket": 20}, {"parentId": "c_ovr", "key": "Add into BOM", "value": "No"}),
            _rec({"type": "ATTR", "id": "a5", "ticket": 21}, {"parentId": "c_ovr", "key": "Supplier Part", "value": "C99999"}),
            # Active component with paste-disabled pad only (tests MISSING_STENCIL_LAYER suppression)
            _rec({"type": "COMPONENT", "id": "c_np", "ticket": 22}, {"layerId": 1, "x": 500, "y": 500, "angle": 0}),
            _rec({"type": "ATTR", "id": "b1", "ticket": 23}, {"parentId": "c_np", "key": "Designator", "value": "TP2"}),
            _rec({"type": "ATTR", "id": "b2", "ticket": 24}, {"parentId": "c_np", "key": "Footprint", "value": "fp_mix"}),
            # Slot component with square pad and relativeAngle=90 (world axis 90 deg)
            _rec({"type": "COMPONENT", "id": "c_sl", "ticket": 25}, {"layerId": 1, "x": 700, "y": 700, "angle": 0}),
            _rec({"type": "ATTR", "id": "s1", "ticket": 26}, {"parentId": "c_sl", "key": "Designator", "value": "J1"}),
            _rec({"type": "ATTR", "id": "s2", "ticket": 27}, {"parentId": "c_sl", "key": "Footprint", "value": "fp_slot"}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            (proj / "pcb").mkdir(parents=True)
            (proj / "demo.eprj3").write_text(json.dumps({"name": "p0p1"}), encoding="utf-8")
            (proj / "pcb" / "PCB1.epcb2").write_text("\n".join(lines) + "\n", encoding="utf-8")
            truth, aux = extract_design_truth_with_aux(proj)
            comp_r9 = next(c for c in truth["components"] if c["designator"] == "R9")
            self.assertEqual(comp_r9["lcsc_code"], "C99999")
            self.assertEqual(comp_r9["bom_status"], "dnp")
            # Silkscreen PAD ignored
            r9_pads = [p for p in truth["pads"] if p["designator"] == "R9"]
            self.assertEqual(len(r9_pads), 1)
            # Drill slot axis tracked in aux_data (schema untouched)
            j1_pad = next(p for p in truth["pads"] if p["designator"] == "J1")
            self.assertAlmostEqual(aux["drill_truth"]["slot_axis_deg_by_pad_id"][j1_pad["pad_id"]], 90.0, places=3)

            # check_stencil skips MISSING_STENCIL_LAYER when all top SMD pads disable paste
            pkg = load_fabrication_package(BOARD_B_PACKAGE)
            pkg_no_tp = copy.deepcopy(pkg)
            pkg_no_tp.files = dict(pkg.files)
            pkg_no_tp.files["top_paste"] = None
            pkg_no_tp.flashes_by_layer = dict(pkg.flashes_by_layer)
            pkg_no_tp.flashes_by_layer["top_paste"] = []
            st_findings = check_stencil.run_check(
                truth,
                {
                    "parsed_fab": pkg_no_tp,
                    "fab_index": pkg_no_tp.to_index_dict(),
                    "alignment": {"dx_mm": 0.0, "dy_mm": 0.0},
                    "thresholds": {"stencil_mm": 0.05},
                    "designed_paste_truth": aux["paste_truth"],
                },
            )
            self.assertEqual(st_findings, [])

            # check_drill uses aux slot_axis_deg_by_pad_id (90 deg passes; 0 deg fails)
            pkg_slot_ok = copy.deepcopy(pkg)
            pkg_slot_ok.drills_pth = [
                DrillHole(
                    x_mm=j1_pad["x_mm"],
                    y_mm=j1_pad["y_mm"],
                    diameter_mm=j1_pad["hole_diameter_mm"],
                    is_plated=True,
                    is_slot=True,
                    slot_length_mm=j1_pad["slot_length_mm"],
                    start_mm=(j1_pad["x_mm"], j1_pad["y_mm"] - 1.0),
                    end_mm=(j1_pad["x_mm"], j1_pad["y_mm"] + 1.0),
                )
            ]
            pkg_slot_ok.drills_npth = []
            d_ok = check_drill.run_check(
                truth,
                {
                    "parsed_fab": pkg_slot_ok,
                    "fab_index": pkg_slot_ok.to_index_dict(),
                    "alignment": {"dx_mm": 0.0, "dy_mm": 0.0},
                    "thresholds": {"drill_mm": 0.05},
                    "drill_truth": aux["drill_truth"],
                },
            )
            self.assertEqual(d_ok, [])

            pkg_slot_bad = copy.deepcopy(pkg_slot_ok)
            pkg_slot_bad.drills_pth = [
                DrillHole(
                    x_mm=j1_pad["x_mm"],
                    y_mm=j1_pad["y_mm"],
                    diameter_mm=j1_pad["hole_diameter_mm"],
                    is_plated=True,
                    is_slot=True,
                    slot_length_mm=j1_pad["slot_length_mm"],
                    start_mm=(j1_pad["x_mm"] - 1.0, j1_pad["y_mm"]),
                    end_mm=(j1_pad["x_mm"] + 1.0, j1_pad["y_mm"]),
                )
            ]
            d_bad = check_drill.run_check(
                truth,
                {
                    "parsed_fab": pkg_slot_bad,
                    "fab_index": pkg_slot_bad.to_index_dict(),
                    "alignment": {"dx_mm": 0.0, "dy_mm": 0.0},
                    "thresholds": {"drill_mm": 0.05},
                    "drill_truth": aux["drill_truth"],
                },
            )
            self.assertTrue(any("misoriented" in f["actual"] for f in d_bad))


if __name__ == "__main__":
    unittest.main()

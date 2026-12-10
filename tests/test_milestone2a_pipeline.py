"""Integration and adversarial tests for Milestone 2A (truth_extractor, fab_parser, aligner)."""

from __future__ import annotations

import copy
import json
import math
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
from jlc_fab_verify.aligner import align_package_to_truth, transform_point
from jlc_fab_verify.fab_parser import (
    _parse_bom_file,
    load_fabrication_package,
    parse_excellon_drills,
    parse_gerber_geometry,
)
from jlc_fab_verify.safety import compute_path_sha256
from jlc_fab_verify.truth_extractor import extract_design_truth

BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
BOARD_B_PROJECT = BOARD_B_DIR / "project"
BOARD_B_PACKAGE = BOARD_B_DIR / "fab_clean.zip"


def _transform_fab_package(pkg, *, dx: float = 0.0, dy: float = 0.0, angle_deg: float = 0.0, scale: float = 1.0):
    """Clone a ParsedFabPackage and apply affine perturbation to all coordinates."""
    cloned = copy.deepcopy(pkg)
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)

    def _xf(x: float, y: float) -> tuple[float, float]:
        sx, sy = x * scale, y * scale
        return (sx * ca - sy * sa + dx, sx * sa + sy * ca + dy)

    cloned.outline_points = [_xf(x, y) for x, y in pkg.outline_points]
    if cloned.outline_points:
        xs = [p[0] for p in cloned.outline_points]
        ys = [p[1] for p in cloned.outline_points]
        cloned.outline_bbox_mm = (min(xs), min(ys), max(xs), max(ys))
    cloned.drills_pth = [
        replace(h, x_mm=_xf(h.x_mm, h.y_mm)[0], y_mm=_xf(h.x_mm, h.y_mm)[1])
        for h in pkg.drills_pth
    ]
    cloned.drills_npth = [
        replace(h, x_mm=_xf(h.x_mm, h.y_mm)[0], y_mm=_xf(h.x_mm, h.y_mm)[1])
        for h in pkg.drills_npth
    ]
    for layer, flashes in pkg.flashes_by_layer.items():
        cloned.flashes_by_layer[layer] = [
            replace(f, x_mm=_xf(f.x_mm, f.y_mm)[0], y_mm=_xf(f.x_mm, f.y_mm)[1])
            for f in flashes
        ]
    return cloned


class TestMilestone2ABoardB(unittest.TestCase):
    def test_board_b_truth_extraction_and_contract(self) -> None:
        sha_before = compute_path_sha256(BOARD_B_PROJECT)
        truth = extract_design_truth(BOARD_B_PROJECT)
        sha_after = compute_path_sha256(BOARD_B_PROJECT)
        self.assertEqual(sha_before, sha_after)

        with tempfile.TemporaryDirectory() as tmp:
            out_json = Path(tmp) / "design_truth.json"
            out_json.write_text(json.dumps(truth), encoding="utf-8")
            errs = validate_contracts.validate_instance("design_truth", out_json)
            self.assertEqual(errs, [])

        self.assertEqual(truth["meta"]["layer_count"], 4)
        self.assertEqual(len(truth["components"]), 294)
        self.assertEqual(len(truth["vias"]), 380)
        self.assertEqual(len(truth["pads"]), 721)

        xs = [p[0] for p in truth["board_outline_mm"]]
        ys = [p[1] for p in truth["board_outline_mm"]]
        self.assertAlmostEqual(max(xs) - min(xs), 96.52, places=3)
        self.assertAlmostEqual(max(ys) - min(ys), 49.53, places=3)

        lines = [s for s in truth["outline_segments"] if s["type"] == "line"]
        arcs = [s for s in truth["outline_segments"] if s["type"] == "arc"]
        self.assertEqual(len(lines), 4)
        self.assertEqual(len(arcs), 4)
        for arc in arcs:
            self.assertAlmostEqual(arc["radius_mm"], 3.302, places=3)

        net_names = {n["net_name"] for n in truth["nets"]}
        self.assertTrue({"GND", "5V", "3V3"}.issubset(net_names))

    def test_board_b_fab_parser_and_pure_python_gerber_fallback(self) -> None:
        sha_before = compute_path_sha256(BOARD_B_PACKAGE)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)
        sha_after = compute_path_sha256(BOARD_B_PACKAGE)
        self.assertEqual(sha_before, sha_after)

        self.assertIsNotNone(pkg.files["top_copper"])
        self.assertIsNotNone(pkg.files["bottom_copper"])
        self.assertEqual(len(pkg.files["inner_coppers"]), 2)
        self.assertIsNotNone(pkg.files["top_mask"])
        self.assertIsNotNone(pkg.files["bottom_mask"])
        self.assertIsNotNone(pkg.files["top_paste"])
        self.assertIsNotNone(pkg.files["outline"])
        self.assertIsNotNone(pkg.files["drill_pth"])
        self.assertIsNotNone(pkg.files["drill_npth"])
        self.assertIsNotNone(pkg.files["bom_file"])
        self.assertIsNotNone(pkg.files["cpl_file"])

        # Confirm PCB下单必读.txt was excluded from drill/gerber roles
        other_files = pkg.classified_files.get("other", [])
        self.assertTrue(any("PCB下单必读.txt" in f for f in other_files))

        self.assertEqual(len(pkg.drills_pth), 388)
        self.assertEqual(sum(1 for d in pkg.drills_pth if d.is_slot), 4)
        self.assertEqual(pkg.pth_via_deduped_count, 380)
        self.assertEqual(len(pkg.drills_npth), 2)
        self.assertEqual(len(pkg.bom_rows), 294)
        self.assertEqual(len(pkg.cpl_rows), 294)
        self.assertEqual(len(pkg.flashes_by_layer["top_mask"]), 719)
        self.assertEqual(len(pkg.flashes_by_layer["top_paste"]), 711)
        top_paste_regions = [f for f in pkg.flashes_by_layer["top_paste"] if f.shape == "region"]
        self.assertEqual(len(top_paste_regions), 24)
        self.assertTrue(all((f.area_mm2 or 0.0) > 0.0 for f in top_paste_regions))

        # Explicitly verify pure-Python Gerber parser (no gerbonara path) for core CI parity
        with zipfile.ZipFile(BOARD_B_PACKAGE, "r") as zf:
            nested_bytes = zf.read("Gerber_PCB1_2026-12-09.zip")
        with tempfile.TemporaryDirectory() as tmp:
            nested_zip = Path(tmp) / "nested.zip"
            nested_zip.write_bytes(nested_bytes)
            with zipfile.ZipFile(nested_zip, "r") as nz:
                gko_text = nz.read("Gerber_BoardOutlineLayer.GKO").decode("utf-8")
                gts_text = nz.read("Gerber_TopSolderMaskLayer.GTS").decode("utf-8")
                gtp_text = nz.read("Gerber_TopPasteMaskLayer.GTP").decode("utf-8")

        unit_gko, gko_segs, _, gko_bbox = parse_gerber_geometry(gko_text, use_gerbonara_path=None)
        self.assertEqual(unit_gko, "mm")
        self.assertEqual(len(gko_segs), 8)
        self.assertIsNotNone(gko_bbox)
        self.assertAlmostEqual(gko_bbox[2] - gko_bbox[0], 96.52, places=3)
        self.assertAlmostEqual(gko_bbox[3] - gko_bbox[1], 49.53, places=3)

        unit_gts, _, gts_flashes, _ = parse_gerber_geometry(gts_text, use_gerbonara_path=None)
        self.assertEqual(unit_gts, "mm")
        self.assertEqual(len(gts_flashes), 719)
        self.assertEqual(sum(1 for f in gts_flashes if f.width_mm <= 0.0 or f.height_mm <= 0.0), 0)
        for f_pure, f_pkg in zip(gts_flashes, pkg.flashes_by_layer["top_mask"]):
            self.assertAlmostEqual(f_pure.width_mm, f_pkg.width_mm, places=3)
            self.assertAlmostEqual(f_pure.height_mm, f_pkg.height_mm, places=3)

        unit_gtp, _, gtp_flashes, _ = parse_gerber_geometry(gtp_text, use_gerbonara_path=None)
        self.assertEqual(unit_gtp, "mm")
        self.assertEqual(len(gtp_flashes), 711)
        gtp_regions = [f for f in gtp_flashes if f.shape == "region"]
        self.assertEqual(len(gtp_regions), 24)
        self.assertTrue(all((f.area_mm2 or 0.0) > 0.0 for f in gtp_regions))

    def test_board_b_rigid_alignment_and_dict_parity(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        aligned_from_obj = align_package_to_truth(truth, pkg)
        aligned_from_dict = align_package_to_truth(truth, pkg.to_index_dict())
        self.assertEqual(aligned_from_obj, aligned_from_dict)

        with tempfile.TemporaryDirectory() as tmp:
            idx_json = Path(tmp) / "fab_package_index.json"
            idx_json.write_text(json.dumps(aligned_from_obj), encoding="utf-8")
            errs = validate_contracts.validate_instance("fab_package_index", idx_json)
            self.assertEqual(errs, [])

        align = aligned_from_obj["alignment"]
        self.assertTrue(align["passed"])
        self.assertEqual(align["unit_detected"], "mm")
        self.assertLessEqual(abs(align["scale_factor"] - 1.0), 0.0005)
        self.assertLessEqual(align["max_residual_mm"], 0.01)
        self.assertEqual(align["threshold_used"]["drill_mm"], 0.05)


class TestMilestone2AAdversarial(unittest.TestCase):
    def test_rigid_translation_and_small_rotation_recovery(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        # Pure translation (+12.5, -7.3 mm)
        shifted = _transform_fab_package(pkg, dx=12.5, dy=-7.3)
        idx_shifted = align_package_to_truth(truth, shifted)
        a_shift = idx_shifted["alignment"]
        self.assertTrue(a_shift["passed"])
        self.assertAlmostEqual(a_shift["dx_mm"], -12.5, places=3)
        self.assertAlmostEqual(a_shift["dy_mm"], 7.3, places=3)
        self.assertLessEqual(a_shift["max_residual_mm"], 0.005)
        px, py = transform_point(pkg.drills_pth[0].x_mm + 12.5, pkg.drills_pth[0].y_mm - 7.3, a_shift)
        self.assertAlmostEqual(px, pkg.drills_pth[0].x_mm, places=3)
        self.assertAlmostEqual(py, pkg.drills_pth[0].y_mm, places=3)

        # Small rigid rotation (+1.5 deg CCW)
        rotated = _transform_fab_package(pkg, angle_deg=1.5)
        idx_rot = align_package_to_truth(truth, rotated)
        a_rot = idx_rot["alignment"]
        self.assertTrue(a_rot["passed"])
        self.assertAlmostEqual(a_rot["rotation_deg"], -1.5, places=3)
        self.assertLessEqual(a_rot["max_residual_mm"], 0.005)

    def test_scale_cheat_rejected_and_schema_valid(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        scaled = _transform_fab_package(pkg, scale=1.01)
        idx_scaled = align_package_to_truth(truth, scaled)
        align = idx_scaled["alignment"]
        self.assertFalse(align["passed"])
        self.assertGreater(abs(align["scale_factor"] - 1.0), 0.001)

        with tempfile.TemporaryDirectory() as tmp:
            idx_json = Path(tmp) / "fab_package_index_scaled.json"
            idx_json.write_text(json.dumps(idx_scaled), encoding="utf-8")
            errs = validate_contracts.validate_instance("fab_package_index", idx_json)
            self.assertEqual(errs, [])

    def test_excellon_tz_lz_file_format_and_csv_preamble_and_gerber_polarity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            drl_tz = tmp_dir / "tz.drl"
            drl_tz.write_text(
                "\n".join(
                    [
                        "M48",
                        ";FILE_FORMAT=3:3",
                        "METRIC,TZ",
                        "T01F00S00C0.300",
                        "%",
                        "T01",
                        "X12500Y-5000",
                        "M30",
                    ]
                ),
                encoding="utf-8",
            )
            unit_tz, holes_tz = parse_excellon_drills(drl_tz, is_plated=True, source_name="tz.drl")
            self.assertEqual(unit_tz, "mm")
            self.assertEqual(len(holes_tz), 1)
            self.assertAlmostEqual(holes_tz[0].diameter_mm, 0.3, places=4)
            self.assertAlmostEqual(holes_tz[0].x_mm, 12.5, places=4)
            self.assertAlmostEqual(holes_tz[0].y_mm, -5.0, places=4)

            drl_lz = tmp_dir / "lz.drl"
            drl_lz.write_text(
                "\n".join(
                    [
                        "M48",
                        ";FILE_FORMAT=3:3",
                        "METRIC,LZ",
                        "T01C0.300",
                        "%",
                        "T01",
                        "X0125Y-005",
                        "M30",
                    ]
                ),
                encoding="utf-8",
            )
            unit_lz, holes_lz = parse_excellon_drills(drl_lz, is_plated=True, source_name="lz.drl")
            self.assertEqual(unit_lz, "mm")
            self.assertEqual(len(holes_lz), 1)
            self.assertAlmostEqual(holes_lz[0].x_mm, 12.5, places=4)
            self.assertAlmostEqual(holes_lz[0].y_mm, -5.0, places=4)

            bom_csv = tmp_dir / "BOM_preamble.csv"
            bom_csv.write_text(
                "\n".join(
                    [
                        "Project: TestBoard",
                        "Exported: 2026-12-10",
                        "",
                        "Comment,Designator,Footprint,Quantity,Supplier Part",
                        '"10k","R1, R2","R0603",2,"C21190"',
                    ]
                ),
                encoding="utf-8",
            )
            bom_rows = _parse_bom_file(bom_csv)
            self.assertEqual([r.designator for r in bom_rows], ["R1", "R2"])
            self.assertTrue(all(r.lcsc_code == "C21190" for r in bom_rows))

        inch_gerber = "\n".join(
            [
                "%FSLAX24Y24*%",
                "%MOIN*%",
                "%AMRoundRect*1,1,$1,$2,$3*1,1,$1,$4,$5*1,1,$1,0-$2,0-$3*1,1,$1,0-$4,0-$5*4,1,4,$2,$3,$4,$5,0-$2,0-$3,0-$4,0-$5,$2,$3,0*%",
                "%ADD10RoundRect,0.01X-0.02X0.03X0.02X0.03*%",
                "D10*",
                "%LPD*%X0100Y0100D03*",
                "%LPC*%X0200Y0200D03*",
                "%LPD*%X0300Y0300D02*",
                "D03*",
                "M02*",
            ]
        )
        unit, _, flashes, _ = parse_gerber_geometry(inch_gerber, use_gerbonara_path=None)
        self.assertEqual(unit, "inch")
        self.assertEqual(len(flashes), 2)
        self.assertAlmostEqual(flashes[0].x_mm, 0.254, places=3)
        self.assertAlmostEqual(flashes[0].width_mm, 1.27, places=3)
        self.assertAlmostEqual(flashes[0].height_mm, 1.778, places=3)
        self.assertAlmostEqual(flashes[1].x_mm, 0.762, places=3)

    def test_aligner_defect_resilience_vs_uniform_outline_scale(self) -> None:
        truth = extract_design_truth(BOARD_B_PROJECT)
        pkg = load_fabrication_package(BOARD_B_PACKAGE)

        # 1. Single shifted drill defect must NOT fail alignment or inflate drill_mm threshold
        pkg_1drill = copy.deepcopy(pkg)
        h0 = pkg_1drill.drills_pth[0]
        pkg_1drill.drills_pth[0] = replace(h0, x_mm=h0.x_mm + 0.20)
        a_1drill = align_package_to_truth(truth, pkg_1drill)["alignment"]
        self.assertTrue(a_1drill["passed"])
        self.assertLessEqual(a_1drill["max_residual_mm"], 0.01)
        self.assertEqual(a_1drill["threshold_used"]["drill_mm"], 0.05)

        # 2. Shrinking only one outline edge must NOT trip global scale rejection
        pkg_trim = copy.deepcopy(pkg)
        max_x_ol = max(pt[0] for pt in pkg_trim.outline_points)
        pkg_trim.outline_points = [
            (x - 0.5 if abs(x - max_x_ol) < 1.0 else x, y) for x, y in pkg_trim.outline_points
        ]
        a_trim = align_package_to_truth(truth, pkg_trim)["alignment"]
        self.assertTrue(a_trim["passed"])
        self.assertLessEqual(abs(a_trim["scale_factor"] - 1.0), 0.001)

        # 3. Uniformly scaling ONLY the outline by 1.01x while drills stay 1:1 MUST fail alignment
        pkg_ol_scaled = copy.deepcopy(pkg)
        pkg_ol_scaled.outline_points = [(x * 1.01, y * 1.01) for x, y in pkg.outline_points]
        xs = [p[0] for p in pkg_ol_scaled.outline_points]
        ys = [p[1] for p in pkg_ol_scaled.outline_points]
        pkg_ol_scaled.outline_bbox_mm = (min(xs), min(ys), max(xs), max(ys))
        a_ol_scaled = align_package_to_truth(truth, pkg_ol_scaled)["alignment"]
        self.assertFalse(a_ol_scaled["passed"])
        self.assertGreater(abs(a_ol_scaled["scale_factor"] - 1.0), 0.001)

        # 4. Systematic drill noise (+/-0.08mm) MUST fail max_residual_mm > 0.05
        pkg_noisy = copy.deepcopy(pkg)
        pkg_noisy.drills_pth = [
            replace(
                h,
                x_mm=h.x_mm + (0.08 if idx % 2 == 0 else -0.08),
                y_mm=h.y_mm + (0.08 if idx % 3 == 0 else -0.08),
            )
            for idx, h in enumerate(pkg.drills_pth)
        ]
        a_noisy = align_package_to_truth(truth, pkg_noisy)["alignment"]
        self.assertFalse(a_noisy["passed"])
        self.assertGreater(a_noisy["max_residual_mm"], 0.05)

    def test_synthetic_evar_dnp_and_bottom_side_mirroring(self) -> None:
        records = [
            (
                {"type": "DOCHEAD", "ticket": 1},
                {"docType": "PCB", "uuid": "pcb1", "editVersion": "4.1.126"},
            ),
            ({"type": "CANVAS", "ticket": 2, "id": "CANVAS"}, {"originX": 0, "originY": 0, "unit": "mil"}),
            ({"type": "LAYER", "ticket": 3, "id": '["LAYER",1]'}, {"layerId": 1, "layerType": "TOP", "use": True}),
            ({"type": "LAYER", "ticket": 4, "id": '["LAYER",2]'}, {"layerId": 2, "layerType": "BOTTOM", "use": True}),
            (
                {"type": "POLY", "ticket": 5, "id": "outline1"},
                {"layerId": 11, "width": 10, "path": ["R", 0, 0, 1000, 1000, 0, 0]},
            ),
            (
                {"type": "COMPONENT", "ticket": 6, "id": "cmp1"},
                {"layerId": 2, "x": 500, "y": -500, "angle": 90, "attrs": {}},
            ),
            ({"type": "ATTR", "ticket": 7, "id": "a1"}, {"parentId": "cmp1", "key": "Designator", "value": "R9"}),
            ({"type": "ATTR", "ticket": 8, "id": "a2"}, {"parentId": "cmp1", "key": "Footprint", "value": "fp1"}),
            ({"type": "ATTR", "ticket": 9, "id": "a3"}, {"parentId": "cmp1", "key": "Device", "value": "dev1"}),
            (
                {"type": "PAD_NET", "ticket": 10, "id": '["PAD_NET","cmp1","1","e1"]'},
                {"padNet": "GND"},
            ),
            (
                {"type": "PAD", "ticket": 100, "id": "pcb_npth_1"},
                {
                    "layerId": 12,
                    "num": "M1",
                    "centerX": 100.0,
                    "centerY": -100.0,
                    "padAngle": 0,
                    "hole": {"holeType": "ROUND", "width": 100.0, "height": 100.0},
                    "defaultPad": {"padType": "ROUND", "width": 0.0, "height": 0.0, "radius": 0},
                    "padOffsetX": 0.0,
                    "padOffsetY": 0.0,
                    "plated": False,
                },
            ),
            (
                {"type": "DOCHEAD", "ticket": 11},
                {"docType": "FOOTPRINT", "uuid": "fp1", "editVersion": "4.1.126"},
            ),
            ({"type": "META", "ticket": 12, "id": "META"}, {"title": "R0603"}),
            (
                {"type": "PAD", "ticket": 13, "id": "e1"},
                {
                    "layerId": 1,
                    "num": "1",
                    "centerX": 100.0,
                    "centerY": 0.0,
                    "padAngle": 30,
                    "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                    "defaultPad": {"padType": "RECT", "width": 40.0, "height": 30.0, "radius": 0},
                    "padOffsetX": 0.0,
                    "padOffsetY": 0.0,
                    "plated": True,
                },
            ),
            (
                {"type": "DOCHEAD", "ticket": 14},
                {"docType": "DEVICE", "uuid": "dev1", "editVersion": "4.1.126"},
            ),
            (
                {"type": "META", "ticket": 15, "id": "META"},
                {"title": "RES_10K", "attributes": {"Supplier Part": "C21190", "Add into BOM": "yes"}},
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "synth_proj"
            (proj / "pcb").mkdir(parents=True)
            (proj / "synth.eprj3").write_text(
                json.dumps({"name": "synth-2layer", "profile": {"pcbs": {"p1": {"title": "PCB1"}}}}),
                encoding="utf-8",
            )
            epcb_lines = [f"{json.dumps(h)}||{json.dumps(b)}|" for h, b in records]
            (proj / "pcb" / "PCB1.epcb2").write_text("\n".join(epcb_lines), encoding="utf-8")
            (proj / "variants.evar").write_text(
                json.dumps({"variants": {"dnp_v1": {"dnp": ["R9"]}}}),
                encoding="utf-8",
            )

            truth = extract_design_truth(proj, variant="dnp_v1")
            out_json = Path(tmp) / "truth.json"
            out_json.write_text(json.dumps(truth), encoding="utf-8")
            self.assertEqual(validate_contracts.validate_instance("design_truth", out_json), [])

            self.assertEqual(truth["meta"]["layer_count"], 2)
            self.assertEqual(len(truth["components"]), 1)
            comp = truth["components"][0]
            self.assertEqual(comp["designator"], "R9")
            self.assertEqual(comp["side"], "bottom")
            self.assertEqual(comp["bom_status"], "dnp")

            self.assertEqual(len(truth["pads"]), 2)
            pad = next(p for p in truth["pads"] if p["designator"] == "R9")
            self.assertEqual(pad["layer"], "bottom")
            self.assertEqual(pad["net_name"], "GND")
            self.assertAlmostEqual(pad["rotation_deg"], 60.0, places=4)
            # Bottom-side local X (+100 mil) mirrored to -100 mil, rotated 90 deg CCW -> (500, -500 - 100) mil
            self.assertAlmostEqual(pad["x_mm"], 500.0 * 0.0254, places=5)
            self.assertAlmostEqual(pad["y_mm"], -600.0 * 0.0254, places=5)

            npth_pad = next(p for p in truth["pads"] if p["pad_id"] == "pad_pcb_pcb_npth_1")
            self.assertFalse(npth_pad["is_plated"])
            self.assertAlmostEqual(npth_pad["hole_diameter_mm"], 2.54, places=4)
            self.assertAlmostEqual(npth_pad["width_mm"], 2.54, places=4)
            self.assertAlmostEqual(npth_pad["height_mm"], 2.54, places=4)


if __name__ == "__main__":
    unittest.main()

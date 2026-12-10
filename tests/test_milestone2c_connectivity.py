"""Milestone 2C tests: 2L/4L 1-bit no-AA raster connectivity engine."""

from __future__ import annotations

import copy
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify import visualizer
from jlc_fab_verify.aligner import align_package_to_truth, compute_rigid_alignment
from jlc_fab_verify.checks import check_connectivity
from jlc_fab_verify.fab_parser import (
    DrillHole,
    GerberDrawOp,
    ParsedFabPackage,
    load_fabrication_package,
    parse_gerber_full,
)
from jlc_fab_verify.truth_extractor import extract_design_truth

BOARD_B_PROJECT = REPO_ROOT / "examples" / "board_b_4layer" / "project"
BOARD_B_FAB_ZIP = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"


def _inv_transform_pt(x_t: float, y_t: float, dx: float, dy: float, rot_deg: float) -> tuple[float, float]:
    rad = math.radians(-rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    ux, uy = x_t - dx, y_t - dy
    return (round(ux * ca - uy * sa, 6), round(ux * sa + uy * ca, 6))


def _inv_transform_ops(
    ops: list[GerberDrawOp],
    dx: float,
    dy: float,
    rot_deg: float,
) -> list[GerberDrawOp]:
    out: list[GerberDrawOp] = []
    for op in ops:
        if op.kind == "flash":
            fx, fy = _inv_transform_pt(op.x0_mm, op.y0_mm, dx, dy, rot_deg)
            out.append(
                GerberDrawOp(
                    kind="flash",
                    polarity=op.polarity,
                    x0_mm=fx,
                    y0_mm=fy,
                    width_mm=op.width_mm,
                    height_mm=op.height_mm,
                    shape=op.shape,
                )
            )
        elif op.kind == "line":
            fx0, fy0 = _inv_transform_pt(op.x0_mm, op.y0_mm, dx, dy, rot_deg)
            fx1, fy1 = _inv_transform_pt(op.x1_mm, op.y1_mm, dx, dy, rot_deg)
            out.append(
                GerberDrawOp(
                    kind="line",
                    polarity=op.polarity,
                    x0_mm=fx0,
                    y0_mm=fy0,
                    x1_mm=fx1,
                    y1_mm=fy1,
                    width_mm=op.width_mm,
                    shape=op.shape,
                )
            )
        elif op.kind == "arc":
            out.append(
                GerberDrawOp(
                    kind="arc",
                    polarity=op.polarity,
                    width_mm=op.width_mm,
                    shape=op.shape,
                    points_mm=tuple(_inv_transform_pt(px, py, dx, dy, rot_deg) for px, py in op.points_mm),
                )
            )
        elif op.kind == "region":
            out.append(
                GerberDrawOp(
                    kind="region",
                    polarity=op.polarity,
                    contours_mm=tuple(
                        tuple(_inv_transform_pt(px, py, dx, dy, rot_deg) for px, py in contour)
                        for contour in op.contours_mm
                    ),
                )
            )
    return out


def _make_synthetic_4l_case(
    *,
    break_trace: bool = False,
    bridge_nets: bool = False,
    drop_pth_hole: bool = False,
    narrow_gap_mm: float | None = None,
) -> tuple[dict, ParsedFabPackage]:
    """Build a synthetic 4-layer board with Top, Inner1 (GND), Inner2 (VCC), Bottom copper."""
    design_truth = {
        "schema_version": "1.0",
        "meta": {
            "project_id": "syn_4l",
            "project_path": "synthetic",
            "truth_mode": "direct",
            "client_version": "4.1.70",
            "variant": "Default",
            "layer_count": 4,
            "origin_mm": {"x": 0.0, "y": 0.0},
            "source_dir_sha256": "0" * 64,
        },
        "board_outline_mm": [[0.0, 0.0], [30.0, 0.0], [30.0, 20.0], [0.0, 20.0]],
        "outline_segments": [],
        "cutouts": [],
        "components": [],
        "pads": [
            {
                "pad_id": "P_A1",
                "component_key": "U1",
                "designator": "U1",
                "pad_number": "1",
                "layer": "top",
                "net_name": "SIG_A",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 5.0,
                "y_mm": 10.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "P_A2",
                "component_key": "U2",
                "designator": "U2",
                "pad_number": "1",
                "layer": "bottom",
                "net_name": "SIG_A",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 25.0,
                "y_mm": 10.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "P_B1",
                "component_key": "U1",
                "designator": "U1",
                "pad_number": "2",
                "layer": "top",
                "net_name": "SIG_B",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 5.0,
                "y_mm": 12.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "P_B2",
                "component_key": "U2",
                "designator": "U2",
                "pad_number": "2",
                "layer": "top",
                "net_name": "SIG_B",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 25.0,
                "y_mm": 12.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "P_GND1",
                "component_key": "J1",
                "designator": "J1",
                "pad_number": "1",
                "layer": "top",
                "net_name": "GND",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 8.0,
                "y_mm": 5.0,
                "width_mm": 1.0,
                "height_mm": 1.0,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "P_GND2",
                "component_key": "J2",
                "designator": "J2",
                "pad_number": "1",
                "layer": "bottom",
                "net_name": "GND",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 22.0,
                "y_mm": 5.0,
                "width_mm": 1.0,
                "height_mm": 1.0,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
        ],
        "vias": [],
        "nets": [
            {"net_name": "SIG_A", "pad_ids": ["P_A1", "P_A2"], "via_ids": []},
            {"net_name": "SIG_B", "pad_ids": ["P_B1", "P_B2"], "via_ids": []},
            {"net_name": "GND", "pad_ids": ["P_GND1", "P_GND2"], "via_ids": []},
        ],
    }

    if narrow_gap_mm is not None:
        # Place SIG_B pad P_B1 next to SIG_A pad P_A1 using rect shape so coarse-vs-fine gap is exact
        design_truth["pads"][0]["shape"] = "rect"
        design_truth["pads"][2]["shape"] = "rect"
        design_truth["pads"][2]["x_mm"] = 5.0
        design_truth["pads"][2]["y_mm"] = 10.0 + 0.8 + narrow_gap_mm

    top_ops = [
        GerberDrawOp(
            kind="flash",
            polarity="DARK",
            x0_mm=5.0,
            y0_mm=10.0,
            width_mm=0.8,
            height_mm=0.8,
            shape=design_truth["pads"][0]["shape"],
        ),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=15.0, y0_mm=10.0, width_mm=0.6, height_mm=0.6, shape="circle"),
        GerberDrawOp(kind="line", polarity="DARK", x0_mm=5.0, y0_mm=10.0, x1_mm=15.0, y1_mm=10.0, width_mm=0.25),
        GerberDrawOp(
            kind="flash",
            polarity="DARK",
            x0_mm=float(design_truth["pads"][2]["x_mm"]),
            y0_mm=float(design_truth["pads"][2]["y_mm"]),
            width_mm=0.8,
            height_mm=0.8,
            shape=design_truth["pads"][2]["shape"],
        ),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=25.0, y0_mm=12.0, width_mm=0.8, height_mm=0.8, shape="circle"),
        GerberDrawOp(
            kind="line",
            polarity="DARK",
            x0_mm=float(design_truth["pads"][2]["x_mm"]),
            y0_mm=float(design_truth["pads"][2]["y_mm"]),
            x1_mm=25.0,
            y1_mm=12.0,
            width_mm=0.25,
        ),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=8.0, y0_mm=5.0, width_mm=1.0, height_mm=1.0, shape="circle"),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=15.0, y0_mm=5.0, width_mm=0.6, height_mm=0.6, shape="circle"),
        GerberDrawOp(kind="line", polarity="DARK", x0_mm=8.0, y0_mm=5.0, x1_mm=15.0, y1_mm=5.0, width_mm=0.3),
    ]
    if break_trace:
        top_ops.append(
            GerberDrawOp(kind="flash", polarity="CLEAR", x0_mm=10.0, y0_mm=10.0, width_mm=0.6, height_mm=0.6, shape="circle")
        )
    if bridge_nets:
        top_ops.append(
            GerberDrawOp(kind="line", polarity="DARK", x0_mm=7.0, y0_mm=10.0, x1_mm=7.0, y1_mm=12.0, width_mm=0.12)
        )

    inner1_ops = [
        GerberDrawOp(
            kind="region",
            polarity="DARK",
            contours_mm=(((1.0, 1.0), (29.0, 1.0), (29.0, 19.0), (1.0, 19.0)),),
        ),
        GerberDrawOp(kind="flash", polarity="CLEAR", x0_mm=15.0, y0_mm=10.0, width_mm=1.3, height_mm=1.3, shape="circle"),
    ]
    inner2_ops = [
        GerberDrawOp(
            kind="region",
            polarity="DARK",
            contours_mm=(((1.0, 1.0), (29.0, 1.0), (29.0, 19.0), (1.0, 19.0)),),
        ),
        GerberDrawOp(kind="flash", polarity="CLEAR", x0_mm=15.0, y0_mm=10.0, width_mm=1.3, height_mm=1.3, shape="circle"),
        GerberDrawOp(kind="flash", polarity="CLEAR", x0_mm=15.0, y0_mm=5.0, width_mm=1.3, height_mm=1.3, shape="circle"),
    ]
    bottom_ops = [
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=15.0, y0_mm=10.0, width_mm=0.6, height_mm=0.6, shape="circle"),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=25.0, y0_mm=10.0, width_mm=0.8, height_mm=0.8, shape="circle"),
        GerberDrawOp(kind="line", polarity="DARK", x0_mm=15.0, y0_mm=10.0, x1_mm=25.0, y1_mm=10.0, width_mm=0.25),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=15.0, y0_mm=5.0, width_mm=0.6, height_mm=0.6, shape="circle"),
        GerberDrawOp(kind="flash", polarity="DARK", x0_mm=22.0, y0_mm=5.0, width_mm=1.0, height_mm=1.0, shape="circle"),
        GerberDrawOp(kind="line", polarity="DARK", x0_mm=15.0, y0_mm=5.0, x1_mm=22.0, y1_mm=5.0, width_mm=0.3),
    ]

    drills_pth = [
        DrillHole(x_mm=15.0, y_mm=5.0, diameter_mm=0.3, is_plated=True, source_file="pth.drl"),
    ]
    if not drop_pth_hole:
        drills_pth.append(DrillHole(x_mm=15.0, y_mm=10.0, diameter_mm=0.3, is_plated=True, source_file="pth.drl"))

    parsed_fab = ParsedFabPackage(
        package_path="synthetic",
        package_sha256="0" * 64,
        files={
            "top_copper": "top.gtl",
            "bottom_copper": "bot.gbl",
            "inner_coppers": ["in1.g1", "in2.g2"],
            "top_mask": None,
            "bottom_mask": None,
            "top_paste": None,
            "bottom_paste": None,
            "outline": None,
            "drill_pth": "pth.drl",
            "drill_npth": None,
            "cpl_file": None,
            "bom_file": None,
        },
        unit_detected="mm",
        copper_ops_by_layer={
            "top": top_ops,
            "inner1": inner1_ops,
            "inner2": inner2_ops,
            "bottom": bottom_ops,
        },
        drills_pth=drills_pth,
    )
    return design_truth, parsed_fab


class TestMilestone2CConnectivity(unittest.TestCase):
    def test_board_b_real_4layer_clean_zero_findings(self) -> None:
        dt = extract_design_truth(BOARD_B_PROJECT)
        pf = load_fabrication_package(BOARD_B_FAB_ZIP)
        fab_idx = align_package_to_truth(dt, pf)
        findings = check_connectivity.run_check(dt, {"parsed_fab": pf, "alignment": fab_idx["alignment"]})
        self.assertEqual(findings, [])

    def test_board_b_injected_open_and_short(self) -> None:
        dt = extract_design_truth(BOARD_B_PROJECT)
        pf = load_fabrication_package(BOARD_B_FAB_ZIP)
        al = align_package_to_truth(dt, pf)["alignment"]

        top_net_pads = [p for p in dt["pads"] if p["layer"] == "top" and p["net_name"]]
        pad_1 = top_net_pads[0]
        pad_2 = next(p for p in top_net_pads if p["net_name"] != pad_1["net_name"])

        pf_mut = copy.deepcopy(pf)
        dx = float(al["dx_mm"])
        dy = float(al["dy_mm"])
        pf_mut.copper_ops_by_layer["top"].append(
            GerberDrawOp(
                kind="line",
                polarity="DARK",
                x0_mm=float(pad_1["x_mm"]) - dx,
                y0_mm=float(pad_1["y_mm"]) - dy,
                x1_mm=float(pad_2["x_mm"]) - dx,
                y1_mm=float(pad_2["y_mm"]) - dy,
                width_mm=0.2,
            )
        )
        multi_net = next(n for n in dt["nets"] if len(n["pad_ids"]) >= 3)
        open_pad = next(
            p for p in dt["pads"]
            if p["pad_id"] in multi_net["pad_ids"] and p["layer"] == "top" and p["hole_diameter_mm"] == 0.0
        )
        pf_mut.copper_ops_by_layer["top"].append(
            GerberDrawOp(
                kind="flash",
                polarity="CLEAR",
                x0_mm=float(open_pad["x_mm"]) - dx,
                y0_mm=float(open_pad["y_mm"]) - dy,
                width_mm=max(float(open_pad["width_mm"]), float(open_pad["height_mm"])) + 0.8,
                height_mm=max(float(open_pad["width_mm"]), float(open_pad["height_mm"])) + 0.8,
                shape="circle",
            )
        )
        findings = check_connectivity.run_check(dt, {"parsed_fab": pf_mut, "alignment": al})
        shorts = [f for f in findings if f["check_type"] == "net_short"]
        opens = [f for f in findings if f["check_type"] == "net_open"]
        self.assertTrue(any({pad_1["net_name"], pad_2["net_name"]}.issubset(set(s["net_names"])) for s in shorts))
        self.assertTrue(any(open_pad["net_name"] in o["net_names"] for o in opens))
        self.assertTrue(all(s["severity"] == "fatal" for s in shorts))
        self.assertTrue(all(o["severity"] == "fatal" for o in opens))

    def test_synthetic_4layer_clean_and_defects(self) -> None:
        dt, pf_clean = _make_synthetic_4l_case()
        self.assertEqual(check_connectivity.run_check(dt, pf_clean), [])

        dt_open, pf_open = _make_synthetic_4l_case(break_trace=True)
        f_open = check_connectivity.run_check(dt_open, pf_open)
        self.assertEqual([x["check_type"] for x in f_open], ["net_open"])
        self.assertEqual(f_open[0]["net_names"], ["SIG_A"])

        dt_pth, pf_pth = _make_synthetic_4l_case(drop_pth_hole=True)
        f_pth = check_connectivity.run_check(dt_pth, pf_pth)
        self.assertEqual([x["check_type"] for x in f_pth], ["net_open"])
        self.assertEqual(f_pth[0]["net_names"], ["SIG_A"])

        dt_short, pf_short = _make_synthetic_4l_case(bridge_nets=True)
        f_short = check_connectivity.run_check(dt_short, pf_short)
        self.assertEqual([x["check_type"] for x in f_short], ["net_short"])
        self.assertEqual(f_short[0]["net_names"], ["SIG_A", "SIG_B"])

    def test_tiled_fine_eliminates_0_015mm_narrow_gap_false_short_on_4layer(self) -> None:
        # 0.015mm gap bridges in 20um/px coarse raster, but separates in 5um/px tiled raster
        # even with a solid GND plane directly underneath on inner1.
        dt, pf = _make_synthetic_4l_case(narrow_gap_mm=0.015)
        findings = check_connectivity.run_check(dt, pf)
        self.assertEqual(findings, [])

    def test_real_short_not_suppressed_when_close_pins_exist(self) -> None:
        # 2L board with adjacent 0.10mm-gap pins near x=5 plus a real 0.25mm copper bridge far away at x=14
        dt, pf = _make_synthetic_4l_case(narrow_gap_mm=0.10)
        dt["meta"]["layer_count"] = 2
        pf.copper_ops_by_layer.pop("inner1")
        pf.copper_ops_by_layer.pop("inner2")
        pf.copper_ops_by_layer["top"].append(
            GerberDrawOp(kind="line", polarity="DARK", x0_mm=14.0, y0_mm=10.0, x1_mm=14.0, y1_mm=11.4, width_mm=0.25)
        )
        findings = check_connectivity.run_check(dt, pf)
        self.assertEqual([x["check_type"] for x in findings], ["net_short"])
        self.assertEqual(findings[0]["net_names"], ["SIG_A", "SIG_B"])
        self.assertEqual(findings[0]["severity"], "fatal")

    def test_pil_rle_fallback_matches_cv2_and_real_board_b(self) -> None:
        dt_b = extract_design_truth(BOARD_B_PROJECT)
        pf_b = load_fabrication_package(BOARD_B_FAB_ZIP)
        al_b = align_package_to_truth(dt_b, pf_b)["alignment"]

        with mock.patch.object(check_connectivity, "cv2", None):
            # Real Board-B must pass cleanly with zero false-positive shorts on oval pads / arcs
            self.assertEqual(check_connectivity.run_check(dt_b, {"parsed_fab": pf_b, "alignment": al_b}), [])

            # Synthetic 4L open/short & multi-contour even-odd hole carving
            dt, pf_clean = _make_synthetic_4l_case()
            # Multi-contour region with an inner hole isolating (20, 15) from outer pour
            pf_clean.copper_ops_by_layer["top"].append(
                GerberDrawOp(
                    kind="region",
                    polarity="DARK",
                    contours_mm=(
                        ((18.0, 14.0), (22.0, 14.0), (22.0, 18.0), (18.0, 18.0)),
                        ((19.0, 15.0), (21.0, 15.0), (21.0, 17.0), (19.0, 17.0)),
                    ),
                )
            )
            bmp = check_connectivity._render_copper_layer_1bit(
                200, 200, 17.0, 13.0, 50.0, [pf_clean.copper_ops_by_layer["top"][-1]], {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0}
            )
            cx_px, cy_px = check_connectivity._mm_to_px(20.0, 16.0, 17.0, 13.0, 50.0)
            edge_px, edge_py = check_connectivity._mm_to_px(18.5, 16.0, 17.0, 13.0, 50.0)
            self.assertEqual(int(bmp[cy_px, cx_px]), 0)
            self.assertEqual(int(bmp[edge_py, edge_px]), 1)

            dt_open, pf_open = _make_synthetic_4l_case(break_trace=True)
            f_open = check_connectivity.run_check(dt_open, pf_open)
            self.assertEqual([x["check_type"] for x in f_open], ["net_open"])

            dt_short, pf_short = _make_synthetic_4l_case(bridge_nets=True)
            f_short = check_connectivity.run_check(dt_short, pf_short)
            self.assertEqual([x["check_type"] for x in f_short], ["net_short"])

    def test_same_layer_pth_drill_bridge_short(self) -> None:
        dt, pf = _make_synthetic_4l_case()
        dt["meta"]["layer_count"] = 2
        pf.copper_ops_by_layer.pop("inner1")
        pf.copper_ops_by_layer.pop("inner2")
        # Add an oversized PTH drill centered at (5.0, 11.0) bridging P_A1 (5,10) and P_B1 (5,12) on top
        pf.drills_pth.append(
            DrillHole(x_mm=5.0, y_mm=11.0, diameter_mm=1.6, is_plated=True, source_file="pth.drl")
        )
        findings = check_connectivity.run_check(dt, pf)
        self.assertEqual([x["check_type"] for x in findings], ["net_short"])
        self.assertEqual(findings[0]["net_names"], ["SIG_A", "SIG_B"])

    def test_multi_pad_missing_pth_with_bottom_short(self) -> None:
        dt, pf = _make_synthetic_4l_case()
        dt["pads"].append(
            {
                "pad_id": "P_THT",
                "component_key": "J3",
                "designator": "J3",
                "pad_number": "1",
                "layer": "multi",
                "net_name": "SIG_B",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 25.0,
                "y_mm": 12.0,
                "width_mm": 1.2,
                "height_mm": 1.2,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.6,
                "slot_length_mm": 0.0,
                "is_plated": True,
            }
        )
        dt["nets"][1]["pad_ids"].append("P_THT")
        # Top copper connects J3:1 to P_B2, bottom copper touches SIG_A at (25, 10) -> no PTH at (25, 12)!
        pf.copper_ops_by_layer["top"].append(
            GerberDrawOp(kind="flash", polarity="DARK", x0_mm=25.0, y0_mm=12.0, width_mm=1.2, height_mm=1.2, shape="circle")
        )
        pf.copper_ops_by_layer["bottom"].extend(
            [
                GerberDrawOp(kind="flash", polarity="DARK", x0_mm=25.0, y0_mm=12.0, width_mm=1.2, height_mm=1.2, shape="circle"),
                GerberDrawOp(kind="line", polarity="DARK", x0_mm=25.0, y0_mm=12.0, x1_mm=25.0, y1_mm=10.0, width_mm=0.25),
            ]
        )
        findings = check_connectivity.run_check(dt, pf)
        types = sorted(f["check_type"] for f in findings)
        self.assertEqual(types, ["net_open", "net_short"])

    def test_gerber_macro_rotated_pads_no_false_short(self) -> None:
        # Two 45-deg rotated 1.0 x 0.3 mm %AM rectangle pads at (5.0, 10.0) and (5.25, 9.75):
        # true normal gap is sqrt(0.25^2 + 0.25^2) - 0.30 ~= 0.054 mm (isolated), whereas
        # axis-aligned bounding boxes (0.92 x 0.92 each) overlap heavily.
        # Also include a second %AM macro with an exposure=0 cutout circle inside a center rect.
        gerber_txt = "\n".join(
            [
                "%FSLAX45Y45*%",
                "%MOMM*%",
                "%AMROTRECT*21,1,$1,$2,0,0,$3*%",
                "%AMCUTRECT*21,1,1.2,1.2,0,0,0*1,0,0.5,0,0*%",
                "%ADD10ROTRECT,1.0X0.3X45*%",
                "%ADD11CUTRECT*%",
                "%LPD*%",
                "D10*",
                "X500000Y1000000D03*",
                "X525000Y975000D03*",
                "D11*",
                "X800000Y500000D03*",
                "M02*",
            ]
        )
        _, _, _, _, ops = parse_gerber_full(gerber_txt, collect_draw_ops=True)
        self.assertTrue(any(op.polarity == "CLEAR" and op.kind == "flash" for op in ops))

        dt, pf = _make_synthetic_4l_case()
        dt["meta"]["layer_count"] = 2
        pf.copper_ops_by_layer = {
            "top": ops + [
                GerberDrawOp(kind="flash", polarity="DARK", x0_mm=2.0, y0_mm=10.5, width_mm=0.8, height_mm=0.8, shape="circle"),
                GerberDrawOp(kind="line", polarity="DARK", x0_mm=5.0, y0_mm=10.0, x1_mm=2.0, y1_mm=10.5, width_mm=0.15),
                GerberDrawOp(kind="flash", polarity="DARK", x0_mm=10.0, y0_mm=9.2, width_mm=0.8, height_mm=0.8, shape="circle"),
                GerberDrawOp(kind="line", polarity="DARK", x0_mm=5.25, y0_mm=9.75, x1_mm=10.0, y1_mm=9.2, width_mm=0.15),
                GerberDrawOp(kind="flash", polarity="DARK", x0_mm=8.0, y0_mm=5.0, width_mm=1.0, height_mm=1.0, shape="circle"),
                GerberDrawOp(kind="flash", polarity="DARK", x0_mm=22.0, y0_mm=5.0, width_mm=1.0, height_mm=1.0, shape="circle"),
                GerberDrawOp(kind="line", polarity="DARK", x0_mm=8.0, y0_mm=5.0, x1_mm=22.0, y1_mm=5.0, width_mm=0.3),
            ],
            "bottom": [],
        }
        dt["pads"][1]["layer"] = "top"
        dt["pads"][1]["x_mm"] = 2.0
        dt["pads"][1]["y_mm"] = 10.5
        dt["pads"][2]["x_mm"] = 5.25
        dt["pads"][2]["y_mm"] = 9.75
        dt["pads"][3]["x_mm"] = 10.0
        dt["pads"][3]["y_mm"] = 9.2
        dt["pads"][5]["layer"] = "top"
        pf.drills_pth = []

        self.assertEqual(check_connectivity.run_check(dt, pf), [])

    def test_nonzero_translation_and_rotation_alignment(self) -> None:
        dt, pf_clean = _make_synthetic_4l_case()
        dx_t, dy_t, rot_t = 12.5, -7.25, 4.0

        pf_shifted = copy.deepcopy(pf_clean)
        pf_shifted.copper_ops_by_layer = {
            layer: _inv_transform_ops(ops, dx_t, dy_t, rot_t)
            for layer, ops in pf_clean.copper_ops_by_layer.items()
        }
        pf_shifted.drills_pth = [
            DrillHole(
                x_mm=_inv_transform_pt(h.x_mm, h.y_mm, dx_t, dy_t, rot_t)[0],
                y_mm=_inv_transform_pt(h.x_mm, h.y_mm, dx_t, dy_t, rot_t)[1],
                diameter_mm=h.diameter_mm,
                is_plated=h.is_plated,
                source_file=h.source_file,
            )
            for h in pf_clean.drills_pth
        ]
        # Give rigid aligner a 4-point via/hole cloud matching rotated positions
        dt["vias"] = [
            {"via_id": "V1", "x_mm": 15.0, "y_mm": 5.0, "outer_diameter_mm": 0.6, "hole_diameter_mm": 0.3, "net_name": "GND"},
            {"via_id": "V2", "x_mm": 15.0, "y_mm": 10.0, "outer_diameter_mm": 0.6, "hole_diameter_mm": 0.3, "net_name": "SIG_A"},
            {"via_id": "V3", "x_mm": 5.0, "y_mm": 18.0, "outer_diameter_mm": 0.6, "hole_diameter_mm": 0.3, "net_name": "GND"},
        ]
        p3x, p3y = _inv_transform_pt(5.0, 18.0, dx_t, dy_t, rot_t)
        pf_shifted.drills_pth.append(
            DrillHole(x_mm=p3x, y_mm=p3y, diameter_mm=0.3, is_plated=True, source_file="pth.drl")
        )
        al = compute_rigid_alignment(dt, pf_shifted)
        self.assertTrue(al["passed"])
        self.assertAlmostEqual(al["dx_mm"], dx_t, places=2)
        self.assertAlmostEqual(al["dy_mm"], dy_t, places=2)
        self.assertAlmostEqual(al["rotation_deg"], rot_t, places=2)
        self.assertEqual(check_connectivity.run_check(dt, {"parsed_fab": pf_shifted, "alignment": al}), [])

    def test_inner_layer_finding_visible_in_overlay(self) -> None:
        self.assertTrue(visualizer._finding_matches_side({"layer": "inner1"}, "top"))
        self.assertTrue(visualizer._finding_matches_side({"layer": "inner2"}, "bottom"))


if __name__ == "__main__":
    unittest.main()

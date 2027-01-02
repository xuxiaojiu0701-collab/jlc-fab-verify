"""v0.4.0 tests: 1-16+L multilayer support, pre-order checks, JLC tiers, and SMT cost hints."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "src"))
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from jlc_fab_verify.agent_report import classify_finding_root_cause
from jlc_fab_verify.aligner import compute_dynamic_thresholds
from jlc_fab_verify.checks import check_bom_cpl, check_drill, check_pad_mask, check_stencil
from jlc_fab_verify.copper_render import get_copper_layer_color
from jlc_fab_verify.eda_bridge import _extract_board_summary
from jlc_fab_verify.explain_zh import ROOT_CAUSE_ZH, explain_finding_zh
from jlc_fab_verify.fab_parser import (
    BomRow,
    DrillHole,
    GerberFlash,
    ParsedFabPackage,
    _classify_fab_file,
    _inner_layer_sort_key,
    _load_layer_patterns,
    load_fabrication_package,
)
from jlc_fab_verify.runner import run_verification
from validate_contracts import validate_instance


def _default_alignment() -> dict[str, Any]:
    return {
        "dx_mm": 0.0,
        "dy_mm": 0.0,
        "rotation_deg": 0.0,
        "scale_factor": 1.0,
        "unit_detected": "mm",
        "max_residual_mm": 0.0,
        "threshold_used": compute_dynamic_thresholds(0.0),
        "passed": True,
    }


def _gerber_header(layer_comment: str, x2_func: str | None = None) -> str:
    lines = []
    if x2_func:
        lines.append(f"%TF.FileFunction,{x2_func}*%")
    lines.extend(
        [
            f"G04 Layer: {layer_comment}*",
            "%FSLAX44Y44*%",
            "%MOMM*%",
            "%ADD10C,0.8000*%",
            "%ADD11C,0.3000*%",
        ]
    )
    return "\n".join(lines) + "\n"


def _gerber_coord(val_mm: float) -> str:
    return str(int(round(val_mm * 10000)))


def _gerber_flash(x_mm: float, y_mm: float, dcode: int = 10) -> str:
    return f"D{dcode:02d}*\nX{_gerber_coord(x_mm)}Y{_gerber_coord(y_mm)}D03*\n"


def _gerber_line(x0: float, y0: float, x1: float, y1: float, dcode: int = 11) -> str:
    return (
        f"D{dcode:02d}*\n"
        f"X{_gerber_coord(x0)}Y{_gerber_coord(y0)}D02*\n"
        f"X{_gerber_coord(x1)}Y{_gerber_coord(y1)}D01*\n"
    )


def _gerber_rect_outline(w_mm: float, h_mm: float) -> str:
    return (
        "G04 Layer: BoardOutlineLayer*\n"
        "%FSLAX44Y44*%\n"
        "%MOMM*%\n"
        "%ADD10C,0.1000*%\n"
        "D10*\n"
        f"X0Y0D02*\n"
        f"X{_gerber_coord(w_mm)}Y0D01*\n"
        f"X{_gerber_coord(w_mm)}Y{_gerber_coord(h_mm)}D01*\n"
        f"X0Y{_gerber_coord(h_mm)}D01*\n"
        "X0Y0D01*\n"
        "M02*\n"
    )


def _build_multilayer_fixture(
    root: Path,
    layer_count: int,
    *,
    defect_open_layer: str | None = None,
    defect_short_layer: str | None = None,
) -> tuple[Path, Path]:
    """Create a complete synthetic 6L or 8L precomputed design truth + fab package dir."""
    assert layer_count >= 6
    w_mm, h_mm = 40.0, 30.0
    n_inner = layer_count - 2
    route_layer = f"inner{min(3, n_inner)}"
    short_layer = f"inner{n_inner}"

    # Two independent nets routed cleanly through inner layers via PTH vias:
    # NET_A: U1:1 (top 6,10) -> via (10,10) -> inner3 trace -> via (28,10) -> U2:1 (bottom 32,10)
    # NET_B: U1:2 (top 6,20) -> via (10,20) -> innerN trace -> via (28,20) -> U2:2 (bottom 32,20)
    truth: dict[str, Any] = {
        "schema_version": "1.0",
        "meta": {
            "project_id": f"syn_{layer_count}l",
            "project_path": "synthetic",
            "truth_mode": "direct",
            "client_version": "4.1.70",
            "variant": "default",
            "layer_count": layer_count,
            "origin_mm": {"x": 0.0, "y": 0.0},
            "source_dir_sha256": "0" * 64,
        },
        "board_outline_mm": [[0.0, 0.0], [w_mm, 0.0], [w_mm, h_mm], [0.0, h_mm]],
        "outline_segments": [
            {"type": "line", "start_mm": [0.0, 0.0], "end_mm": [w_mm, 0.0]},
            {"type": "line", "start_mm": [w_mm, 0.0], "end_mm": [w_mm, h_mm]},
            {"type": "line", "start_mm": [w_mm, h_mm], "end_mm": [0.0, h_mm]},
            {"type": "line", "start_mm": [0.0, h_mm], "end_mm": [0.0, 0.0]},
        ],
        "cutouts": [],
        "components": [
            {
                "component_key": "cmp_u1",
                "pcb_primitive_id": "e1",
                "designator": "U1",
                "footprint_norm": "SOT-23",
                "lcsc_code": "C25804",
                "side": "top",
                "x_mm": 6.0,
                "y_mm": 15.0,
                "rotation_deg": 0.0,
                "bom_status": "in_bom",
            },
            {
                "component_key": "cmp_u2",
                "pcb_primitive_id": "e2",
                "designator": "U2",
                "footprint_norm": "SOT-23",
                "lcsc_code": "C25804",
                "side": "bottom",
                "x_mm": 32.0,
                "y_mm": 15.0,
                "rotation_deg": 0.0,
                "bom_status": "in_bom",
            },
        ],
        "pads": [
            {
                "pad_id": "p_u1_1",
                "component_key": "cmp_u1",
                "designator": "U1",
                "pad_number": "1",
                "layer": "top",
                "net_name": "NET_A",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 6.0,
                "y_mm": 10.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "p_u1_2",
                "component_key": "cmp_u1",
                "designator": "U1",
                "pad_number": "2",
                "layer": "top",
                "net_name": "NET_B",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 6.0,
                "y_mm": 20.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "p_u2_1",
                "component_key": "cmp_u2",
                "designator": "U2",
                "pad_number": "1",
                "layer": "bottom",
                "net_name": "NET_A",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 32.0,
                "y_mm": 10.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
            {
                "pad_id": "p_u2_2",
                "component_key": "cmp_u2",
                "designator": "U2",
                "pad_number": "2",
                "layer": "bottom",
                "net_name": "NET_B",
                "shape": "circle",
                "shape_params": {},
                "x_mm": 32.0,
                "y_mm": 20.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "slot_length_mm": 0.0,
                "is_plated": False,
            },
        ],
        "vias": [
            {"via_id": "v_a1", "net_name": "NET_A", "x_mm": 10.0, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True, "via_type": "through", "layer_from": 1, "layer_to": 2},
            {"via_id": "v_a2", "net_name": "NET_A", "x_mm": 28.0, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True, "via_type": "through", "layer_from": 1, "layer_to": 2},
            {"via_id": "v_b1", "net_name": "NET_B", "x_mm": 10.0, "y_mm": 20.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True, "via_type": "through", "layer_from": 1, "layer_to": 2},
            {"via_id": "v_b2", "net_name": "NET_B", "x_mm": 28.0, "y_mm": 20.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True, "via_type": "through", "layer_from": 1, "layer_to": 2},
        ],
        "nets": [
            {"net_name": "NET_A", "pad_ids": ["p_u1_1", "p_u2_1"], "via_ids": ["v_a1", "v_a2"]},
            {"net_name": "NET_B", "pad_ids": ["p_u1_2", "p_u2_2"], "via_ids": ["v_b1", "v_b2"]},
        ],
    }

    root.mkdir(parents=True, exist_ok=True)
    truth_path = root / "design_truth.json"
    truth_path.write_text(json.dumps(truth, indent=2), encoding="utf-8")

    fab_dir = root / "fab"
    fab_dir.mkdir(parents=True, exist_ok=True)
    (fab_dir / "Gerber_BoardOutlineLayer.GKO").write_text(_gerber_rect_outline(w_mm, h_mm), encoding="utf-8")

    top_cu = (
        _gerber_header("TopLayer", "Copper,L1,Top")
        + _gerber_flash(6.0, 10.0)
        + _gerber_flash(6.0, 20.0)
        + _gerber_flash(10.0, 10.0)
        + _gerber_flash(10.0, 20.0)
        + _gerber_line(6.0, 10.0, 10.0, 10.0)
        + _gerber_line(6.0, 20.0, 10.0, 20.0)
        + "M02*\n"
    )
    (fab_dir / "Gerber_TopLayer.GTL").write_text(top_cu, encoding="utf-8")

    bot_cu = (
        _gerber_header("BottomLayer", f"Copper,L{layer_count},Bot")
        + _gerber_flash(32.0, 10.0)
        + _gerber_flash(32.0, 20.0)
        + _gerber_flash(28.0, 10.0)
        + _gerber_flash(28.0, 20.0)
        + _gerber_line(28.0, 10.0, 32.0, 10.0)
        + _gerber_line(28.0, 20.0, 32.0, 20.0)
        + "M02*\n"
    )
    (fab_dir / "Gerber_BottomLayer.GBL").write_text(bot_cu, encoding="utf-8")

    for i in range(1, n_inner + 1):
        lname = f"inner{i}"
        body = (
            _gerber_header(f"InnerLayer{i}", f"Copper,L{i + 1},Inr")
            + _gerber_flash(10.0, 10.0)
            + _gerber_flash(28.0, 10.0)
            + _gerber_flash(10.0, 20.0)
            + _gerber_flash(28.0, 20.0)
        )
        if lname == route_layer:
            if defect_open_layer == lname:
                # Broken trace (gap between 16mm and 22mm)
                body += _gerber_line(10.0, 10.0, 16.0, 10.0)
                body += _gerber_line(22.0, 10.0, 28.0, 10.0)
            else:
                body += _gerber_line(10.0, 10.0, 28.0, 10.0)
        if lname == short_layer:
            body += _gerber_line(10.0, 20.0, 28.0, 20.0)
            if defect_short_layer == lname:
                # Bridge NET_A (10,10) to NET_B (10,20)
                body += _gerber_line(10.0, 10.0, 10.0, 20.0)
        body += "M02*\n"
        (fab_dir / f"Gerber_InnerLayer{i}.G{i}").write_text(body, encoding="utf-8")

    # Mask & paste
    (fab_dir / "Gerber_TopSolderMaskLayer.GTS").write_text(
        _gerber_header("TopSolderMaskLayer") + _gerber_flash(6.0, 10.0) + _gerber_flash(6.0, 20.0) + "M02*\n",
        encoding="utf-8",
    )
    (fab_dir / "Gerber_BottomSolderMaskLayer.GBS").write_text(
        _gerber_header("BottomSolderMaskLayer") + _gerber_flash(32.0, 10.0) + _gerber_flash(32.0, 20.0) + "M02*\n",
        encoding="utf-8",
    )
    (fab_dir / "Gerber_TopPasteMaskLayer.GTP").write_text(
        _gerber_header("TopPasteMaskLayer") + _gerber_flash(6.0, 10.0) + _gerber_flash(6.0, 20.0) + "M02*\n",
        encoding="utf-8",
    )
    (fab_dir / "Gerber_BottomPasteMaskLayer.GBP").write_text(
        _gerber_header("BottomPasteMaskLayer") + _gerber_flash(32.0, 10.0) + _gerber_flash(32.0, 20.0) + "M02*\n",
        encoding="utf-8",
    )

    # Silkscreen files (must classify into silkscreen_files, not fab_package_index.files)
    (fab_dir / "Gerber_TopSilkscreenLayer.GTO").write_text(
        _gerber_header("TopSilkscreenLayer", "Legend,Top") + "M02*\n", encoding="utf-8"
    )
    (fab_dir / "Gerber_BottomSilkscreenLayer.GBO").write_text(
        _gerber_header("BottomSilkscreenLayer", "Legend,Bot") + "M02*\n", encoding="utf-8"
    )

    # PTH drill file
    (fab_dir / "Drill_PTH_Through.DRL").write_text(
        "M48\nMETRIC,TZ\nT1C0.300\n%\nT1\nX10.000Y10.000\nX28.000Y10.000\nX10.000Y20.000\nX28.000Y20.000\nM30\n",
        encoding="utf-8",
    )

    # BOM & CPL
    (fab_dir / "BOM_Test.csv").write_text(
        "Designator,Comment,Footprint,Supplier Part,Quantity\n"
        '"U1, U2",SOT23-IC,SOT-23,C25804,2\n',
        encoding="utf-8",
    )
    (fab_dir / "PickAndPlace_Test.csv").write_text(
        "Designator,Footprint,Mid X,Mid Y,Layer,Rotation\n"
        "U1,SOT-23,6.0mm,15.0mm,Top,0\n"
        "U2,SOT-23,32.0mm,15.0mm,Bottom,0\n",
        encoding="utf-8",
    )
    return truth_path, fab_dir


class TestV040MultilayerAndChecks(unittest.TestCase):
    def test_copper_layer_color_palette(self) -> None:
        colors = [get_copper_layer_color(f"inner{i}") for i in range(1, 13)]
        for rgb in colors:
            self.assertEqual(len(rgb), 3)
            self.assertTrue(all(0 <= ch <= 255 for ch in rgb))
        self.assertEqual(len(set(colors[:8])), 8)
        self.assertNotEqual(get_copper_layer_color("top"), get_copper_layer_color("bottom"))

    def test_inner_layer_sort_and_silkscreen_classification(self) -> None:
        g_names = [f"Board.G{i}" for i in (10, 2, 1, 9, 3)]
        self.assertEqual(
            sorted(g_names, key=_inner_layer_sort_key),
            ["Board.G1", "Board.G2", "Board.G3", "Board.G9", "Board.G10"],
        )
        cu_names = ["In4_Cu.gbr", "In1_Cu.gbr", "In6_Cu.gbr", "In2_Cu.gbr"]
        self.assertEqual(
            sorted(cu_names, key=_inner_layer_sort_key),
            ["In1_Cu.gbr", "In2_Cu.gbr", "In4_Cu.gbr", "In6_Cu.gbr"],
        )
        x2_items = [
            ("alpha.gbr", "%TF.FileFunction,Copper,L11,Inr*%"),
            ("beta.gbr", "%TF.FileFunction,Copper,L2,Inr*%"),
            ("gamma.gbr", "%TF.FileFunction,Copper,L5,Inr*%"),
        ]
        self.assertEqual(
            [p for p, _ in sorted(x2_items, key=lambda kv: _inner_layer_sort_key(kv[0], kv[1]))],
            ["beta.gbr", "gamma.gbr", "alpha.gbr"],
        )

        cfg = _load_layer_patterns(None)
        self.assertEqual(
            _classify_fab_file("Gerber_TopSilkscreenLayer.GTO", "G04 Layer: TopSilkscreenLayer*\n", cfg),
            "top_silkscreen",
        )
        self.assertEqual(
            _classify_fab_file("Gerber_BottomSilkscreenLayer.GBO", "G04 Layer: BottomSilkscreenLayer*\n", cfg),
            "bottom_silkscreen",
        )
        self.assertEqual(
            _classify_fab_file("legend_top.gbr", "%TF.FileFunction,Legend,Top*%\n", cfg),
            "top_silkscreen",
        )
        self.assertEqual(
            _classify_fab_file("In5_Cu.gbr", "", cfg),
            "inner_copper",
        )

    def test_6layer_clean_and_contracts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            truth_path, fab_dir = _build_multilayer_fixture(root, 6)
            out_dir = root / "out_6l"
            rc, vf, _ = run_verification(
                project_path=None,
                truth_path=truth_path,
                package_path=fab_dir,
                out_dir=out_dir,
                report_format="all",
                overlay_format="both",
            )
            self.assertEqual(rc, 0, msg=json.dumps((vf or {}).get("findings"), ensure_ascii=False))
            assert vf is not None
            self.assertEqual(vf["layer_count"], 6)
            for schema_name, fname in (
                ("design_truth", "design_truth.json"),
                ("fab_package_index", "fab_package_index.json"),
                ("verify_findings", "verify_findings.json"),
                ("agent_report", "agent_report.json"),
            ):
                self.assertEqual(validate_instance(schema_name, out_dir / fname), [], msg=fname)

            parsed = load_fabrication_package(fab_dir)
            self.assertEqual(parsed.silkscreen_files["top_silkscreen"], "Gerber_TopSilkscreenLayer.GTO")
            self.assertEqual(parsed.silkscreen_files["bottom_silkscreen"], "Gerber_BottomSilkscreenLayer.GBO")
            idx_data = json.loads((out_dir / "fab_package_index.json").read_text(encoding="utf-8"))
            self.assertNotIn("top_silkscreen", idx_data["files"])
            self.assertNotIn("bottom_silkscreen", idx_data["files"])

            html_txt = (out_dir / "report.html").read_text(encoding="utf-8")
            for idx in range(1, 5):
                self.assertIn(f'id="pcb-svg-inner{idx}"', html_txt)
                self.assertIn(f"INNER {idx} LAYER", html_txt)

    def test_8layer_clean_and_inner_defects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            truth_clean, fab_clean = _build_multilayer_fixture(root / "clean", 8)
            out_clean = root / "out_clean"
            rc, vf, _ = run_verification(
                project_path=None,
                truth_path=truth_clean,
                package_path=fab_clean,
                out_dir=out_clean,
                report_format="all",
                overlay_format="both",
            )
            self.assertEqual(rc, 0, msg=json.dumps((vf or {}).get("findings"), ensure_ascii=False))
            html_txt = (out_clean / "report.html").read_text(encoding="utf-8")
            for idx in range(1, 7):
                self.assertIn(f'id="pcb-svg-inner{idx}"', html_txt)
                self.assertIn(f"INNER {idx} LAYER", html_txt)
            self.assertIn("mInner", html_txt)

            # Inject open on inner3 and short on inner6
            truth_bad, fab_bad = _build_multilayer_fixture(
                root / "bad",
                8,
                defect_open_layer="inner3",
                defect_short_layer="inner6",
            )
            out_bad = root / "out_bad"
            rc_bad, vf_bad, _ = run_verification(
                project_path=None,
                truth_path=truth_bad,
                package_path=fab_bad,
                out_dir=out_bad,
                report_format="all",
                overlay_format="both",
            )
            self.assertEqual(rc_bad, 1)
            assert vf_bad is not None
            types = {f["check_type"] for f in vf_bad["findings"]}
            self.assertIn("net_open", types)
            self.assertIn("net_short", types)
            for f in vf_bad["findings"]:
                self.assertTrue(f.get("evidence_crop_path"))
                self.assertTrue((out_bad / str(f["evidence_crop_path"])).is_file())
            self.assertEqual(validate_instance("verify_findings", out_bad / "verify_findings.json"), [])
            self.assertEqual(validate_instance("agent_report", out_bad / "agent_report.json"), [])

    def test_jlc_free_proto_tiers_and_double_side_smt_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)

            def _make_summary(lc: int, w: float, h: float, smd_top: int, smd_bot: int) -> dict[str, Any]:
                comps = []
                pads = []
                for idx in range(smd_top):
                    ck = f"t{idx}"
                    comps.append({"component_key": ck, "designator": f"R{idx+1}", "side": "top", "bom_status": "in_bom", "lcsc_code": "C12345"})
                    pads.append({"pad_id": f"pt{idx}", "component_key": ck, "hole_diameter_mm": 0.0, "width_mm": 0.6, "height_mm": 0.6, "is_plated": False})
                for idx in range(smd_bot):
                    ck = f"b{idx}"
                    comps.append({"component_key": ck, "designator": f"C{idx+1}", "side": "bottom", "bom_status": "in_bom", "lcsc_code": "C12345"})
                    pads.append({"pad_id": f"pb{idx}", "component_key": ck, "hole_diameter_mm": 0.0, "width_mm": 0.6, "height_mm": 0.6, "is_plated": False})
                dt = {
                    "meta": {"layer_count": lc},
                    "board_outline_mm": [[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]],
                    "cutouts": [],
                    "components": comps,
                    "pads": pads,
                    "vias": [],
                    "nets": [],
                }
                (tdir / "design_truth.json").write_text(json.dumps(dt), encoding="utf-8")
                return _extract_board_summary(tdir, {"layer_count": lc, "findings": [], "degraded_checks": []})

            s4 = _make_summary(4, 100.0, 100.0, 12, 0)
            self.assertTrue(s4["jlc_free_proto_eligible"])
            self.assertEqual(s4["jlc_free_proto_tier"], "free_1_4l_100x100")
            self.assertFalse(s4["components"]["double_side_smt_cost_alert"])

            s6_free = _make_summary(6, 50.0, 50.0, 12, 2)
            self.assertTrue(s6_free["jlc_free_proto_eligible"])
            self.assertEqual(s6_free["jlc_free_proto_tier"], "free_6l_100x100")
            self.assertTrue(s6_free["components"]["double_side_smt_cost_alert"])
            self.assertEqual(s6_free["components"]["minor_smt_side"], "bottom")
            self.assertEqual(s6_free["components"]["minor_smt_count"], 2)
            self.assertEqual(s6_free["components"]["minor_smt_designators"], ["C1", "C2"])
            self.assertIn("省钱提示", s6_free["components"]["smt_cost_hint_zh"])

            s6_paid = _make_summary(6, 120.0, 80.0, 12, 8)
            self.assertFalse(s6_paid["jlc_free_proto_eligible"])
            self.assertEqual(s6_paid["jlc_free_proto_tier"], "paid_6l_over_100x100")
            self.assertFalse(s6_paid["components"]["double_side_smt_cost_alert"])

            s8 = _make_summary(8, 40.0, 40.0, 5, 0)
            self.assertFalse(s8["jlc_free_proto_eligible"])
            self.assertEqual(s8["jlc_free_proto_tier"], "paid_multilayer")

    def test_check_drill_duplicate_overlap_and_edge_clearance(self) -> None:
        outline = [[0.0, 0.0], [20.0, 0.0], [20.0, 20.0], [0.0, 20.0]]
        align = _default_alignment()

        # 1. Stacked matched PTH+PTH -> DRILL_DUPLICATE_HIT (warn)
        dt_dup = {
            "board_outline_mm": outline,
            "vias": [
                {"via_id": "v1", "net_name": "N1", "x_mm": 10.0, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True},
                {"via_id": "v2", "net_name": "N1", "x_mm": 10.005, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True},
            ],
            "pads": [],
        }
        pf_dup = ParsedFabPackage(
            package_path="syn",
            package_sha256="0" * 64,
            files={"drill_pth": "pth.drl", "drill_npth": None},
            unit_detected="mm",
            drills_pth=[
                DrillHole(10.0, 10.0, 0.3, True),
                DrillHole(10.005, 10.0, 0.3, True),
            ],
        )
        res_dup = check_drill.run_check(dt_dup, {"parsed_fab": pf_dup, "fab_index": pf_dup.to_index_dict(align), "alignment": align, "thresholds": align["threshold_used"]})
        codes_dup = [classify_finding_root_cause(f) for f in res_dup]
        self.assertEqual(codes_dup, ["DRILL_DUPLICATE_HIT"])
        self.assertEqual(res_dup[0]["severity"], "warn")

        # 2. Overlapping matched PTH+NPTH -> DRILL_DUPLICATE_HIT (error)
        dt_cross = {
            "board_outline_mm": outline,
            "vias": [
                {"via_id": "v1", "net_name": "N1", "x_mm": 10.0, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True},
                {"via_id": "v2", "net_name": None, "x_mm": 10.005, "y_mm": 10.0, "hole_diameter_mm": 1.0, "outer_diameter_mm": 1.0, "is_plated": False},
            ],
            "pads": [],
        }
        pf_cross = ParsedFabPackage(
            package_path="syn",
            package_sha256="0" * 64,
            files={"drill_pth": "pth.drl", "drill_npth": "npth.drl"},
            unit_detected="mm",
            drills_pth=[DrillHole(10.0, 10.0, 0.3, True)],
            drills_npth=[DrillHole(10.005, 10.0, 1.0, False)],
        )
        res_cross = check_drill.run_check(dt_cross, {"parsed_fab": pf_cross, "fab_index": pf_cross.to_index_dict(align), "alignment": align, "thresholds": align["threshold_used"]})
        cross_dups = [f for f in res_cross if classify_finding_root_cause(f) == "DRILL_DUPLICATE_HIT"]
        self.assertEqual(len(cross_dups), 1)
        self.assertEqual(cross_dups[0]["severity"], "error")

        # 3. Unmatched extra drill at same coord -> ONLY EXTRA_DRILL_HIT (no duplicate spam)
        dt_extra = {
            "board_outline_mm": outline,
            "vias": [{"via_id": "v1", "net_name": "N1", "x_mm": 10.0, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True}],
            "pads": [],
        }
        pf_extra = ParsedFabPackage(
            package_path="syn",
            package_sha256="0" * 64,
            files={"drill_pth": "pth.drl", "drill_npth": None},
            unit_detected="mm",
            drills_pth=[DrillHole(10.0, 10.0, 0.3, True), DrillHole(10.0, 10.0, 0.3, True)],
        )
        res_extra = check_drill.run_check(dt_extra, {"parsed_fab": pf_extra, "fab_index": pf_extra.to_index_dict(align), "alignment": align, "thresholds": align["threshold_used"]})
        self.assertEqual([classify_finding_root_cause(f) for f in res_extra], ["EXTRA_DRILL_HIT"])

        # 4. Edge clearance: 0.15 mm -> warn; 0.35 mm -> pass; castellated centered on edge -> pass
        dt_edge = {
            "board_outline_mm": outline,
            "vias": [
                {"via_id": "v_bad", "net_name": "N1", "x_mm": 0.30, "y_mm": 5.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True},
                {"via_id": "v_ok", "net_name": "N2", "x_mm": 0.50, "y_mm": 10.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True},
                {"via_id": "v_cast", "net_name": "N3", "x_mm": 0.0, "y_mm": 15.0, "hole_diameter_mm": 0.6, "outer_diameter_mm": 1.0, "is_plated": True},
            ],
            "pads": [],
        }
        pf_edge = ParsedFabPackage(
            package_path="syn",
            package_sha256="0" * 64,
            files={"drill_pth": "pth.drl", "drill_npth": None},
            unit_detected="mm",
            drills_pth=[
                DrillHole(0.30, 5.0, 0.3, True),
                DrillHole(0.50, 10.0, 0.3, True),
                DrillHole(0.0, 15.0, 0.6, True),
            ],
        )
        res_edge = check_drill.run_check(dt_edge, {"parsed_fab": pf_edge, "fab_index": pf_edge.to_index_dict(align), "alignment": align, "thresholds": align["threshold_used"]})
        self.assertEqual(len(res_edge), 1)
        self.assertEqual(classify_finding_root_cause(res_edge[0]), "DRILL_TOO_CLOSE_TO_EDGE")
        self.assertEqual(res_edge[0]["severity"], "warn")
        self.assertEqual(res_edge[0]["pcb_primitive_ids"], ["v_bad"])

    def test_check_bom_lcsc_format_and_quantity_mismatch(self) -> None:
        align = _default_alignment()
        dt = {
            "board_outline_mm": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]],
            "components": [
                {"component_key": "c1", "pcb_primitive_id": "e1", "designator": "R1", "side": "top", "x_mm": 1.0, "y_mm": 1.0, "bom_status": "in_bom", "lcsc_code": None},
                {"component_key": "c2", "pcb_primitive_id": "e2", "designator": "R2", "side": "top", "x_mm": 2.0, "y_mm": 1.0, "bom_status": "in_bom", "lcsc_code": None},
                {"component_key": "c3", "pcb_primitive_id": "e3", "designator": "R3", "side": "top", "x_mm": 3.0, "y_mm": 1.0, "bom_status": "in_bom", "lcsc_code": None},
            ],
            "pads": [],
        }
        pf = ParsedFabPackage(
            package_path="syn",
            package_sha256="0" * 64,
            files={"bom_file": "bom.csv", "cpl_file": None},
            unit_detected="mm",
            bom_rows=[
                BomRow(designator="R1", lcsc_code="123456", quantity_raw=2, row_index=1, row_designator_count=3, has_explicit_quantity=True),
                BomRow(designator="R2", lcsc_code="TBD", quantity_raw=2, row_index=1, row_designator_count=3, has_explicit_quantity=True),
                BomRow(designator="R3", lcsc_code="C25804", quantity_raw=2, row_index=1, row_designator_count=3, has_explicit_quantity=True),
            ],
        )
        res = check_bom_cpl.run_check(dt, {"parsed_fab": pf, "fab_index": pf.to_index_dict(align), "alignment": align, "thresholds": align["threshold_used"]})
        codes = sorted(classify_finding_root_cause(f) for f in res)
        self.assertEqual(codes, ["BOM_LCSC_FORMAT_INVALID", "BOM_LCSC_FORMAT_INVALID", "BOM_QUANTITY_MISMATCH"])
        qty_f = next(f for f in res if classify_finding_root_cause(f) == "BOM_QUANTITY_MISMATCH")
        self.assertEqual(qty_f["severity"], "error")
        self.assertEqual(qty_f["designators"], ["R1", "R2", "R3"])

    def test_empty_mask_and_stencil_layers(self) -> None:
        align = _default_alignment()
        pads = [
            {
                "pad_id": f"p{i}",
                "component_key": f"c{i}",
                "designator": f"R{i}",
                "pad_number": "1",
                "layer": "top",
                "net_name": f"N{i}",
                "shape": "rect",
                "x_mm": 2.0 * i,
                "y_mm": 2.0,
                "width_mm": 0.8,
                "height_mm": 0.8,
                "rotation_deg": 0.0,
                "hole_diameter_mm": 0.0,
                "is_plated": False,
            }
            for i in range(1, 4)
        ]
        dt = {
            "components": [{"component_key": f"c{i}", "bom_status": "in_bom"} for i in range(1, 4)],
            "pads": pads,
        }
        pf = ParsedFabPackage(
            package_path="syn",
            package_sha256="0" * 64,
            files={"top_mask": "top.gts", "top_paste": "top.gtp"},
            unit_detected="mm",
            flashes_by_layer={"top_mask": [], "bottom_mask": [], "top_paste": [], "bottom_paste": []},
        )
        bundle = {"parsed_fab": pf, "fab_index": pf.to_index_dict(align), "alignment": align, "thresholds": align["threshold_used"]}
        mask_res = check_pad_mask.run_check(dt, bundle)
        self.assertEqual(len(mask_res), 1)
        self.assertEqual(mask_res[0]["severity"], "fatal")
        self.assertEqual(classify_finding_root_cause(mask_res[0]), "EMPTY_MASK_LAYER")

        stencil_res = check_stencil.run_check(dt, bundle)
        self.assertEqual(len(stencil_res), 1)
        self.assertEqual(stencil_res[0]["severity"], "error")
        self.assertEqual(classify_finding_root_cause(stencil_res[0]), "EMPTY_STENCIL_LAYER")

        # Disabled-paste pads should emit 0 findings on empty paste layer
        bundle_disabled = dict(bundle)
        bundle_disabled["designed_paste_truth"] = {
            "pads_by_id": {f"p{i}": {"auto_paste_enabled": False} for i in range(1, 4)},
            "custom_shapes": [],
        }
        self.assertEqual(check_stencil.run_check(dt, bundle_disabled), [])

    def test_explain_zh_covers_all_new_root_causes(self) -> None:
        new_codes = (
            "DRILL_DUPLICATE_HIT",
            "DRILL_TOO_CLOSE_TO_EDGE",
            "BOM_LCSC_FORMAT_INVALID",
            "BOM_QUANTITY_MISMATCH",
            "EMPTY_MASK_LAYER",
            "EMPTY_STENCIL_LAYER",
        )
        for code in new_codes:
            self.assertIn(code, ROOT_CAUSE_ZH)
            zh = explain_finding_zh(
                {"designators": ["R1"], "net_names": ["GND"], "layer": "top", "severity": "warn"},
                code,
                variant="lite",
            )
            self.assertTrue(zh["zh_title"])
            self.assertTrue(zh["zh_what"])
            self.assertTrue(zh["zh_impact"])
            self.assertTrue(len(zh["zh_fix_steps"]) >= 1)

    def test_bridge_port_fallback_wakeup_and_mcp_discovery(self) -> None:
        import errno
        import os
        import socket
        import threading
        from unittest import mock

        from jlc_fab_verify import mcp_server
        from jlc_fab_verify.eda_bridge import (
            BRIDGE_CANDIDATE_PORTS,
            bind_bridge_server_with_fallback,
            create_bridge_server,
            discover_running_bridge_url,
        )

        def _make_winerr_10013(port: int) -> PermissionError:
            err = PermissionError(errno.EACCES, f"reserved port {port}")
            err.winerror = 10013  # type: ignore[attr-defined]
            return err

        class _DummySrv:
            def __init__(self, host: str, port: int) -> None:
                self.server_address = (host, port)

        # 1. 49635 hits WSAEACCES 10013 -> auto-binds 39635
        seen_ports_1: list[int] = []

        def _factory_1(**kw: Any) -> Any:
            p = int(kw["port"])
            seen_ports_1.append(p)
            if p == 49635:
                raise _make_winerr_10013(p)
            return _DummySrv(str(kw["host"]), p)

        srv1, info1 = bind_bridge_server_with_fallback(
            server_factory=_factory_1,
            probe_fn=lambda _u: None,
        )
        self.assertIsNotNone(srv1)
        self.assertEqual(info1["status"], "bound")
        self.assertEqual(info1["port"], 39635)
        self.assertTrue(info1["fallback_used"])
        self.assertEqual(seen_ports_1, [49635, 39635])

        # 2. 49635 reserved, 39635 occupied by existing jlc-verify-bridge -> wakes it, never tries 29635
        seen_ports_2: list[int] = []

        def _factory_2(**kw: Any) -> Any:
            p = int(kw["port"])
            seen_ports_2.append(p)
            if p == 49635:
                raise _make_winerr_10013(p)
            if p == 39635:
                raise OSError(errno.EADDRINUSE, "in use")
            return _DummySrv(str(kw["host"]), p)

        srv2, info2 = bind_bridge_server_with_fallback(
            server_factory=_factory_2,
            probe_fn=lambda u: {"ok": True, "service": "jlc-verify-bridge"} if u.endswith(":39635") else None,
        )
        self.assertIsNone(srv2)
        self.assertEqual(info2["status"], "existing_bridge")
        self.assertEqual(info2["url"], "http://127.0.0.1:39635/")
        self.assertEqual(seen_ports_2, [49635, 39635])

        # 3. Explicit custom port does NOT silently fall back
        def _factory_custom(**kw: Any) -> Any:
            raise OSError(errno.EADDRINUSE, f"port {kw['port']} busy")

        srv3, info3 = bind_bridge_server_with_fallback(
            port=28888,
            server_factory=_factory_custom,
            probe_fn=lambda _u: None,
        )
        self.assertIsNone(srv3)
        self.assertEqual(info3["status"], "exhausted")
        self.assertEqual(len(info3["attempted_ports"]), 1)

        # 4. All 6 candidate ports blocked -> exhausted with 6 attempts
        def _factory_all_blocked(**kw: Any) -> Any:
            raise _make_winerr_10013(int(kw["port"]))

        srv4, info4 = bind_bridge_server_with_fallback(
            server_factory=_factory_all_blocked,
            probe_fn=lambda _u: None,
        )
        self.assertIsNone(srv4)
        self.assertEqual(info4["status"], "exhausted")
        self.assertEqual(len(info4["attempted_ports"]), len(BRIDGE_CANDIDATE_PORTS))

        # 5. Live loopback discovery + MCP _resolve_bridge_url behavior
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_dead:
            s_dead.bind(("127.0.0.1", 0))
            p_dead = int(s_dead.getsockname()[1])
        live_srv = create_bridge_server(host="127.0.0.1", port=0)
        p_live = int(live_srv.server_address[1])
        th = threading.Thread(target=live_srv.serve_forever, daemon=True)
        th.start()
        try:
            self.assertEqual(
                discover_running_bridge_url(ports=(p_dead, p_live), timeout=0.5),
                f"http://127.0.0.1:{p_live}",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("JLC_VERIFY_BRIDGE_URL", None)
                os.environ.pop("JLC_VERIFY_DISABLE_BRIDGE_SYNC", None)
                with mock.patch.object(
                    mcp_server,
                    "discover_running_bridge_url",
                    return_value=f"http://127.0.0.1:{p_live}",
                ):
                    self.assertEqual(mcp_server._resolve_bridge_url(None), f"http://127.0.0.1:{p_live}")
                with mock.patch.dict(os.environ, {"JLC_VERIFY_BRIDGE_URL": "http://127.0.0.1:49999"}, clear=False):
                    self.assertEqual(mcp_server._resolve_bridge_url(None), "http://127.0.0.1:49999")
        finally:
            live_srv.shutdown()
            live_srv.server_close()
            th.join(timeout=2.0)

    def test_eext_http500_hardening_and_auto_port_discovery(self) -> None:
        import re
        import shutil
        import subprocess

        ext_js_path = ROOT_DIR / "extensions" / "easyeda-pro" / "src" / "index.js"
        iframe_html_path = ROOT_DIR / "extensions" / "easyeda-pro" / "iframe" / "index.html"
        html_report_py = ROOT_DIR / "src" / "jlc_fab_verify" / "html_report.py"

        iframe_html = iframe_html_path.read_text(encoding="utf-8")
        html_report_src = html_report_py.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", iframe_html)
        self.assertNotIn("innerHTML", html_report_src)

        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to validate extension JS syntax & runtime behavior")
        assert node is not None

        # Syntax check on src/index.js and iframe inline script
        subprocess.run([node, "--check", str(ext_js_path)], check=True)
        scripts = re.findall(r"<script(?:\s+[^>]*)?>(.*?)</script>", iframe_html, flags=re.S | re.I)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_js = Path(tmp) / "iframe_inline.js"
            tmp_js.write_text(scripts[-1], encoding="utf-8")
            subprocess.run([node, "--check", str(tmp_js)], check=True)

        ext_js_json = json.dumps(str(ext_js_path.resolve()))
        node_script = f"""
const assert = require('assert');
let handler = null;
let panelOpened = 0;
globalThis.fetch = undefined;
globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}}, subscribe: () => {{}} }},
  sys_Message: {{ showToastMessage: () => {{}} }},
  sys_IFrame: {{ openIFrame: async () => {{ panelOpened += 1; return true; }} }},
  sys_ClientUrl: {{
    request: async (url, method, body) => handler(String(url), String(method || 'GET'), body),
  }},
}};
const ext = require({ext_js_json});
(async () => {{
  // 1. Non-empty plain-text HTTP 500 -> bridge-offline guide error
  handler = async () => ({{ ok: false, status: 500, text: async () => 'Internal Server Error' }});
  await assert.rejects(
    () => ext.getBridgeHealth('http://127.0.0.1:49635'),
    (err) => err.isBridgeOffline === true && String(err.message).includes('jlc-verify-bridge.exe') && String(err.message).includes('允许外部交互')
  );

  // 2. Non-empty HTML HTTP 502 -> bridge-offline guide error
  handler = async () => ({{ ok: false, status: 502, text: async () => '<html>502 Bad Gateway</html>' }});
  await assert.rejects(
    () => ext.getBridgeHealth('http://127.0.0.1:49635'),
    (err) => err.isBridgeOffline === true && String(err.message).includes('jlc-verify-bridge.exe')
  );

  // 3. Genuine bridge JSON HTTP 500 -> exact backend error preserved, NOT flagged offline
  handler = async () => ({{
    ok: false,
    status: 500,
    text: async () => JSON.stringify({{ ok: false, error: 'Internal live verification error (RuntimeError): boom' }}),
  }});
  await assert.rejects(
    () => ext.verifyExternalPackage({{ bridgeUrl: 'http://127.0.0.1:28888', projectPath: 'p', packagePath: 'q' }}),
    (err) => String(err.message) === 'Internal live verification error (RuntimeError): boom' && !err.isBridgeOffline
  );

  // 4. Auto-discovery from 49635 (HTTP 500 proxy error) -> 39635 (healthy bridge) & sticks for subsequent calls
  const seenUrls = [];
  handler = async (url, method) => {{
    seenUrls.push(method + ' ' + url);
    if (url.includes(':39635/health')) {{
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{ ok: true, service: 'jlc-verify-bridge', version: '0.4.0' }}),
      }};
    }}
    if (url.includes(':39635/verify')) {{
      return {{
        ok: true,
        status: 200,
        text: async () => JSON.stringify({{ ok: true, report: {{ status: 'pass', layer_count: 2, variant: 'default', findings: [] }} }}),
      }};
    }}
    return {{ ok: false, status: 500, text: async () => 'proxy error' }};
  }};
  const h = await ext.getBridgeHealth();
  assert.strictEqual(h.bridge_url, 'http://127.0.0.1:39635');
  assert.strictEqual(ext.getBridgeState().bridgeUrl, 'http://127.0.0.1:39635');
  await ext.verifyExternalPackage({{ projectPath: 'p', packagePath: 'q' }});
  assert.ok(seenUrls.some((u) => u === 'POST http://127.0.0.1:39635/verify'), 'Expected /verify to hit discovered 39635: ' + JSON.stringify(seenUrls));

  // 5. Top-menu verifyCurrentPcbLive when ALL candidate ports return non-empty HTTP 500 -> opens guide panel
  panelOpened = 0;
  handler = async () => ({{ ok: false, status: 500, text: async () => 'Internal Server Error' }});
  const liveRes = await ext.verifyCurrentPcbLive();
  assert.strictEqual(liveRes.ok, false);
  assert.strictEqual(panelOpened, 1);
  assert.ok(String(liveRes.error || '').includes('jlc-verify-bridge.exe'));

  console.log(JSON.stringify({{ ok: true, seenUrls }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run([node, "-e", node_script], capture_output=True, check=False, timeout=20)
        if proc.returncode != 0:
            raise AssertionError(
                f"Node HTTP 500 / auto-discovery test failed:\n"
                f"STDOUT: {proc.stdout.decode('utf-8', errors='replace')}\n"
                f"STDERR: {proc.stderr.decode('utf-8', errors='replace')}"
            )
        self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])


if __name__ == "__main__":
    unittest.main()

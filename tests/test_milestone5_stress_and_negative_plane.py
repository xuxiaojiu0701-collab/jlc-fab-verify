"""Milestone 5 high-complexity stress, dual-sided bottom SMT, 4L negative-plane, and Board-C lite tests."""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import openpyxl

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
TESTS_DIR = ROOT_DIR / "tests"
for entry in (ROOT_DIR, SRC_DIR, TESTS_DIR):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import validate_contracts  # noqa: E402
from jlc_fab_verify.checks import check_connectivity  # noqa: E402
from jlc_fab_verify.exit_codes import EXIT_DEFECT, EXIT_PASS  # noqa: E402
from jlc_fab_verify.fab_parser import load_fabrication_package  # noqa: E402
from jlc_fab_verify.runner import run_verification  # noqa: E402
from jlc_fab_verify.safety import compute_path_sha256  # noqa: E402

MM_PER_MIL = 0.0254
MIL_PER_MM = 1.0 / MM_PER_MIL


def _mil(mm: float) -> float:
    return round(mm * MIL_PER_MM, 6)


def _g_coord(mm: float) -> int:
    return int(round(mm * 100000.0))


def _r_mm(val: float) -> float:
    return round(float(val), 5)


def _rec(head: dict[str, Any], body: Any) -> str:
    return f"{json.dumps(head, separators=(',', ':'))}||{json.dumps(body, separators=(',', ':'))}|"


def _build_epcb2_project(
    proj_dir: Path,
    *,
    name: str,
    width_mm: float,
    height_mm: float,
    corner_r_mm: float = 0.0,
    cutouts_mm: list[tuple[float, float, float, float]] | None = None,
    layer_count: int = 2,
    devices: dict[str, dict[str, str]] | None = None,
    footprints: dict[str, dict[str, Any]] | None = None,
    components: list[dict[str, Any]] | None = None,
    vias: list[dict[str, Any]] | None = None,
    npth_holes_mm: list[tuple[float, float, float]] | None = None,
) -> Path:
    """Create a synthetic EasyEDA Pro .eprj3 folder project cleanly in a temp directory."""
    (proj_dir / "pcb").mkdir(parents=True, exist_ok=True)
    (proj_dir / "sch" / "Schematic1").mkdir(parents=True, exist_ok=True)
    eprj3 = {
        "name": name,
        "profile": {"pcbs": {"pcb1": {"title": "PCB1"}}},
    }
    (proj_dir / f"{name}.eprj3").write_text(json.dumps(eprj3, indent=2), encoding="utf-8")

    lines: list[str] = []
    for dev_uuid, attrs in (devices or {}).items():
        lines.append(_rec({"type": "DOCHEAD"}, {"docType": "DEVICE", "uuid": dev_uuid}))
        lines.append(_rec({"type": "META", "id": "META"}, {"attributes": attrs}))

    for fp_uuid, fp in (footprints or {}).items():
        lines.append(_rec({"type": "DOCHEAD"}, {"docType": "FOOTPRINT", "uuid": fp_uuid}))
        lines.append(_rec({"type": "META", "id": "META"}, {"title": fp["title"]}))
        for p_idx, pad in enumerate(fp.get("pads", []), start=1):
            pid = f"fpp_{p_idx}"
            hole_obj = None
            hole_d = float(pad.get("hole_mm", 0.0))
            slot_len = float(pad.get("slot_len_mm", 0.0))
            if hole_d > 0.0 and slot_len > 0.0:
                hole_obj = {"holeType": "SLOT", "width": _mil(hole_d), "height": _mil(slot_len)}
            elif hole_d > 0.0:
                hole_obj = {"holeType": "ROUND", "width": _mil(hole_d), "height": _mil(hole_d)}
            lines.append(
                _rec(
                    {"type": "PAD", "id": pid},
                    {
                        "layerId": pad.get("layerId", 1),
                        "num": str(pad["num"]),
                        "centerX": _mil(float(pad["lx_mm"])),
                        "centerY": _mil(float(pad["ly_mm"])),
                        "padOffsetX": 0.0,
                        "padOffsetY": 0.0,
                        "padAngle": float(pad.get("padAngle", 0.0)),
                        "plated": bool(pad.get("plated", True)),
                        "defaultPad": {
                            "padType": pad.get("padType", "RECT"),
                            "width": _mil(float(pad["w_mm"])),
                            "height": _mil(float(pad["h_mm"])),
                        },
                        "hole": hole_obj,
                    },
                )
            )

    lines.append(
        _rec({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": "pcb1", "editVersion": "4.1.128"})
    )
    lines.append(_rec({"type": "CANVAS", "id": "CANVAS"}, {"originX": 0.0, "originY": 0.0}))

    lines.append(_rec({"type": "LAYER", "id": "L1"}, {"layerId": 1, "layerType": "TOP", "use": True}))
    lines.append(_rec({"type": "LAYER", "id": "L2"}, {"layerId": 2, "layerType": "BOTTOM", "use": True}))
    if layer_count >= 4:
        lines.append(_rec({"type": "LAYER", "id": "L15"}, {"layerId": 15, "layerType": "PLANE", "use": True}))
        lines.append(_rec({"type": "LAYER", "id": "L16"}, {"layerId": 16, "layerType": "PLANE", "use": True}))

    lines.append(
        _rec(
            {"type": "POLY", "id": "outline_main"},
            {
                "layerId": 11,
                "path": ["R", 0.0, _mil(height_mm), _mil(width_mm), _mil(height_mm), 0.0, _mil(corner_r_mm)],
            },
        )
    )
    for c_idx, (cx0, cy0, cw, ch) in enumerate(cutouts_mm or [], start=1):
        lines.append(
            _rec(
                {"type": "POLY", "id": f"outline_cut_{c_idx}"},
                {
                    "layerId": 11,
                    "path": ["R", _mil(cx0), _mil(cy0 + ch), _mil(cw), _mil(ch), 0.0, 0.0],
                },
            )
        )

    for c_idx, comp in enumerate(components or [], start=1):
        cid = f"c{c_idx}"
        lid = 2 if comp.get("side", "top") == "bottom" else 1
        lines.append(
            _rec(
                {"type": "COMPONENT", "id": cid},
                {
                    "layerId": lid,
                    "x": _mil(float(comp["x_mm"])),
                    "y": _mil(float(comp["y_mm"])),
                    "angle": float(comp.get("rotation_deg", 0.0)),
                },
            )
        )
        lines.append(_rec({"type": "ATTR", "id": f"ad_{cid}"}, {"parentId": cid, "key": "Designator", "value": comp["designator"]}))
        lines.append(_rec({"type": "ATTR", "id": f"af_{cid}"}, {"parentId": cid, "key": "Footprint", "value": comp["footprint_uuid"]}))
        lines.append(_rec({"type": "ATTR", "id": f"av_{cid}"}, {"parentId": cid, "key": "Device", "value": comp["device_uuid"]}))
        fp = (footprints or {})[comp["footprint_uuid"]]
        pad_nets = comp.get("pad_nets", {})
        for p_idx, pad in enumerate(fp.get("pads", []), start=1):
            pnum = str(pad["num"])
            net = pad_nets.get(pnum)
            if net:
                pid = f"fpp_{p_idx}"
                pn_id = json.dumps([0, cid, pnum, pid], separators=(",", ":"))
                lines.append(_rec({"type": "PAD_NET", "id": pn_id}, {"padNet": net}))

    for v_idx, via in enumerate(vias or [], start=1):
        lines.append(
            _rec(
                {"type": "VIA", "id": f"v{v_idx}"},
                {
                    "centerX": _mil(float(via["x_mm"])),
                    "centerY": _mil(float(via["y_mm"])),
                    "viaDiameter": _mil(float(via["outer_mm"])),
                    "holeDiameter": _mil(float(via["hole_mm"])),
                    "netName": via.get("net_name", ""),
                    "viaType": "NORMAL",
                },
            )
        )

    for n_idx, (hx, hy, hd) in enumerate(npth_holes_mm or [], start=1):
        lines.append(
            _rec(
                {"type": "FILL", "id": f"npth{n_idx}"},
                {"layerId": 47, "path": ["CIRCLE", _mil(hx), _mil(hy), _mil(hd * 0.5)]},
            )
        )

    (proj_dir / "pcb" / "PCB1.epcb2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return proj_dir


def _build_gerber(
    layer_comment: str,
    apertures: list[str],
    commands: list[str],
    *,
    macros: list[str] | None = None,
    polarity_directive: str = "",
) -> str:
    hdr = [
        f"G04 Layer: {layer_comment}*",
        "%FSLAX45Y45*%",
        "%MOMM*%",
    ]
    if polarity_directive:
        hdr.append(polarity_directive)
    if macros:
        hdr.extend(macros)
    hdr.extend(apertures)
    hdr.extend(commands)
    hdr.append("M02*")
    return "\n".join(hdr) + "\n"


def _build_outline_gerber(
    width_mm: float,
    height_mm: float,
    *,
    corner_r_mm: float = 0.0,
    cutouts_mm: list[tuple[float, float, float, float]] | None = None,
) -> str:
    cmds = ["D10*", "G01*"]
    w, h, r = width_mm, height_mm, corner_r_mm
    if r > 1e-6:
        pts = [(r, 0.0), (w - r, 0.0), (w, r), (w, h - r), (w - r, h), (r, h), (0.0, h - r), (0.0, r)]
        cmds.append(f"X{_g_coord(pts[0][0])}Y{_g_coord(pts[0][1])}D02*")
        # Edges and CCW G03 quarter-circle corners
        corners = [
            ((w - r, 0.0), (w, r), 0.0, r),
            ((w, h - r), (w - r, h), -r, 0.0),
            ((r, h), (0.0, h - r), 0.0, -r),
            ((0.0, r), (r, 0.0), r, 0.0),
        ]
        for end_edge, end_arc, oi, oj in corners:
            cmds.append(f"G01X{_g_coord(end_edge[0])}Y{_g_coord(end_edge[1])}D01*")
            cmds.append(
                f"G75*\nG03X{_g_coord(end_arc[0])}Y{_g_coord(end_arc[1])}"
                f"I{_g_coord(oi)}J{_g_coord(oj)}D01*"
            )
        cmds.append("G01*")
    else:
        cmds.extend(
            [
                f"X0Y0D02*",
                f"X{_g_coord(w)}Y0D01*",
                f"X{_g_coord(w)}Y{_g_coord(h)}D01*",
                f"X0Y{_g_coord(h)}D01*",
                "X0Y0D01*",
            ]
        )
    for cx0, cy0, cw, ch in cutouts_mm or []:
        cmds.extend(
            [
                f"X{_g_coord(cx0)}Y{_g_coord(cy0)}D02*",
                f"X{_g_coord(cx0 + cw)}Y{_g_coord(cy0)}D01*",
                f"X{_g_coord(cx0 + cw)}Y{_g_coord(cy0 + ch)}D01*",
                f"X{_g_coord(cx0)}Y{_g_coord(cy0 + ch)}D01*",
                f"X{_g_coord(cx0)}Y{_g_coord(cy0)}D01*",
            ]
        )
    return _build_gerber("BoardOutlineLayer", ["%ADD10C,0.10000*%"], cmds)


def _build_bom_xlsx(rows: list[dict[str, str]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOM"
    ws.append(["BOM Banner: EasyEDA Pro Synthetic Test"])
    ws.append(["Designator", "Footprint", "Quantity", "Supplier Part", "Value"])
    for r in rows:
        ws.append([r["designator"], r["footprint"], 1, r["lcsc"], r.get("value", "10k")])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_cpl_utf16(rows: list[dict[str, Any]]) -> bytes:
    header = "Designator\tFootprint\tMid X\tMid Y\tLayer\tRotation\tComment\n"
    body = []
    for r in rows:
        layer_str = "BottomLayer" if r["side"] == "bottom" else "TopLayer"
        body.append(
            f"{r['designator']}\t{r['footprint']}\t{r['x_mm']:.4f}mm\t{r['y_mm']:.4f}mm\t"
            f"{layer_str}\t{r['rotation_deg']:.1f}\t{r.get('comment', 'Part')}"
        )
    return (header + "\n".join(body) + "\n").encode("utf-16")


def _write_zip_bytes(out_zip: Path, file_map: dict[str, bytes]) -> Path:
    nested_files = {k: v for k, v in file_map.items() if k.lower().endswith((".gtl", ".gbl", ".g1", ".g2", ".gts", ".gbs", ".gtp", ".gbp", ".gko", ".drl"))}
    top_files = {k: v for k, v in file_map.items() if k not in nested_files}

    nbuf = io.BytesIO()
    with zipfile.ZipFile(nbuf, "w", compression=zipfile.ZIP_DEFLATED) as nzf:
        for name, data in sorted(nested_files.items()):
            nzf.writestr(name, data)

    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gerber_PCB1.zip", nbuf.getvalue())
        for name, data in sorted(top_files.items()):
            zf.writestr(name, data)
    return out_zip


def _compute_world_pad(comp: dict[str, Any], pad: dict[str, Any]) -> tuple[float, float, float, float]:
    cx, cy = float(comp["x_mm"]), float(comp["y_mm"])
    angle = float(comp.get("rotation_deg", 0.0))
    lx, ly = float(pad["lx_mm"]), float(pad["ly_mm"])
    if comp.get("side", "top") == "bottom":
        lx = -lx
    rad = math.radians(angle)
    ca, sa = math.cos(rad), math.sin(rad)
    wx = _r_mm(cx + lx * ca - ly * sa)
    wy = _r_mm(cy + lx * sa + ly * ca)
    pad_rot = (angle - float(pad.get("padAngle", 0.0))) % 360.0 if comp.get("side") == "bottom" else (angle + float(pad.get("padAngle", 0.0))) % 360.0
    w, h = float(pad["w_mm"]), float(pad["h_mm"])
    if int(round(pad_rot)) % 180 == 90:
        w, h = h, w
    return wx, wy, _r_mm(w), _r_mm(h)


def _create_dual_sided_2layer_fixture(root: Path) -> tuple[Path, Path, dict[str, bytes]]:
    devices = {
        "dev_u": {"Supplier Part": "C11111", "Add into BOM": "yes"},
        "dev_r": {"Supplier Part": "C22222", "Add into BOM": "yes"},
        "dev_c": {"Supplier Part": "C33333", "Add into BOM": "yes"},
        "dev_j": {"Supplier Part": "C44444", "Add into BOM": "yes"},
    }
    # Asymmetric 3-pad SOT-23 style footprint so bottom mirror (x -> -x) + 270 deg rotation is exercised
    footprints = {
        "fp_sot3": {
            "title": "SOT-23-ASYM",
            "pads": [
                {"num": "1", "lx_mm": -1.1, "ly_mm": 0.95, "w_mm": 0.8, "h_mm": 0.6},
                {"num": "2", "lx_mm": -1.1, "ly_mm": -0.95, "w_mm": 0.8, "h_mm": 0.6},
                {"num": "3", "lx_mm": 1.1, "ly_mm": 0.0, "w_mm": 0.9, "h_mm": 0.7},
            ],
        },
        "fp_0603": {
            "title": "R0603",
            "pads": [
                {"num": "1", "lx_mm": -0.8, "ly_mm": 0.0, "w_mm": 0.8, "h_mm": 0.9},
                {"num": "2", "lx_mm": 0.8, "ly_mm": 0.0, "w_mm": 0.8, "h_mm": 0.9},
            ],
        },
        "fp_hdr_slot": {
            "title": "HDR_SLOT_2P",
            "pads": [
                {
                    "num": "1",
                    "layerId": 12,
                    "lx_mm": -1.5,
                    "ly_mm": 0.0,
                    "w_mm": 1.8,
                    "h_mm": 1.8,
                    "hole_mm": 0.9,
                    "padType": "ELLIPSE",
                },
                {
                    "num": "2",
                    "layerId": 12,
                    "lx_mm": 1.5,
                    "ly_mm": 0.0,
                    "w_mm": 1.6,
                    "h_mm": 2.8,
                    "hole_mm": 0.8,
                    "slot_len_mm": 1.8,
                    "padType": "OVAL",
                },
            ],
        },
    }
    components = [
        {"designator": "J1", "side": "top", "x_mm": 8.0, "y_mm": 10.0, "rotation_deg": 0.0, "footprint_uuid": "fp_hdr_slot", "device_uuid": "dev_j", "pad_nets": {"1": "VCC", "2": "GND"}},
        {"designator": "U1", "side": "top", "x_mm": 20.0, "y_mm": 25.0, "rotation_deg": 0.0, "footprint_uuid": "fp_sot3", "device_uuid": "dev_u", "pad_nets": {"1": "VCC", "2": "GND", "3": "SIG_A"}},
        {"designator": "R1", "side": "top", "x_mm": 30.0, "y_mm": 25.0, "rotation_deg": 90.0, "footprint_uuid": "fp_0603", "device_uuid": "dev_r", "pad_nets": {"1": "SIG_A", "2": "SIG_B"}},
        {"designator": "C1", "side": "top", "x_mm": 40.0, "y_mm": 25.0, "rotation_deg": 180.0, "footprint_uuid": "fp_0603", "device_uuid": "dev_c", "pad_nets": {"1": "SIG_B", "2": "GND"}},
        {"designator": "U2", "side": "bottom", "x_mm": 20.0, "y_mm": 12.0, "rotation_deg": 270.0, "footprint_uuid": "fp_sot3", "device_uuid": "dev_u", "pad_nets": {"1": "VCC", "2": "GND", "3": "SIG_A"}},
        {"designator": "R2", "side": "bottom", "x_mm": 32.0, "y_mm": 12.0, "rotation_deg": 0.0, "footprint_uuid": "fp_0603", "device_uuid": "dev_r", "pad_nets": {"1": "SIG_A", "2": "GND"}},
        {"designator": "C2", "side": "bottom", "x_mm": 40.0, "y_mm": 12.0, "rotation_deg": 90.0, "footprint_uuid": "fp_0603", "device_uuid": "dev_c", "pad_nets": {"1": "VCC", "2": "GND"}},
    ]
    vias = [
        {"x_mm": 15.0, "y_mm": 18.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "VCC"},
        {"x_mm": 24.0, "y_mm": 18.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "GND"},
        {"x_mm": 28.0, "y_mm": 18.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "SIG_A"},
    ]
    npth = [(45.0, 5.0, 3.0)]
    cutouts = [(10.0, 28.0, 6.0, 4.0)]

    proj_dir = _build_epcb2_project(
        root / "project",
        name="dual_2l_board",
        width_mm=50.0,
        height_mm=35.0,
        corner_r_mm=2.0,
        cutouts_mm=cutouts,
        layer_count=2,
        devices=devices,
        footprints=footprints,
        components=components,
        vias=vias,
        npth_holes_mm=npth,
    )

    # Compute exact pad coordinates per net/layer
    pad_coords: dict[tuple[str, str], tuple[str, float, float, float, float]] = {}
    top_aps: dict[tuple[str, float, float], int] = {}
    bot_aps: dict[tuple[str, float, float], int] = {}
    top_cmds: list[str] = []
    bot_cmds: list[str] = []
    gts_cmds: list[str] = []
    gbs_cmds: list[str] = []
    gtp_cmds: list[str] = []
    gbp_cmds: list[str] = []
    ap_map_mask_t: dict[tuple[float, float], int] = {}
    ap_map_mask_b: dict[tuple[float, float], int] = {}
    ap_map_paste_t: dict[tuple[float, float], int] = {}
    ap_map_paste_b: dict[tuple[float, float], int] = {}

    def _get_ap(tbl: dict[Any, int], key: Any, start: int = 12) -> int:
        if key not in tbl:
            tbl[key] = start + len(tbl)
        return tbl[key]

    for comp in components:
        fp = footprints[comp["footprint_uuid"]]
        for pad in fp["pads"]:
            wx, wy, w, h = _compute_world_pad(comp, pad)
            pnum = str(pad["num"])
            layer_id = int(pad.get("layerId", 1))
            pad_coords[(comp["designator"], pnum)] = (comp["side"], wx, wy, w, h)
            is_tht = layer_id == 12
            shape = "C" if pad.get("padType") in {"ELLIPSE", "OVAL"} and abs(w - h) < 1e-4 else ("O" if pad.get("padType") == "OVAL" else "R")

            if is_tht or comp["side"] == "top":
                dc = _get_ap(top_aps, (shape, w, h))
                top_cmds.append(f"D{dc}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")
                dm = _get_ap(ap_map_mask_t, (_r_mm(w + 0.1), _r_mm(h + 0.1)))
                gts_cmds.append(f"D{dm}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")
                if not is_tht:
                    dp = _get_ap(ap_map_paste_t, (w, h))
                    gtp_cmds.append(f"D{dp}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")

            if is_tht or comp["side"] == "bottom":
                dc = _get_ap(bot_aps, (shape, w, h))
                bot_cmds.append(f"D{dc}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")
                dm = _get_ap(ap_map_mask_b, (_r_mm(w + 0.1), _r_mm(h + 0.1)))
                gbs_cmds.append(f"D{dm}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")
                if not is_tht:
                    dp = _get_ap(ap_map_paste_b, (w, h))
                    gbp_cmds.append(f"D{dp}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")

    # Flash vias on both copper layers
    vdc_t = _get_ap(top_aps, ("C", 0.65, 0.65))
    vdc_b = _get_ap(bot_aps, ("C", 0.65, 0.65))
    for via in vias:
        vx, vy = via["x_mm"], via["y_mm"]
        top_cmds.append(f"D{vdc_t}*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")
        bot_cmds.append(f"D{vdc_b}*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")

    def _trace(cmds: list[str], p0: tuple[float, float], p1: tuple[float, float]) -> None:
        cmds.append(f"D10*\nG01X{_g_coord(p0[0])}Y{_g_coord(p0[1])}D02*\nX{_g_coord(p1[0])}Y{_g_coord(p1[1])}D01*")

    def _trace_pts(cmds: list[str], pts: list[tuple[float, float]]) -> None:
        cmds.append(f"D10*\nG01X{_g_coord(pts[0][0])}Y{_g_coord(pts[0][1])}D02*")
        for px, py in pts[1:]:
            cmds.append(f"X{_g_coord(px)}Y{_g_coord(py)}D01*")

    # Non-crossing Manhattan routing for Top and Bottom nets:
    # Vias spaced along y=18.0: VCC=(15, 18), GND=(24, 18), SIG_A=(28, 18)
    # Note: bottom-side X is mirrored, so route strictly using computed pad_coords!
    # VCC (top lane y=29.0, bot lane y=6.0):
    p_j1_1 = pad_coords[("J1", "1")][1:3]
    p_u1_1 = pad_coords[("U1", "1")][1:3]
    p_u2_1 = pad_coords[("U2", "1")][1:3]
    p_c2_1 = pad_coords[("C2", "1")][1:3]
    _trace_pts(top_cmds, [p_j1_1, (p_j1_1[0], 29.0), (15.0, 29.0), (15.0, 18.0)])
    _trace_pts(top_cmds, [p_u1_1, (p_u1_1[0], 29.0), (15.0, 29.0)])
    _trace_pts(bot_cmds, [(15.0, 18.0), (15.0, 6.0), (p_c2_1[0], 6.0), (p_c2_1[0] + 1.5, 6.0), (p_c2_1[0] + 1.5, p_c2_1[1]), p_c2_1])
    _trace_pts(bot_cmds, [p_u2_1, (p_u2_1[0], 6.0)])

    # GND (top lane y=21.5, bot lane y=20.0 above all bottom vias so no bottom traces cross):
    p_j1_2 = pad_coords[("J1", "2")][1:3]
    p_u1_2 = pad_coords[("U1", "2")][1:3]
    p_c1_2 = pad_coords[("C1", "2")][1:3]
    p_u2_2 = pad_coords[("U2", "2")][1:3]
    p_r2_2 = pad_coords[("R2", "2")][1:3]
    p_c2_2 = pad_coords[("C2", "2")][1:3]
    _trace_pts(top_cmds, [p_j1_2, (p_j1_2[0], 15.5), (24.0, 15.5), (24.0, 18.0)])
    _trace_pts(top_cmds, [p_u1_2, (p_u1_2[0], 21.5), (24.0, 21.5), (24.0, 18.0)])
    _trace_pts(top_cmds, [p_c1_2, (p_c1_2[0], 21.5), (31.5, 21.5), (31.5, 15.5), (24.0, 15.5)])
    _trace_pts(bot_cmds, [(24.0, 18.0), (24.0, 20.0), (38.0, 20.0), (38.0, p_c2_2[1]), p_c2_2])
    _trace_pts(bot_cmds, [p_u2_2, (17.5, p_u2_2[1]), (17.5, 20.0), (24.0, 20.0)])
    _trace_pts(bot_cmds, [p_r2_2, (p_r2_2[0], 20.0)])

    # SIG_A (top lane y=25.0, bot lane y=9.0 -> p_r2_1 & p_u2_3):
    p_u1_3 = pad_coords[("U1", "3")][1:3]
    p_r1_1 = pad_coords[("R1", "1")][1:3]
    p_u2_3 = pad_coords[("U2", "3")][1:3]
    p_r2_1 = pad_coords[("R2", "1")][1:3]
    _trace_pts(top_cmds, [p_u1_3, (28.0, 25.0), (28.0, 18.0)])
    _trace_pts(top_cmds, [p_r1_1, (p_r1_1[0], 22.8), (28.0, 22.8), (28.0, 25.0)])
    _trace_pts(bot_cmds, [(28.0, 18.0), (28.0, 9.0), (p_r2_1[0], 9.0), p_r2_1])
    _trace_pts(bot_cmds, [p_u2_3, (25.5, p_u2_3[1]), (25.5, 9.0), (28.0, 9.0)])

    # SIG_B (top lane y=27.5):
    p_r1_2 = pad_coords[("R1", "2")][1:3]
    p_c1_1 = pad_coords[("C1", "1")][1:3]
    _trace_pts(top_cmds, [p_r1_2, (p_r1_2[0], 27.5), (p_c1_1[0], 27.5), p_c1_1])

    def _fmt_aps(tbl: dict[tuple[str, float, float], int]) -> list[str]:
        res = ["%ADD10C,0.25000*%"]
        for (sh, w, h), code in sorted(tbl.items(), key=lambda x: x[1]):
            if sh == "C":
                res.append(f"%ADD{code}C,{w:.5f}*%")
            else:
                res.append(f"%ADD{code}{sh},{w:.5f}X{h:.5f}*%")
        return res

    def _fmt_box_aps(tbl: dict[tuple[float, float], int]) -> list[str]:
        return [f"%ADD{code}R,{w:.5f}X{h:.5f}*%" for (w, h), code in sorted(tbl.items(), key=lambda x: x[1])]

    pth_drl = "\n".join(
        [
            ";TYPE=PLATED",
            "M48",
            "METRIC,LZ,0000.0000",
            "T01C0.30000",
            "T02C0.90000",
            "T03C0.80000",
            "%",
            "G05",
            "G90",
            "T01",
            "X15.00000Y18.00000",
            "X24.00000Y18.00000",
            "X28.00000Y18.00000",
            "T02",
            "X6.50000Y10.00000",
            "T03",
            "X9.50000Y9.50000G85X9.50000Y10.50000",
            "M30",
        ]
    ) + "\n"
    npth_drl = "\n".join(
        [
            ";TYPE=NON_PLATED",
            "M48",
            "METRIC,LZ,0000.0000",
            "T01C3.00000",
            "%",
            "G05",
            "G90",
            "T01",
            "X45.00000Y5.00000",
            "M30",
        ]
    ) + "\n"

    bom_rows = [
        {"designator": c["designator"], "footprint": footprints[c["footprint_uuid"]]["title"], "lcsc": devices[c["device_uuid"]]["Supplier Part"]}
        for c in components
    ]
    cpl_rows = [
        {
            "designator": c["designator"],
            "footprint": footprints[c["footprint_uuid"]]["title"],
            "x_mm": c["x_mm"],
            "y_mm": c["y_mm"],
            "side": c["side"],
            "rotation_deg": c["rotation_deg"],
        }
        for c in components
        if c["designator"] != "J1" or True
    ]

    files: dict[str, bytes] = {
        "Gerber_BoardOutlineLayer.GKO": _build_outline_gerber(50.0, 35.0, corner_r_mm=2.0, cutouts_mm=cutouts).encode("utf-8"),
        "Gerber_TopLayer.GTL": _build_gerber("TopLayer", _fmt_aps(top_aps), top_cmds).encode("utf-8"),
        "Gerber_BottomLayer.GBL": _build_gerber("BottomLayer", _fmt_aps(bot_aps), bot_cmds).encode("utf-8"),
        "Gerber_TopSolderMaskLayer.GTS": _build_gerber("TopSolderMaskLayer", _fmt_box_aps(ap_map_mask_t), gts_cmds).encode("utf-8"),
        "Gerber_BottomSolderMaskLayer.GBS": _build_gerber("BottomSolderMaskLayer", _fmt_box_aps(ap_map_mask_b), gbs_cmds).encode("utf-8"),
        "Gerber_TopPasteMaskLayer.GTP": _build_gerber("TopPasteMaskLayer", _fmt_box_aps(ap_map_paste_t), gtp_cmds).encode("utf-8"),
        "Gerber_BottomPasteMaskLayer.GBP": _build_gerber("BottomPasteMaskLayer", _fmt_box_aps(ap_map_paste_b), gbp_cmds).encode("utf-8"),
        "Drill_PTH_Through.DRL": pth_drl.encode("utf-8"),
        "Drill_NPTH_Through.DRL": npth_drl.encode("utf-8"),
        "BOM_Board1.xlsx": _build_bom_xlsx(bom_rows),
        "PickAndPlace_PCB1.csv": _build_cpl_utf16(cpl_rows),
    }
    zip_path = _write_zip_bytes(root / "fab_clean.zip", files)
    return proj_dir, zip_path, files


def _create_4layer_negative_plane_fixture(
    root: Path,
    *,
    width_mm: float = 40.0,
    height_mm: float = 30.0,
    fine_pitch_stress: bool = False,
) -> tuple[Path, Path, dict[str, bytes]]:
    devices = {
        "dev_u": {"Supplier Part": "C51111", "Add into BOM": "yes"},
        "dev_r": {"Supplier Part": "C52222", "Add into BOM": "yes"},
    }
    qfn_pads = []
    if fine_pitch_stress:
        # 16 fine-pitch pins per side (0.40 mm pitch, 0.22 mm wide) testing 5um/px fine resolution
        for idx in range(12):
            off = -2.2 + idx * 0.40
            qfn_pads.append({"num": str(idx + 1), "lx_mm": off, "ly_mm": -3.2, "w_mm": 0.22, "h_mm": 0.70})
            qfn_pads.append({"num": str(idx + 13), "lx_mm": off, "ly_mm": 3.2, "w_mm": 0.22, "h_mm": 0.70})
    footprints = {
        "fp_pwr": {
            "title": "PWR_4PIN",
            "pads": [
                {"num": "1", "lx_mm": -1.5, "ly_mm": 0.0, "w_mm": 0.9, "h_mm": 0.9},
                {"num": "2", "lx_mm": 0.0, "ly_mm": 0.0, "w_mm": 0.9, "h_mm": 0.9},
                {"num": "3", "lx_mm": 1.5, "ly_mm": 0.0, "w_mm": 0.9, "h_mm": 0.9},
                {"num": "4", "lx_mm": 3.0, "ly_mm": 0.0, "w_mm": 0.9, "h_mm": 0.9},
            ],
        },
        "fp_0603": {
            "title": "R0603",
            "pads": [
                {"num": "1", "lx_mm": -0.8, "ly_mm": 0.0, "w_mm": 0.8, "h_mm": 0.8},
                {"num": "2", "lx_mm": 0.8, "ly_mm": 0.0, "w_mm": 0.8, "h_mm": 0.8},
            ],
        },
        **({"fp_qfn": {"title": "QFN-24-FP", "pads": qfn_pads}} if fine_pitch_stress else {}),
    }

    split_x = width_mm * 0.5
    components = [
        {"designator": "U1", "side": "top", "x_mm": 10.0, "y_mm": 15.0, "rotation_deg": 0.0, "footprint_uuid": "fp_pwr", "device_uuid": "dev_u", "pad_nets": {"1": "GND", "2": "VCC", "3": "SIG1", "4": "3V3"}},
        {"designator": "U2", "side": "top", "x_mm": width_mm - 10.0, "y_mm": 15.0, "rotation_deg": 0.0, "footprint_uuid": "fp_pwr", "device_uuid": "dev_u", "pad_nets": {"1": "GND", "2": "SIG2", "3": "SIG1", "4": "3V3"}},
        {"designator": "R1", "side": "top", "x_mm": 14.0, "y_mm": 8.0, "rotation_deg": 0.0, "footprint_uuid": "fp_0603", "device_uuid": "dev_r", "pad_nets": {"1": "VCC", "2": "SIG2"}},
    ]
    if fine_pitch_stress:
        # Pair adjacent fine-pitch QFN pads (1-2, 3-4, ...) into 12 non-crossing nets so all 0.40 mm pitch gaps remain open
        qfn_nets = {p["num"]: f"FPN_{(int(p['num']) - 1) // 2}" for p in qfn_pads}
        components.append(
            {
                "designator": "U3",
                "side": "top",
                "x_mm": split_x + 25.0,
                "y_mm": height_mm * 0.5,
                "rotation_deg": 0.0,
                "footprint_uuid": "fp_qfn",
                "device_uuid": "dev_u",
                "pad_nets": qfn_nets,
            }
        )

    vias = [
        {"x_mm": 8.5, "y_mm": 19.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "GND"},
        {"x_mm": width_mm - 11.5, "y_mm": 19.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "GND"},
        {"x_mm": 10.0, "y_mm": 21.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "VCC"},
        {"x_mm": 14.0, "y_mm": 21.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "VCC"},
        {"x_mm": 11.5, "y_mm": 23.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "SIG1"},
        {"x_mm": width_mm - 8.5, "y_mm": 23.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "SIG1"},
        {"x_mm": width_mm - 13.0, "y_mm": 19.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "3V3"},
        {"x_mm": width_mm - 7.0, "y_mm": 19.0, "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "3V3"},
    ]
    if fine_pitch_stress:
        # Spread 120+ ground stitching vias across the large 140x90 board
        for gx in range(10, int(width_mm) - 10, 10):
            for gy in range(10, int(height_mm) - 10, 8):
                if abs(gx - split_x) < 3.0 or (abs(gx - (split_x + 25.0)) < 6.0 and abs(gy - height_mm * 0.5) < 6.0):
                    continue
                if any(math.hypot(gx - ev["x_mm"], gy - ev["y_mm"]) < 2.0 for ev in vias):
                    continue
                vias.append({"x_mm": float(gx), "y_mm": float(gy), "outer_mm": 0.65, "hole_mm": 0.30, "net_name": "GND"})

    proj_dir = _build_epcb2_project(
        root / "project",
        name="neg_4l_board",
        width_mm=width_mm,
        height_mm=height_mm,
        layer_count=4,
        devices=devices,
        footprints=footprints,
        components=components,
        vias=vias,
    )

    top_cmds: list[str] = []
    bot_cmds: list[str] = []
    gts_cmds: list[str] = []
    gtp_cmds: list[str] = []
    extra_top_aps: list[str] = []
    pad_xy: dict[tuple[str, str], tuple[float, float]] = {}

    for comp in components:
        fp = footprints[comp["footprint_uuid"]]
        ap_code = 13 if comp["footprint_uuid"] == "fp_qfn" else (12 if comp["footprint_uuid"] == "fp_0603" else 11)
        for pad in fp["pads"]:
            wx, wy, _w, _h = _compute_world_pad(comp, pad)
            pad_xy[(comp["designator"], str(pad["num"]))] = (wx, wy)
            top_cmds.append(f"D{ap_code}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")
            gts_cmds.append(f"D{ap_code}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")
            gtp_cmds.append(f"D{ap_code}*\nG01X{_g_coord(wx)}Y{_g_coord(wy)}D03*")

    for via in vias:
        top_cmds.append(f"D14*\nG01X{_g_coord(via['x_mm'])}Y{_g_coord(via['y_mm'])}D03*")
        bot_cmds.append(f"D14*\nG01X{_g_coord(via['x_mm'])}Y{_g_coord(via['y_mm'])}D03*")

    def _tr(cmds: list[str], p0: tuple[float, float], p1: tuple[float, float]) -> None:
        cmds.append(f"D10*\nG01X{_g_coord(p0[0])}Y{_g_coord(p0[1])}D02*\nX{_g_coord(p1[0])}Y{_g_coord(p1[1])}D01*")

    def _tr_pts(cmds: list[str], pts: list[tuple[float, float]]) -> None:
        cmds.append(f"D10*\nG01X{_g_coord(pts[0][0])}Y{_g_coord(pts[0][1])}D02*")
        for px, py in pts[1:]:
            cmds.append(f"X{_g_coord(px)}Y{_g_coord(py)}D01*")

    # Top connections: stay strictly separated (3V3 routes below via y=12.5? No, R1 is at y=8.0 -> route 3V3 at y=13.5 ONLY if VCC stays >=16.5; wait route VCC top at y=21.0!)
    # Put R1:1 -> via(14,21) AROUND U1 on left or above y=17? Wait: R1:1 is (13.2, 8.0), R1:2 is (14.8, 8.0).
    # Keep 3V3 strictly above y=13.5 and below y=16.5 ONLY between x=13..width_mm-13, while VCC goes down x=16.5? NO!
    # Route VCC via top edge at x=7.0 -> y=21.0, and R1:1 -> (14.0, 21.0) only after x=16? Even simpler:
    # Put U1:2(VCC, x=10,y=15) -> (10,21) -> (14,21), and R1:1(VCC, x=13.2,y=8) -> (13.2,5.5) -> (6.5,5.5) -> (6.5,21.0) -> (10,21.0)!
    # Put U1:4(3V3, x=13,y=15) -> (13.0, 12.5) -> (width_mm-13.0, 12.5) -> (width_mm-13.0, 19.0)! Zero crossings!
    _tr(top_cmds, pad_xy[("U1", "1")], (8.5, 19.0))
    _tr(top_cmds, pad_xy[("U2", "1")], (width_mm - 11.5, 19.0))
    _tr(top_cmds, pad_xy[("U1", "2")], (10.0, 21.0))
    _tr(top_cmds, (10.0, 21.0), (14.0, 21.0))
    _tr_pts(top_cmds, [pad_xy[("R1", "1")], (13.2, 5.5), (6.5, 5.5), (6.5, 21.0), (10.0, 21.0)])
    # SIG1 pads -> SIG1 vias (x=11.5 -> 15.5 at y=17.0, then up to y=23.0)
    _tr_pts(top_cmds, [pad_xy[("U1", "3")], (11.5, 17.0), (15.5, 17.0), (15.5, 23.0), (11.5, 23.0)])
    _tr_pts(top_cmds, [pad_xy[("U2", "3")], (width_mm - 8.5, 23.0)])
    # 3V3 on top connects U1:4 -> right-side 3V3 via (W-13, 19), then inner2 joins (W-13, 19) <-> (W-7, 19) -> U2:4
    _tr_pts(top_cmds, [pad_xy[("U1", "4")], (13.0, 12.5), (width_mm - 13.0, 12.5), (width_mm - 13.0, 19.0)])
    _tr_pts(top_cmds, [pad_xy[("U2", "4")], (width_mm - 7.0, 19.0)])
    # R1:2 -> U2:2 on top along y=8.0
    _tr_pts(top_cmds, [pad_xy[("R1", "2")], (width_mm - 10.0, 8.0), pad_xy[("U2", "2")]])
    # Bottom signal trace SIG1 connecting the two SIG1 vias along y=23.0
    _tr(bot_cmds, (11.5, 23.0), (width_mm - 8.5, 23.0))
    if fine_pitch_stress:
        # Pair adjacent fine-pitch QFN pads (1-2, 3-4, ...) safely outside the QFN body
        cy_q = height_mm * 0.5
        for base in range(1, 24, 2):
            p_a = pad_xy[("U3", str(base))]
            p_b = pad_xy[("U3", str(base + 1))]
            sign = -1.0 if base <= 12 else 1.0
            stub_y = cy_q + sign * 4.1
            _tr_pts(top_cmds, [p_a, (p_a[0], stub_y), (p_b[0], stub_y), p_b])

    # Inner1 (%IPNEG*): solid GND copper plane EXCEPT anti-pads (DARK circles in NEG) and GND thermal reliefs
    i1_cmds: list[str] = []
    for via in vias:
        vx, vy = via["x_mm"], via["y_mm"]
        if via["net_name"] == "GND":
            # In NEG image polarity, DARK thermal aperture draws clearance around spokes -> GND connects!
            i1_cmds.append(f"D11*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")
        else:
            # 1.00 mm DARK anti-pad isolates via from negative GND plane
            i1_cmds.append(f"D10*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")

    # Inner2 (%TF.FilePolarity,Negative*): split plane (left=VCC, right=3V3) + DARK 0.8mm split barrier
    i2_cmds: list[str] = [
        "D12*",
        f"G01X{_g_coord(split_x)}Y0D02*",
        f"X{_g_coord(split_x)}Y{_g_coord(height_mm)}D01*",
    ]
    for via in vias:
        vx, vy = via["x_mm"], via["y_mm"]
        if via["net_name"] == "VCC" and vx < split_x - 0.5:
            i2_cmds.append(f"D11*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")
        elif via["net_name"] == "3V3" and vx > split_x + 0.5:
            i2_cmds.append(f"D11*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")
        else:
            i2_cmds.append(f"D10*\nG01X{_g_coord(vx)}Y{_g_coord(vy)}D03*")

    top_aps = [
        "%ADD10C,0.25000*%",
        "%ADD11R,0.90000X0.90000*%",
        "%ADD12R,0.80000X0.80000*%",
        "%ADD13R,0.22000X0.70000*%",
        "%ADD14C,0.65000*%",
        "%ADD15C,0.12000*%",
        *extra_top_aps,
    ]
    mask_aps = ["%ADD11R,1.00000X1.00000*%", "%ADD12R,0.90000X0.90000*%", "%ADD13R,0.28000X0.76000*%"]
    paste_aps = ["%ADD11R,0.90000X0.90000*%", "%ADD12R,0.80000X0.80000*%", "%ADD13R,0.22000X0.70000*%"]

    pth_lines = [";TYPE=PLATED", "M48", "METRIC,LZ,0000.0000", "T01C0.30000", "%", "G05", "G90", "T01"]
    for via in vias:
        pth_lines.append(f"X{via['x_mm']:.5f}Y{via['y_mm']:.5f}")
    pth_lines.append("M30")

    bom_rows = [
        {"designator": c["designator"], "footprint": footprints[c["footprint_uuid"]]["title"], "lcsc": devices[c["device_uuid"]]["Supplier Part"]}
        for c in components
    ]
    cpl_rows = [
        {"designator": c["designator"], "footprint": footprints[c["footprint_uuid"]]["title"], "x_mm": c["x_mm"], "y_mm": c["y_mm"], "side": c["side"], "rotation_deg": c["rotation_deg"]}
        for c in components
    ]

    neg_macros = ["%AMTHERM*7,0,0,1.20000,0.60000,0.22000,0*%"]
    neg_aps = ["%ADD10C,1.00000*%", "%ADD11THERM*%", "%ADD12C,0.80000*%"]

    files: dict[str, bytes] = {
        "Gerber_BoardOutlineLayer.GKO": _build_outline_gerber(width_mm, height_mm).encode("utf-8"),
        "Gerber_TopLayer.GTL": _build_gerber("TopLayer", top_aps, top_cmds).encode("utf-8"),
        "Gerber_BottomLayer.GBL": _build_gerber("BottomLayer", ["%ADD10C,0.25000*%", "%ADD14C,0.65000*%"], bot_cmds).encode("utf-8"),
        "Gerber_InnerLayer1.G1": _build_gerber("InnerLayer1", neg_aps, i1_cmds, macros=neg_macros, polarity_directive="%IPNEG*%").encode("utf-8"),
        "Gerber_InnerLayer2.G2": _build_gerber("InnerLayer2", neg_aps, i2_cmds, macros=neg_macros, polarity_directive="%TF.FilePolarity,Negative*%").encode("utf-8"),
        "Gerber_TopSolderMaskLayer.GTS": _build_gerber("TopSolderMaskLayer", mask_aps, gts_cmds).encode("utf-8"),
        "Gerber_TopPasteMaskLayer.GTP": _build_gerber("TopPasteMaskLayer", paste_aps, gtp_cmds).encode("utf-8"),
        "Drill_PTH_Through.DRL": ("\n".join(pth_lines) + "\n").encode("utf-8"),
        "BOM_Board1.xlsx": _build_bom_xlsx(bom_rows),
        "PickAndPlace_PCB1.csv": _build_cpl_utf16(cpl_rows),
    }
    zip_path = _write_zip_bytes(root / "fab_clean.zip", files)
    return proj_dir, zip_path, files


class TestMilestone5StressAndNegativePlane(unittest.TestCase):
    def test_suite_a_dual_sided_2l_bottom_smt_and_slot_cutout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jlc_m5_a_") as tmp:
            tmp_path = Path(tmp)
            proj_dir, clean_zip, files = _create_dual_sided_2layer_fixture(tmp_path)
            out_clean = tmp_path / "out_clean"
            code, vf, _ = run_verification(
                project_path=proj_dir,
                truth_path=None,
                package_path=clean_zip,
                out_dir=out_clean,
                report_format="all",
                overlay_format="none",
            )
            self.assertEqual(code, EXIT_PASS, msg=json.dumps(vf, indent=2))
            self.assertEqual(vf["layer_count"], 2)
            self.assertEqual(vf["findings"], [])
            for sc, fn in (
                ("design_truth", "design_truth.json"),
                ("fab_package_index", "fab_package_index.json"),
                ("verify_findings", "verify_findings.json"),
                ("agent_report", "agent_report.json"),
            ):
                self.assertEqual(validate_contracts.validate_instance(sc, out_clean / fn), [])
            html_txt = (out_clean / "report.html").read_text(encoding="utf-8")
            self.assertIn('"bottom"', html_txt)

            dt = json.loads((out_clean / "design_truth.json").read_text(encoding="utf-8"))
            pad_xy_a = {(p["designator"], p["pad_number"]): (float(p["x_mm"]), float(p["y_mm"])) for p in dt["pads"] if p.get("designator")}
            p_c2_1 = pad_xy_a[("C2", "1")]
            p_c2_2 = pad_xy_a[("C2", "2")]
            p_r2_1 = pad_xy_a[("R2", "1")]

            # Negative tests specifically exercising bottom-side mirror/mask/paste/copper rules
            # 1. Bottom CPL rotation mismatch on U2 (270 -> 0)
            mut_rot = dict(files)
            mut_rot["PickAndPlace_PCB1.csv"] = files["PickAndPlace_PCB1.csv"].decode("utf-16").replace(
                "U2\tSOT-23-ASYM\t20.0000mm\t12.0000mm\tBottomLayer\t270.0",
                "U2\tSOT-23-ASYM\t20.0000mm\t12.0000mm\tBottomLayer\t0.0",
            ).encode("utf-16")
            mzip = _write_zip_bytes(tmp_path / "mut_rot.zip", mut_rot)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_rot", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "cpl" and f["layer"] == "bottom" and "U2" in f["designators"] for f in mvf["findings"]))

            # 2. Bottom CPL side flip (BottomLayer -> TopLayer on R2)
            mut_side = dict(files)
            mut_side["PickAndPlace_PCB1.csv"] = files["PickAndPlace_PCB1.csv"].decode("utf-16").replace(
                "R2\tR0603\t32.0000mm\t12.0000mm\tBottomLayer\t0.0",
                "R2\tR0603\t32.0000mm\t12.0000mm\tTopLayer\t0.0",
            ).encode("utf-16")
            mzip = _write_zip_bytes(tmp_path / "mut_side.zip", mut_side)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_side", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "cpl" and f["severity"] == "fatal" and "R2" in f["designators"] for f in mvf["findings"]))

            # 3. Bottom solder mask (GBS) missing pad flash for C2:1
            mut_mask = dict(files)
            coord_tok = f"X{_g_coord(p_c2_1[0])}Y{_g_coord(p_c2_1[1])}D03"
            gbs_lines = [ln for ln in files["Gerber_BottomSolderMaskLayer.GBS"].decode("utf-8").splitlines() if coord_tok not in ln]
            mut_mask["Gerber_BottomSolderMaskLayer.GBS"] = ("\n".join(gbs_lines) + "\n").encode("utf-8")
            mzip = _write_zip_bytes(tmp_path / "mut_gbs.zip", mut_mask)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_gbs", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "pad_mask" and f["layer"] == "bottom" and f["severity"] == "fatal" and "C2" in f["designators"] for f in mvf["findings"]))

            # 4. Bottom paste (GBP) missing aperture for R2:1
            mut_paste = dict(files)
            coord_tok_p = f"X{_g_coord(p_r2_1[0])}Y{_g_coord(p_r2_1[1])}D03"
            gbp_lines = [ln for ln in files["Gerber_BottomPasteMaskLayer.GBP"].decode("utf-8").splitlines() if coord_tok_p not in ln]
            mut_paste["Gerber_BottomPasteMaskLayer.GBP"] = ("\n".join(gbp_lines) + "\n").encode("utf-8")
            mzip = _write_zip_bytes(tmp_path / "mut_gbp.zip", mut_paste)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_gbp", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "stencil" and f["layer"] == "bottom" and "R2" in f["designators"] for f in mvf["findings"]))

            # 5. Missing GBP file completely
            mut_no_gbp = {k: v for k, v in files.items() if k != "Gerber_BottomPasteMaskLayer.GBP"}
            mzip = _write_zip_bytes(tmp_path / "mut_nogbp.zip", mut_no_gbp)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_nogbp", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "stencil" and f["layer"] == "bottom" for f in mvf["findings"]))

            # 6. Bottom copper (GBL) broken trace (open VCC to C2:1)
            mut_open = dict(files)
            gbl_txt = files["Gerber_BottomLayer.GBL"].decode("utf-8").replace(
                f"X{_g_coord(p_c2_1[0])}Y{_g_coord(p_c2_1[1])}D01*",
                f"X{_g_coord(p_c2_1[0])}Y{_g_coord(p_c2_1[1])}D02*",
            )
            mut_open["Gerber_BottomLayer.GBL"] = gbl_txt.encode("utf-8")
            mzip = _write_zip_bytes(tmp_path / "mut_b_open.zip", mut_open)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_bopen", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "net_open" and "VCC" in f["net_names"] for f in mvf["findings"]))

            # 7. Bottom copper (GBL) bridged trace (short VCC and GND on bottom)
            mut_short = dict(files)
            gbl_short = files["Gerber_BottomLayer.GBL"].decode("utf-8").replace(
                "M02*",
                f"D10*\nG01X{_g_coord(p_c2_1[0])}Y{_g_coord(p_c2_1[1])}D02*\nX{_g_coord(p_c2_2[0])}Y{_g_coord(p_c2_2[1])}D01*\nM02*",
            )
            mut_short["Gerber_BottomLayer.GBL"] = gbl_short.encode("utf-8")
            mzip = _write_zip_bytes(tmp_path / "mut_b_short.zip", mut_short)
            ec, mvf, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=mzip, out_dir=tmp_path / "o_bshort", report_format="json", overlay_format="none")
            self.assertEqual(ec, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "net_short" and f["layer"] == "bottom" and {"GND", "VCC"} <= set(f["net_names"]) for f in mvf["findings"]))

    def test_suite_b_4l_negative_planes_thermal_antipad_split_and_pillow_parity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jlc_m5_b_") as tmp:
            tmp_path = Path(tmp)
            proj_dir, clean_zip, files = _create_4layer_negative_plane_fixture(tmp_path)

            parsed = load_fabrication_package(clean_zip)
            self.assertEqual(
                parsed.copper_polarity_by_layer,
                {"top": "POS", "bottom": "POS", "inner1": "NEG", "inner2": "NEG"},
            )

            ec, vf, _ = run_verification(
                project_path=proj_dir,
                truth_path=None,
                package_path=clean_zip,
                out_dir=tmp_path / "out_clean",
                report_format="json",
                overlay_format="none",
            )
            self.assertEqual(ec, EXIT_PASS, msg=json.dumps(vf, indent=2))
            self.assertEqual(vf["findings"], [])

            # Defect 1: Delete anti-pad around SIG1 via (11.5, 23.0) on %IPNEG* Inner1 -> GND/SIG1 short
            mut_ap = dict(files)
            mut_ap["Gerber_InnerLayer1.G1"] = files["Gerber_InnerLayer1.G1"].decode("utf-8").replace(
                f"D10*\nG01X{_g_coord(11.5)}Y{_g_coord(23.0)}D03*",
                "",
            ).encode("utf-8")
            ap_zip = _write_zip_bytes(tmp_path / "mut_antipad.zip", mut_ap)
            ec1, vf1, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=ap_zip, out_dir=tmp_path / "o_ap", report_format="json", overlay_format="none")
            self.assertEqual(ec1, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "net_short" and {"GND", "SIG1"} <= set(f["net_names"]) for f in vf1["findings"]))

            # Pillow fallback parity check for negative planes (clean pass + fine-pass short)
            with patch.object(check_connectivity, "cv2", None):
                ec_p0, vf_p0, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=clean_zip, out_dir=tmp_path / "o_pil_clean", report_format="json", overlay_format="none")
                self.assertEqual(ec_p0, EXIT_PASS)
                self.assertEqual(vf_p0["findings"], [])

                ec_p1, vf_p1, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=ap_zip, out_dir=tmp_path / "o_pil_ap", report_format="json", overlay_format="none")
                self.assertEqual(ec_p1, EXIT_DEFECT)
                self.assertTrue(any(f["check_type"] == "net_short" and {"GND", "SIG1"} <= set(f["net_names"]) for f in vf_p1["findings"]))

            # Defect 2: Replace GND thermal relief (D11*) at (8.5, 19.0) with full anti-pad (D10*) -> net_open on GND
            mut_th = dict(files)
            mut_th["Gerber_InnerLayer1.G1"] = files["Gerber_InnerLayer1.G1"].decode("utf-8").replace(
                f"D11*\nG01X{_g_coord(8.5)}Y{_g_coord(19.0)}D03*",
                f"D10*\nG01X{_g_coord(8.5)}Y{_g_coord(19.0)}D03*",
            ).encode("utf-8")
            th_zip = _write_zip_bytes(tmp_path / "mut_th.zip", mut_th)
            ec2, vf2, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=th_zip, out_dir=tmp_path / "o_th", report_format="json", overlay_format="none")
            self.assertEqual(ec2, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "net_open" and "GND" in f["net_names"] for f in vf2["findings"]))

            # Defect 3: Remove split-plane barrier line on %TF.FilePolarity,Negative* Inner2 -> 3V3/VCC short
            mut_sp = dict(files)
            mut_sp["Gerber_InnerLayer2.G2"] = files["Gerber_InnerLayer2.G2"].decode("utf-8").replace(
                f"X{_g_coord(20.0)}Y{_g_coord(30.0)}D01*",
                f"X{_g_coord(20.0)}Y{_g_coord(30.0)}D02*",
            ).encode("utf-8")
            sp_zip = _write_zip_bytes(tmp_path / "mut_sp.zip", mut_sp)
            ec3, vf3, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=sp_zip, out_dir=tmp_path / "o_sp", report_format="json", overlay_format="none")
            self.assertEqual(ec3, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] == "net_short" and {"3V3", "VCC"} <= set(f["net_names"]) for f in vf3["findings"]))

            # Defect 4: Strip %IPNEG* polarity header from Inner1 -> polarity mismatch caught cleanly
            mut_pol = dict(files)
            mut_pol["Gerber_InnerLayer1.G1"] = files["Gerber_InnerLayer1.G1"].decode("utf-8").replace("%IPNEG*%\n", "").encode("utf-8")
            pol_zip = _write_zip_bytes(tmp_path / "mut_pol.zip", mut_pol)
            ec4, vf4, _ = run_verification(project_path=proj_dir, truth_path=None, package_path=pol_zip, out_dir=tmp_path / "o_pol", report_format="json", overlay_format="none")
            self.assertEqual(ec4, EXIT_DEFECT)
            self.assertTrue(any(f["check_type"] in {"net_open", "net_short"} and f["severity"] == "fatal" for f in vf4["findings"]))

    def test_suite_c_board_c_lite_clean_export_e2e_and_readonly(self) -> None:
        board_c_proj = ROOT_DIR / "examples" / "board_c_variant" / "project"
        board_c_zip = ROOT_DIR / "examples" / "board_c_variant" / "fab_default_clean.zip"
        proj_sha0 = compute_path_sha256(board_c_proj)
        zip_sha0 = compute_path_sha256(board_c_zip)

        with tempfile.TemporaryDirectory(prefix="jlc_m5_c_") as tmp:
            tmp_path = Path(tmp)
            lite_zip = tmp_path / "fab_lite_clean.zip"
            dnp_set = {"C1", "R1", "R2"}

            with zipfile.ZipFile(board_c_zip, "r") as zin, zipfile.ZipFile(lite_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    raw = zin.read(info.filename)
                    low = info.filename.lower()
                    if low.endswith(".xlsx") and "bom" in low:
                        wb = openpyxl.load_workbook(io.BytesIO(raw))
                        ws = wb.active
                        # Remove DNP designators cleanly from BOM sheet
                        header_idx = None
                        des_col = None
                        qty_col = None
                        for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                            vals = [str(v).strip().lower() if v is not None else "" for v in row]
                            if "designator" in vals:
                                header_idx = r_idx
                                des_col = vals.index("designator") + 1
                                for q_name in ("quantity", "qty", "数量"):
                                    if q_name in vals:
                                        qty_col = vals.index(q_name) + 1
                                        break
                                break
                        assert header_idx is not None and des_col is not None
                        for r_idx in range(ws.max_row, header_idx, -1):
                            val = ws.cell(r_idx, des_col).value
                            if val is None:
                                continue
                            toks = [t.strip() for t in str(val).replace(";", ",").split(",") if t.strip()]
                            kept = [t for t in toks if t not in dnp_set]
                            if not kept:
                                ws.delete_rows(r_idx, 1)
                            elif len(kept) != len(toks):
                                ws.cell(r_idx, des_col, ", ".join(kept))
                                if qty_col is not None:
                                    ws.cell(r_idx, qty_col, len(kept))
                        buf = io.BytesIO()
                        wb.save(buf)
                        raw = buf.getvalue()
                    elif low.endswith(".csv") and "pickandplace" in low:
                        txt = raw.decode("utf-16")
                        lines = txt.splitlines()
                        hdr = lines[0]
                        kept_lines = [hdr]
                        for ln in lines[1:]:
                            des = ln.split("\t")[0].strip().strip('"') if ln.strip() else ""
                            if des not in dnp_set:
                                kept_lines.append(ln)
                        raw = ("\n".join(kept_lines) + "\n").encode("utf-16")
                    zout.writestr(info.filename, raw)

            ec_lite, vf_lite, _ = run_verification(
                project_path=board_c_proj,
                truth_path=None,
                package_path=lite_zip,
                out_dir=tmp_path / "out_lite",
                variant="lite",
                report_format="all",
                overlay_format="none",
            )
            self.assertEqual(ec_lite, EXIT_PASS, msg=json.dumps(vf_lite, indent=2))
            self.assertEqual(vf_lite["findings"], [])
            self.assertEqual(vf_lite["variant"], "lite")
            for sc, fn in (
                ("design_truth", "design_truth.json"),
                ("fab_package_index", "fab_package_index.json"),
                ("verify_findings", "verify_findings.json"),
                ("agent_report", "agent_report.json"),
            ):
                self.assertEqual(validate_contracts.validate_instance(sc, tmp_path / "out_lite" / fn), [])

            ec_def, vf_def, _ = run_verification(
                project_path=board_c_proj,
                truth_path=None,
                package_path=lite_zip,
                out_dir=tmp_path / "out_def",
                variant="default",
                report_format="json",
                overlay_format="none",
            )
            self.assertEqual(ec_def, EXIT_DEFECT)
            missing_refs = sorted({ref for f in vf_def["findings"] for ref in f.get("designators", [])})
            self.assertEqual(missing_refs, ["C1", "R1", "R2"])

        self.assertEqual(compute_path_sha256(board_c_proj), proj_sha0)
        self.assertEqual(compute_path_sha256(board_c_zip), zip_sha0)

    def test_suite_d_large_140x90mm_fine_pitch_negative_plane_memory_stress(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jlc_m5_d_") as tmp:
            tmp_path = Path(tmp)
            proj_dir, stress_zip, _ = _create_4layer_negative_plane_fixture(
                tmp_path, width_mm=140.0, height_mm=90.0, fine_pitch_stress=True
            )
            env = os.environ.copy()
            existing_pp = env.get("PYTHONPATH")
            env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
            out_dir = tmp_path / "out_stress"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "jlc_fab_verify",
                    "--project",
                    str(proj_dir),
                    "--package",
                    str(stress_zip),
                    "--out",
                    str(out_dir),
                    "--report-format",
                    "json",
                    "--overlay-format",
                    "none",
                ],
                cwd=str(ROOT_DIR),
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                EXIT_PASS,
                msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            vf = json.loads((out_dir / "verify_findings.json").read_text(encoding="utf-8"))
            self.assertEqual(vf["findings"], [])
            peak_mb = float(vf["summary"]["peak_memory_mb"])
            self.assertGreater(peak_mb, 0.0)
            self.assertLess(peak_mb, 500.0)

    def test_negative_plane_masks_schema_dict_cutouts_on_both_backends(self) -> None:
        truth_cutout = {
            "board_outline_mm": [[0.0, 0.0], [20.0, 0.0], [20.0, 20.0], [0.0, 20.0]],
            "cutouts": [
                {
                    "cutout_id": "C1",
                    "polygon_mm": [[6.0, 6.0], [14.0, 6.0], [14.0, 14.0], [6.0, 14.0]],
                }
            ],
        }
        outline, cutouts = check_connectivity._extract_board_polygons_mm(truth_cutout)
        self.assertEqual(len(outline), 4)
        self.assertEqual(len(cutouts), 1)
        align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0}

        if check_connectivity.cv2 is not None:
            bmp_cv = check_connectivity._render_copper_layer_1bit(
                200,
                200,
                0.0,
                0.0,
                100.0,
                [],
                align,
                image_polarity="NEG",
                board_outline_mm=outline,
                board_cutouts_mm=cutouts,
            )
            self.assertEqual(int(bmp_cv[20, 20]), 255)
            self.assertEqual(int(bmp_cv[100, 100]), 0)

        with patch.object(check_connectivity, "cv2", None):
            bmp_pil = check_connectivity._render_copper_layer_1bit(
                200,
                200,
                0.0,
                0.0,
                100.0,
                [],
                align,
                image_polarity="NEG",
                board_outline_mm=outline,
                board_cutouts_mm=cutouts,
            )
            self.assertGreater(int(bmp_pil[20, 20]), 0)
            self.assertEqual(int(bmp_pil[100, 100]), 0)


if __name__ == "__main__":
    unittest.main()

"""Generate deterministic README visual showcase PNGs from real Board-B runs."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
TESTS_DIR = ROOT_DIR / "tests"
for entry in (ROOT_DIR, SRC_DIR, TESTS_DIR):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import mutation_suite as ms  # noqa: E402
from jlc_fab_verify.aligner import align_package_to_truth  # noqa: E402
from jlc_fab_verify.exit_codes import EXIT_DEFECT, EXIT_PASS  # noqa: E402
from jlc_fab_verify.fab_parser import load_fabrication_package  # noqa: E402
from jlc_fab_verify.runner import run_verification  # noqa: E402
from jlc_fab_verify.safety import compute_path_sha256  # noqa: E402
from jlc_fab_verify.truth_extractor import extract_design_truth  # noqa: E402

BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
DEFAULT_ASSETS_DIR = ROOT_DIR / "docs" / "assets"


def _save_optimized_png(src: Path, dst: Path, *, max_width: int = 1200) -> int:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_h = max(1, int(round(img.height * ratio)))
            img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
        img.save(dst, format="PNG", optimize=True)
    return dst.stat().st_size


def generate_assets(assets_dir: Path = DEFAULT_ASSETS_DIR) -> dict[str, Any]:
    """Generate clean overlay, defect overlay, and defect crop PNGs read-only."""
    project_dir = BOARD_B_DIR / "project"
    package_zip = BOARD_B_DIR / "fab_clean.zip"
    proj_sha0 = compute_path_sha256(project_dir)
    pkg_sha0 = compute_path_sha256(package_zip)

    dt = extract_design_truth(project_dir)
    pads_by_key = {(str(p["designator"]), str(p["pad_number"])): p for p in dt["pads"]}
    pkg_idx = align_package_to_truth(dt, load_fabrication_package(package_zip))
    al = pkg_idx["alignment"]
    dx, dy = float(al["dx_mm"]), float(al["dy_mm"])

    p_u1_32 = pads_by_key[("U1", "32")]
    p_u1_33 = pads_by_key[("U1", "33")]
    p_j2_1 = pads_by_key[("J2", "1")]

    with tempfile.TemporaryDirectory(prefix="jlc_readme_assets_") as tmp:
        tmp_path = Path(tmp)

        # 1. Clean baseline Top overlay
        clean_out = tmp_path / "clean_out"
        c_code, _, _ = run_verification(
            project_path=project_dir,
            truth_path=None,
            package_path=package_zip,
            out_dir=clean_out,
            report_format="json",
            overlay_format="png",
        )
        if c_code != EXIT_PASS:
            raise RuntimeError(f"Expected clean Board-B PASS, got exit_code={c_code}")
        clean_png_size = _save_optimized_png(
            clean_out / "overlay_top.png",
            assets_dir / "board_b_clean_overlay.png",
        )

        # 2. Compound fatal defects overlay + crop (copper short + missing drill + CPL rot 90)
        mut_zip = tmp_path / "board_b_compound.zip"

        def _mutate_nested(files: dict[str, bytes]) -> None:
            files["Gerber_TopLayer.GTL"] = ms.mutate_gerber_add_bridge(
                files["Gerber_TopLayer.GTL"].decode("utf-8"),
                p_u1_32["x_mm"] - dx,
                p_u1_32["y_mm"] - dy,
                p_u1_33["x_mm"] - dx,
                p_u1_33["y_mm"] - dy,
                width_mm=0.20,
            ).encode("utf-8")
            new_main, _ = ms.mutate_excellon_delete_hole(
                files["Drill_PTH_Through.DRL"].decode("utf-8"),
                p_j2_1["x_mm"] - dx,
                p_j2_1["y_mm"] - dy,
            )
            files["Drill_PTH_Through.DRL"] = new_main.encode("utf-8")
            if "Drill_PTH_Through_Via.DRL" in files:
                new_via, _ = ms.mutate_excellon_delete_hole(
                    files["Drill_PTH_Through_Via.DRL"].decode("utf-8"),
                    p_j2_1["x_mm"] - dx,
                    p_j2_1["y_mm"] - dy,
                )
                files["Drill_PTH_Through_Via.DRL"] = new_via.encode("utf-8")

        ms.build_mutated_zip(
            package_zip,
            mut_zip,
            nested_mutator=_mutate_nested,
            cpl_mutator=lambda raw: ms.mutate_cpl_rotate_component(raw, "U1", 90.0),
            pygerber_mode="auto",
        )

        def_out = tmp_path / "def_out"
        d_code, d_vf, _ = run_verification(
            project_path=project_dir,
            truth_path=None,
            package_path=mut_zip,
            out_dir=def_out,
            report_format="json",
            overlay_format="png",
        )
        if d_code != EXIT_DEFECT or not d_vf or not d_vf.get("findings"):
            raise RuntimeError(f"Expected defect Board-B FAIL, got exit_code={d_code}")

        defect_png_size = _save_optimized_png(
            def_out / "overlay_top.png",
            assets_dir / "board_b_defect_overlay.png",
        )
        findings = d_vf["findings"]
        chosen = next(
            (f for f in findings if f.get("check_type") == "net_short" and f.get("evidence_crop_path")),
            next(f for f in findings if f.get("evidence_crop_path")),
        )
        crop_src = def_out / str(chosen["evidence_crop_path"])
        crop_png_size = _save_optimized_png(
            crop_src,
            assets_dir / "board_b_defect_crop.png",
            max_width=800,
        )

    if compute_path_sha256(project_dir) != proj_sha0 or compute_path_sha256(package_zip) != pkg_sha0:
        raise RuntimeError("Read-only invariant violated on examples/board_b_4layer!")

    return {
        "board_b_clean_overlay.png": clean_png_size,
        "board_b_defect_overlay.png": defect_png_size,
        "board_b_defect_crop.png": crop_png_size,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate README showcase PNG assets.")
    parser.add_argument("--out", type=Path, default=DEFAULT_ASSETS_DIR)
    args = parser.parse_args(argv)
    sizes = generate_assets(args.out)
    for name, sz in sizes.items():
        print(f"[generate_readme_assets] wrote '{args.out / name}' ({sz} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

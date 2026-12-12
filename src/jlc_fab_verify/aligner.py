"""Rigid-body alignment and dynamic error budget computation (Phase 2)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from .fab_parser import ParsedFabPackage


class AlignmentError(Exception):
    """Raised when rigid-body alignment lacks sufficient geometry anchors."""


def compute_dynamic_thresholds(max_residual_mm: float) -> dict[str, float]:
    """Compute verification thresholds dynamically from rigid registration residual."""
    if max_residual_mm <= 0.02:
        geom_tol = 0.05
    else:
        geom_tol = max(0.10, 2.0 * max_residual_mm)

    return {
        "pad_mask_mm": round(geom_tol, 6),
        "stencil_mm": round(geom_tol, 6),
        "drill_mm": round(geom_tol, 6),
        "cpl_mm": 0.12,
        "cpl_deg": 2.0,
    }


def transform_point(
    x_mm: float,
    y_mm: float,
    alignment: dict[str, Any],
) -> tuple[float, float]:
    """Apply strict rigid transformation (no scaling) from fab frame into design truth frame."""
    rad = math.radians(float(alignment.get("rotation_deg", 0.0)))
    ca, sa = math.cos(rad), math.sin(rad)
    dx = float(alignment.get("dx_mm", 0.0))
    dy = float(alignment.get("dy_mm", 0.0))
    nx = x_mm * ca - y_mm * sa + dx
    ny = x_mm * sa + y_mm * ca + dy
    return (round(nx, 6), round(ny, 6))


def _bbox_from_points(pts: np.ndarray) -> tuple[float, float, float, float] | None:
    if len(pts) == 0:
        return None
    x0, y0 = float(np.min(pts[:, 0])), float(np.min(pts[:, 1]))
    x1, y1 = float(np.max(pts[:, 0])), float(np.max(pts[:, 1]))
    return (x0, y0, x1, y1)


def _truth_outline_bbox(design_truth: dict[str, Any]) -> tuple[float, float, float, float] | None:
    outline_pts = design_truth.get("board_outline_mm") or []
    if len(outline_pts) >= 3:
        arr = np.asarray(outline_pts, dtype=float)
        return _bbox_from_points(arr)
    return None


def _select_anchor_clouds(
    design_truth: dict[str, Any],
    parsed_fab: ParsedFabPackage,
) -> tuple[np.ndarray, np.ndarray, str]:
    truth_drills = [
        (float(v["x_mm"]), float(v["y_mm"])) for v in design_truth.get("vias", [])
    ] + [
        (float(p["x_mm"]), float(p["y_mm"]))
        for p in design_truth.get("pads", [])
        if float(p.get("hole_diameter_mm", 0.0)) > 0.0
    ]
    fab_drills = [
        (float(h.x_mm), float(h.y_mm))
        for h in (parsed_fab.drills_pth + parsed_fab.drills_npth)
    ]
    if len(truth_drills) >= 3 and len(fab_drills) >= 3:
        return np.asarray(truth_drills, dtype=float), np.asarray(fab_drills, dtype=float), "drills"

    truth_pads = [
        (float(p["x_mm"]), float(p["y_mm"]))
        for p in design_truth.get("pads", [])
        if p.get("layer") in {"top", "multi"}
    ]
    fab_flashes = [
        (float(f.x_mm), float(f.y_mm))
        for f in parsed_fab.flashes_by_layer.get("top_mask", [])
    ]
    if not fab_flashes:
        truth_pads = [
            (float(p["x_mm"]), float(p["y_mm"]))
            for p in design_truth.get("pads", [])
            if p.get("layer") in {"bottom", "multi"}
        ]
        fab_flashes = [
            (float(f.x_mm), float(f.y_mm))
            for f in parsed_fab.flashes_by_layer.get("bottom_mask", [])
        ]
    if len(truth_pads) >= 3 and len(fab_flashes) >= 3:
        return np.asarray(truth_pads, dtype=float), np.asarray(fab_flashes, dtype=float), "mask"

    truth_outline = [
        (float(pt[0]), float(pt[1])) for pt in design_truth.get("board_outline_mm", [])
    ]
    fab_outline = [(float(pt[0]), float(pt[1])) for pt in parsed_fab.outline_points]
    if len(truth_outline) >= 3 and len(fab_outline) >= 3:
        return np.asarray(truth_outline, dtype=float), np.asarray(fab_outline, dtype=float), "outline"

    raise AlignmentError(
        "Insufficient matching anchors (need >= 3 drills, mask flashes, or outline vertices) "
        "to perform rigid-body alignment."
    )


def _nearest_distances(
    src: np.ndarray,
    dst: np.ndarray,
    *,
    chunk_size: int = 512,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute nearest destination index and Euclidean distance for each source point."""
    n_src = len(src)
    if n_src == 0:
        return np.empty(0, dtype=np.intp), np.empty(0, dtype=float)
    step = max(1, int(chunk_size))
    nn_idx = np.empty(n_src, dtype=np.intp)
    nn_dist = np.empty(n_src, dtype=float)
    for start in range(0, n_src, step):
        end = min(n_src, start + step)
        diff = src[start:end, None, :] - dst[None, :, :]
        sq_dists = np.sum(diff * diff, axis=2)
        chunk_idx = np.argmin(sq_dists, axis=1)
        nn_idx[start:end] = chunk_idx
        nn_dist[start:end] = np.sqrt(sq_dists[np.arange(end - start), chunk_idx])
    return nn_idx, nn_dist


def _solve_rigid_2d(p_src: np.ndarray, q_dst: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Solve exact 2D rigid transform (R, t) with det(R)=+1 minimizing ||R@p + t - q||."""
    p_mean = np.mean(p_src, axis=0)
    q_mean = np.mean(q_dst, axis=0)
    p_c = p_src - p_mean
    q_c = q_dst - q_mean
    cov = p_c.T @ q_c
    u, _, vt = np.linalg.svd(cov)
    r = vt.T @ u.T
    if np.linalg.det(r) < 0.0:
        vt_fixed = vt.copy()
        vt_fixed[-1, :] *= -1.0
        r = vt_fixed.T @ u.T
    t = q_mean - (r @ p_mean)
    return r, t


def _apply_rigid(pts: np.ndarray, r: np.ndarray, t: np.ndarray) -> np.ndarray:
    return (pts @ r.T) + t


def compute_rigid_alignment(
    design_truth: dict[str, Any],
    parsed_fab: ParsedFabPackage,
) -> dict[str, Any]:
    """Compute rigid-body alignment (translation + rotation, no scale > 0.1%)."""
    truth_pts, fab_pts, anchor_kind = _select_anchor_clouds(design_truth, parsed_fab)

    truth_bbox = _truth_outline_bbox(design_truth)
    if truth_bbox is not None and len(parsed_fab.outline_points) >= 3:
        # Initial centroid translation avoids bbox axis distortion under rotation
        t_center = np.mean(truth_pts, axis=0)
        f_center = np.mean(fab_pts, axis=0)
    elif truth_bbox is not None and parsed_fab.outline_bbox_mm is not None:
        t_center = np.array(
            [(truth_bbox[0] + truth_bbox[2]) * 0.5, (truth_bbox[1] + truth_bbox[3]) * 0.5],
            dtype=float,
        )
        fb = parsed_fab.outline_bbox_mm
        f_center = np.array([(fb[0] + fb[2]) * 0.5, (fb[1] + fb[3]) * 0.5], dtype=float)
    else:
        t_center = np.mean(truth_pts, axis=0)
        f_center = np.mean(fab_pts, axis=0)

    r_cur = np.eye(2, dtype=float)
    t_cur = t_center - f_center

    t_bbox_arr = _bbox_from_points(truth_pts)
    diag = (
        math.hypot(t_bbox_arr[2] - t_bbox_arr[0], t_bbox_arr[3] - t_bbox_arr[1])
        if t_bbox_arr is not None
        else 50.0
    )

    for iteration in range(20):
        transformed = _apply_rigid(fab_pts, r_cur, t_cur)
        nn_idx, nn_dist = _nearest_distances(transformed, truth_pts)
        if iteration == 0:
            gate = max(2.0, 0.05 * diag)
            inlier_mask = nn_dist <= gate
        else:
            med = float(np.median(nn_dist))
            gate = min(1.0, max(0.05, 3.0 * med))
            inlier_mask = nn_dist <= gate
            if int(np.sum(inlier_mask)) < 3:
                inlier_mask = nn_dist <= max(0.5, 5.0 * med)

        if int(np.sum(inlier_mask)) < 3:
            break

        r_new, t_new = _solve_rigid_2d(fab_pts[inlier_mask], truth_pts[nn_idx[inlier_mask]])
        delta_t = float(np.linalg.norm(t_new - t_cur))
        delta_r = float(np.linalg.norm(r_new - r_cur))
        r_cur, t_cur = r_new, t_new
        if delta_t < 1e-7 and delta_r < 1e-7:
            break

    final_pts = _apply_rigid(fab_pts, r_cur, t_cur)
    nn_idx, nn_dist = _nearest_distances(final_pts, truth_pts)
    inliers_tight = nn_dist <= 0.05
    inliers_broad = nn_dist <= 0.5
    tight_ratio = float(np.mean(inliers_tight)) if len(nn_dist) > 0 else 0.0
    matched_ratio = float(np.mean(inliers_broad)) if len(nn_dist) > 0 else 0.0

    # Independent scale audit (NEVER applied to coordinates)
    scale_candidates: list[float] = []
    aligned_outline_bbox: tuple[float, float, float, float] | None = None
    if truth_bbox is not None:
        tw = max(0.0, truth_bbox[2] - truth_bbox[0])
        th = max(0.0, truth_bbox[3] - truth_bbox[1])
        if len(parsed_fab.outline_points) >= 3:
            aligned_outline = _apply_rigid(
                np.asarray(parsed_fab.outline_points, dtype=float), r_cur, t_cur
            )
            aligned_outline_bbox = _bbox_from_points(aligned_outline)
        else:
            aligned_outline_bbox = parsed_fab.outline_bbox_mm
        if aligned_outline_bbox is not None and tw > 0.0 and th > 0.0:
            fw = max(0.0, aligned_outline_bbox[2] - aligned_outline_bbox[0])
            fh = max(0.0, aligned_outline_bbox[3] - aligned_outline_bbox[1])
            if fw > 0.0 and fh > 0.0:
                sx, sy = tw / fw, th / fh
                if anchor_kind == "outline":
                    scale_candidates.extend([sx, sy])
                elif abs(sx - 1.0) > 0.001 and abs(sy - 1.0) > 0.001 and (sx - 1.0) * (sy - 1.0) > 0.0:
                    # Only flag outline scale when anchors are drills/mask AND outline is uniformly scaled
                    scale_candidates.extend([sx, sy])

    rms_mask = inliers_tight if (tight_ratio >= 0.75 and int(np.sum(inliers_tight)) >= 3) else inliers_broad
    if int(np.sum(rms_mask)) >= 3:
        p_matched = fab_pts[rms_mask]
        q_matched = truth_pts[nn_idx[rms_mask]]
        rms_fab = float(np.sqrt(np.mean(np.sum((p_matched - np.mean(p_matched, axis=0)) ** 2, axis=1))))
        rms_truth = float(np.sqrt(np.mean(np.sum((q_matched - np.mean(q_matched, axis=0)) ** 2, axis=1))))
        if rms_fab > 1e-6:
            scale_candidates.append(rms_truth / rms_fab)

    if scale_candidates:
        scale_factor = max(scale_candidates, key=lambda s: abs(s - 1.0))
    else:
        scale_factor = 1.0

    if tight_ratio >= 0.75 and int(np.sum(inliers_tight)) >= 3:
        max_residual_mm = float(np.max(nn_dist[inliers_tight]))
    elif matched_ratio >= 0.5 and int(np.sum(inliers_broad)) > 0:
        max_residual_mm = float(np.max(nn_dist[inliers_broad]))
    else:
        max_residual_mm = float(np.median(nn_dist)) if len(nn_dist) > 0 else 999.0

    if anchor_kind == "outline" and truth_bbox is not None and abs(scale_factor - 1.0) <= 0.001 and aligned_outline_bbox is not None:
        corner_res = max(
            abs(truth_bbox[0] - aligned_outline_bbox[0]),
            abs(truth_bbox[1] - aligned_outline_bbox[1]),
            abs(truth_bbox[2] - aligned_outline_bbox[2]),
            abs(truth_bbox[3] - aligned_outline_bbox[3]),
        )
        max_residual_mm = max(max_residual_mm, float(corner_res))

    rotation_deg = round(math.degrees(math.atan2(float(r_cur[1, 0]), float(r_cur[0, 0]))), 6)
    if rotation_deg == -0.0:
        rotation_deg = 0.0
    dx_mm = round(float(t_cur[0]), 6)
    dy_mm = round(float(t_cur[1]), 6)
    scale_factor = round(float(scale_factor), 6)
    max_residual_mm = round(float(max_residual_mm), 6)

    thresholds = compute_dynamic_thresholds(max_residual_mm)
    passed = (
        abs(scale_factor - 1.0) <= 0.001
        and max_residual_mm <= 0.05
        and matched_ratio >= 0.5
    )

    return {
        "dx_mm": 0.0 if dx_mm == -0.0 else dx_mm,
        "dy_mm": 0.0 if dy_mm == -0.0 else dy_mm,
        "rotation_deg": rotation_deg,
        "scale_factor": scale_factor,
        "unit_detected": parsed_fab.unit_detected,
        "max_residual_mm": max_residual_mm,
        "threshold_used": thresholds,
        "passed": passed,
    }


def align_package_to_truth(
    design_truth: dict[str, Any],
    fab_index: dict[str, Any] | ParsedFabPackage,
) -> dict[str, Any]:
    """Compute rigid-body alignment (translation + small rotation, no scale > 0.1%)."""
    from .fab_parser import ParsedFabPackage as _ParsedFabPackage, load_fabrication_package

    if isinstance(fab_index, _ParsedFabPackage):
        parsed_fab = fab_index
    else:
        pkg_path = Path(str(fab_index["package_path"]))
        parsed_fab = load_fabrication_package(pkg_path)

    alignment = compute_rigid_alignment(design_truth, parsed_fab)
    return parsed_fab.to_index_dict(alignment=alignment)

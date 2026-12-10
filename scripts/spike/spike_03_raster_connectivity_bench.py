"""Phase 0 Spike 03: 4-layer 1-bit no-AA raster connectivity & Anti-pad benchmark."""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import math
import sys
import time
import tracemalloc
from bisect import bisect_right
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

try:
    import cv2  # type: ignore
except ImportError:
    cv2 = None


def _get_process_peak_rss_mb() -> float | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()
        fn = getattr(kernel32, "K32GetProcessMemoryInfo", None)
        if fn is None:
            fn = ctypes.windll.psapi.GetProcessMemoryInfo
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        fn.restype = wintypes.BOOL
        if fn(handle, ctypes.byref(counters), counters.cb):
            return round(counters.PeakWorkingSetSize / (1024 * 1024), 2)
    except Exception:
        return None
    return None


class _UnionFind:
    def __init__(self) -> None:
        self.parent: list[int] = []

    def new_root(self) -> int:
        idx = len(self.parent)
        self.parent.append(idx)
        return idx

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int) -> int:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        self.parent[rb] = ra
        return ra


def _mm_to_px(x_mm: float, y_mm: float, origin_x_mm: float, origin_y_mm: float, um_per_px: float) -> tuple[int, int]:
    px_per_mm = 1000.0 / um_per_px
    return (
        int(round((x_mm - origin_x_mm) * px_per_mm)),
        int(round((y_mm - origin_y_mm) * px_per_mm)),
    )


def _render_layer_1bit(
    width_px: int,
    height_px: int,
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
    ops: list[dict[str, Any]],
) -> np.ndarray:
    """Render ordered DARK/CLEAR primitives onto a strict 1-bit (0/255) uint8 canvas."""
    px_per_mm = 1000.0 / um_per_px

    if cv2 is not None:
        canvas = np.zeros((height_px, width_px), dtype=np.uint8)
        for op in ops:
            color = 255 if op["polarity"] == "DARK" else 0
            kind = op["kind"]
            if kind == "rect":
                x0, y0 = _mm_to_px(op["x0"], op["y0"], origin_x_mm, origin_y_mm, um_per_px)
                x1, y1 = _mm_to_px(op["x1"], op["y1"], origin_x_mm, origin_y_mm, um_per_px)
                cv2.rectangle(canvas, (x0, y0), (x1, y1), color, thickness=-1, lineType=cv2.LINE_8)
            elif kind == "circle":
                cx, cy = _mm_to_px(op["x"], op["y"], origin_x_mm, origin_y_mm, um_per_px)
                r = max(1, int(round(op["r"] * px_per_mm)))
                cv2.circle(canvas, (cx, cy), r, color, thickness=-1, lineType=cv2.LINE_8)
            elif kind == "line":
                x0, y0 = _mm_to_px(op["x0"], op["y0"], origin_x_mm, origin_y_mm, um_per_px)
                x1, y1 = _mm_to_px(op["x1"], op["y1"], origin_x_mm, origin_y_mm, um_per_px)
                w = max(1, int(round(op["width"] * px_per_mm)))
                cv2.line(canvas, (x0, y0), (x1, y1), color, thickness=w, lineType=cv2.LINE_8)
        return canvas

    img = Image.new("1", (width_px, height_px), 0)
    draw = ImageDraw.Draw(img)
    for op in ops:
        fill = 1 if op["polarity"] == "DARK" else 0
        kind = op["kind"]
        if kind == "rect":
            x0, y0 = _mm_to_px(op["x0"], op["y0"], origin_x_mm, origin_y_mm, um_per_px)
            x1, y1 = _mm_to_px(op["x1"], op["y1"], origin_x_mm, origin_y_mm, um_per_px)
            draw.rectangle([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], fill=fill)
        elif kind == "circle":
            cx, cy = _mm_to_px(op["x"], op["y"], origin_x_mm, origin_y_mm, um_per_px)
            r = max(1, int(round(op["r"] * px_per_mm)))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)
        elif kind == "line":
            x0, y0 = _mm_to_px(op["x0"], op["y0"], origin_x_mm, origin_y_mm, um_per_px)
            x1, y1 = _mm_to_px(op["x1"], op["y1"], origin_x_mm, origin_y_mm, um_per_px)
            w = max(1, int(round(op["width"] * px_per_mm)))
            draw.line([(x0, y0), (x1, y1)], fill=fill, width=w)
            r = max(0, w // 2)
            if r > 0:
                draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=fill)
                draw.ellipse([x1 - r, y1 - r, x1 + r, y1 + r], fill=fill)

    return np.asarray(img, dtype=np.uint8)


def _sample_points_rle_numpy(
    binary_img: np.ndarray,
    queries_px: list[tuple[str, list[tuple[int, int]]]],
) -> dict[str, int | None]:
    """Compute 8-connected components via horizontal RLE + Union-Find and sample query pixels."""
    height, width = binary_img.shape
    uf = _UnionFind()
    row_runs: list[list[tuple[int, int, int]]] = [[] for _ in range(height)]
    prev_runs: list[tuple[int, int, int]] = []

    for y in range(height):
        row = binary_img[y]
        nz = np.flatnonzero(row)
        if nz.size == 0:
            prev_runs = []
            continue

        # Fast contiguous run extraction from sorted non-zero column indices.
        if nz.size == width:
            starts = [0]
            ends = [width]
        else:
            breaks = np.flatnonzero(np.diff(nz) > 1)
            starts = [int(nz[0])] + [int(nz[i + 1]) for i in breaks]
            ends = [int(nz[i]) + 1 for i in breaks] + [int(nz[-1]) + 1]

        cur_runs: list[tuple[int, int, int]] = []
        p_idx = 0
        p_len = len(prev_runs)
        for sx, ex in zip(starts, ends):
            while p_idx < p_len and prev_runs[p_idx][1] < sx:
                p_idx += 1
            root: int | None = None
            scan = p_idx
            while scan < p_len and prev_runs[scan][0] <= ex:
                pr_root = prev_runs[scan][2]
                if root is None:
                    root = uf.find(pr_root)
                else:
                    root = uf.union(root, pr_root)
                scan += 1
            if root is None:
                root = uf.new_root()
            cur_runs.append((sx, ex, root))

        row_runs[y] = cur_runs
        prev_runs = cur_runs

    results: dict[str, int | None] = {}
    for key, pts in queries_px:
        found_label: int | None = None
        for px, py in pts:
            if not (0 <= px < width and 0 <= py < height):
                continue
            runs = row_runs[py]
            if not runs:
                continue
            starts_only = [r[0] for r in runs]
            idx = bisect_right(starts_only, px) - 1
            if idx >= 0 and runs[idx][0] <= px < runs[idx][1]:
                found_label = uf.find(runs[idx][2])
                break
        results[key] = found_label
    return results


def _sample_points(
    binary_img: np.ndarray,
    queries_px: list[tuple[str, list[tuple[int, int]]]],
) -> dict[str, int | None]:
    if cv2 is not None:
        _, labels = cv2.connectedComponents(binary_img, connectivity=8, ltype=cv2.CV_32S)
        height, width = labels.shape
        out: dict[str, int | None] = {}
        for key, pts in queries_px:
            found: int | None = None
            for px, py in pts:
                if 0 <= px < width and 0 <= py < height:
                    val = int(labels[py, px])
                    if val > 0:
                        found = val
                        break
            out[key] = found
        del labels
        return out
    return _sample_points_rle_numpy(binary_img, queries_px)


def _ring_sample_pixels(
    x_mm: float,
    y_mm: float,
    radius_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
) -> list[tuple[int, int]]:
    if radius_mm <= 0:
        return [_mm_to_px(x_mm, y_mm, origin_x_mm, origin_y_mm, um_per_px)]
    pts: list[tuple[int, int]] = []
    for i in range(8):
        ang = (2.0 * math.pi * i) / 8.0
        pts.append(
            _mm_to_px(
                x_mm + radius_mm * math.cos(ang),
                y_mm + radius_mm * math.sin(ang),
                origin_x_mm,
                origin_y_mm,
                um_per_px,
            )
        )
    return pts


def _build_synthetic_4layer_board(
    board_mm: float,
    *,
    inject_defects: bool,
) -> dict[str, Any]:
    cx = board_mm * 0.5
    cy = board_mm * 0.5
    pad_a1 = (cx - 10.0, cy - 4.0)
    via_a = (cx, cy - 4.0)
    pad_a2 = (cx + 10.0, cy - 4.0)

    pad_b1 = (cx - 10.0, cy - 2.8)
    pad_b2 = (cx + 10.0, cy - 2.8)

    gnd_pad_top = (cx - 8.0, cy + 6.0)
    gnd_via = (cx, cy + 6.0)

    top_ops = [
        {"kind": "circle", "x": pad_a1[0], "y": pad_a1[1], "r": 0.35, "polarity": "DARK"},
        {"kind": "circle", "x": via_a[0], "y": via_a[1], "r": 0.30, "polarity": "DARK"},
        {"kind": "line", "x0": pad_a1[0], "y0": pad_a1[1], "x1": via_a[0], "y1": via_a[1], "width": 0.20, "polarity": "DARK"},
        {"kind": "circle", "x": pad_b1[0], "y": pad_b1[1], "r": 0.35, "polarity": "DARK"},
        {"kind": "circle", "x": pad_b2[0], "y": pad_b2[1], "r": 0.35, "polarity": "DARK"},
        {"kind": "line", "x0": pad_b1[0], "y0": pad_b1[1], "x1": pad_b2[0], "y1": pad_b2[1], "width": 0.20, "polarity": "DARK"},
        {"kind": "circle", "x": gnd_pad_top[0], "y": gnd_pad_top[1], "r": 0.50, "polarity": "DARK"},
        {"kind": "circle", "x": gnd_via[0], "y": gnd_via[1], "r": 0.30, "polarity": "DARK"},
        {"kind": "line", "x0": gnd_pad_top[0], "y0": gnd_pad_top[1], "x1": gnd_via[0], "y1": gnd_via[1], "width": 0.30, "polarity": "DARK"},
    ]

    if inject_defects:
        # Inject net_open on SIG_A (clear 0.6mm break mid-trace) and net_short SIG_A <-> SIG_B.
        top_ops.append(
            {
                "kind": "circle",
                "x": (pad_a1[0] + via_a[0]) * 0.5,
                "y": pad_a1[1],
                "r": 0.30,
                "polarity": "CLEAR",
            }
        )
        top_ops.append(
            {
                "kind": "line",
                "x0": pad_a1[0] + 3.0,
                "y0": pad_a1[1],
                "x1": pad_a1[0] + 3.0,
                "y1": pad_b1[1],
                "width": 0.08,
                "polarity": "DARK",
            }
        )

    inner1_gnd_ops = [
        {"kind": "rect", "x0": 2.0, "y0": 2.0, "x1": board_mm - 2.0, "y1": board_mm - 2.0, "polarity": "DARK"},
        # Anti-pad around SIG_A PTH via (radius 0.65 mm > via outer 0.30 mm)
        {"kind": "circle", "x": via_a[0], "y": via_a[1], "r": 0.65, "polarity": "CLEAR"},
    ]

    inner2_pwr_ops = [
        {"kind": "rect", "x0": 2.0, "y0": 2.0, "x1": board_mm - 2.0, "y1": board_mm - 2.0, "polarity": "DARK"},
        {"kind": "circle", "x": via_a[0], "y": via_a[1], "r": 0.65, "polarity": "CLEAR"},
        {"kind": "circle", "x": gnd_via[0], "y": gnd_via[1], "r": 0.65, "polarity": "CLEAR"},
    ]

    bottom_ops = [
        {"kind": "circle", "x": via_a[0], "y": via_a[1], "r": 0.30, "polarity": "DARK"},
        {"kind": "circle", "x": pad_a2[0], "y": pad_a2[1], "r": 0.45, "polarity": "DARK"},
        {"kind": "line", "x0": via_a[0], "y0": via_a[1], "x1": pad_a2[0], "y1": pad_a2[1], "width": 0.25, "polarity": "DARK"},
        {"kind": "circle", "x": gnd_via[0], "y": gnd_via[1], "r": 0.30, "polarity": "DARK"},
    ]

    nodes = [
        {"id": "pad_a1", "net": "SIG_A", "layer": "top", "x": pad_a1[0], "y": pad_a1[1], "ring_r": 0.0},
        {"id": "pad_a2", "net": "SIG_A", "layer": "bottom", "x": pad_a2[0], "y": pad_a2[1], "ring_r": 0.0},
        {"id": "pad_b1", "net": "SIG_B", "layer": "top", "x": pad_b1[0], "y": pad_b1[1], "ring_r": 0.0},
        {"id": "pad_b2", "net": "SIG_B", "layer": "top", "x": pad_b2[0], "y": pad_b2[1], "ring_r": 0.0},
        {"id": "gnd_pad_top", "net": "GND", "layer": "top", "x": gnd_pad_top[0], "y": gnd_pad_top[1], "ring_r": 0.0},
    ]
    pth_vias = [
        {"id": "via_a", "net": "SIG_A", "x": via_a[0], "y": via_a[1], "ring_r": 0.22},
        {"id": "gnd_via", "net": "GND", "x": gnd_via[0], "y": gnd_via[1], "ring_r": 0.22},
    ]

    return {
        "layers": {
            "top": top_ops,
            "inner1_gnd": inner1_gnd_ops,
            "inner2_pwr": inner2_pwr_ops,
            "bottom": bottom_ops,
        },
        "nodes": nodes,
        "pth_vias": pth_vias,
        "roi_center_open": ((pad_a1[0] + via_a[0]) * 0.5, pad_a1[1]),
        "roi_center_short": (pad_a1[0] + 3.0, (pad_a1[1] + pad_b1[1]) * 0.5),
    }


def _evaluate_connectivity(
    board: dict[str, Any],
    origin_x_mm: float,
    origin_y_mm: float,
    span_mm: float,
    um_per_px: float,
) -> dict[str, Any]:
    size_px = max(64, int(round(span_mm * 1000.0 / um_per_px)))
    global_uf = _UnionFind()
    node_roots: dict[str, int] = {}
    via_layer_roots: dict[str, list[int]] = {v["id"]: [] for v in board["pth_vias"]}
    layer_timings_ms: dict[str, float] = {}

    for layer_name, ops in board["layers"].items():
        t0 = time.perf_counter()
        bitmap = _render_layer_1bit(size_px, size_px, origin_x_mm, origin_y_mm, um_per_px, ops)

        queries: list[tuple[str, list[tuple[int, int]]]] = []
        for n in board["nodes"]:
            if n["layer"] == layer_name:
                queries.append(
                    (f"node:{n['id']}", _ring_sample_pixels(n["x"], n["y"], n["ring_r"], origin_x_mm, origin_y_mm, um_per_px))
                )
        for v in board["pth_vias"]:
            queries.append(
                (f"via:{v['id']}", _ring_sample_pixels(v["x"], v["y"], v["ring_r"], origin_x_mm, origin_y_mm, um_per_px))
            )

        sampled = _sample_points(bitmap, queries)
        del bitmap
        gc.collect()

        local_to_global: dict[int, int] = {}
        for key, local_lbl in sampled.items():
            if local_lbl is None:
                continue
            if local_lbl not in local_to_global:
                local_to_global[local_lbl] = global_uf.new_root()
            g_id = local_to_global[local_lbl]
            if key.startswith("node:"):
                node_roots[key.split(":", 1)[1]] = g_id
            elif key.startswith("via:"):
                via_layer_roots[key.split(":", 1)[1]].append(g_id)

        layer_timings_ms[layer_name] = round((time.perf_counter() - t0) * 1000.0, 2)

    # PTH union-find: only merge layers where the PTH ring actually hits copper (label != None).
    for vid, roots in via_layer_roots.items():
        if len(roots) >= 2:
            base = roots[0]
            for other in roots[1:]:
                base = global_uf.union(base, other)

    # Check net opens and net shorts.
    net_to_roots: dict[str, set[int]] = {}
    root_to_nets: dict[int, set[str]] = {}
    for n in board["nodes"]:
        r = node_roots.get(n["id"])
        final_r = global_uf.find(r) if r is not None else global_uf.new_root()
        net_to_roots.setdefault(n["net"], set()).add(final_r)
        root_to_nets.setdefault(final_r, set()).add(n["net"])

    opens = sorted(net for net, roots in net_to_roots.items() if len(roots) > 1)
    shorts = sorted(tuple(sorted(nets)) for nets in root_to_nets.values() if len(nets) > 1)

    return {
        "grid_px": [size_px, size_px],
        "layer_timings_ms": layer_timings_ms,
        "opens": opens,
        "shorts": [list(pair) for pair in shorts],
    }


def run_benchmark(
    out_dir: Path,
    *,
    board_mm: float = 100.0,
    coarse_um: float = 20.0,
    fine_um: float = 5.0,
) -> dict[str, Any]:
    """Run clean and mutated 4-layer 1-bit connectivity benchmark and ROI refinement."""
    tracemalloc.start()
    t_start = time.perf_counter()

    clean_board = _build_synthetic_4layer_board(board_mm, inject_defects=False)
    clean_res = _evaluate_connectivity(clean_board, 0.0, 0.0, board_mm, coarse_um)

    mutated_board = _build_synthetic_4layer_board(board_mm, inject_defects=True)
    mutated_res = _evaluate_connectivity(mutated_board, 0.0, 0.0, board_mm, coarse_um)

    # Fine 2mm x 2mm ROI re-render at fine_um on top copper around the injected short bridge.
    roi_cx, roi_cy = mutated_board["roi_center_short"]
    roi_px = max(64, int(round(2000.0 / fine_um)))
    t_roi = time.perf_counter()
    roi_bmp = _render_layer_1bit(
        roi_px,
        roi_px,
        roi_cx - 1.0,
        roi_cy - 1.0,
        fine_um,
        mutated_board["layers"]["top"],
    )
    roi_samples = _sample_points(
        roi_bmp,
        [
            ("north_trace", [_mm_to_px(roi_cx, roi_cy - 0.60, roi_cx - 1.0, roi_cy - 1.0, fine_um)]),
            ("south_trace", [_mm_to_px(roi_cx, roi_cy + 0.60, roi_cx - 1.0, roi_cy - 1.0, fine_um)]),
        ],
    )
    roi_ms = round((time.perf_counter() - t_roi) * 1000.0, 2)
    del roi_bmp
    gc.collect()

    _, peak_traced_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)

    roi_confirmed_short = (
        roi_samples["north_trace"] is not None
        and roi_samples["north_trace"] == roi_samples["south_trace"]
    )
    passed = (
        clean_res["opens"] == []
        and clean_res["shorts"] == []
        and "SIG_A" in mutated_res["opens"]
        and ["SIG_A", "SIG_B"] in mutated_res["shorts"]
        and roi_confirmed_short
    )

    report = {
        "backend": "opencv_line8" if cv2 is not None else "pil_1bit_numpy_rle",
        "board_mm": board_mm,
        "coarse_um_per_px": coarse_um,
        "fine_um_per_px": fine_um,
        "total_runtime_ms": total_ms,
        "tracemalloc_peak_mb": round(peak_traced_bytes / (1024 * 1024), 2),
        "process_peak_rss_mb": _get_process_peak_rss_mb(),
        "clean_4layer": clean_res,
        "mutated_4layer": mutated_res,
        "roi_refinement": {
            "roi_mm": 2.0,
            "roi_px": [roi_px, roi_px],
            "runtime_ms": roi_ms,
            "confirmed_short": roi_confirmed_short,
        },
        "all_assertions_passed": passed,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spike_03_connectivity_bench.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Phase 0 Spike 03: 4-layer 1-bit connectivity benchmark."
    )
    parser.add_argument("--out", type=Path, required=True, help="Output directory for JSON report.")
    parser.add_argument("--board-mm", type=float, default=100.0, help="Board size in mm (default 100).")
    parser.add_argument("--coarse-um", type=float, default=20.0, help="Coarse um/px (default 20).")
    parser.add_argument("--fine-um", type=float, default=5.0, help="Fine ROI um/px (default 5).")
    args = parser.parse_args(argv)

    report = run_benchmark(
        args.out,
        board_mm=args.board_mm,
        coarse_um=args.coarse_um,
        fine_um=args.fine_um,
    )
    print(
        f"Backend={report['backend']} | Board={report['board_mm']}mm | "
        f"Total={report['total_runtime_ms']}ms | "
        f"TracemallocPeak={report['tracemalloc_peak_mb']}MB | "
        f"RSSPeak={report['process_peak_rss_mb']}MB | "
        f"Passed={report['all_assertions_passed']}"
    )
    return 0 if report["all_assertions_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

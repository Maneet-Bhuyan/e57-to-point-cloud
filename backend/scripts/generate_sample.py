"""Deterministic generator for the industrial pump sample scan & showcase GLBs.

Creates `backend/static/samples/industrial_pump_sample.ply` (~16,000 points) with:
  - Horizontal cylindrical pump casing
  - Left & right bolted end flanges with bolt rings
  - Vertical suction/discharge nozzle with top flange & bolt ring
  - Mounting baseplate with anchor bolts
  - Realistic industrial RGB colors, subtle Gaussian LiDAR noise, ~1.5% outliers
  - Deliberate occlusion shadow strip on one side for Confidence Heatmap QA
  - Standard PLY `comment sensor_origin 2.6 -2.4 1.8` header

Then runs every available CPU reconstruction method and writes
`backend/static/showcase/manifest.json` covering all 6 architecture methods.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from pipeline import HAS_OPEN3D, run_reconstruction_pipeline

SAMPLE_DIR = BACKEND_DIR / "static" / "samples"
SHOWCASE_DIR = BACKEND_DIR / "static" / "showcase"
TMP_EXPORT_DIR = SHOWCASE_DIR / "_build"
SAMPLE_PLY = SAMPLE_DIR / "industrial_pump_sample.ply"
MANIFEST_PATH = SHOWCASE_DIR / "manifest.json"
SENSOR_ORIGIN = (2.6, -2.4, 1.8)


def _sample_cylinder_side(
    rng: np.random.Generator,
    n: int,
    axis: str,
    center: Tuple[float, float, float],
    radius: float,
    length: float,
    color: Tuple[float, float, float],
) -> Tuple[np.ndarray, np.ndarray]:
    theta = rng.uniform(0.0, 2.0 * np.pi, size=n)
    axial = rng.uniform(-0.5 * length, 0.5 * length, size=n)
    c1 = radius * np.cos(theta)
    c2 = radius * np.sin(theta)
    cx, cy, cz = center
    if axis == "x":
        pts = np.stack([cx + axial, cy + c1, cz + c2], axis=-1)
    elif axis == "z":
        pts = np.stack([cx + c1, cy + c2, cz + axial], axis=-1)
    else:
        pts = np.stack([cx + c1, cy + axial, cz + c2], axis=-1)
    cols = np.tile(np.array(color, dtype=np.float32), (n, 1))
    cols += rng.normal(0.0, 0.025, size=cols.shape).astype(np.float32)
    return pts, np.clip(cols, 0.0, 1.0)


def _sample_annulus_disk(
    rng: np.random.Generator,
    n: int,
    axis: str,
    center: Tuple[float, float, float],
    r_inner: float,
    r_outer: float,
    color: Tuple[float, float, float],
) -> Tuple[np.ndarray, np.ndarray]:
    u = rng.uniform(r_inner * r_inner, r_outer * r_outer, size=n)
    r = np.sqrt(u)
    theta = rng.uniform(0.0, 2.0 * np.pi, size=n)
    c1 = r * np.cos(theta)
    c2 = r * np.sin(theta)
    cx, cy, cz = center
    if axis == "x":
        pts = np.stack([np.full(n, cx), cy + c1, cz + c2], axis=-1)
    else:
        pts = np.stack([cx + c1, cy + c2, np.full(n, cz)], axis=-1)
    cols = np.tile(np.array(color, dtype=np.float32), (n, 1))
    cols += rng.normal(0.0, 0.02, size=cols.shape).astype(np.float32)
    return pts, np.clip(cols, 0.0, 1.0)


def _sample_box(
    rng: np.random.Generator,
    n: int,
    center: Tuple[float, float, float],
    size: Tuple[float, float, float],
    color: Tuple[float, float, float],
) -> Tuple[np.ndarray, np.ndarray]:
    sx, sy, sz = size
    cx, cy, cz = center
    areas = np.array([sy * sz, sy * sz, sx * sz, sx * sz, sx * sy, sx * sy], dtype=np.float64)
    probs = areas / areas.sum()
    face_ids = rng.choice(6, size=n, p=probs)
    pts = np.empty((n, 3), dtype=np.float64)
    for fid in range(6):
        mask = face_ids == fid
        cnt = int(np.sum(mask))
        if cnt == 0:
            continue
        u = rng.uniform(-0.5, 0.5, size=cnt)
        v = rng.uniform(-0.5, 0.5, size=cnt)
        if fid == 0:
            pts[mask] = np.stack([np.full(cnt, cx - 0.5 * sx), cy + u * sy, cz + v * sz], axis=-1)
        elif fid == 1:
            pts[mask] = np.stack([np.full(cnt, cx + 0.5 * sx), cy + u * sy, cz + v * sz], axis=-1)
        elif fid == 2:
            pts[mask] = np.stack([cx + u * sx, np.full(cnt, cy - 0.5 * sy), cz + v * sz], axis=-1)
        elif fid == 3:
            pts[mask] = np.stack([cx + u * sx, np.full(cnt, cy + 0.5 * sy), cz + v * sz], axis=-1)
        elif fid == 4:
            pts[mask] = np.stack([cx + u * sx, cy + v * sy, np.full(cnt, cz - 0.5 * sz)], axis=-1)
        else:
            pts[mask] = np.stack([cx + u * sx, cy + v * sy, np.full(cnt, cz + 0.5 * sz)], axis=-1)
    cols = np.tile(np.array(color, dtype=np.float32), (n, 1))
    cols += rng.normal(0.0, 0.02, size=cols.shape).astype(np.float32)
    return pts, np.clip(cols, 0.0, 1.0)


def _sample_bolt_ring(
    rng: np.random.Generator,
    axis: str,
    center: Tuple[float, float, float],
    ring_radius: float,
    num_bolts: int,
    bolt_radius: float,
    bolt_height: float,
    pts_per_bolt: int,
    color: Tuple[float, float, float],
) -> Tuple[np.ndarray, np.ndarray]:
    all_p = []
    all_c = []
    cx, cy, cz = center
    for i in range(num_bolts):
        ang = (2.0 * np.pi * i) / num_bolts
        if axis == "x":
            bc = (cx, cy + ring_radius * np.cos(ang), cz + ring_radius * np.sin(ang))
        else:
            bc = (cx + ring_radius * np.cos(ang), cy + ring_radius * np.sin(ang), cz)
        p, c = _sample_cylinder_side(
            rng, pts_per_bolt, axis, bc, bolt_radius, bolt_height, color
        )
        all_p.append(p)
        all_c.append(c)
    return np.vstack(all_p), np.vstack(all_c)


def generate_pump_point_cloud(seed: int = 202505) -> Tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    chunks_p: List[np.ndarray] = []
    chunks_c: List[np.ndarray] = []

    casing_blue = (0.19, 0.39, 0.58)
    steel_gray = (0.64, 0.68, 0.72)
    brass_bolt = (0.78, 0.62, 0.25)
    base_gunmetal = (0.23, 0.26, 0.30)

    # Horizontal main cylindrical pump casing (along X)
    chunks_p_c = _sample_cylinder_side(rng, 4400, "x", (0.0, 0.0, 0.36), 0.32, 1.12, casing_blue)
    chunks_p.append(chunks_p_c[0]); chunks_c.append(chunks_p_c[1])

    # Slightly stepped volute ring around center
    p, c = _sample_cylinder_side(rng, 1000, "x", (-0.08, 0.0, 0.36), 0.36, 0.24, (0.15, 0.34, 0.52))
    chunks_p.append(p); chunks_c.append(c)
    for dx in (-0.20, 0.04):
        p, c = _sample_annulus_disk(rng, 220, "x", (dx, 0.0, 0.36), 0.31, 0.365, (0.16, 0.35, 0.54))
        chunks_p.append(p); chunks_c.append(c)

    # Left and right end flanges + faces + bolt rings
    for side in (-1.0, 1.0):
        fx = side * 0.58
        p, c = _sample_cylinder_side(rng, 700, "x", (fx, 0.0, 0.36), 0.45, 0.09, steel_gray)
        chunks_p.append(p); chunks_c.append(c)
        p, c = _sample_annulus_disk(rng, 420, "x", (fx - side * 0.045, 0.0, 0.36), 0.31, 0.455, steel_gray)
        chunks_p.append(p); chunks_c.append(c)
        p, c = _sample_annulus_disk(rng, 520, "x", (fx + side * 0.045, 0.0, 0.36), 0.14, 0.455, steel_gray)
        chunks_p.append(p); chunks_c.append(c)
        # Inner bore collar
        p, c = _sample_cylinder_side(rng, 260, "x", (fx + side * 0.08, 0.0, 0.36), 0.16, 0.10, (0.48, 0.52, 0.56))
        chunks_p.append(p); chunks_c.append(c)
        # 8 bolts per end flange
        p, c = _sample_bolt_ring(
            rng, "x", (fx + side * 0.068, 0.0, 0.36), 0.39, 8, 0.028, 0.045, 36, brass_bolt
        )
        chunks_p.append(p); chunks_c.append(c)

    # Vertical discharge nozzle + top flange + bolt ring
    p, c = _sample_cylinder_side(rng, 1300, "z", (-0.08, 0.0, 0.80), 0.15, 0.38, casing_blue)
    chunks_p.append(p); chunks_c.append(c)
    p, c = _sample_cylinder_side(rng, 360, "z", (-0.08, 0.0, 1.00), 0.25, 0.06, steel_gray)
    chunks_p.append(p); chunks_c.append(c)
    p, c = _sample_annulus_disk(rng, 220, "z", (-0.08, 0.0, 0.97), 0.14, 0.255, steel_gray)
    chunks_p.append(p); chunks_c.append(c)
    p, c = _sample_annulus_disk(rng, 280, "z", (-0.08, 0.0, 1.03), 0.10, 0.255, steel_gray)
    chunks_p.append(p); chunks_c.append(c)
    p, c = _sample_bolt_ring(
        rng, "z", (-0.08, 0.0, 1.045), 0.205, 6, 0.022, 0.036, 30, brass_bolt
    )
    chunks_p.append(p); chunks_c.append(c)

    # Saddle supports connecting casing to baseplate
    for sx in (-0.36, 0.34):
        p, c = _sample_box(rng, 450, (sx, 0.0, 0.14), (0.14, 0.44, 0.20), base_gunmetal)
        chunks_p.append(p); chunks_c.append(c)

    # Heavy mounting baseplate
    p, c = _sample_box(rng, 2800, (0.0, 0.0, 0.02), (1.42, 0.82, 0.09), base_gunmetal)
    chunks_p.append(p); chunks_c.append(c)

    # 4 corner anchor bolts on baseplate
    for bx in (-0.61, 0.61):
        for by in (-0.32, 0.32):
            p, c = _sample_cylinder_side(rng, 55, "z", (bx, by, 0.085), 0.032, 0.045, brass_bolt)
            chunks_p.append(p); chunks_c.append(c)

    pts = np.vstack(chunks_p).astype(np.float64)
    cols = np.vstack(chunks_c).astype(np.float32)

    # Subtle occlusion shadow strip on the rear (+Y) casing side to test confidence QA.
    shadow_mask = (
        (pts[:, 1] > 0.19)
        & (pts[:, 0] > -0.18)
        & (pts[:, 0] < 0.22)
        & (pts[:, 2] > 0.20)
        & (pts[:, 2] < 0.52)
    )
    # Keep ~10% sparse points inside shadow zone so confidence drops visibly.
    keep_shadow = rng.random(len(pts)) < 0.10
    keep = (~shadow_mask) | keep_shadow
    pts = pts[keep]
    cols = cols[keep]

    # Subtle Gaussian LiDAR range noise.
    pts += rng.normal(0.0, 0.0024, size=pts.shape)

    # ~1.5% stray dust/outlier points for SOR + ROR denoising verification.
    n_outliers = max(120, int(0.015 * len(pts)))
    out_pts = rng.uniform(
        low=np.array([-1.05, -0.78, -0.25]),
        high=np.array([1.05, 0.78, 1.32]),
        size=(n_outliers, 3),
    )
    out_cols = rng.uniform(0.55, 0.90, size=(n_outliers, 3)).astype(np.float32)
    pts = np.vstack([pts, out_pts])
    cols = np.vstack([cols, out_cols])

    return pts, cols


def write_sample_ply(path: Path, points: np.ndarray, colors: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    verts = np.asarray(points, dtype="<f4")
    rgb = np.clip(np.round(colors * 255.0), 0, 255).astype(np.uint8)
    header = "\n".join(
        [
            "ply",
            "format binary_little_endian 1.0",
            "comment E57 Meshify deterministic industrial pump manifold sample",
            f"comment sensor_origin {SENSOR_ORIGIN[0]} {SENSOR_ORIGIN[1]} {SENSOR_ORIGIN[2]}",
            f"element vertex {len(verts)}",
            "property float x",
            "property float y",
            "property float z",
            "property uchar red",
            "property uchar green",
            "property uchar blue",
            "end_header",
            "",
        ]
    ).encode("ascii")

    dtype = np.dtype(
        [("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("red", "u1"), ("green", "u1"), ("blue", "u1")]
    )
    buf = np.empty(len(verts), dtype=dtype)
    buf["x"] = verts[:, 0]
    buf["y"] = verts[:, 1]
    buf["z"] = verts[:, 2]
    buf["red"] = rgb[:, 0]
    buf["green"] = rgb[:, 1]
    buf["blue"] = rgb[:, 2]

    with path.open("wb") as fh:
        fh.write(header)
        fh.write(buf.tobytes())


def build_showcase() -> Dict[str, Any]:
    SHOWCASE_DIR.mkdir(parents=True, exist_ok=True)
    TMP_EXPORT_DIR.mkdir(parents=True, exist_ok=True)

    specs = [
        {
            "method_id": "poisson",
            "display_name": "Screened Poisson",
            "category": "cpu",
            "citation": "Kazhdan & Hoppe, ACM TOG 2013",
            "description": "Smooth watertight implicit surface with quantile density trimming.",
            "requires_open3d": True,
        },
        {
            "method_id": "voxel_delaunay",
            "display_name": "Voxel Delaunay (ImMesh-Inspired)",
            "category": "cpu",
            "citation": "Inspired by ImMesh (Lin et al., IEEE T-RO 2023)",
            "description": "Pure NumPy/SciPy sparse-voxel tangent-plane Delaunay meshing.",
            "requires_open3d": False,
        },
        {
            "method_id": "bpa",
            "display_name": "Ball Pivoting (BPA)",
            "category": "cpu",
            "citation": "Bernardini et al., IEEE TVCG 1999",
            "description": "Exact vertex-preserving rolling-ball triangulation with log-spaced radii.",
            "requires_open3d": True,
        },
        {
            "method_id": "nksr",
            "display_name": "NKSR (Neural Kernel)",
            "category": "gpu",
            "citation": "Huang et al., CVPR 2023",
            "description": "Sparse neural kernel surface reconstruction for noisy large-scale scans.",
            "requires_open3d": False,
        },
        {
            "method_id": "s2df",
            "display_name": "S2DF (Neural SDF)",
            "category": "gpu",
            "citation": "Neural Signed Distance Field",
            "description": "Learned signed distance field reconstruction preserving sharp creases.",
            "requires_open3d": False,
        },
        {
            "method_id": "point2cad",
            "display_name": "Point2CAD (CAD Primitives)",
            "category": "gpu",
            "citation": "Liu et al., CVPR 2024",
            "description": "Analytic plane/cylinder/cone primitive fitting with B-Rep intersections.",
            "requires_open3d": False,
        },
    ]

    entries: List[Dict[str, Any]] = []
    available_count = 0

    for spec in specs:
        mid = spec["method_id"]
        if spec["category"] == "gpu":
            entries.append(
                {
                    "method_id": mid,
                    "display_name": spec["display_name"],
                    "category": spec["category"],
                    "citation": spec["citation"],
                    "description": spec["description"],
                    "status": "pending_gpu",
                    "glb_url": None,
                    "note": "Requires CUDA GPU worker (NVIDIA RTX / A10G).",
                }
            )
            continue

        if spec["requires_open3d"] and not HAS_OPEN3D:
            entries.append(
                {
                    "method_id": mid,
                    "display_name": spec["display_name"],
                    "category": spec["category"],
                    "citation": spec["citation"],
                    "description": spec["description"],
                    "status": "requires_open3d",
                    "glb_url": None,
                    "note": "Pre-baked automatically in Docker / Python 3.10-3.12 with Open3D.",
                }
            )
            continue

        print(f"Generating showcase GLB for '{mid}'...")
        result = run_reconstruction_pipeline(
            file_path=SAMPLE_PLY,
            output_dir=TMP_EXPORT_DIR,
            base_name=f"showcase_{mid}",
            method=mid,
            quality="medium",
            params={"smoothing_iterations": 4},
        )
        src_glb = Path(result["exports"]["glb"]["path"])
        dst_glb = SHOWCASE_DIR / f"{mid}.glb"
        shutil.copy2(src_glb, dst_glb)
        available_count += 1
        entries.append(
            {
                "method_id": mid,
                "display_name": spec["display_name"],
                "category": spec["category"],
                "citation": spec["citation"],
                "description": spec["description"],
                "status": "ready",
                "glb_url": f"/static/showcase/{mid}.glb",
                "size_bytes": dst_glb.stat().st_size,
                "vertex_count": result["vertex_count"],
                "face_count": result["face_count"],
                "topology": result["topology"],
                "confidence": result["confidence"],
                "total_time_seconds": result["total_time_seconds"],
            }
        )

    # Clean up temporary intermediate exports.
    shutil.rmtree(TMP_EXPORT_DIR, ignore_errors=True)

    manifest = {
        "sample_name": "Industrial Pump Manifold",
        "sample_file": "/static/samples/industrial_pump_sample.ply",
        "available_count": available_count,
        "total_methods": len(entries),
        "methods": entries,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    pts, cols = generate_pump_point_cloud()
    write_sample_ply(SAMPLE_PLY, pts, cols)
    print(f"Wrote sample scan: {SAMPLE_PLY} ({len(pts):,} points, {SAMPLE_PLY.stat().st_size:,} bytes)")
    manifest = build_showcase()
    print(
        f"Wrote showcase manifest: {MANIFEST_PATH} "
        f"({manifest['available_count']}/{manifest['total_methods']} ready)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Multi-method surface reconstruction benchmark harness.

Runs one or more registered CPU/GPU reconstructors on a single scan, records
runtime, memory, topology, confidence, geometric error (bidirectional Chamfer
and P95 symmetric Hausdorff), and exported GLB size, and optionally updates the
interactive Method Comparison showcase manifest.

Usage:
    python backend/scripts/benchmark.py --input path/to/scan.ply
    python backend/scripts/benchmark.py --input scan.e57 --methods poisson,voxel_delaunay,bpa --export-showcase

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import cKDTree

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from exporters import write_glb
from pipeline import (
    compute_mesh_topology_stats,
    compute_vertex_confidence,
    denoise_point_cloud,
    estimate_and_orient_normals,
    load_scan,
    taubin_smooth_mesh,
)
from reconstructors import get_reconstructor, list_reconstructors
from reconstructors.base import MeshData, PointCloudData

DEFAULT_METHODS = "poisson,voxel_delaunay,bpa,nksr,s2df,point2cad"
SHOWCASE_DIR = BACKEND_DIR / "static" / "showcase"
DEFAULT_MANIFEST_PATH = SHOWCASE_DIR / "manifest.json"


def _cuda_available() -> Tuple[bool, Any]:
    try:
        import torch

        if torch.cuda.is_available():
            return True, torch
    except Exception:
        pass
    return False, None


def sample_mesh_surface(
    mesh: MeshData, num_samples: int = 15000, seed: int = 42
) -> np.ndarray:
    """Sample points uniformly by triangle area across a MeshData surface."""
    vertices = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(vertices) == 0 or len(faces) == 0 or num_samples <= 0:
        return np.empty((0, 3), dtype=np.float64)

    v0 = vertices[faces[:, 0]]
    v1 = vertices[faces[:, 1]]
    v2 = vertices[faces[:, 2]]
    areas = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
    total_area = float(np.sum(areas))
    if not np.isfinite(total_area) or total_area <= 0.0:
        return np.empty((0, 3), dtype=np.float64)

    rng = np.random.default_rng(seed)
    probs = areas / total_area
    tri_idx = rng.choice(len(faces), size=num_samples, replace=True, p=probs)

    r1 = np.sqrt(rng.random(num_samples))
    r2 = rng.random(num_samples)
    w0 = 1.0 - r1
    w1 = r1 * (1.0 - r2)
    w2 = r1 * r2

    samples = (
        w0[:, None] * v0[tri_idx]
        + w1[:, None] * v1[tri_idx]
        + w2[:, None] * v2[tri_idx]
    )
    return samples


def compute_surface_errors(
    cloud: PointCloudData,
    mesh: MeshData,
    num_samples: int = 15000,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float]]:
    """Compute bidirectional mean Chamfer error and symmetric P95 Hausdorff.

    Returns ``(chamfer_error, hausdorff_p95)`` in scan coordinate units, or
    ``(None, None)`` if either the cloud or the sampled mesh is empty.
    """
    src_pts = np.asarray(cloud.points, dtype=np.float64)
    mesh_pts = sample_mesh_surface(mesh, num_samples=num_samples, seed=seed)
    if len(src_pts) == 0 or len(mesh_pts) == 0:
        return None, None

    if len(src_pts) > num_samples:
        rng = np.random.default_rng(seed)
        idx = rng.choice(len(src_pts), size=num_samples, replace=False)
        eval_cloud = src_pts[idx]
    else:
        eval_cloud = src_pts

    mesh_tree = cKDTree(mesh_pts)
    cloud_tree = cKDTree(eval_cloud)

    d_cloud_to_mesh, _ = mesh_tree.query(eval_cloud, k=1)
    d_mesh_to_cloud, _ = cloud_tree.query(mesh_pts, k=1)

    chamfer_error = 0.5 * (
        float(np.mean(d_cloud_to_mesh)) + float(np.mean(d_mesh_to_cloud))
    )
    hausdorff_p95 = max(
        float(np.percentile(d_cloud_to_mesh, 95)),
        float(np.percentile(d_mesh_to_cloud, 95)),
    )
    return chamfer_error, hausdorff_p95


def _round_opt(value: Optional[float], digits: int = 6) -> Optional[float]:
    if value is None or not np.isfinite(value):
        return None
    return round(float(value), digits)


def _format_cell(value: Any, fmt: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if fmt:
        return format(value, fmt)
    return str(value)


def _render_markdown_table(results: List[Dict[str, Any]], meta: Dict[str, Any]) -> str:
    lines = [
        "# Surface Reconstruction Benchmark",
        "",
        f"- **Input:** `{meta['input_file']}` ({meta['points']:,} cleaned points)",
        f"- **Quality preset:** `{meta['quality']}`",
        f"- **Surface samples:** {meta['samples']:,}",
        f"- **Timestamp (UTC):** {meta['generated_at']}",
        f"- **CUDA available:** {'yes' if meta['cuda_available'] else 'no'}",
        "",
        "| Method | Status | Runtime (s) | RAM (MB) | VRAM (MB) | Vertices | Triangles | Watertight | Boundary | Non-Manifold | Conf Mean | Conf P10 | Chamfer | Hausdorff P95 | GLB (MB) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in results:
        label = row.get("display_name") or row["method_id"]
        status = row["status"]
        if status != "ok":
            note = row.get("reason") or row.get("error") or status
            lines.append(
                f"| {label} (`{row['method_id']}`) | {status}: {note} | — | — | — | — | — | — | — | — | — | — | — | — | — |"
            )
            continue
        lines.append(
            "| "
            + " | ".join(
                [
                    f"{label} (`{row['method_id']}`)",
                    status,
                    _format_cell(row.get("runtime_s"), ".2f"),
                    _format_cell(row.get("peak_ram_mb"), ".1f"),
                    _format_cell(row.get("peak_vram_mb"), ".1f"),
                    _format_cell(row.get("vertices"), ","),
                    _format_cell(row.get("triangles"), ","),
                    _format_cell(row.get("is_watertight")),
                    _format_cell(row.get("boundary_edges"), ","),
                    _format_cell(row.get("non_manifold_edges"), ","),
                    _format_cell(row.get("confidence_mean"), ".3f"),
                    _format_cell(row.get("confidence_p10"), ".3f"),
                    _format_cell(row.get("chamfer_error"), ".5f"),
                    _format_cell(row.get("hausdorff_p95"), ".5f"),
                    _format_cell(row.get("file_size_mb"), ".2f"),
                ]
            )
            + " |"
        )
    lines.append("")
    return "\n".join(lines)


def _update_showcase_manifest(
    manifest_path: Path,
    new_entries: List[Dict[str, Any]],
    input_name: str,
    quality: str,
) -> None:
    """Merge benchmark showcase entries into manifest.json without dropping others."""
    existing: Dict[str, Any] = {}
    if manifest_path.exists():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[WARN] Could not parse existing manifest ({exc}); recreating.")
            existing = {}

    methods_by_id: Dict[str, Dict[str, Any]] = {}
    raw_methods = existing.get("methods", [])
    if isinstance(raw_methods, list):
        for entry in raw_methods:
            if isinstance(entry, dict) and "method_id" in entry:
                methods_by_id[str(entry["method_id"])] = entry
    elif isinstance(raw_methods, dict):
        for key, entry in raw_methods.items():
            if isinstance(entry, dict):
                entry = dict(entry)
                entry.setdefault("method_id", key)
                methods_by_id[str(key)] = entry

    for row in new_entries:
        mid = row["method_id"]
        methods_by_id[mid] = {
            "method_id": mid,
            "display_name": row["display_name"],
            "category": row["category"],
            "citation": row["citation"],
            "glb_url": f"/static/showcase/{mid}.glb",
            "file": f"{mid}.glb",
            "file_size_mb": row["file_size_mb"],
            "vertices": row["vertices"],
            "triangles": row["triangles"],
            "is_watertight": row["is_watertight"],
            "boundary_edges": row["boundary_edges"],
            "non_manifold_edges": row["non_manifold_edges"],
            "confidence_mean": row["confidence_mean"],
            "confidence_p10": row["confidence_p10"],
            "chamfer_error": row["chamfer_error"],
            "hausdorff_p95": row["hausdorff_p95"],
            "runtime_s": row["runtime_s"],
            "peak_ram_mb": row["peak_ram_mb"],
            "peak_vram_mb": row["peak_vram_mb"],
            "quality": quality,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    manifest_payload = dict(existing)
    manifest_payload.setdefault("title", "Surface Reconstruction Method Comparison")
    manifest_payload["source_scan"] = input_name
    manifest_payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    manifest_payload["methods"] = list(methods_by_id.values())

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
    print(f"[INFO] Updated showcase manifest: {manifest_path}")


def _build_params(
    quality: str, smoothing_iterations: int, median_spacing: float
) -> Dict[str, Any]:
    q = quality.lower()
    poisson_depth = {"low": 7, "medium": 9, "high": 10}.get(q, 9)
    bpa_mult = {"low": 8.0, "medium": 4.0, "high": 2.0}.get(q, 4.0)
    nksr_detail = {"low": 0.4, "medium": 0.7, "high": 1.0}.get(q, 0.7)
    return {
        "quality": q,
        "median_spacing": median_spacing,
        "poisson_depth": poisson_depth,
        "ball_radius_multiplier": bpa_mult,
        "smoothing_iterations": smoothing_iterations,
        "confidence_threshold": 0.45,
        "nksr_detail_level": nksr_detail,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark CPU and GPU surface reconstructors on a point cloud scan."
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to input scan (.e57 or .ply).",
    )
    parser.add_argument(
        "--methods",
        default=DEFAULT_METHODS,
        help=f"Comma-separated method IDs (default: {DEFAULT_METHODS}).",
    )
    parser.add_argument(
        "--quality",
        default="medium",
        choices=["low", "medium", "high"],
        help="Reconstruction quality preset (default: medium).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(BACKEND_DIR / "benchmark_results"),
        help="Directory for benchmark_results.json and benchmark_table.md.",
    )
    parser.add_argument(
        "--export-showcase",
        action="store_true",
        help="Export <method_id>.glb to backend/static/showcase/ and update manifest.json.",
    )
    parser.add_argument(
        "--manifest-path",
        default=str(DEFAULT_MANIFEST_PATH),
        help="Path to showcase manifest.json (used with --export-showcase).",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=15000,
        help="Surface sample count for Chamfer and Hausdorff P95 (default: 15000).",
    )
    parser.add_argument(
        "--target-points",
        type=int,
        default=250000,
        help="Maximum points kept during ingest downsampling (default: 250000).",
    )
    parser.add_argument(
        "--std-ratio",
        type=float,
        default=2.0,
        help="Statistical outlier removal std ratio (default: 2.0).",
    )
    parser.add_argument(
        "--smoothing-iterations",
        type=int,
        default=5,
        help="Taubin smoothing iterations applied post-reconstruction (default: 5).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    input_path = Path(args.input).resolve()
    if not input_path.exists():
        print(f"[ERROR] Input scan not found: {input_path}", file=sys.stderr)
        return 1

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    glb_dir = SHOWCASE_DIR if args.export_showcase else (output_dir / "meshes")
    glb_dir.mkdir(parents=True, exist_ok=True)

    cuda_ok, torch_mod = _cuda_available()
    requested_methods = [m.strip() for m in args.methods.split(",") if m.strip()]
    known_registry = {entry["method_id"]: entry for entry in list_reconstructors()}

    print(f"[INFO] Loading scan: {input_path}")
    t_load = time.perf_counter()
    cloud_raw, _ingest_info = load_scan(str(input_path), target_points=args.target_points)
    cloud_clean, outliers_removed = denoise_point_cloud(
        cloud_raw, std_ratio=args.std_ratio
    )
    cloud = estimate_and_orient_normals(cloud_clean, k=24)
    median_spacing = cloud.median_spacing()
    print(
        f"[INFO] Prepared {len(cloud.points):,} points (removed {outliers_removed:,} outliers, "
        f"median spacing {median_spacing:.5f}) in {time.perf_counter() - t_load:.2f}s "
        f"(CUDA: {'yes' if cuda_ok else 'no'})"
    )

    params = _build_params(args.quality, args.smoothing_iterations, median_spacing)
    results: List[Dict[str, Any]] = []
    showcase_entries: List[Dict[str, Any]] = []

    for method_id in requested_methods:
        print(f"\n--- Method: {method_id} ---")
        try:
            reconstructor = get_reconstructor(method_id)
        except Exception as exc:
            print(f"[SKIP] {method_id}: unknown or failed to load ({exc})")
            results.append(
                {
                    "method_id": method_id,
                    "display_name": known_registry.get(method_id, {}).get(
                        "display_name", method_id
                    ),
                    "status": "skipped",
                    "reason": str(exc),
                }
            )
            continue

        available, reason = reconstructor.is_available()
        if not available:
            msg = reason or "Not available in this environment."
            print(f"[SKIP] {reconstructor.display_name} ({method_id}): {msg}")
            results.append(
                {
                    "method_id": method_id,
                    "display_name": reconstructor.display_name,
                    "category": reconstructor.category,
                    "citation": reconstructor.citation,
                    "status": "skipped",
                    "reason": msg,
                }
            )
            continue

        if cuda_ok:
            torch_mod.cuda.empty_cache()
            torch_mod.cuda.reset_peak_memory_stats()

        tracemalloc.start()
        t_start = time.perf_counter()
        try:
            mesh = reconstructor.reconstruct(cloud, dict(params))
            if args.smoothing_iterations > 0 and len(mesh.faces) > 0:
                mesh = taubin_smooth_mesh(
                    mesh, iterations=args.smoothing_iterations, lamb=0.5, mu=-0.53
                )
            mesh.confidence = compute_vertex_confidence(
                mesh.vertices, cloud.points, median_spacing, k=8
            )
            runtime_s = time.perf_counter() - t_start
            _, peak_bytes = tracemalloc.get_traced_memory()
        except Exception as exc:
            tracemalloc.stop()
            print(f"[ERROR] {reconstructor.display_name} ({method_id}) failed: {exc}")
            results.append(
                {
                    "method_id": method_id,
                    "display_name": reconstructor.display_name,
                    "category": reconstructor.category,
                    "citation": reconstructor.citation,
                    "status": "error",
                    "error": str(exc),
                }
            )
            continue
        finally:
            if tracemalloc.is_tracing():
                tracemalloc.stop()

        peak_ram_mb = peak_bytes / (1024.0 * 1024.0)
        peak_vram_mb: Optional[float] = None
        if cuda_ok:
            peak_vram_mb = torch_mod.cuda.max_memory_allocated() / (1024.0 * 1024.0)

        topo = compute_mesh_topology_stats(mesh.faces)
        conf_arr = (
            np.asarray(mesh.confidence, dtype=np.float32)
            if mesh.confidence is not None and len(mesh.confidence) > 0
            else None
        )
        conf_mean = float(np.mean(conf_arr)) if conf_arr is not None else None
        conf_p10 = float(np.percentile(conf_arr, 10)) if conf_arr is not None else None

        chamfer_err, hausdorff_p95 = compute_surface_errors(
            cloud, mesh, num_samples=args.samples
        )

        glb_path = glb_dir / f"{method_id}.glb"
        write_glb(glb_path, mesh)
        file_size_mb = (
            glb_path.stat().st_size / (1024.0 * 1024.0) if glb_path.exists() else 0.0
        )

        row: Dict[str, Any] = {
            "method_id": method_id,
            "display_name": reconstructor.display_name,
            "category": reconstructor.category,
            "citation": reconstructor.citation,
            "status": "ok",
            "runtime_s": _round_opt(runtime_s, 3),
            "peak_ram_mb": _round_opt(peak_ram_mb, 2),
            "peak_vram_mb": _round_opt(peak_vram_mb, 2),
            "vertices": int(len(mesh.vertices)),
            "triangles": int(len(mesh.faces)),
            "is_watertight": bool(topo.get("is_watertight", False)),
            "boundary_edges": int(topo.get("boundary_edges", 0)),
            "non_manifold_edges": int(topo.get("non_manifold_edges", 0)),
            "confidence_mean": _round_opt(conf_mean, 4),
            "confidence_p10": _round_opt(conf_p10, 4),
            "chamfer_error": _round_opt(chamfer_err, 6),
            "hausdorff_p95": _round_opt(hausdorff_p95, 6),
            "file_size_mb": _round_opt(file_size_mb, 3),
            "glb_path": str(glb_path),
        }
        results.append(row)
        showcase_entries.append(row)

        print(
            f"[OK] {runtime_s:.2f}s | {row['vertices']:,} verts / {row['triangles']:,} tris | "
            f"watertight={row['is_watertight']} | chamfer={row['chamfer_error']} | "
            f"H95={row['hausdorff_p95']} | {row['file_size_mb']:.2f} MB"
        )

    meta = {
        "input_file": input_path.name,
        "points": int(len(cloud.points)),
        "quality": args.quality,
        "samples": int(args.samples),
        "cuda_available": cuda_ok,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    json_path = output_dir / "benchmark_results.json"
    json_path.write_text(
        json.dumps({"metadata": meta, "results": results}, indent=2),
        encoding="utf-8",
    )

    md_path = output_dir / "benchmark_table.md"
    md_path.write_text(_render_markdown_table(results, meta), encoding="utf-8")

    print(f"\n[INFO] Wrote {json_path}")
    print(f"[INFO] Wrote {md_path}")

    if args.export_showcase and showcase_entries:
        _update_showcase_manifest(
            Path(args.manifest_path).resolve(),
            showcase_entries,
            input_name=input_path.name,
            quality=args.quality,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

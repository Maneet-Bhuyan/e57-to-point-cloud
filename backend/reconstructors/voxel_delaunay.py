"""Pure-NumPy/SciPy sparse-voxel tangent-plane Delaunay surface reconstructor.

Clean-room implementation conceptually inspired by ImMesh (Lin et al., IEEE T-RO 2023).
Zero Open3D or C++ build dependencies — runs on any Python version with NumPy and SciPy.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import Delaunay, QhullError, cKDTree

from reconstructors.base import BaseReconstructor, MeshData, PointCloudData


def _area_weighted_normals(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    n = len(vertices)
    normals = np.zeros((n, 3), dtype=np.float64)
    if len(faces) == 0:
        if n > 0:
            normals[:, 2] = 1.0
        return normals.astype(np.float32)
    v0 = vertices[faces[:, 0]]
    v1 = vertices[faces[:, 1]]
    v2 = vertices[faces[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0).astype(np.float64)
    np.add.at(normals, faces[:, 0], fn)
    np.add.at(normals, faces[:, 1], fn)
    np.add.at(normals, faces[:, 2], fn)
    lens = np.linalg.norm(normals, axis=1, keepdims=True)
    valid = lens[:, 0] > 1e-12
    normals[valid] /= lens[valid]
    normals[~valid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return normals.astype(np.float32)


class VoxelDelaunayReconstructor(BaseReconstructor):
    """Sparse-voxel tangent-plane Delaunay meshing (pure NumPy + SciPy)."""

    method_id = "voxel_delaunay"
    display_name = "Voxel Delaunay (ImMesh-Inspired)"
    category = "cpu"
    description = (
        "Pure NumPy/SciPy sparse-voxel local PCA tangent projection with 2D Delaunay "
        "triangulation, adaptive edge pruning, and exact measured-vertex retention."
    )
    citation = "Inspired by ImMesh (Lin et al., IEEE T-RO 2023)"

    @classmethod
    def is_available(cls) -> Tuple[bool, Optional[str]]:
        return True, None

    def reconstruct(self, cloud: PointCloudData, params: Dict[str, Any]) -> MeshData:
        pts = np.asarray(cloud.points, dtype=np.float64)
        cols = np.asarray(cloud.colors, dtype=np.float32)
        nrms = (
            np.asarray(cloud.normals, dtype=np.float64)
            if cloud.normals is not None and len(cloud.normals) == len(pts)
            else None
        )
        n_pts = len(pts)
        if n_pts < 3:
            return MeshData(
                vertices=pts.astype(np.float32),
                faces=np.zeros((0, 3), dtype=np.int32),
                normals=(
                    nrms.astype(np.float32)
                    if nrms is not None
                    else np.zeros((n_pts, 3), dtype=np.float32)
                ),
                colors=cols,
                metadata={"method": self.method_id, "note": "insufficient_points"},
            )

        median_spacing = float(
            params.get("median_spacing") or cloud.median_spacing()
        )
        if not np.isfinite(median_spacing) or median_spacing <= 1e-8:
            median_spacing = 0.01

        quality = str(params.get("quality", "medium")).lower()
        default_scale = {"low": 6.5, "medium": 5.5, "high": 4.5}.get(quality, 5.5)
        voxel_scale = float(params.get("voxel_scale") or default_scale)
        voxel_scale = max(2.5, min(14.0, voxel_scale))

        edge_factor = float(params.get("edge_factor", 3.8))
        edge_factor = max(2.0, min(8.0, edge_factor))

        bbox_min = pts.min(axis=0)
        bbox_max = pts.max(axis=0)
        diag = float(np.linalg.norm(bbox_max - bbox_min))
        diag = max(diag, median_spacing * 10.0)

        voxel_size = max(voxel_scale * median_spacing, diag / 200.0)
        voxel_size = min(voxel_size, diag / 3.0)

        # Partition points into sparse 3D voxels.
        keys = np.floor((pts - bbox_min) / voxel_size).astype(np.int64)
        # Keep voxel count bounded for very sparse/large scans.
        unique_keys = np.unique(keys, axis=0)
        if len(unique_keys) > 6500:
            factor = float((len(unique_keys) / 5000.0) ** (1.0 / 3.0))
            voxel_size *= max(factor, 1.15)
            keys = np.floor((pts - bbox_min) / voxel_size).astype(np.int64)

        voxel_map: Dict[Tuple[int, int, int], List[int]] = defaultdict(list)
        for idx, k in enumerate(keys.tolist()):
            voxel_map[(k[0], k[1], k[2])].append(idx)

        tree = cKDTree(pts)
        halo_radius = 0.90 * voxel_size
        max_neighbors = 64
        max_edge_sq = (edge_factor * median_spacing) ** 2
        min_area_sq = (1e-6 * diag * diag) ** 2

        seen_faces = set()
        edge_counts: Dict[Tuple[int, int], int] = defaultdict(int)
        kept_faces: List[Tuple[int, int, int]] = []
        voxels_processed = 0

        for vkey, core_list in voxel_map.items():
            if len(core_list) < 3:
                continue
            core_set = set(core_list)
            center = bbox_min + (np.array(vkey, dtype=np.float64) + 0.5) * voxel_size

            nbr_idx = tree.query_ball_point(center, r=halo_radius)
            if len(nbr_idx) < 3:
                continue

            if len(nbr_idx) > max_neighbors:
                # Prefer core points first, then closest halo points by distance.
                nbr_arr = np.asarray(nbr_idx, dtype=np.int32)
                d2 = np.sum((pts[nbr_arr] - center) ** 2, axis=1)
                order = np.argsort(d2)[:max_neighbors]
                nbr_arr = nbr_arr[order]
            else:
                nbr_arr = np.asarray(nbr_idx, dtype=np.int32)

            local_pts = pts[nbr_arr]
            centroid = local_pts.mean(axis=0)
            centered = local_pts - centroid
            cov = (centered.T @ centered) / max(len(local_pts) - 1, 1)
            eigvals, eigvecs = np.linalg.eigh(cov)

            # Skip nearly collinear or degenerate patches.
            if eigvals[1] <= 1e-12 or eigvals[2] <= 1e-12:
                continue

            local_n = eigvecs[:, 0].copy()
            u_axis = eigvecs[:, 2]
            v_axis = eigvecs[:, 1]

            # Ensure right-handed basis (u x v == n).
            if np.dot(np.cross(u_axis, v_axis), local_n) < 0.0:
                v_axis = -v_axis

            # Orient local normal to align with input normals if available.
            if nrms is not None:
                mean_n = nrms[nbr_arr].mean(axis=0)
                if np.linalg.norm(mean_n) > 1e-6 and np.dot(local_n, mean_n) < 0.0:
                    local_n = -local_n
                    v_axis = -v_axis

            uv = np.column_stack((centered @ u_axis, centered @ v_axis))
            try:
                tri = Delaunay(uv)
            except QhullError:
                continue

            voxels_processed += 1

            for simplex in tri.simplices:
                i0 = int(nbr_arr[simplex[0]])
                i1 = int(nbr_arr[simplex[1]])
                i2 = int(nbr_arr[simplex[2]])

                if i0 == i1 or i1 == i2 or i0 == i2:
                    continue

                # Retain only triangles anchored in this voxel's core.
                if (
                    i0 not in core_set
                    and i1 not in core_set
                    and i2 not in core_set
                ):
                    continue

                # Deduplicate regardless of winding order.
                s_key = tuple(sorted((i0, i1, i2)))
                if s_key in seen_faces:
                    continue

                p0, p1, p2 = pts[i0], pts[i1], pts[i2]
                e01 = p1 - p0
                e12 = p2 - p1
                e20 = p0 - p2
                l01_sq = float(np.dot(e01, e01))
                l12_sq = float(np.dot(e12, e12))
                l20_sq = float(np.dot(e20, e20))
                longest_sq = max(l01_sq, l12_sq, l20_sq)
                if longest_sq > max_edge_sq or longest_sq <= 1e-16:
                    continue

                cross = np.cross(e01, p2 - p0)
                cross_sq = float(np.dot(cross, cross))
                if cross_sq <= min_area_sq:
                    continue

                # Reject extreme slivers (height / base too small).
                if cross_sq < (0.015 * longest_sq) ** 2:
                    continue

                # Maintain 2-manifoldness across overlapping voxel halos.
                e0 = (i0, i1) if i0 < i1 else (i1, i0)
                e1 = (i1, i2) if i1 < i2 else (i2, i1)
                e2 = (i2, i0) if i2 < i0 else (i0, i2)
                if (
                    edge_counts[e0] >= 2
                    or edge_counts[e1] >= 2
                    or edge_counts[e2] >= 2
                ):
                    continue

                # Align winding so triangle normal faces local_n.
                if float(np.dot(cross, local_n)) < 0.0:
                    i1, i2 = i2, i1

                seen_faces.add(s_key)
                edge_counts[e0] += 1
                edge_counts[e1] += 1
                edge_counts[e2] += 1
                kept_faces.append((i0, i1, i2))

        if not kept_faces:
            return MeshData(
                vertices=np.zeros((0, 3), dtype=np.float32),
                faces=np.zeros((0, 3), dtype=np.int32),
                normals=np.zeros((0, 3), dtype=np.float32),
                colors=np.zeros((0, 3), dtype=np.float32),
                metadata={
                    "method": self.method_id,
                    "voxel_scale": voxel_scale,
                    "edge_factor": edge_factor,
                    "voxels_processed": voxels_processed,
                },
            )

        faces_raw = np.asarray(kept_faces, dtype=np.int32)
        # Compact to referenced vertices so exported GLB/OBJ/PLY/STL are lean.
        used_idx, inverse = np.unique(faces_raw.reshape(-1), return_inverse=True)
        out_verts = pts[used_idx].astype(np.float32)
        out_colors = cols[used_idx].astype(np.float32)
        out_faces = inverse.reshape((-1, 3)).astype(np.int32)
        out_normals = _area_weighted_normals(out_verts, out_faces)

        return MeshData(
            vertices=out_verts,
            faces=out_faces,
            normals=out_normals,
            colors=out_colors,
            source_tags=np.zeros((len(out_verts),), dtype=np.uint8),
            metadata={
                "method": self.method_id,
                "voxel_scale": round(voxel_scale, 3),
                "edge_factor": round(edge_factor, 3),
                "median_spacing": round(median_spacing, 6),
                "voxel_size": round(voxel_size, 6),
                "voxels_processed": voxels_processed,
            },
        )

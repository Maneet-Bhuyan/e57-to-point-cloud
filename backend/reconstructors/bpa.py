"""Ball Pivoting Algorithm (BPA) surface reconstructor (CPU, via Open3D).

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import importlib.util
from typing import Any, Dict, Optional, Tuple

import numpy as np

from reconstructors.base import BaseReconstructor, MeshData, PointCloudData


class BPAReconstructor(BaseReconstructor):
    """Adaptive Ball Pivoting reconstruction with color-safe topology cleanup."""

    method_id = "bpa"
    display_name = "Ball Pivoting (BPA)"
    category = "cpu"
    description = (
        "Preserves exact input vertex positions using median-spacing log-spaced "
        "ball radii and assigns vertex colors before duplicate/degenerate cleanup."
    )
    citation = "Bernardini et al., IEEE TVCG 1999"

    @classmethod
    def is_available(cls) -> Tuple[bool, Optional[str]]:
        if importlib.util.find_spec("open3d") is None:
            return False, "Requires Open3D (installed in Docker / Python 3.10-3.12)"
        return True, None

    def reconstruct(self, cloud: PointCloudData, params: Dict[str, Any]) -> MeshData:
        ok, reason = self.is_available()
        if not ok:
            raise RuntimeError(reason or "Open3D is not installed.")

        import open3d as o3d

        median_spacing = float(
            params.get("median_spacing") or cloud.median_spacing()
        )
        if not np.isfinite(median_spacing) or median_spacing <= 1e-8:
            median_spacing = 0.01

        quality = str(params.get("quality", "medium")).lower()
        default_mult = {"low": 3.5, "medium": 2.9, "high": 2.5}.get(quality, 2.9)
        base_mult = float(params.get("bpa_multiplier") or default_mult)
        base_mult = max(1.5, min(6.0, base_mult))

        min_r = median_spacing * base_mult
        max_r = min_r * 3.5
        radii = np.geomspace(min_r, max_r, num=4).tolist()

        pcd = o3d.geometry.PointCloud()
        pcd.points = o3d.utility.Vector3dVector(cloud.points.astype(np.float64))
        pcd.colors = o3d.utility.Vector3dVector(
            np.clip(cloud.colors, 0.0, 1.0).astype(np.float64)
        )
        if cloud.normals is not None and len(cloud.normals) == len(cloud.points):
            pcd.normals = o3d.utility.Vector3dVector(cloud.normals.astype(np.float64))
        else:
            pcd.estimate_normals()

        mesh = o3d.geometry.TriangleMesh.create_from_point_cloud_ball_pivoting(
            pcd, o3d.utility.DoubleVector(radii)
        )

        # Assign colors BEFORE topology cleanup so indices stay aligned with pcd.
        if len(mesh.vertices) == len(pcd.points):
            mesh.vertex_colors = o3d.utility.Vector3dVector(
                np.clip(cloud.colors, 0.0, 1.0).astype(np.float64)
            )

        mesh.remove_degenerate_triangles()
        mesh.remove_duplicated_triangles()
        mesh.remove_duplicated_vertices()
        mesh.remove_unreferenced_vertices()
        mesh.compute_vertex_normals()

        vertices = np.asarray(mesh.vertices, dtype=np.float32)
        faces = np.asarray(mesh.triangles, dtype=np.int32)
        normals = np.asarray(mesh.vertex_normals, dtype=np.float32)
        if mesh.has_vertex_colors() and len(mesh.vertex_colors) == len(vertices):
            colors = np.asarray(mesh.vertex_colors, dtype=np.float32)
        else:
            colors = np.full((len(vertices), 3), 0.72, dtype=np.float32)

        return MeshData(
            vertices=vertices,
            faces=faces,
            normals=normals,
            colors=colors,
            source_tags=np.zeros((len(vertices),), dtype=np.uint8),
            metadata={
                "method": self.method_id,
                "bpa_multiplier": round(base_mult, 3),
                "radii": [round(float(r), 6) for r in radii],
                "median_spacing": round(median_spacing, 6),
            },
        )

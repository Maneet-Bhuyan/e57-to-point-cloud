"""Screened Poisson surface reconstruction backend (CPU, via Open3D).

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import importlib.util
from typing import Any, Dict, Optional, Tuple

import numpy as np
from scipy.spatial import cKDTree

from reconstructors.base import BaseReconstructor, MeshData, PointCloudData

QUALITY_DEPTH_MAP = {
    "low": 8,
    "medium": 9,
    "high": 10,
}


class PoissonReconstructor(BaseReconstructor):
    """Screened Poisson reconstruction with density trimming and floater removal."""

    method_id = "poisson"
    display_name = "Screened Poisson"
    category = "cpu"
    description = (
        "Smooth watertight implicit surface reconstruction with quantile density "
        "trimming, small-component pruning, and nearest-neighbor RGB transfer."
    )
    citation = "Kazhdan & Hoppe, ACM TOG 2013"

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

        quality = str(params.get("quality", "medium")).lower()
        default_depth = QUALITY_DEPTH_MAP.get(quality, 9)
        depth = int(params.get("poisson_depth") or default_depth)
        depth = max(5, min(12, depth))

        density_trim_quantile = float(params.get("density_trim_quantile", 0.05))
        density_trim_quantile = max(0.0, min(0.45, density_trim_quantile))

        pcd = o3d.geometry.PointCloud()
        pcd.points = o3d.utility.Vector3dVector(cloud.points.astype(np.float64))
        pcd.colors = o3d.utility.Vector3dVector(
            np.clip(cloud.colors, 0.0, 1.0).astype(np.float64)
        )
        if cloud.normals is not None and len(cloud.normals) == len(cloud.points):
            pcd.normals = o3d.utility.Vector3dVector(cloud.normals.astype(np.float64))
        else:
            pcd.estimate_normals()

        mesh, densities = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(
            pcd, depth=depth, width=0, scale=1.1, linear_fit=False
        )
        densities_arr = np.asarray(densities, dtype=np.float64)

        if density_trim_quantile > 0.0 and len(densities_arr) > 0:
            threshold = float(np.quantile(densities_arr, density_trim_quantile))
            mesh.remove_vertices_by_mask(densities_arr < threshold)

        mesh.remove_degenerate_triangles()
        mesh.remove_duplicated_triangles()
        mesh.remove_duplicated_vertices()
        mesh.remove_unreferenced_vertices()

        # Keep significant connected components (prune detached floaters < 1% of max).
        if len(mesh.triangles) > 0:
            tri_clusters, cluster_n_tris, _ = mesh.cluster_connected_triangles()
            cluster_n_tris_arr = np.asarray(cluster_n_tris)
            if len(cluster_n_tris_arr) > 1:
                min_keep = max(12, int(0.01 * int(cluster_n_tris_arr.max())))
                tri_clusters_arr = np.asarray(tri_clusters)
                remove_mask = cluster_n_tris_arr[tri_clusters_arr] < min_keep
                if not np.all(remove_mask):
                    mesh.remove_triangles_by_mask(remove_mask)
                    mesh.remove_unreferenced_vertices()

        mesh.compute_vertex_normals()

        vertices = np.asarray(mesh.vertices, dtype=np.float32)
        faces = np.asarray(mesh.triangles, dtype=np.int32)
        normals = np.asarray(mesh.vertex_normals, dtype=np.float32)

        if len(vertices) > 0 and len(cloud.points) > 0:
            tree = cKDTree(cloud.points)
            _, nn_idx = tree.query(vertices, k=1)
            colors = cloud.colors[nn_idx].astype(np.float32)
        else:
            colors = np.full((len(vertices), 3), 0.72, dtype=np.float32)

        return MeshData(
            vertices=vertices,
            faces=faces,
            normals=normals,
            colors=colors,
            metadata={
                "method": self.method_id,
                "poisson_depth": depth,
                "density_trim_quantile": density_trim_quantile,
            },
        )

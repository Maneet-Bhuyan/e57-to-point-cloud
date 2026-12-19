"""Shared data contracts and abstract base class for surface reconstructors.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np


@dataclass
class PointCloudData:
    """Cleaned, centroid-shifted point cloud passed into reconstructors."""

    points: np.ndarray  # (N, 3) float32, centroid-shifted
    colors: np.ndarray  # (N, 3) float32 in [0, 1]
    normals: Optional[np.ndarray]  # (N, 3) float32 unit normals, or None
    centroid_offset: np.ndarray = field(
        default_factory=lambda: np.zeros(3, dtype=np.float64)
    )  # (3,) float64 global origin subtracted during ingest
    scan_origins: List[np.ndarray] = field(default_factory=list)  # per-scan origins (centroid-shifted)
    profile: Dict[str, Any] = field(default_factory=dict)

    def median_spacing(self, sample_size: int = 20000) -> float:
        """Estimate median nearest-neighbor spacing using scipy.spatial.cKDTree."""
        from scipy.spatial import cKDTree

        n = len(self.points)
        if n < 2:
            return 0.01
        pts = self.points
        tree = cKDTree(pts)
        if n > sample_size:
            rng = np.random.default_rng(42)
            idx = rng.choice(n, size=sample_size, replace=False)
            query_pts = pts[idx]
        else:
            query_pts = pts
        dists, _ = tree.query(query_pts, k=2)
        nn = dists[:, 1]
        finite = nn[np.isfinite(nn) & (nn > 0)]
        if len(finite) == 0:
            return 0.01
        return float(np.median(finite))


@dataclass
class MeshData:
    """Standardized triangle mesh representation across CPU and GPU backends."""

    vertices: np.ndarray  # (N, 3) float32
    faces: np.ndarray  # (M, 3) int32
    normals: np.ndarray  # (N, 3) float32
    colors: np.ndarray  # (N, 3) float32 in [0, 1]
    confidence: Optional[np.ndarray] = None  # (N,) float32 in [0, 1]
    source_tags: Optional[np.ndarray] = None  # (N,) uint8: 0=measured, 1=interpolated/neural_filled
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.vertices = np.asarray(self.vertices, dtype=np.float32)
        self.faces = np.asarray(self.faces, dtype=np.int32)
        n = len(self.vertices)
        if self.normals is None or len(self.normals) != n:
            self.normals = np.zeros((n, 3), dtype=np.float32)
            if n > 0:
                self.normals[:, 2] = 1.0
        else:
            self.normals = np.asarray(self.normals, dtype=np.float32)
        if self.colors is None or len(self.colors) != n:
            self.colors = np.full((n, 3), 0.72, dtype=np.float32)
        else:
            self.colors = np.clip(np.asarray(self.colors, dtype=np.float32), 0.0, 1.0)
        if self.confidence is None:
            self.confidence = np.ones((n,), dtype=np.float32)
        else:
            self.confidence = np.clip(np.asarray(self.confidence, dtype=np.float32), 0.0, 1.0)
        if self.source_tags is not None:
            self.source_tags = np.asarray(self.source_tags, dtype=np.uint8)


class BaseReconstructor(ABC):
    """Abstract interface implemented by all CPU and GPU surface reconstructors."""

    method_id: str = "base"
    display_name: str = "Base Reconstructor"
    category: str = "cpu"  # "cpu" or "gpu"
    description: str = ""
    citation: str = ""

    @classmethod
    def is_available(cls) -> Tuple[bool, Optional[str]]:
        """Return (available, reason_if_unavailable)."""
        return True, None

    @abstractmethod
    def reconstruct(self, cloud: PointCloudData, params: Dict[str, Any]) -> MeshData:
        """Reconstruct a triangle mesh from a cleaned PointCloudData instance."""
        raise NotImplementedError

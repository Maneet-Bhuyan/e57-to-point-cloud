"""Point2CAD (Analytic Primitives + B-Rep Reconstruction) GPU backend stub.

Implements the ``BaseReconstructor`` interface for reverse-engineering CAD
parts from 3D point clouds on CUDA hardware. See
``docs/gpu-handoff/GPU_PROMPT.md`` for setup (including official Docker flow).

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import importlib.util
from typing import Any, Dict, Optional, Tuple

from .base import BaseReconstructor, MeshData, PointCloudData

_HANDOFF_DOC = "docs/gpu-handoff/GPU_PROMPT.md"


class Point2CADReconstructor(BaseReconstructor):
    """Analytic CAD primitive fitting and B-Rep intersection reconstruction.

    Citation:
        Liu, Y., Obukhov, A., Wegner, J. D., & Schindler, K. (2024).
        Point2CAD: Reverse Engineering CAD Models from 3D Point Clouds.
        IEEE/CVF CVPR 2024.

    Intended CUDA Contract
    ----------------------
    Point2CAD decomposes mechanical/industrial scans into exact analytic
    surface primitives and recovers crisp B-Rep topological intersections:

    1. **Instance segmentation:**
       Predict per-point primitive clusters (using a pretrained segmentation
       backbone or supplied cluster labels in ``cloud.profile``).
    2. **Analytic & freeform fitting:**
       Fit planes, spheres, cylinders, cones, and open/closed freeform NURBS
       or INR patches to each cluster.
    3. **B-Rep topology recovery:**
       Intersect adjacent analytic surfaces to reconstruct sharp creases,
       corner vertices, and trimmed face loops.
    4. **Tessellation for viewing & benchmarking:**
       Export a clean triangle mesh as ``MeshData`` with ``source_tags`` set to
       ``0`` on fitted measured surfaces (and ``1`` on extrapolated B-Rep fill
       if applicable), plus primitive counts and optional B-Rep edge/file paths
       in ``MeshData.metadata``.

    Expected ``params`` Keys
    ------------------------
    - ``cad_tessellation_tol`` (float, default ``0.002``):
      Chordal deviation tolerance for converting trimmed B-Rep faces to triangles.
    - ``cad_min_cluster_points`` (int, default ``100``):
      Minimum cluster size required to fit an analytic primitive.
    - ``cad_export_step`` (bool, default ``False``):
      When ``True`` and supported by the local Point2CAD runtime, persist a
      STEP/IGES file path in ``MeshData.metadata["step_path"]``.
    """

    method_id: str = "point2cad"
    display_name: str = "Point2CAD (B-Rep CAD)"
    category: str = "gpu"
    description: str = (
        "Reverse-engineers mechanical point clouds into analytic CAD primitives "
        "and sharp B-Rep intersections."
    )
    citation: str = "Liu et al., CVPR 2024"

    @classmethod
    def is_available(cls) -> Tuple[bool, Optional[str]]:
        """Check that PyTorch with CUDA is available."""
        if importlib.util.find_spec("torch") is None:
            return (
                False,
                f"Requires PyTorch with CUDA and optional Point2CAD runtime/Docker (see {_HANDOFF_DOC})",
            )
        try:
            import torch
        except Exception as exc:
            return (
                False,
                f"PyTorch failed to import ({exc}); requires CUDA GPU (see {_HANDOFF_DOC})",
            )
        if not torch.cuda.is_available():
            return (
                False,
                f"Requires CUDA GPU and optional Point2CAD runtime/Docker (see {_HANDOFF_DOC})",
            )
        return True, None

    def reconstruct(self, cloud: PointCloudData, params: Dict[str, Any]) -> MeshData:
        """Stub entry point for Point2CAD B-Rep reconstruction."""
        available, reason = self.is_available()
        detail = reason or "Point2CAD runtime has not been installed on this machine."
        raise RuntimeError(
            f"Point2CAD reconstructor is not executable in this environment: {detail} "
            f"Follow {_HANDOFF_DOC} on a CUDA workstation to enable this backend."
        )

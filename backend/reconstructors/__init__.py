"""Surface reconstructor registry for E57 Meshify.

CPU reconstructors are always registered. Optional GPU reconstructor hooks
(NKSR, S2DF, Point2CAD) are discovered dynamically when present.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

from typing import Any, Dict, List, Type

from reconstructors.base import BaseReconstructor
from reconstructors.bpa import BPAReconstructor
from reconstructors.poisson import PoissonReconstructor
from reconstructors.voxel_delaunay import VoxelDelaunayReconstructor

RECONSTRUCTORS: Dict[str, Type[BaseReconstructor]] = {
    PoissonReconstructor.method_id: PoissonReconstructor,
    VoxelDelaunayReconstructor.method_id: VoxelDelaunayReconstructor,
    BPAReconstructor.method_id: BPAReconstructor,
}

# Optional GPU research hooks (loaded cleanly when modules exist).
for _mod_name, _cls_name in (
    ("reconstructors.nksr_gpu", "NKSRReconstructor"),
    ("reconstructors.s2df_gpu", "S2DFReconstructor"),
    ("reconstructors.point2cad_gpu", "Point2CADReconstructor"),
):
    try:
        _mod = __import__(_mod_name, fromlist=[_cls_name])
        _cls = getattr(_mod, _cls_name, None)
        if _cls is not None and issubclass(_cls, BaseReconstructor):
            RECONSTRUCTORS[_cls.method_id] = _cls
    except Exception:
        pass


def list_reconstructors() -> List[Dict[str, Any]]:
    """Return metadata and runtime availability for all registered methods."""
    items: List[Dict[str, Any]] = []
    for method_id, cls in RECONSTRUCTORS.items():
        available, reason = cls.is_available()
        items.append(
            {
                "method_id": method_id,
                "display_name": cls.display_name,
                "category": cls.category,
                "description": cls.description,
                "citation": cls.citation,
                "available": bool(available),
                "unavailable_reason": reason,
            }
        )
    return items


def get_reconstructor(method_id: str) -> BaseReconstructor:
    """Instantiate a reconstructor by method_id."""
    key = (method_id or "poisson").strip().lower()
    if key not in RECONSTRUCTORS:
        supported = ", ".join(sorted(RECONSTRUCTORS.keys()))
        raise ValueError(f"Unknown reconstruction method '{key}'. Supported: {supported}")
    return RECONSTRUCTORS[key]()


__all__ = [
    "RECONSTRUCTORS",
    "BaseReconstructor",
    "PoissonReconstructor",
    "VoxelDelaunayReconstructor",
    "BPAReconstructor",
    "list_reconstructors",
    "get_reconstructor",
]

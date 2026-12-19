"""Core point-cloud ingest, cleaning, normal estimation, reconstruction, and QA pipeline.

Pure-Python/NumPy/SciPy paths work without Open3D or pye57 so `.ply` samples and
`voxel_delaunay` run on any Python environment (including Python 3.14+). When
`open3d` and `pye57` are installed (e.g., Docker / Python 3.10-3.12), full `.e57`
ingest, Poisson, and Ball Pivoting are automatically enabled.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import importlib.util
import math
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from scipy import sparse
from scipy.spatial import cKDTree

from exporters import export_mesh_bundle
from reconstructors import get_reconstructor
from reconstructors.base import MeshData, PointCloudData

HAS_OPEN3D = importlib.util.find_spec("open3d") is not None
HAS_PYE57 = importlib.util.find_spec("pye57") is not None

PIPELINE_STEPS: List[Dict[str, str]] = [
    {"id": "profiling", "label": "Scan Profiling"},
    {"id": "ingesting", "label": "Spec-Compliant Ingest"},
    {"id": "downsampling", "label": "Adaptive Voxel Sampling"},
    {"id": "denoising", "label": "SOR + ROR Denoising"},
    {"id": "normals", "label": "Sensor-Origin Normals"},
    {"id": "reconstructing", "label": "Surface Reconstruction"},
    {"id": "smoothing", "label": "Taubin Smoothing & Confidence"},
    {"id": "exporting", "label": "Multi-Format Export"},
]

_PLY_TYPE_MAP: Dict[str, str] = {
    "char": "i1",
    "int8": "i1",
    "uchar": "u1",
    "uint8": "u1",
    "short": "<i2",
    "int16": "<i2",
    "ushort": "<u2",
    "uint16": "<u2",
    "int": "<i4",
    "int32": "<i4",
    "uint": "<u4",
    "uint32": "<u4",
    "float": "<f4",
    "float32": "<f4",
    "double": "<f8",
    "float64": "<f8",
}

_PLY_BE_TYPE_MAP: Dict[str, str] = {
    k: v.replace("<", ">") for k, v in _PLY_TYPE_MAP.items()
}


def _quat_wxyz_to_matrix(q: np.ndarray) -> np.ndarray:
    """Convert quaternion [w, x, y, z] to 3x3 rotation matrix."""
    q = np.asarray(q, dtype=np.float64).reshape(-1)
    if len(q) == 9:
        return q.reshape(3, 3)
    if len(q) != 4:
        return np.eye(3, dtype=np.float64)
    n = np.linalg.norm(q)
    if n < 1e-12:
        return np.eye(3, dtype=np.float64)
    w, x, y, z = q / n
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _intensity_to_rgb(intensity: np.ndarray) -> np.ndarray:
    """Map normalized [0, 1] intensity to a subtle perceptual blue-cyan-white ramp."""
    t = np.clip(intensity.astype(np.float32), 0.0, 1.0)
    r = np.clip(0.14 + 0.82 * (t ** 1.25), 0.0, 1.0)
    g = np.clip(0.26 + 0.72 * (t ** 1.02), 0.0, 1.0)
    b = np.clip(0.42 + 0.56 * (t ** 0.85), 0.0, 1.0)
    return np.stack([r, g, b], axis=-1).astype(np.float32)


def _normalize_channel(
    values: np.ndarray, limits: Optional[Tuple[float, float]] = None
) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float64)
    if limits is not None and len(limits) == 2:
        lo, hi = float(limits[0]), float(limits[1])
        if np.isfinite(lo) and np.isfinite(hi) and hi > lo:
            return np.clip((arr - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)
    finite = arr[np.isfinite(arr)]
    if len(finite) == 0:
        return np.zeros(arr.shape, dtype=np.float32)
    max_v = float(np.max(finite))
    min_v = float(np.min(finite))
    if max_v > 255.0:
        return np.clip(arr / 65535.0, 0.0, 1.0).astype(np.float32)
    if max_v > 1.001:
        return np.clip(arr / 255.0, 0.0, 1.0).astype(np.float32)
    if max_v > min_v and (min_v < 0.0 or max_v < 0.1):
        return np.clip((arr - min_v) / (max_v - min_v), 0.0, 1.0).astype(np.float32)
    return np.clip(arr, 0.0, 1.0).astype(np.float32)


def _parse_ply_header(fh) -> Dict[str, Any]:
    """Parse PLY header and leave stream positioned at the start of body data."""
    first = fh.readline()
    if first.strip() != b"ply":
        raise ValueError("Not a valid PLY file (missing 'ply' magic header).")

    fmt = None
    elements: List[Dict[str, Any]] = []
    current_el: Optional[Dict[str, Any]] = None
    sensor_origin: Optional[List[float]] = None

    while True:
        raw_line = fh.readline()
        if not raw_line:
            raise ValueError("Unexpected EOF while reading PLY header.")
        line = raw_line.decode("ascii", errors="replace").strip()
        if not line:
            continue
        if line == "end_header":
            break
        parts = line.split()
        kw = parts[0]
        if kw == "format" and len(parts) >= 2:
            fmt = parts[1]
        elif kw in ("comment", "#"):
            lower = line.lower()
            if "sensor_origin" in lower:
                tokens = line.replace(",", " ").split()
                for i, tok in enumerate(tokens):
                    if tok.lower() == "sensor_origin" and i + 3 < len(tokens):
                        try:
                            sensor_origin = [
                                float(tokens[i + 1]),
                                float(tokens[i + 2]),
                                float(tokens[i + 3]),
                            ]
                        except ValueError:
                            pass
                        break
        elif kw == "element" and len(parts) >= 3:
            current_el = {
                "name": parts[1],
                "count": int(parts[2]),
                "properties": [],
            }
            elements.append(current_el)
        elif kw == "property" and current_el is not None:
            if len(parts) >= 5 and parts[1] == "list":
                current_el["properties"].append(
                    {"kind": "list", "count_type": parts[2], "item_type": parts[3], "name": parts[4]}
                )
            elif len(parts) >= 3:
                current_el["properties"].append(
                    {"kind": "scalar", "type": parts[1], "name": parts[2]}
                )

    if fmt is None:
        raise ValueError("PLY header missing format specification.")
    return {
        "format": fmt,
        "elements": elements,
        "sensor_origin": sensor_origin,
        "data_offset": fh.tell(),
    }


def _read_ply_vertices(
    file_path: str | Path,
) -> Tuple[np.ndarray, Optional[np.ndarray], Optional[np.ndarray], Optional[np.ndarray], Optional[np.ndarray]]:
    """Read vertex positions, optional colors/normals/intensity, and optional sensor origin."""
    path = Path(file_path)
    with path.open("rb") as fh:
        header = _parse_ply_header(fh)
        fmt = header["format"]
        vertex_el = next((e for e in header["elements"] if e["name"] == "vertex"), None)
        if vertex_el is None:
            raise ValueError("PLY file contains no 'vertex' element.")

        count = int(vertex_el["count"])
        props = vertex_el["properties"]
        if any(p["kind"] == "list" for p in props):
            raise ValueError("List properties on PLY vertices are not supported.")

        names = [p["name"] for p in props]
        if fmt == "ascii":
            rows = []
            for _ in range(count):
                ln = fh.readline()
                if not ln:
                    break
                rows.append([float(x) for x in ln.decode("ascii", errors="ignore").split()])
            if not rows:
                raise ValueError("PLY file has zero readable vertices.")
            arr = np.asarray(rows, dtype=np.float64)
            def col_by(candidates: Tuple[str, ...]) -> Optional[np.ndarray]:
                for c in candidates:
                    if c in names:
                        idx = names.index(c)
                        if idx < arr.shape[1]:
                            return arr[:, idx]
                return None
            x, y, z = col_by(("x",)), col_by(("y",)), col_by(("z",))
            if x is None or y is None or z is None:
                raise ValueError("PLY vertex element missing x/y/z properties.")
            pts = np.stack([x, y, z], axis=-1).astype(np.float64)
            r = col_by(("red", "r"))
            g = col_by(("green", "g"))
            b = col_by(("blue", "b"))
            cols = (
                np.stack(
                    [_normalize_channel(r), _normalize_channel(g), _normalize_channel(b)],
                    axis=-1,
                ).astype(np.float32)
                if (r is not None and g is not None and b is not None)
                else None
            )
            nx, ny, nz = col_by(("nx",)), col_by(("ny",)), col_by(("nz",))
            nrms = (
                np.stack([nx, ny, nz], axis=-1).astype(np.float32)
                if (nx is not None and ny is not None and nz is not None)
                else None
            )
            inten = col_by(("intensity", "scalar_intensity"))
            inten_arr = _normalize_channel(inten) if inten is not None else None
        elif fmt in ("binary_little_endian", "binary_big_endian"):
            tmap = _PLY_TYPE_MAP if fmt == "binary_little_endian" else _PLY_BE_TYPE_MAP
            fields = []
            for p in props:
                dt = tmap.get(p["type"])
                if dt is None:
                    raise ValueError(f"Unsupported PLY property type: {p['type']}")
                fields.append((p["name"], dt))
            v_dtype = np.dtype(fields)
            raw = fh.read(count * v_dtype.itemsize)
            data = np.frombuffer(raw, dtype=v_dtype, count=min(count, len(raw) // v_dtype.itemsize))
            if len(data) == 0:
                raise ValueError("PLY file has zero binary vertices.")

            def field_by(candidates: Tuple[str, ...]) -> Optional[np.ndarray]:
                for c in candidates:
                    if c in data.dtype.names:
                        return np.asarray(data[c], dtype=np.float64)
                return None

            x, y, z = field_by(("x",)), field_by(("y",)), field_by(("z",))
            if x is None or y is None or z is None:
                raise ValueError("PLY vertex element missing x/y/z properties.")
            pts = np.stack([x, y, z], axis=-1).astype(np.float64)
            r = field_by(("red", "r"))
            g = field_by(("green", "g"))
            b = field_by(("blue", "b"))
            cols = (
                np.stack(
                    [_normalize_channel(r), _normalize_channel(g), _normalize_channel(b)],
                    axis=-1,
                ).astype(np.float32)
                if (r is not None and g is not None and b is not None)
                else None
            )
            nx, ny, nz = field_by(("nx",)), field_by(("ny",)), field_by(("nz",))
            nrms = (
                np.stack([nx, ny, nz], axis=-1).astype(np.float32)
                if (nx is not None and ny is not None and nz is not None)
                else None
            )
            inten = field_by(("intensity", "scalar_intensity"))
            inten_arr = _normalize_channel(inten) if inten is not None else None
        else:
            raise ValueError(f"Unsupported PLY format: {fmt}")

    valid = np.all(np.isfinite(pts), axis=1)
    pts = pts[valid]
    if cols is not None:
        cols = cols[valid]
    if nrms is not None:
        nrms = nrms[valid]
    if inten_arr is not None:
        inten_arr = inten_arr[valid]

    sensor_origin = (
        np.asarray(header["sensor_origin"], dtype=np.float64)
        if header["sensor_origin"] is not None
        else None
    )
    return pts, cols, nrms, inten_arr, sensor_origin


def _estimate_spacing(points: np.ndarray, sample_size: int = 12000) -> float:
    n = len(points)
    if n < 2:
        return 0.01
    if n > sample_size:
        rng = np.random.default_rng(42)
        idx = rng.choice(n, size=sample_size, replace=False)
        pts = points[idx]
    else:
        pts = points
    tree = cKDTree(pts)
    dists, _ = tree.query(pts, k=2)
    nn = dists[:, 1]
    finite = nn[np.isfinite(nn) & (nn > 0)]
    if len(finite) == 0:
        return 0.01
    return float(np.median(finite))


def _build_recommendations(
    raw_point_count: int,
    bbox_diagonal: float,
    estimated_spacing: float,
    has_normals: bool,
    open3d_available: bool,
) -> Dict[str, Any]:
    if raw_point_count > 1_500_000:
        quality = "low"
        target_points = 200_000
        poisson_depth = 8
        smoothing_iterations = 6
    elif raw_point_count > 250_000:
        quality = "medium"
        target_points = 180_000
        poisson_depth = 9
        smoothing_iterations = 5
    else:
        quality = "high" if raw_point_count <= 40_000 else "medium"
        target_points = min(max(raw_point_count, 5000), 180_000)
        poisson_depth = 9 if raw_point_count <= 40_000 else 10
        smoothing_iterations = 4

    voxel_size = max(
        estimated_spacing * (1.2 if raw_point_count > 120_000 else 0.0),
        bbox_diagonal / 400.0 if raw_point_count > target_points else 0.0,
    )
    method = "poisson" if open3d_available else "voxel_delaunay"

    return {
        "method": method,
        "quality": quality,
        "voxel_size": round(float(voxel_size), 6),
        "target_points": int(target_points),
        "outlier_std_ratio": 2.0,
        "poisson_depth": int(poisson_depth),
        "density_trim_quantile": 0.05,
        "smoothing_iterations": int(smoothing_iterations),
        "voxel_scale": 5.5,
    }


def profile_scan(file_path: str | Path) -> Dict[str, Any]:
    """Inspect `.e57` or `.ply` metadata and return geometry profile + recommendations."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Scan file not found: {path}")

    ext = path.suffix.lower()
    size_bytes = path.stat().st_size

    if ext == ".ply":
        pts, cols, nrms, inten, sensor_origin = _read_ply_vertices(path)
        bbox_min = pts.min(axis=0).astype(float).tolist()
        bbox_max = pts.max(axis=0).astype(float).tolist()
        diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
        spacing = _estimate_spacing(pts)
        has_rgb = cols is not None
        has_intensity = inten is not None
        has_normals = nrms is not None
        has_pose = sensor_origin is not None
        scan_count = 1
        raw_count = len(pts)
    elif ext == ".e57":
        if not HAS_PYE57:
            raise RuntimeError(
                "Reading .e57 files requires pye57 (available in the Docker image / Python 3.10-3.12)."
            )
        import pye57

        e57 = pye57.E57(str(path))
        scan_count = int(getattr(e57, "scan_count", 0))
        if scan_count <= 0:
            raise ValueError("E57 file contains zero scans.")

        raw_count = 0
        has_rgb = False
        has_intensity = False
        has_normals = False
        has_pose = False
        sample_chunks: List[np.ndarray] = []

        for i in range(scan_count):
            hdr = e57.get_header(i)
            pc = int(getattr(hdr, "point_count", 0))
            raw_count += pc
            fields = set(getattr(hdr, "point_fields", []))
            if {"colorRed", "colorGreen", "colorBlue"}.issubset(fields):
                has_rgb = True
            if "intensity" in fields:
                has_intensity = True
            if {"normalX", "normalY", "normalZ"}.issubset(fields):
                has_normals = True
            trans = getattr(hdr, "translation", None)
            if trans is not None and np.any(np.asarray(trans, dtype=np.float64) != 0):
                has_pose = True
            elif getattr(hdr, "rotation", None) is not None:
                has_pose = True

            if i == 0:
                try:
                    data = e57.read_scan(i, colors=False, intensity=False, ignore_missing_fields=True)
                    if all(k in data for k in ("cartesianX", "cartesianY", "cartesianZ")):
                        p0 = np.stack(
                            [data["cartesianX"], data["cartesianY"], data["cartesianZ"]], axis=-1
                        ).astype(np.float64)
                        p0 = p0[np.all(np.isfinite(p0), axis=1)]
                        if len(p0) > 15000:
                            rng = np.random.default_rng(42)
                            p0 = p0[rng.choice(len(p0), size=15000, replace=False)]
                        sample_chunks.append(p0)
                except Exception:
                    pass

        if sample_chunks:
            sample_pts = np.vstack(sample_chunks)
            bbox_min = sample_pts.min(axis=0).astype(float).tolist()
            bbox_max = sample_pts.max(axis=0).astype(float).tolist()
            diag = float(np.linalg.norm(sample_pts.max(axis=0) - sample_pts.min(axis=0)))
            spacing = _estimate_spacing(sample_pts)
        else:
            bbox_min = [0.0, 0.0, 0.0]
            bbox_max = [1.0, 1.0, 1.0]
            diag = math.sqrt(3.0)
            spacing = 0.01
    else:
        raise ValueError(f"Unsupported scan format '{ext}'. Expected .e57 or .ply.")

    return {
        "filename": path.name,
        "file_size_bytes": int(size_bytes),
        "format": ext.lstrip("."),
        "scan_count": int(scan_count),
        "raw_point_count": int(raw_count),
        "bbox_min": [round(float(v), 4) for v in bbox_min],
        "bbox_max": [round(float(v), 4) for v in bbox_max],
        "bbox_diagonal": round(float(diag), 4),
        "estimated_spacing": round(float(spacing), 6),
        "has_rgb": bool(has_rgb),
        "has_intensity": bool(has_intensity),
        "has_sensor_pose": bool(has_pose),
        "has_normals": bool(has_normals),
        "recommended": _build_recommendations(
            raw_count, diag, spacing, has_normals, HAS_OPEN3D
        ),
    }


def voxel_downsample_np(
    points: np.ndarray,
    colors: Optional[np.ndarray],
    normals: Optional[np.ndarray],
    voxel_size: float,
) -> Tuple[np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]:
    """Fast pure-NumPy voxel centroid downsampling via integer cell hashing."""
    if len(points) == 0 or voxel_size <= 1e-12:
        return points, colors, normals

    pts = np.asarray(points, dtype=np.float64)
    pmin = pts.min(axis=0)
    coords = np.floor((pts - pmin) / voxel_size).astype(np.int64)
    # Contiguous row view for fast lexicographical unique grouping.
    _, inv, counts = np.unique(coords, axis=0, return_inverse=True, return_counts=True)
    n_vox = len(counts)
    counts_f = counts.astype(np.float64)[:, None]

    out_pts = np.zeros((n_vox, 3), dtype=np.float64)
    for d in range(3):
        out_pts[:, d] = np.bincount(inv, weights=pts[:, d], minlength=n_vox)
    out_pts /= counts_f

    out_cols: Optional[np.ndarray] = None
    if colors is not None and len(colors) == len(pts):
        cols = np.asarray(colors, dtype=np.float64)
        out_cols_d = np.zeros((n_vox, 3), dtype=np.float64)
        for d in range(3):
            out_cols_d[:, d] = np.bincount(inv, weights=cols[:, d], minlength=n_vox)
        out_cols = np.clip(out_cols_d / counts_f, 0.0, 1.0).astype(np.float32)

    out_nrms: Optional[np.ndarray] = None
    if normals is not None and len(normals) == len(pts):
        nrms = np.asarray(normals, dtype=np.float64)
        out_nrms_d = np.zeros((n_vox, 3), dtype=np.float64)
        for d in range(3):
            out_nrms_d[:, d] = np.bincount(inv, weights=nrms[:, d], minlength=n_vox)
        lens = np.linalg.norm(out_nrms_d, axis=1, keepdims=True)
        valid = lens[:, 0] > 1e-12
        out_nrms_d[valid] /= lens[valid]
        out_nrms_d[~valid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        out_nrms = out_nrms_d.astype(np.float32)

    return out_pts, out_cols, out_nrms


def _extract_e57_scan(e57, scan_idx: int) -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], np.ndarray]:
    """Read a single E57 scan in float64 world coordinates, returning (pts, cols, nrms, origin)."""
    hdr = e57.get_header(scan_idx)
    raw_rot = getattr(hdr, "rotation", None)
    raw_trans = getattr(hdr, "translation", None)
    R = _quat_wxyz_to_matrix(raw_rot) if raw_rot is not None else np.eye(3, dtype=np.float64)
    t = (
        np.asarray(raw_trans, dtype=np.float64).reshape(3)
        if raw_trans is not None
        else np.zeros(3, dtype=np.float64)
    )

    used_raw = False
    try:
        data = e57.read_scan(
            scan_idx, colors=True, intensity=True, ignore_missing_fields=True
        )
    except Exception:
        data = e57.read_scan_raw(scan_idx)
        used_raw = True

    if all(k in data for k in ("cartesianX", "cartesianY", "cartesianZ")):
        x = np.asarray(data["cartesianX"], dtype=np.float64)
        y = np.asarray(data["cartesianY"], dtype=np.float64)
        z = np.asarray(data["cartesianZ"], dtype=np.float64)
        pts = np.stack([x, y, z], axis=-1)
        invalid_key = "cartesianInvalidState"
    elif all(k in data for k in ("sphericalRange", "sphericalAzimuth", "sphericalElevation")):
        rng = np.asarray(data["sphericalRange"], dtype=np.float64)
        az = np.asarray(data["sphericalAzimuth"], dtype=np.float64)
        el = np.asarray(data["sphericalElevation"], dtype=np.float64)
        cos_el = np.cos(el)
        x = rng * cos_el * np.cos(az)
        y = rng * cos_el * np.sin(az)
        z = rng * np.sin(el)
        pts = np.stack([x, y, z], axis=-1)
        invalid_key = "sphericalInvalidState"
    else:
        raise ValueError(f"E57 scan {scan_idx} has neither Cartesian nor spherical coordinates.")

    valid = np.all(np.isfinite(pts), axis=1)
    if invalid_key in data:
        inv_state = np.asarray(data[invalid_key])
        valid &= inv_state == 0

    pts = pts[valid]
    if used_raw:
        pts = (pts @ R.T) + t

    # Extract colors with per-scan limits fallback.
    color_limits = getattr(hdr, "color_limits", None)
    intensity_limits = getattr(hdr, "intensity_limits", None)
    if all(k in data for k in ("colorRed", "colorGreen", "colorBlue")):
        r_lim = None
        g_lim = None
        b_lim = None
        if color_limits is not None:
            r_lim = getattr(color_limits, "colorRedMinimum", None), getattr(color_limits, "colorRedMaximum", None)
            g_lim = getattr(color_limits, "colorGreenMinimum", None), getattr(color_limits, "colorGreenMaximum", None)
            b_lim = getattr(color_limits, "colorBlueMinimum", None), getattr(color_limits, "colorBlueMaximum", None)
            if None in r_lim:
                r_lim = None
            if None in g_lim:
                g_lim = None
            if None in b_lim:
                b_lim = None
        r = _normalize_channel(np.asarray(data["colorRed"])[valid], r_lim)
        g = _normalize_channel(np.asarray(data["colorGreen"])[valid], g_lim)
        b = _normalize_channel(np.asarray(data["colorBlue"])[valid], b_lim)
        cols = np.stack([r, g, b], axis=-1).astype(np.float32)
    elif "intensity" in data:
        i_lim = None
        if intensity_limits is not None:
            lo = getattr(intensity_limits, "intensityMinimum", None)
            hi = getattr(intensity_limits, "intensityMaximum", None)
            if lo is not None and hi is not None:
                i_lim = (lo, hi)
        inten = _normalize_channel(np.asarray(data["intensity"])[valid], i_lim)
        cols = _intensity_to_rgb(inten)
    else:
        cols = np.full((len(pts), 3), 0.72, dtype=np.float32)

    nrms: Optional[np.ndarray] = None
    if all(k in data for k in ("normalX", "normalY", "normalZ")):
        nx = np.asarray(data["normalX"], dtype=np.float64)[valid]
        ny = np.asarray(data["normalY"], dtype=np.float64)[valid]
        nz = np.asarray(data["normalZ"], dtype=np.float64)[valid]
        cand = np.stack([nx, ny, nz], axis=-1)
        if used_raw:
            cand = cand @ R.T
        lens = np.linalg.norm(cand, axis=1, keepdims=True)
        good_n = lens[:, 0] > 1e-8
        if np.any(good_n):
            cand[good_n] /= lens[good_n]
            nrms = cand.astype(np.float32)

    return pts, cols, nrms, t


def load_scan(
    file_path: str | Path,
    target_points: int = 250000,
    voxel_size: Optional[float] = None,
) -> Tuple[PointCloudData, Dict[str, Any]]:
    """Load `.e57` or `.ply` scan, apply centroid shift in float64, and downsample."""
    path = Path(file_path)
    ext = path.suffix.lower()

    scan_pts_list: List[np.ndarray] = []
    scan_cols_list: List[np.ndarray] = []
    scan_nrms_list: List[Optional[np.ndarray]] = []
    scan_origins_world: List[np.ndarray] = []
    raw_total = 0
    has_normals_all = True

    if ext == ".ply":
        pts, cols, nrms, inten, sensor_origin = _read_ply_vertices(path)
        raw_total = len(pts)
        if cols is None:
            if inten is not None:
                cols = _intensity_to_rgb(inten)
            else:
                cols = np.full((len(pts), 3), 0.72, dtype=np.float32)
        if nrms is None:
            has_normals_all = False
        scan_pts_list.append(pts)
        scan_cols_list.append(cols)
        scan_nrms_list.append(nrms)
        if sensor_origin is not None:
            scan_origins_world.append(sensor_origin)
    elif ext == ".e57":
        if not HAS_PYE57:
            raise RuntimeError(
                "Reading .e57 files requires pye57 (available in the Docker image / Python 3.10-3.12)."
            )
        import pye57

        e57 = pye57.E57(str(path))
        n_scans = int(getattr(e57, "scan_count", 0))
        if n_scans <= 0:
            raise ValueError("E57 file contains zero scans.")

        per_scan_target = max(10_000, int(target_points // max(n_scans, 1)))
        for i in range(n_scans):
            pts_i, cols_i, nrms_i, origin_i = _extract_e57_scan(e57, i)
            if len(pts_i) == 0:
                continue
            raw_total += len(pts_i)
            # Per-scan adaptive voxel downsampling BEFORE merging scans.
            if voxel_size is not None and voxel_size > 0:
                vs = float(voxel_size)
            elif len(pts_i) > per_scan_target:
                diag_i = float(np.linalg.norm(pts_i.max(axis=0) - pts_i.min(axis=0)))
                vs = max(diag_i / 280.0, _estimate_spacing(pts_i) * 1.35)
            else:
                vs = 0.0
            if vs > 0:
                pts_i, cols_i, nrms_i = voxel_downsample_np(pts_i, cols_i, nrms_i, vs)
            scan_pts_list.append(pts_i)
            scan_cols_list.append(cols_i if cols_i is not None else np.full((len(pts_i), 3), 0.72, dtype=np.float32))
            scan_nrms_list.append(nrms_i)
            if nrms_i is None:
                has_normals_all = False
            scan_origins_world.append(origin_i)
    else:
        raise ValueError(f"Unsupported scan format '{ext}'. Expected .e57 or .ply.")

    if not scan_pts_list:
        raise ValueError("No valid 3D points found in scan.")

    merged_pts = np.vstack(scan_pts_list).astype(np.float64)
    merged_cols = np.vstack(scan_cols_list).astype(np.float32)
    merged_nrms: Optional[np.ndarray] = None
    if has_normals_all and all(n is not None for n in scan_nrms_list):
        merged_nrms = np.vstack([n for n in scan_nrms_list if n is not None]).astype(np.float32)

    # Subtract global centroid in float64 BEFORE float32 conversion (UTM precision).
    centroid_offset = merged_pts.mean(axis=0).astype(np.float64)
    shifted_pts = (merged_pts - centroid_offset).astype(np.float64)
    shifted_origins = [
        (o - centroid_offset).astype(np.float64) for o in scan_origins_world
    ]

    # Global adaptive cap if merged cloud still exceeds target_points.
    if (voxel_size is not None and voxel_size > 0 and ext == ".ply") or len(shifted_pts) > target_points:
        diag = float(np.linalg.norm(shifted_pts.max(axis=0) - shifted_pts.min(axis=0)))
        vs = float(voxel_size) if (voxel_size is not None and voxel_size > 0) else 0.0
        if len(shifted_pts) > target_points and vs <= 0:
            est_sp = _estimate_spacing(shifted_pts)
            ratio = math.sqrt(len(shifted_pts) / float(max(target_points, 1)))
            vs = max(est_sp * ratio * 1.1, diag / 320.0)
        if vs > 0:
            shifted_pts, cols_ds, merged_nrms = voxel_downsample_np(
                shifted_pts, merged_cols, merged_nrms, vs
            )
            merged_cols = cols_ds if cols_ds is not None else np.full((len(shifted_pts), 3), 0.72, dtype=np.float32)

    cloud = PointCloudData(
        points=shifted_pts.astype(np.float32),
        colors=np.clip(merged_cols, 0.0, 1.0).astype(np.float32),
        normals=merged_nrms,
        centroid_offset=centroid_offset,
        scan_origins=shifted_origins,
        profile={
            "format": ext.lstrip("."),
            "scan_count": len(scan_pts_list),
            "raw_point_count": int(raw_total),
            "ingested_point_count": int(len(shifted_pts)),
        },
    )
    info = {
        "raw_point_count": int(raw_total),
        "after_ingest_count": int(len(shifted_pts)),
        "scan_count": len(scan_pts_list),
        "centroid_offset": [round(float(v), 4) for v in centroid_offset],
        "has_sensor_pose": len(shifted_origins) > 0,
    }
    return cloud, info


def denoise_point_cloud(
    cloud: PointCloudData,
    std_ratio: float = 2.0,
    nb_neighbors: int = 24,
    ror_radius_mult: float = 3.8,
    ror_min_neighbors: int = 4,
) -> Tuple[PointCloudData, int]:
    """Remove outliers using Statistical Outlier Removal (SOR) + Radius Outlier Removal (ROR)."""
    pts = cloud.points
    n = len(pts)
    if n < nb_neighbors + 4:
        return cloud, 0

    k = min(max(6, int(nb_neighbors)), n - 1)
    used_o3d = False
    keep_mask = np.ones(n, dtype=bool)

    if HAS_OPEN3D and n > 60_000:
        try:
            import open3d as o3d

            pcd = o3d.geometry.PointCloud()
            pcd.points = o3d.utility.Vector3dVector(pts.astype(np.float64))
            _, ind_sor = pcd.remove_statistical_outlier(nb_neighbors=k, std_ratio=float(std_ratio))
            sor_mask = np.zeros(n, dtype=bool)
            sor_mask[np.asarray(ind_sor, dtype=np.int64)] = True
            spacing = cloud.median_spacing()
            pcd_sor = pcd.select_by_index(ind_sor)
            _, ind_ror = pcd_sor.remove_radius_outlier(
                nb_points=int(ror_min_neighbors),
                radius=float(max(spacing * ror_radius_mult, 1e-6)),
            )
            sor_indices = np.asarray(ind_sor, dtype=np.int64)
            ror_keep = sor_indices[np.asarray(ind_ror, dtype=np.int64)]
            keep_mask = np.zeros(n, dtype=bool)
            keep_mask[ror_keep] = True
            used_o3d = True
        except Exception:
            used_o3d = False

    if not used_o3d:
        tree = cKDTree(pts.astype(np.float64))
        dists, _ = tree.query(pts.astype(np.float64), k=k + 1)
        nn_dists = dists[:, 1:]
        mean_d = nn_dists.mean(axis=1)
        mu = float(np.median(mean_d))
        sigma = float(np.std(mean_d))
        if sigma > 1e-12:
            sor_thresh = mu + float(std_ratio) * sigma
            sor_mask = mean_d <= sor_thresh
        else:
            sor_mask = np.ones(n, dtype=bool)

        spacing = float(np.median(nn_dists[:, 0]))
        if not np.isfinite(spacing) or spacing <= 1e-8:
            spacing = 0.01
        ror_radius = max(spacing * float(ror_radius_mult), 1e-6)
        # Check distance to (ror_min_neighbors)-th neighbor as fast exact ROR.
        rk = min(max(1, int(ror_min_neighbors)), k)
        ror_mask = nn_dists[:, rk - 1] <= ror_radius
        keep_mask = sor_mask & ror_mask

    # Safety cap: never discard more than 40% of points on uneven scans.
    removed = int(n - np.sum(keep_mask))
    if removed > int(0.40 * n):
        tree = cKDTree(pts.astype(np.float64))
        dists, _ = tree.query(pts.astype(np.float64), k=min(k + 1, n))
        mean_d = dists[:, 1:].mean(axis=1)
        cutoff = float(np.quantile(mean_d, 0.85))
        keep_mask = mean_d <= cutoff
        removed = int(n - np.sum(keep_mask))

    new_normals = cloud.normals[keep_mask] if cloud.normals is not None else None
    cleaned = PointCloudData(
        points=cloud.points[keep_mask],
        colors=cloud.colors[keep_mask],
        normals=new_normals,
        centroid_offset=cloud.centroid_offset,
        scan_origins=cloud.scan_origins,
        profile=cloud.profile,
    )
    return cleaned, removed


def estimate_and_orient_normals(
    cloud: PointCloudData, k: int = 24
) -> PointCloudData:
    """Estimate local PCA normals and orient them toward sensor origin when known."""
    pts = cloud.points.astype(np.float64)
    n = len(pts)
    if n < 3:
        normals = np.zeros((n, 3), dtype=np.float32)
        if n > 0:
            normals[:, 2] = 1.0
        return PointCloudData(
            points=cloud.points,
            colors=cloud.colors,
            normals=normals,
            centroid_offset=cloud.centroid_offset,
            scan_origins=cloud.scan_origins,
            profile=cloud.profile,
        )

    has_existing = cloud.normals is not None and len(cloud.normals) == n
    if has_existing:
        nrms = cloud.normals.astype(np.float64).copy()
        lens = np.linalg.norm(nrms, axis=1, keepdims=True)
        valid = lens[:, 0] > 1e-8
        nrms[valid] /= lens[valid]
        nrms[~valid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        normals_est = nrms
    elif HAS_OPEN3D and n > 40_000:
        import open3d as o3d

        spacing = cloud.median_spacing()
        pcd = o3d.geometry.PointCloud()
        pcd.points = o3d.utility.Vector3dVector(pts)
        pcd.estimate_normals(
            search_param=o3d.geometry.KDTreeSearchParamHybrid(
                radius=max(spacing * 6.0, 1e-4), max_nn=int(k)
            )
        )
        if cloud.scan_origins:
            pcd.orient_normals_towards_camera_location(cloud.scan_origins[0])
        else:
            try:
                pcd.orient_normals_consistent_tangent_plane(min(15, max(5, n - 1)))
            except Exception:
                pass
        normals_est = np.asarray(pcd.normals, dtype=np.float64)
        return PointCloudData(
            points=cloud.points,
            colors=cloud.colors,
            normals=normals_est.astype(np.float32),
            centroid_offset=cloud.centroid_offset,
            scan_origins=cloud.scan_origins,
            profile=cloud.profile,
        )
    else:
        k_eff = min(max(6, int(k)), n)
        tree = cKDTree(pts)
        _, idx = tree.query(pts, k=k_eff)
        normals_est = np.zeros((n, 3), dtype=np.float64)
        batch_size = 4096
        for start in range(0, n, batch_size):
            end = min(start + batch_size, n)
            nbrs = pts[idx[start:end]]  # (B, k, 3)
            centered = nbrs - nbrs.mean(axis=1, keepdims=True)
            cov = np.einsum("bki,bkj->bij", centered, centered) / max(k_eff - 1, 1)
            _, eigvecs = np.linalg.eigh(cov)
            normals_est[start:end] = eigvecs[:, :, 0]

    # Sensor-origin orientation when pose is available; radial fallback otherwise.
    if cloud.scan_origins:
        origin = np.asarray(cloud.scan_origins[0], dtype=np.float64)
        view_vec = origin[None, :] - pts
        flip = np.sum(view_vec * normals_est, axis=1) < 0.0
        normals_est[flip] *= -1.0
    elif not has_existing:
        centroid = pts.mean(axis=0)
        outward = pts - centroid[None, :]
        flip = np.sum(outward * normals_est, axis=1) < 0.0
        normals_est[flip] *= -1.0

    lens = np.linalg.norm(normals_est, axis=1, keepdims=True)
    valid = lens[:, 0] > 1e-12
    normals_est[valid] /= lens[valid]
    normals_est[~valid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)

    return PointCloudData(
        points=cloud.points,
        colors=cloud.colors,
        normals=normals_est.astype(np.float32),
        centroid_offset=cloud.centroid_offset,
        scan_origins=cloud.scan_origins,
        profile=cloud.profile,
    )


def recompute_vertex_normals(mesh: MeshData) -> MeshData:
    """Recompute area-weighted unit vertex normals in-place."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    n = len(verts)
    normals = np.zeros((n, 3), dtype=np.float64)
    if len(faces) > 0:
        v0 = verts[faces[:, 0]]
        v1 = verts[faces[:, 1]]
        v2 = verts[faces[:, 2]]
        fn = np.cross(v1 - v0, v2 - v0)
        np.add.at(normals, faces[:, 0], fn)
        np.add.at(normals, faces[:, 1], fn)
        np.add.at(normals, faces[:, 2], fn)
    lens = np.linalg.norm(normals, axis=1, keepdims=True)
    valid = lens[:, 0] > 1e-12
    normals[valid] /= lens[valid]
    normals[~valid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    mesh.normals = normals.astype(np.float32)
    return mesh


def taubin_smooth_mesh(
    mesh: MeshData,
    iterations: int = 5,
    lamb: float = 0.5,
    mu: float = -0.53,
) -> MeshData:
    """Clean-room sparse umbrella Laplacian Taubin smoothing (shrinkage-free)."""
    n_verts = len(mesh.vertices)
    faces = mesh.faces
    if iterations <= 0 or n_verts == 0 or len(faces) == 0:
        return recompute_vertex_normals(mesh)

    f0, f1, f2 = faces[:, 0], faces[:, 1], faces[:, 2]
    rows = np.concatenate([f0, f1, f1, f2, f2, f0])
    cols = np.concatenate([f1, f0, f2, f1, f0, f2])
    vals = np.ones(len(rows), dtype=np.float64)
    adj = sparse.coo_matrix((vals, (rows, cols)), shape=(n_verts, n_verts)).tocsr()
    # Binarize adjacency so shared interior edges aren't double-weighted.
    adj.data[:] = 1.0
    deg = np.asarray(adj.sum(axis=1)).reshape(-1)
    inv_deg = np.where(deg > 0, 1.0 / deg, 0.0)
    W = sparse.diags(inv_deg) @ adj

    v = mesh.vertices.astype(np.float64).copy()
    has_neighbors = deg > 0
    for _ in range(int(iterations)):
        lv = W @ v - v
        v[has_neighbors] += lamb * lv[has_neighbors]
        lv2 = W @ v - v
        v[has_neighbors] += mu * lv2[has_neighbors]

    mesh.vertices = v.astype(np.float32)
    return recompute_vertex_normals(mesh)


def compute_vertex_confidence(
    vertices: np.ndarray,
    measured_points: np.ndarray,
    median_spacing: float,
    k: int = 8,
) -> np.ndarray:
    """Compute per-vertex measurement confidence in [0, 1].

    Clean-room geometric reliability field inspired by VDB-GPDF (IEEE RA-L 2025):
    combines nearest-neighbor distance decay and k-NN support density decay.
    """
    n_verts = len(vertices)
    if n_verts == 0:
        return np.zeros((0,), dtype=np.float32)
    if len(measured_points) == 0:
        return np.zeros((n_verts,), dtype=np.float32)

    s = float(median_spacing) if np.isfinite(median_spacing) and median_spacing > 1e-8 else 0.01
    k_eff = min(max(2, int(k)), len(measured_points))
    tree = cKDTree(measured_points.astype(np.float64))
    dists, _ = tree.query(vertices.astype(np.float64), k=k_eff)

    d_nearest = dists[:, 0]
    d_support = dists[:, -1]

    s_dist = np.exp(-0.5 * (d_nearest / (2.5 * s)) ** 2)
    s_dens = np.exp(-0.5 * (d_support / (5.0 * s)) ** 2)
    conf = 0.60 * s_dist + 0.40 * s_dens
    return np.clip(conf, 0.0, 1.0).astype(np.float32)


def compute_mesh_topology_stats(faces: np.ndarray) -> Dict[str, Any]:
    """Count boundary and non-manifold undirected edges on a triangle mesh."""
    if len(faces) == 0:
        return {
            "boundary_edges": 0,
            "non_manifold_edges": 0,
            "is_watertight": False,
        }
    f = np.asarray(faces, dtype=np.int64)
    e0 = np.sort(f[:, [0, 1]], axis=1)
    e1 = np.sort(f[:, [1, 2]], axis=1)
    e2 = np.sort(f[:, [2, 0]], axis=1)
    edges = np.vstack([e0, e1, e2])
    _, counts = np.unique(edges, axis=0, return_counts=True)
    boundary = int(np.sum(counts == 1))
    non_manifold = int(np.sum(counts > 2))
    return {
        "boundary_edges": boundary,
        "non_manifold_edges": non_manifold,
        "is_watertight": boundary == 0 and non_manifold == 0,
    }


def run_reconstruction_pipeline(
    file_path: str | Path,
    output_dir: str | Path,
    base_name: str,
    method: str = "poisson",
    quality: str = "medium",
    params: Optional[Dict[str, Any]] = None,
    on_progress: Optional[Callable[[str, str, float], None]] = None,
) -> Dict[str, Any]:
    """Execute the full 8-stage reconstruction pipeline and export all 4 mesh formats."""
    cfg: Dict[str, Any] = dict(params or {})
    cfg.setdefault("quality", quality)

    method_key = (method or "poisson").strip().lower()
    reconstructor = get_reconstructor(method_key)
    ok, reason = reconstructor.is_available()
    if not ok:
        raise RuntimeError(
            f"Reconstruction method '{method_key}' is unavailable in this environment: {reason}"
        )

    step_timings: Dict[str, float] = {}
    t_total_start = time.perf_counter()

    def _run_step(step_id: str, label: str, fn: Callable[[], Any]) -> Any:
        if on_progress:
            on_progress(step_id, label, 0.0)
        t0 = time.perf_counter()
        result = fn()
        elapsed = round(time.perf_counter() - t0, 4)
        step_timings[step_id] = elapsed
        if on_progress:
            on_progress(step_id, label, elapsed)
        return result

    # 1. Scan Profiling
    profile = _run_step(
        "profiling",
        "Scan Profiling",
        lambda: profile_scan(file_path),
    )

    rec = profile["recommended"]
    target_points = int(cfg.get("target_points") or rec["target_points"])
    voxel_size_opt = cfg.get("voxel_size")
    voxel_size = float(voxel_size_opt) if voxel_size_opt is not None else None

    # 2. Spec-Compliant Ingest
    cloud_raw, ingest_info = _run_step(
        "ingesting",
        "Spec-Compliant Ingest",
        lambda: load_scan(file_path, target_points=target_points, voxel_size=voxel_size),
    )

    # 3. Adaptive Voxel Sampling (verify target density post-ingest)
    def _downsample() -> Tuple[PointCloudData, float]:
        spacing = cloud_raw.median_spacing()
        if len(cloud_raw.points) > target_points:
            diag = float(np.linalg.norm(cloud_raw.points.max(axis=0) - cloud_raw.points.min(axis=0)))
            ratio = math.sqrt(len(cloud_raw.points) / float(max(target_points, 1)))
            vs = max(spacing * ratio * 1.05, diag / 300.0)
            p, c, n = voxel_downsample_np(cloud_raw.points, cloud_raw.colors, cloud_raw.normals, vs)
            return (
                PointCloudData(
                    points=p.astype(np.float32),
                    colors=c if c is not None else np.full((len(p), 3), 0.72, dtype=np.float32),
                    normals=n,
                    centroid_offset=cloud_raw.centroid_offset,
                    scan_origins=cloud_raw.scan_origins,
                    profile=cloud_raw.profile,
                ),
                vs,
            )
        return cloud_raw, (voxel_size or 0.0)

    cloud_ds, applied_voxel_size = _run_step(
        "downsampling",
        "Adaptive Voxel Sampling",
        _downsample,
    )

    # 4. SOR + ROR Denoising
    std_ratio = float(cfg.get("outlier_std_ratio") or rec["outlier_std_ratio"])
    cloud_clean, outliers_removed = _run_step(
        "denoising",
        "SOR + ROR Denoising",
        lambda: denoise_point_cloud(cloud_ds, std_ratio=std_ratio),
    )

    # 5. Sensor-Origin Normals
    cloud_nrm = _run_step(
        "normals",
        "Sensor-Origin Normals",
        lambda: estimate_and_orient_normals(cloud_clean, k=24),
    )

    median_spacing = cloud_nrm.median_spacing()
    cfg["median_spacing"] = median_spacing

    # 6. Surface Reconstruction
    mesh = _run_step(
        "reconstructing",
        "Surface Reconstruction",
        lambda: reconstructor.reconstruct(cloud_nrm, cfg),
    )

    # 7. Taubin Smoothing & Confidence
    smoothing_iters = int(
        cfg["smoothing_iterations"]
        if cfg.get("smoothing_iterations") is not None
        else rec["smoothing_iterations"]
    )

    def _smooth_and_score() -> MeshData:
        if smoothing_iters > 0 and len(mesh.faces) > 0:
            taubin_smooth_mesh(mesh, iterations=smoothing_iters, lamb=0.5, mu=-0.53)
        else:
            recompute_vertex_normals(mesh)
        mesh.confidence = compute_vertex_confidence(
            mesh.vertices, cloud_nrm.points, median_spacing, k=8
        )
        return mesh

    mesh = _run_step(
        "smoothing",
        "Taubin Smoothing & Confidence",
        _smooth_and_score,
    )

    # 8. Multi-Format Export
    exports = _run_step(
        "exporting",
        "Multi-Format Export",
        lambda: export_mesh_bundle(mesh, output_dir, base_name),
    )

    total_time = round(time.perf_counter() - t_total_start, 3)
    topo = compute_mesh_topology_stats(mesh.faces)
    conf_arr = mesh.confidence if mesh.confidence is not None else np.ones((len(mesh.vertices),), dtype=np.float32)
    conf_stats = {
        "mean": round(float(np.mean(conf_arr)), 4) if len(conf_arr) else 0.0,
        "p10": round(float(np.quantile(conf_arr, 0.10)), 4) if len(conf_arr) else 0.0,
        "high_pct": round(float(np.mean(conf_arr >= 0.65) * 100.0), 2) if len(conf_arr) else 0.0,
    }

    return {
        "method": method_key,
        "method_display_name": reconstructor.display_name,
        "quality": quality,
        "base_name": base_name,
        "raw_point_count": int(ingest_info["raw_point_count"]),
        "processed_point_count": int(len(cloud_nrm.points)),
        "outliers_removed": int(outliers_removed),
        "applied_voxel_size": round(float(applied_voxel_size), 6),
        "median_spacing": round(float(median_spacing), 6),
        "centroid_offset": ingest_info["centroid_offset"],
        "vertex_count": int(len(mesh.vertices)),
        "face_count": int(len(mesh.faces)),
        "topology": topo,
        "confidence": conf_stats,
        "smoothing_iterations": smoothing_iters,
        "reconstructor_metadata": mesh.metadata,
        "step_timings": step_timings,
        "total_time_seconds": total_time,
        "profile": profile,
        "exports": exports,
    }

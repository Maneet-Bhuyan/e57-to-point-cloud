"""Pure-NumPy/struct multi-format mesh exporters (GLB, OBJ, PLY, STL).

Zero external mesh-export dependencies.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from reconstructors.base import MeshData

GLB_MAGIC = 0x46546C67  # b"glTF"
GLB_VERSION = 2
GLB_CHUNK_JSON = 0x4E4F534A  # b"JSON"
GLB_CHUNK_BIN = 0x004E4942  # b"BIN\x00"

GL_ARRAY_BUFFER = 34962
GL_ELEMENT_ARRAY_BUFFER = 34963
GL_UNSIGNED_BYTE = 5121
GL_UNSIGNED_INT = 5125
GL_FLOAT = 5126


def _pad4_bytes(data: bytes, pad_byte: bytes = b"\x00") -> bytes:
    rem = len(data) % 4
    if rem == 0:
        return data
    return data + pad_byte * (4 - rem)


def _compute_face_normals(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    if len(faces) == 0:
        return np.zeros((0, 3), dtype=np.float32)
    v0 = vertices[faces[:, 0]]
    v1 = vertices[faces[:, 1]]
    v2 = vertices[faces[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0).astype(np.float64)
    lens = np.linalg.norm(fn, axis=1, keepdims=True)
    valid = lens[:, 0] > 1e-12
    fn[valid] /= lens[valid]
    fn[~valid] = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return fn.astype(np.float32)


def write_glb(path: str | Path, mesh: MeshData) -> Path:
    """Write a valid glTF 2.0 binary (.glb) file with custom survey attributes.

    Embedded vertex attributes:
      - POSITION (VEC3 FLOAT, with accurate min/max)
      - NORMAL (VEC3 FLOAT)
      - COLOR_0 (VEC3 FLOAT)
      - _CONFIDENCE (SCALAR FLOAT)
      - _SOURCE_TAG (SCALAR UNSIGNED_BYTE, optional if mesh.source_tags is set)
    Indices:
      - SCALAR UNSIGNED_INT
    """
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    verts = np.ascontiguousarray(mesh.vertices, dtype="<f4")
    faces = np.ascontiguousarray(mesh.faces, dtype="<u4")
    n_verts = len(verts)
    n_faces = len(faces)

    if n_verts == 0 or n_faces == 0:
        gltf_empty: Dict[str, Any] = {
            "asset": {"version": "2.0", "generator": "E57 Meshify"},
            "scene": 0,
            "scenes": [{"nodes": []}],
            "nodes": [],
        }
        json_bytes = _pad4_bytes(
            json.dumps(gltf_empty, separators=(",", ":")).encode("utf-8"), b" "
        )
        total_len = 12 + 8 + len(json_bytes)
        with out_path.open("wb") as fh:
            fh.write(struct.pack("<III", GLB_MAGIC, GLB_VERSION, total_len))
            fh.write(struct.pack("<II", len(json_bytes), GLB_CHUNK_JSON))
            fh.write(json_bytes)
        return out_path

    normals = np.ascontiguousarray(mesh.normals, dtype="<f4")
    colors = np.ascontiguousarray(np.clip(mesh.colors, 0.0, 1.0), dtype="<f4")
    confidence = (
        np.ascontiguousarray(np.clip(mesh.confidence, 0.0, 1.0), dtype="<f4")
        if mesh.confidence is not None and len(mesh.confidence) == n_verts
        else np.ones((n_verts,), dtype="<f4")
    )
    has_source_tag = (
        mesh.source_tags is not None and len(mesh.source_tags) == n_verts
    )
    source_tags = (
        np.ascontiguousarray(mesh.source_tags, dtype=np.uint8)
        if has_source_tag
        else None
    )

    indices = np.ascontiguousarray(faces.reshape(-1), dtype="<u4")

    bin_chunks: List[bytes] = []
    buffer_views: List[Dict[str, Any]] = []
    accessors: List[Dict[str, Any]] = []
    offset = 0

    def add_view(raw: bytes, target: int) -> int:
        nonlocal offset
        aligned = _pad4_bytes(raw, b"\x00")
        bv_idx = len(buffer_views)
        buffer_views.append(
            {
                "buffer": 0,
                "byteOffset": offset,
                "byteLength": len(raw),
                "target": target,
            }
        )
        bin_chunks.append(aligned)
        offset += len(aligned)
        return bv_idx

    # 0: POSITION
    pos_bv = add_view(verts.tobytes(), GL_ARRAY_BUFFER)
    pos_min = verts.min(axis=0).astype(float).tolist()
    pos_max = verts.max(axis=0).astype(float).tolist()
    pos_acc = len(accessors)
    accessors.append(
        {
            "bufferView": pos_bv,
            "byteOffset": 0,
            "componentType": GL_FLOAT,
            "count": n_verts,
            "type": "VEC3",
            "min": pos_min,
            "max": pos_max,
        }
    )

    # 1: NORMAL
    norm_bv = add_view(normals.tobytes(), GL_ARRAY_BUFFER)
    norm_acc = len(accessors)
    accessors.append(
        {
            "bufferView": norm_bv,
            "byteOffset": 0,
            "componentType": GL_FLOAT,
            "count": n_verts,
            "type": "VEC3",
        }
    )

    # 2: COLOR_0
    col_bv = add_view(colors.tobytes(), GL_ARRAY_BUFFER)
    col_acc = len(accessors)
    accessors.append(
        {
            "bufferView": col_bv,
            "byteOffset": 0,
            "componentType": GL_FLOAT,
            "count": n_verts,
            "type": "VEC3",
        }
    )

    # 3: _CONFIDENCE
    conf_bv = add_view(confidence.tobytes(), GL_ARRAY_BUFFER)
    conf_acc = len(accessors)
    accessors.append(
        {
            "bufferView": conf_bv,
            "byteOffset": 0,
            "componentType": GL_FLOAT,
            "count": n_verts,
            "type": "SCALAR",
            "min": [float(confidence.min())],
            "max": [float(confidence.max())],
        }
    )

    attributes: Dict[str, int] = {
        "POSITION": pos_acc,
        "NORMAL": norm_acc,
        "COLOR_0": col_acc,
        "_CONFIDENCE": conf_acc,
    }

    # Optional: _SOURCE_TAG
    if source_tags is not None:
        tag_bv = add_view(source_tags.tobytes(), GL_ARRAY_BUFFER)
        tag_acc = len(accessors)
        accessors.append(
            {
                "bufferView": tag_bv,
                "byteOffset": 0,
                "componentType": GL_UNSIGNED_BYTE,
                "count": n_verts,
                "type": "SCALAR",
                "min": [int(source_tags.min())],
                "max": [int(source_tags.max())],
            }
        )
        attributes["_SOURCE_TAG"] = tag_acc

    # INDICES
    idx_bv = add_view(indices.tobytes(), GL_ELEMENT_ARRAY_BUFFER)
    idx_acc = len(accessors)
    accessors.append(
        {
            "bufferView": idx_bv,
            "byteOffset": 0,
            "componentType": GL_UNSIGNED_INT,
            "count": len(indices),
            "type": "SCALAR",
            "min": [int(indices.min())],
            "max": [int(indices.max())],
        }
    )

    bin_bytes = b"".join(bin_chunks)
    assert len(bin_bytes) % 4 == 0

    gltf: Dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "E57 Meshify"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "ReconstructedSurface"}],
        "materials": [
            {
                "name": "SurveySurface",
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
                    "metallicFactor": 0.12,
                    "roughnessFactor": 0.68,
                },
            }
        ],
        "meshes": [
            {
                "name": "ReconstructedSurface",
                "primitives": [
                    {
                        "attributes": attributes,
                        "indices": idx_acc,
                        "material": 0,
                        "mode": 4,  # TRIANGLES
                    }
                ],
            }
        ],
        "bufferViews": buffer_views,
        "accessors": accessors,
        "buffers": [{"byteLength": len(bin_bytes)}],
    }

    json_bytes = _pad4_bytes(
        json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" "
    )

    total_length = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)

    with out_path.open("wb") as fh:
        fh.write(struct.pack("<III", GLB_MAGIC, GLB_VERSION, total_length))
        fh.write(struct.pack("<II", len(json_bytes), GLB_CHUNK_JSON))
        fh.write(json_bytes)
        fh.write(struct.pack("<II", len(bin_bytes), GLB_CHUNK_BIN))
        fh.write(bin_bytes)

    return out_path


def write_obj(path: str | Path, mesh: MeshData) -> Path:
    """Write Wavefront OBJ with per-vertex RGB colors, normals, and faces."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    verts = mesh.vertices
    norms = mesh.normals
    cols = np.clip(mesh.colors, 0.0, 1.0)
    faces = mesh.faces

    lines: List[str] = [
        "# Exported by E57 Meshify",
        f"# Vertices: {len(verts)}, Faces: {len(faces)}",
    ]
    for v, c in zip(verts, cols):
        lines.append(
            f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f} {c[0]:.4f} {c[1]:.4f} {c[2]:.4f}"
        )
    for n in norms:
        lines.append(f"vn {n[0]:.6f} {n[1]:.6f} {n[2]:.6f}")
    for f in faces:
        a, b, c = int(f[0]) + 1, int(f[1]) + 1, int(f[2]) + 1
        lines.append(f"f {a}//{a} {b}//{b} {c}//{c}")

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def write_ply(path: str | Path, mesh: MeshData) -> Path:
    """Write binary little-endian PLY with normals, RGB, confidence, and faces."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    verts = np.asarray(mesh.vertices, dtype="<f4")
    norms = np.asarray(mesh.normals, dtype="<f4")
    rgb = np.clip(np.round(mesh.colors * 255.0), 0, 255).astype(np.uint8)
    conf = (
        np.asarray(np.clip(mesh.confidence, 0.0, 1.0), dtype="<f4")
        if mesh.confidence is not None and len(mesh.confidence) == len(verts)
        else np.ones((len(verts),), dtype="<f4")
    )
    faces = np.asarray(mesh.faces, dtype="<u4")

    header = "\n".join(
        [
            "ply",
            "format binary_little_endian 1.0",
            "comment Exported by E57 Meshify",
            f"element vertex {len(verts)}",
            "property float x",
            "property float y",
            "property float z",
            "property float nx",
            "property float ny",
            "property float nz",
            "property uchar red",
            "property uchar green",
            "property uchar blue",
            "property float confidence",
            f"element face {len(faces)}",
            "property list uchar uint vertex_indices",
            "end_header",
            "",
        ]
    ).encode("ascii")

    v_dtype = np.dtype(
        [
            ("x", "<f4"),
            ("y", "<f4"),
            ("z", "<f4"),
            ("nx", "<f4"),
            ("ny", "<f4"),
            ("nz", "<f4"),
            ("red", "u1"),
            ("green", "u1"),
            ("blue", "u1"),
            ("confidence", "<f4"),
        ]
    )
    v_buf = np.empty(len(verts), dtype=v_dtype)
    if len(verts) > 0:
        v_buf["x"] = verts[:, 0]
        v_buf["y"] = verts[:, 1]
        v_buf["z"] = verts[:, 2]
        v_buf["nx"] = norms[:, 0]
        v_buf["ny"] = norms[:, 1]
        v_buf["nz"] = norms[:, 2]
        v_buf["red"] = rgb[:, 0]
        v_buf["green"] = rgb[:, 1]
        v_buf["blue"] = rgb[:, 2]
        v_buf["confidence"] = conf

    f_dtype = np.dtype([("count", "u1"), ("i0", "<u4"), ("i1", "<u4"), ("i2", "<u4")])
    f_buf = np.empty(len(faces), dtype=f_dtype)
    if len(faces) > 0:
        f_buf["count"] = 3
        f_buf["i0"] = faces[:, 0]
        f_buf["i1"] = faces[:, 1]
        f_buf["i2"] = faces[:, 2]

    with out_path.open("wb") as fh:
        fh.write(header)
        fh.write(v_buf.tobytes())
        fh.write(f_buf.tobytes())

    return out_path


def write_stl(path: str | Path, mesh: MeshData) -> Path:
    """Write binary little-endian STL with computed facet normals."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    verts = np.asarray(mesh.vertices, dtype="<f4")
    faces = np.asarray(mesh.faces, dtype=np.int32)
    n_faces = len(faces)

    stl_header = b"E57 Meshify Binary STL".ljust(80, b"\x00")[:80]

    tri_dtype = np.dtype(
        [
            ("normal", "<f4", (3,)),
            ("v0", "<f4", (3,)),
            ("v1", "<f4", (3,)),
            ("v2", "<f4", (3,)),
            ("attr", "<u2"),
        ]
    )
    tri_buf = np.empty(n_faces, dtype=tri_dtype)
    if n_faces > 0:
        fn = _compute_face_normals(verts, faces)
        tri_buf["normal"] = fn
        tri_buf["v0"] = verts[faces[:, 0]]
        tri_buf["v1"] = verts[faces[:, 1]]
        tri_buf["v2"] = verts[faces[:, 2]]
        tri_buf["attr"] = 0

    with out_path.open("wb") as fh:
        fh.write(stl_header)
        fh.write(struct.pack("<I", n_faces))
        fh.write(tri_buf.tobytes())

    return out_path


def export_mesh_bundle(
    mesh: MeshData, output_dir: str | Path, base_name: str
) -> Dict[str, Dict[str, Any]]:
    """Export mesh to GLB, OBJ, PLY, and STL and return file metadata map."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    writers = {
        "glb": write_glb,
        "obj": write_obj,
        "ply": write_ply,
        "stl": write_stl,
    }
    bundle: Dict[str, Dict[str, Any]] = {}
    for fmt, writer in writers.items():
        filename = f"{base_name}.{fmt}"
        target = out_dir / filename
        writer(target, mesh)
        bundle[fmt] = {
            "path": str(target),
            "filename": filename,
            "size_bytes": target.stat().st_size,
        }
    return bundle

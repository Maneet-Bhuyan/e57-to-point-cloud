# GPU Handoff Context

Architecture and integration reference for enabling CUDA surface reconstruction backends in `e57-to-point-cloud` without modifying the CPU-only core deployment.

Author: Maneet Bhuyan · License: MIT

---

## 1. Pipeline Overview

Every backend — CPU or GPU — sits behind the same contract in [`backend/reconstructors/base.py`](../../backend/reconstructors/base.py):

```
Input Scan (.e57 / .ply)
        │
        ▼
  load_scan()                  ← returns (PointCloudData, info); centroid-shifts in float64
        │
        ▼
  denoise_point_cloud()        ← returns (PointCloudData, outliers_removed); SOR + ROR
        │
        ▼
  estimate_and_orient_normals()
        │
        ▼
  Reconstructor.reconstruct(cloud: PointCloudData, params: dict) -> MeshData
        │
        ▼
  taubin_smooth_mesh()         ← shrinkage-free Laplacian smoothing
        │
        ▼
  compute_vertex_confidence()  ← (vertices, measured_points, median_spacing) -> [0, 1]
        │
        ▼
  write_glb(path, mesh)        ← glTF 2.0 binary (.glb) with custom vertex attributes
```

---

## 2. Core Data Contracts

Defined verbatim in `backend/reconstructors/base.py`:

### `PointCloudData`
| Field | Type | Notes |
| --- | --- | --- |
| `points` | `(N, 3) float32` | Centroid-shifted scan coordinates |
| `colors` | `(N, 3) float32` | Linear/normalized RGB in `[0, 1]` |
| `normals` | `(N, 3) float32 \| None` | Unit normals, or `None` if unoriented |
| `centroid_offset` | `(3,) float64` | Global offset subtracted during ingest |
| `scan_origins` | `List[np.ndarray]` | Per-scan sensor origins (centroid-shifted) |
| `profile` | `Dict[str, Any]` | Pre-reconstruction diagnostics / metadata |

Helper: `cloud.median_spacing(sample_size=20000) -> float` estimates median nearest-neighbor distance using `scipy.spatial.cKDTree`.

### `MeshData`
| Field | Type | Notes |
| --- | --- | --- |
| `vertices` | `(N, 3) float32` | Centroid-shifted vertex positions |
| `faces` | `(M, 3) int32` | Triangle indices |
| `normals` | `(N, 3) float32` | Vertex normals (auto-filled `(0, 0, 1)` if missing) |
| `colors` | `(N, 3) float32` | RGB in `[0, 1]` (auto-filled `0.72` gray if missing) |
| `confidence` | `(N,) float32 \| None` | Per-vertex confidence in `[0, 1]` |
| `source_tags` | `(N,) uint8 \| None` | Provenance flag: `0 = measured`, `1 = interpolated/neural_filled` |
| `metadata` | `Dict[str, Any]` | Free-form reconstruction metrics / extra outputs |

### `BaseReconstructor`
- Class attributes: `method_id`, `display_name`, `category` (`"cpu"` or `"gpu"`), `description`, `citation`.
- `@classmethod def is_available(cls) -> Tuple[bool, Optional[str]]`: never crash on missing optional deps; return `(False, reason)` cleanly.
- `def reconstruct(self, cloud: PointCloudData, params: Dict[str, Any]) -> MeshData`.

---

## 3. glTF 2.0 `.glb` Attribute Layout

`backend/exporters.py` (`write_glb`) serializes `MeshData` into a self-contained glTF 2.0 binary file read directly by the Three.js viewer:

| glTF Attribute | Source Field | Type / Range | Viewer Purpose |
| --- | --- | --- | --- |
| `POSITION` | `mesh.vertices` | `VEC3 float32` | Surface geometry |
| `NORMAL` | `mesh.normals` | `VEC3 float32` | Lighting / shading |
| `COLOR_0` | `mesh.colors` | `VEC3 float32` `[0, 1]` | Measured RGB / intensity color |
| `_CONFIDENCE` | `mesh.confidence` | `SCALAR float32` `[0, 1]` | Uncertainty heatmap & threshold slider |
| `_SOURCE_TAG` | `mesh.source_tags` | `SCALAR uint8` (`0` or `1`, optional) | Highlights measured vs. neural-filled triangles |

Keep these attribute names exact when exporting `.glb` files from GPU backends so the Three.js shaders work without code changes.

---

## 4. GPU Backend Designs

### 4.1 `nksr` — NKSR with Confidence-Guided Selective Fill (Primary)
- **File:** `backend/reconstructors/nksr_gpu.py` (`method_id="nksr"`, `category="gpu"`)
- **Paper:** Huang et al., *Neural Kernel Surface Reconstruction*, CVPR 2023.
- **Design goal:** Preserve exact measured detail where LiDAR density and visibility are high, while letting NKSR close occluded cavities and sparse gaps.
- **Flow:**
  1. Run a fast CPU base reconstruction (`params.get("base_method", "poisson")` or `"voxel_delaunay"`).
  2. Score per-vertex confidence in `[0, 1]` with `compute_vertex_confidence(base_mesh.vertices, cloud.points, cloud.median_spacing())`.
  3. Fit NKSR on the full centroid-shifted `cloud` (passing `cloud.normals` and optional `cloud.scan_origins`), using `nksr_detail_level` (`[0, 1]`, default `0.7`) and `nksr_mise_iter` (default `2`).
  4. Partition regions by `confidence_threshold` (default `0.45`):
     - Keep base mesh triangles where vertex confidence `>= confidence_threshold` → `source_tags = 0` (`measured`).
     - Fill gaps / low-confidence triangles with NKSR geometry → `source_tags = 1` (`neural_filled`).
  5. Stitch/deduplicate shared boundary vertices (or retain clean disjoint surface patches without double-walls), transfer RGB from `cloud.colors`, recompute vertex normals, and record measured vs. filled triangle counts in `mesh.metadata`.

### 4.2 `s2df` — S²DF Open & Thin Surfaces (Optional)
- **File:** `backend/reconstructors/s2df_gpu.py` (`method_id="s2df"`, `category="gpu"`)
- **Paper:** Yang et al., *Monge-Ampère Regularization for Learning Arbitrary Shapes from Point Clouds*, IEEE TPAMI 2025.
- **Implementation:** Pure PyTorch on CUDA (no custom C++ sparse conv extension).
- **Use case:** Open shells, roofs, sheet metal, railings, foliage, and unoriented scans where watertight signed distance methods invent artificial caps.
- **Parameters:** `s2df_resolution` (default `256`), `s2df_iterations` (default `1500`), `s2df_lr` (default `1e-3`), optional `udf_threshold`.

### 4.3 `point2cad` — Analytic CAD Primitives + B-Rep (Optional)
- **File:** `backend/reconstructors/point2cad_gpu.py` (`method_id="point2cad"`, `category="gpu"`)
- **Paper:** Liu et al., *Point2CAD: Reverse Engineering CAD Models from 3D Point Clouds*, CVPR 2024.
- **Implementation:** Official Point2CAD runtime or Docker container wrapping primitive segmentation, analytic fitting (planes, cylinders, cones, spheres, freeform patches), and topological B-Rep intersection.
- **Output:** Tessellated `MeshData` for the web viewer and benchmark harness, with primitive counts (and optional `step_path`) in `mesh.metadata`.

---

## 5. Benchmarking & Showcase Integration

`backend/scripts/benchmark.py` evaluates CPU and GPU reconstructors on the same cleaned point cloud and emits:

- `benchmark_results.json` — machine-readable metadata + per-method metrics.
- `benchmark_table.md` — summary table ready to paste into docs or README.
- With `--export-showcase`: writes `backend/static/showcase/<method_id>.glb` and merges metrics into `backend/static/showcase/manifest.json` while keeping existing entries for methods not re-run.

### Recorded Metrics
| Metric | Computation |
| --- | --- |
| `runtime_s` | Wall-clock time around reconstruct (+ smoothing/confidence if needed) |
| `peak_ram_mb` | Peak Python heap via `tracemalloc` |
| `peak_vram_mb` | `torch.cuda.max_memory_allocated()` on CUDA, `null` on CPU |
| `vertices`, `triangles` | `len(mesh.vertices)`, `len(mesh.faces)` |
| `is_watertight`, `boundary_edges`, `non_manifold_edges` | From `compute_mesh_topology_stats(mesh.faces)` |
| `confidence_mean`, `confidence_p10` | Summary of `[0, 1]` vertex confidence distribution |
| `chamfer_error` | Bidirectional mean point-to-mesh distance (`15,000` area-weighted surface samples + `cKDTree`) |
| `hausdorff_p95` | `max(P95(cloud → mesh), P95(mesh → cloud))` |
| `file_size_mb` | Exported `.glb` size on disk (MiB) |

Once `<method_id>.glb` and `manifest.json` are committed back to `backend/static/showcase/`, the live Three.js Method Comparison tab serves them automatically — even on the CPU-only Hugging Face Spaces container.

---

## 6. Environment Separation

- **Do NOT add `torch`, `nksr`, `point2cad`, or CUDA wheels to `backend/requirements.txt`.** That file builds the lean CPU Docker image for Hugging Face Spaces.
- On the CUDA workstation, create a separate `backend/requirements-gpu.txt` (or install into a dedicated conda/venv) layered on top of `backend/requirements.txt`.
- Keep all GPU imports lazy (`import torch`, `import nksr`) inside `is_available()` and `reconstruct()` so CPU hosts import the registry cleanly with zero CUDA errors.

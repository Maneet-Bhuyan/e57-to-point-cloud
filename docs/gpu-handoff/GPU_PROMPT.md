# GPU Machine Handoff Prompt

Copy and paste everything inside the block below into an AI coding assistant running on your NVIDIA CUDA workstation inside a clone of `e57-to-point-cloud`.

---

````markdown
You are working in `e57-to-point-cloud` on an NVIDIA CUDA workstation. Your job is to implement the real CUDA surface reconstruction backends behind the existing `BaseReconstructor` stubs, benchmark them against the CPU baselines, and export showcase `.glb` assets + updated `manifest.json` so the CPU-only Hugging Face Spaces deployment can display interactive GPU vs. CPU comparisons.

## Rules & Constraints
- Do NOT add `torch`, `nksr`, `s2df`, `point2cad`, or CUDA packages to `backend/requirements.txt`. Put CUDA-only dependencies in a new `backend/requirements-gpu.txt`.
- Keep all GPU imports lazy so CPU environments continue to import `backend/reconstructors` without errors.
- Preserve exact glTF 2.0 custom attributes exported by `backend/exporters.py`: `POSITION`, `NORMAL`, `COLOR_0`, `_CONFIDENCE`, `_SOURCE_TAG` (`0 = measured`, `1 = neural_filled`).
- Do not break CPU methods (`poisson`, `voxel_delaunay`, `bpa`) or existing `manifest.json` entries.

## Step 1 — Read These Files First
1. `docs/gpu-handoff/CONTEXT.md`
2. `backend/reconstructors/base.py`
3. `backend/reconstructors/nksr_gpu.py`
4. `backend/reconstructors/s2df_gpu.py`
5. `backend/reconstructors/point2cad_gpu.py`
6. `backend/scripts/benchmark.py`
7. `backend/pipeline.py` and `backend/exporters.py`

## Step 2 — Set Up the CUDA Environment
Create a dedicated environment (Python 3.10 or 3.11 recommended) and verify CUDA before installing reconstruction packages:

```bash
python -m venv .venv-gpu
source .venv-gpu/bin/activate  # or .venv-gpu\Scripts\Activate.ps1 on Windows
pip install --upgrade pip
pip install -r backend/requirements.txt
```

Install PyTorch matching your installed CUDA toolkit, then NKSR:
- Install `torch` with CUDA (check `nvidia-smi` for CUDA version and verify `python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"`).
- Install `nksr` and its CUDA dependencies per the official NKSR repository instructions (torch-scatter / pykdtree / etc. matching your PyTorch + CUDA build).
- Record exact pinned GPU packages in `backend/requirements-gpu.txt`.
- Optionally prepare S²DF (pure PyTorch; clone/install reference implementation) and Point2CAD (official Docker image or local environment).

## Step 3 — Implement the GPU Backends

### 3.1 `backend/reconstructors/nksr_gpu.py` (Required — Primary)
Implement `NKSRReconstructor.reconstruct(cloud, params)` with **Confidence-Guided Selective Fill**:
1. Run the base CPU reconstructor (`params.get("base_method", "poisson")`, falling back to `"voxel_delaunay"` if requested) via `get_reconstructor(...)`.
2. Score per-vertex confidence in `[0, 1]` using `compute_vertex_confidence(base_mesh.vertices, cloud.points, cloud.median_spacing())`.
3. Fit NKSR on `cloud.points` (centroid-shifted `float32` tensor on CUDA), supplying `cloud.normals` (or `sensor=cloud.scan_origins` when available). Map `nksr_detail_level` (`[0, 1]`, default `0.7`) to NKSR `voxel_size` / `detail_level` relative to `cloud.median_spacing()`, and use `nksr_mise_iter` (default `2`).
4. Apply selective blending controlled by `confidence_threshold` (default `0.45`):
   - Keep base-mesh triangles whose vertices meet `confidence >= confidence_threshold`, tagged `source_tags = 0` (`measured`).
   - Replace/fill low-confidence, sparse, or occluded hole regions using NKSR triangles (spatial distance mask against measured regions so you avoid double-layered walls), tagged `source_tags = 1` (`neural_filled`).
5. Ensure vertex colors are transferred from `cloud.colors` (preserving base mesh colors where `source_tags == 0`), recompute vertex normals, populate `confidence` for every vertex, and store useful counts in `mesh.metadata` (e.g., `measured_triangles`, `neural_filled_triangles`, `confidence_threshold`, `nksr_voxel_size`).
6. Validate VRAM usage cleanly (call `torch.cuda.empty_cache()` after extraction so sequential benchmark runs report clean memory).

### 3.2 `backend/reconstructors/s2df_gpu.py` (Optional)
Implement `S2DFReconstructor.reconstruct(cloud, params)` for open, thin, and unoriented surfaces using Monge-Ampère regularized neural unsigned distance field optimization (Yang et al., IEEE TPAMI 2025):
- Pure PyTorch on CUDA.
- Read `s2df_resolution` (default `256`), `s2df_iterations` (default `1500`), `s2df_lr` (default `1e-3`), optional `udf_threshold`.
- Transfer RGB via `cKDTree` from `cloud.colors`, compute vertex normals, return `MeshData` with `source_tags = 0`.
- If the external S²DF repo isn't installed locally, keep `is_available()` returning `(False, reason)` clearly.

### 3.3 `backend/reconstructors/point2cad_gpu.py` (Optional)
Implement `Point2CADReconstructor.reconstruct(cloud, params)` wrapping the official Point2CAD pipeline or Docker container (Liu et al., CVPR 2024):
- Read `cad_tessellation_tol` (default `0.002`), `cad_min_cluster_points` (default `100`), `cad_export_step` (default `False`).
- Convert recovered B-Rep faces into a clean triangle `MeshData`, recording primitive type counts (and optional `step_path`) in `mesh.metadata`.
- Keep `is_available()` returning `(False, reason)` clearly if Point2CAD dependencies/Docker are absent.

## Step 4 — Run the Benchmark & Export Showcase
Pick a representative `.e57` scan (same scan used for the CPU showcase if possible) and run:

```bash
python backend/scripts/benchmark.py \
  --input path/to/scan.e57 \
  --methods poisson,voxel_delaunay,bpa,nksr,s2df,point2cad \
  --quality medium \
  --output-dir benchmark_out \
  --export-showcase
```

Unavailable optional backends are skipped cleanly. Inspect:
- `benchmark_out/benchmark_results.json`
- `benchmark_out/benchmark_table.md`
- `backend/static/showcase/<method_id>.glb`
- `backend/static/showcase/manifest.json`

Check that every exported `.glb` contains `POSITION`, `NORMAL`, `COLOR_0`, `_CONFIDENCE`, and `_SOURCE_TAG` and renders properly in the Three.js Method Comparison tab (`python backend/app.py` → `http://localhost:7860`).

## Step 5 — Verification Checklist
- [ ] `python -c "import sys; sys.path.insert(0,'backend'); from reconstructors import list_reconstructors; print(list_reconstructors())"` reports `nksr` (and any optional GPU backends you enabled) as `available: True`.
- [ ] Verify NKSR Selective Fill tags both `0` (measured) and `1` (neural_filled) vertices when occluded gaps exist, and preserves crisp measured geometry.
- [ ] Verify `peak_vram_mb` is populated (non-null) in `benchmark_results.json` for CUDA runs.
- [ ] Verify `backend/requirements.txt` was NOT polluted with CUDA/PyTorch packages.
- [ ] Verify `backend/static/showcase/manifest.json` keeps CPU baseline entries intact alongside the new GPU entries.

## Step 6 — Artifacts to Commit Back to the Repo
Commit and push only:
- `backend/reconstructors/nksr_gpu.py` (and `s2df_gpu.py` / `point2cad_gpu.py` if implemented)
- `backend/requirements-gpu.txt`
- `backend/static/showcase/nksr.glb` (plus `s2df.glb` / `point2cad.glb` if run)
- `backend/static/showcase/manifest.json`
- `benchmark_out/benchmark_results.json` and `benchmark_out/benchmark_table.md` (or paste the table into `README.md`)

Do NOT commit large raw `.e57` scans, model checkpoints, or `.venv-gpu/`.
````

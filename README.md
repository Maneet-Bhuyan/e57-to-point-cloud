---
title: E57 to Point Cloud
emoji: 🌍
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# E57 to Point Cloud

Interactive point-cloud-to-mesh web application and benchmarking suite built with Flask, Open3D, SciPy, and Three.js. Converts `.e57` and `.ply` scans into clean, vertex-attributed glTF 2.0 (`.glb`) meshes (plus `.obj`, `.ply`, and `.stl` exports) with per-vertex reconstruction confidence scoring.

**Author:** Maneet Bhuyan · **License:** [MIT](LICENSE)

---

## Overview

Converting raw LiDAR scans into usable 3D meshes involves a trade-off between faithful detail, hole completion, and compute cost. This project unifies CPU-friendly reconstruction baselines with pluggable CUDA neural/CAD backends behind a single `BaseReconstructor` interface:

- **CPU baselines (run everywhere, including Hugging Face Spaces):**
  - **Screened Poisson** — smooth watertight implicit surfaces.
  - **Voxel-Delaunay (ImMesh-inspired)** — fast local surface triangulation anchored to measured points.
  - **Ball Pivoting (BPA)** — classic adaptive-radius surface pivoting preserving raw point positions.
- **GPU backends (modular CUDA stubs ready for a workstation handoff):**
  - **NKSR (Selective Fill)** — neural kernel reconstruction with *Confidence-Guided Selective Fill* to close occluded gaps without blurring measured regions.
  - **S²DF (Open Surfaces)** — Monge-Ampère regularized unsigned distance field for open, thin, and unoriented surfaces.
  - **Point2CAD (B-Rep CAD)** — analytic primitive fitting and sharp B-Rep intersection recovery for mechanical scans.

Every mesh exported by the pipeline carries a **VDB-GPDF-inspired confidence field** (`[0, 1]`) and provenance tags (`0 = measured`, `1 = interpolated/neural_filled`) embedded directly in the `.glb` binary so the browser viewer can visualize uncertainty interactively.

---

## Architecture & Pipeline

```mermaid
flowchart LR
    A["Input Scan<br/>.e57 / .ply"] --> B["Ingest & Profile<br/>centroid-shift + scan_origins"]
    B --> C["Denoise & Normals<br/>outlier removal + orientation"]
    C --> D{"Reconstructor Registry<br/>(BaseReconstructor)"}
    D --> E["CPU: Poisson<br/>Voxel-Delaunay · BPA"]
    D --> F["GPU (CUDA): NKSR<br/>S²DF · Point2CAD"]
    E --> G["Taubin Smoothing &<br/>Confidence Field [0, 1]"]
    F --> G
    G --> H["glTF 2.0 (.glb) Export<br/>POSITION · NORMAL · COLOR_0<br/>_CONFIDENCE · _SOURCE_TAG"]
    H --> I["Three.js Viewer<br/>port 7860"]
```

### Confidence Field & Selective Fill
- Inspired by VDB-GPDF online distance-field uncertainty estimation, `compute_vertex_confidence()` scores each reconstructed vertex in `[0, 1]` from local measurement support, distance, and visibility evidence.
- In the **NKSR (Selective Fill)** contract, high-confidence triangles stay anchored to measured geometry (`_SOURCE_TAG = 0`) while low-confidence or occluded regions are filled from NKSR (`_SOURCE_TAG = 1`).
- See [`docs/gpu-handoff/CONTEXT.md`](docs/gpu-handoff/CONTEXT.md) for exact data contracts and attribute layouts.

---

## Interactive Three.js Features

Served directly from Flask on port `7860` — no separate frontend server required:

- **Built-in sample scan:** test the full pipeline and viewer controls immediately without uploading a file.
- **Scan profiler:** inspects point count, bounding box, spacing, color/intensity channels, and scan origins.
- **Confidence heatmap:** toggle vertex color vs. calibrated confidence coloring directly in WebGL.
- **Uncertainty threshold slider:** filter or highlight low-confidence triangles live in the viewport.
- **Method Comparison tab:** side-by-side `.glb` viewer driven by `backend/static/showcase/manifest.json` so CPU and GPU benchmark results can be compared interactively.

---

## Quick Start

### Local Python

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r backend/requirements.txt
python backend/app.py
```

Open [http://localhost:7860](http://localhost:7860). Health check: [http://localhost:7860/health](http://localhost:7860/health).

### Docker

```bash
docker build -t e57-to-point-cloud .
docker run --rm -p 7860:7860 e57-to-point-cloud
```

Open [http://localhost:7860](http://localhost:7860).

### Hugging Face Spaces

This repository includes the required `sdk: docker` / `app_port: 7860` frontmatter and `Dockerfile`. Pushing to `main` triggers automatic deployment via `.github/workflows/deploy.yml` (using the `HF_TOKEN` repository secret).

For detailed configuration and troubleshooting, see [`docs/SETUP.md`](docs/SETUP.md).

---

## CLI & Benchmark Usage

Run the multi-method benchmark harness against any supported scan:

```bash
python backend/scripts/benchmark.py \
  --input path/to/scan.e57 \
  --methods poisson,voxel_delaunay,bpa,nksr,s2df,point2cad \
  --quality medium \
  --output-dir benchmark_out \
  --export-showcase
```

Unavailable GPU backends are skipped cleanly on CPU hosts. Outputs:

- `benchmark_out/benchmark_results.json` — runtime, peak RAM/VRAM, vertex/triangle counts, watertight/boundary/non-manifold edge counts, confidence mean & P10, bidirectional Chamfer error, symmetric Hausdorff P95, and `.glb` size.
- `benchmark_out/benchmark_table.md` — Markdown comparison table.
- With `--export-showcase`: writes `backend/static/showcase/<method_id>.glb` and merges entries into `backend/static/showcase/manifest.json` without overwriting other methods.

---

## GPU Handoff

The production container stays lean and CPU-only (`backend/requirements.txt` contains no PyTorch or CUDA wheels). To enable `nksr`, `s2df`, and `point2cad` on a separate NVIDIA CUDA machine and feed their benchmarked `.glb` outputs back into the live Method Comparison tab:

- Architecture & data contracts: [`docs/gpu-handoff/CONTEXT.md`](docs/gpu-handoff/CONTEXT.md)
- Copy-paste setup & implementation prompt: [`docs/gpu-handoff/GPU_PROMPT.md`](docs/gpu-handoff/GPU_PROMPT.md)

---

## Repository Layout

```text
.
├── Dockerfile
├── LICENSE
├── README.md
├── backend/
│   ├── app.py                  # Unified Flask server + web UI (port 7860)
│   ├── requirements.txt        # Lean CPU dependencies
│   ├── README.md
│   ├── reconstructors/
│   │   ├── base.py             # PointCloudData, MeshData, BaseReconstructor
│   │   ├── nksr_gpu.py         # NKSR Selective Fill (CUDA stub)
│   │   ├── s2df_gpu.py         # S²DF Open Surfaces (CUDA stub)
│   │   └── point2cad_gpu.py    # Point2CAD B-Rep (CUDA stub)
│   ├── scripts/
│   │   ├── benchmark.py        # Multi-method benchmark & showcase exporter
│   │   └── pipeline_cli.py     # Standalone CLI script
│   ├── static/
│   │   ├── meshes/             # Generated job outputs
│   │   └── showcase/           # Comparison .glb assets + manifest.json
│   └── uploads/                # Temporary uploads (cleaned post-job)
└── docs/
    ├── SETUP.md
    ├── CHANGELOG.md
    └── gpu-handoff/
        ├── CONTEXT.md
        └── GPU_PROMPT.md
```

---

## References

1. Wu, L., Lee, K. M. B., Le Gentil, C., & Vidal-Calleja, T. (2025). *VDB-GPDF: Online Gaussian Process Distance Field With VDB Structure*. **IEEE Robotics and Automation Letters (RA-L)** / IROS 2025.
2. Lin, J., Yuan, C., Cai, Y., Li, H., Ren, Y., Zou, Y., Hong, X., & Zhang, F. (2023). *ImMesh: An Immediate LiDAR Localization and Meshing Framework*. **IEEE Transactions on Robotics (T-RO)**, 39(6), 4312–4331.
3. Huang, J., Gojcic, Z., Atzmon, M., Litany, O., Fidler, S., & Williams, F. (2023). *Neural Kernel Surface Reconstruction*. **IEEE/CVF CVPR 2023**.
4. Yang, C., et al. (2025). *Monge-Ampère Regularization for Learning Arbitrary Shapes from Point Clouds*. **IEEE TPAMI 2025**.
5. Liu, Y., Obukhov, A., Wegner, J. D., & Schindler, K. (2024). *Point2CAD: Reverse Engineering CAD Models from 3D Point Clouds*. **IEEE/CVF CVPR 2024**.

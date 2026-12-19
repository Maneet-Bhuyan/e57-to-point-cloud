# Changelog

All notable changes to `e57-to-point-cloud` are documented here.

Author: Maneet Bhuyan · License: MIT

---

## v2.0.0 — Unified Architecture, Confidence Scoring & GPU Handoff

### Architecture & Backend
- Consolidated the application into a single Flask-served web app and API running on port `7860` (matching Docker / Hugging Face Spaces).
- Introduced the modular `BaseReconstructor` plugin interface with shared `PointCloudData` and `MeshData` contracts in `backend/reconstructors/base.py`.
- Added GPU backend stubs with lazy CUDA availability checks and full documentation:
  - `backend/reconstructors/nksr_gpu.py` — NKSR with Confidence-Guided Selective Fill (Huang et al., CVPR 2023).
  - `backend/reconstructors/s2df_gpu.py` — Monge-Ampère S²DF for open/thin surfaces (Yang et al., IEEE TPAMI 2025).
  - `backend/reconstructors/point2cad_gpu.py` — Analytic CAD primitives and B-Rep recovery (Liu et al., CVPR 2024).
- Kept `backend/requirements.txt` lean and CPU-only for reliable Hugging Face Spaces Docker builds.

### Benchmarking & Export
- Added `backend/scripts/benchmark.py` measuring runtime, peak RAM (`tracemalloc`), peak VRAM (when CUDA is present), manifold topology stats, vertex confidence summary (`mean`, `p10`), bidirectional Chamfer error, symmetric Hausdorff P95, and exported `.glb` size.
- Added `--export-showcase` support to write `<method_id>.glb` files into `backend/static/showcase/` and merge metadata cleanly into `manifest.json`.
- Standardized glTF 2.0 `.glb` vertex attribute layout: `POSITION`, `NORMAL`, `COLOR_0`, `_CONFIDENCE`, and `_SOURCE_TAG`.

### Documentation & Handoff
- Added `docs/gpu-handoff/CONTEXT.md` detailing contracts, glTF attributes, selective-fill design, and environment separation.
- Added `docs/gpu-handoff/GPU_PROMPT.md` with a copy-paste prompt for implementing and benchmarking CUDA backends on a separate GPU workstation.
- Rewrote `README.md` (preserving Hugging Face Spaces frontmatter), `docs/SETUP.md`, and `backend/README.md` with accurate IEEE citations and unified port `7860` instructions.

---

## v1.0.0 — Initial Release

- Initial Flask API for `.e57` ingestion, outlier removal, normal estimation, Ball Pivoting surface reconstruction, Taubin smoothing, and async job status polling.
- Dockerized deployment targeting port `7860` on Hugging Face Spaces.

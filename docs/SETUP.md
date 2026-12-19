# Local Setup Guide

The application runs as a **single unified Flask service** serving both the REST API and the interactive Three.js frontend on port `7860`.

Author: Maneet Bhuyan · License: MIT

---

## 1. Prerequisites

- Python 3.9–3.14 (CPU deployment) — or Python 3.10–3.11 for optional CUDA GPU backends
- Git
- Optional: Docker (for containerized local testing or matching Hugging Face Spaces)

---

## 2. Create a Virtual Environment & Install Dependencies

From the repository root:

**Linux / macOS:**
```bash
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements.txt
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r backend/requirements.txt
```

If PowerShell blocks script activation:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

> **Note:** `backend/requirements.txt` intentionally contains CPU-only dependencies (no PyTorch or CUDA wheels) to keep the container image lean. For optional CUDA backends (`nksr`, `s2df`, `point2cad`), see [`gpu-handoff/GPU_PROMPT.md`](gpu-handoff/GPU_PROMPT.md).

---

## 3. Start the Unified App

```bash
python backend/app.py
```

By default, Flask binds to `0.0.0.0:7860`. Override the port or enable debug reload with environment variables:

```bash
PORT=7860 FLASK_DEBUG=1 python backend/app.py
```

### Verify it is running
- **Web UI:** [http://localhost:7860](http://localhost:7860)
- **Health check:** [http://localhost:7860/health](http://localhost:7860/health)

Expected health response:
```json
{"status": "online", "service": "E57 Meshify API"}
```

---

## 4. Run with Docker

```bash
docker build -t e57-to-point-cloud .
docker run --rm -p 7860:7860 e57-to-point-cloud
```

Open [http://localhost:7860](http://localhost:7860). This matches the runtime used on Hugging Face Spaces (`gunicorn --bind 0.0.0.0:7860 --workers 1 --threads 2 --timeout 600 --keep-alive 75 app:app`).

---

## 5. Run Benchmarks & Update the Showcase

To evaluate available reconstruction methods on a scan and export comparison `.glb` assets:

```bash
python backend/scripts/benchmark.py \
  --input path/to/scan.e57 \
  --methods poisson,voxel_delaunay,bpa,nksr,s2df,point2cad \
  --quality medium \
  --output-dir benchmark_out \
  --export-showcase
```

- Unavailable GPU backends are skipped cleanly with a log message.
- Results are written to `benchmark_out/benchmark_results.json` and `benchmark_out/benchmark_table.md`.
- With `--export-showcase`, `.glb` files are written to `backend/static/showcase/` and merged into `manifest.json`.

---

## 6. Troubleshooting

| Symptom | Fix |
| --- | --- |
| Port `7860` already in use | Set `PORT=8000 python backend/app.py` or stop the process using port `7860`. |
| `Open3D` missing system libs on Linux | Install `libgl1`, `libglib2.0-0`, `libgomp1`, `libegl1`, `libxext6`, `libxrender1` (or use Docker). |
| GPU method listed as unavailable | Expected on CPU machines; follow [`docs/gpu-handoff/GPU_PROMPT.md`](gpu-handoff/GPU_PROMPT.md) on a CUDA workstation. |
| Upload fails or times out | Verify file format and ensure sufficient RAM/disk space for large `.e57` scans; Docker uses `--timeout 600`. |

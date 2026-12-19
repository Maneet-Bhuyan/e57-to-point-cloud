# Backend (Unified Flask App & API)

Serves both the REST API and the interactive Three.js web interface from a single Flask process on port `7860`.

Author: Maneet Bhuyan · License: MIT

---

## Run Locally

```bash
pip install -r requirements.txt
python app.py
```

Server listens on `http://0.0.0.0:7860` (override with `PORT=<num>`).

Production (Docker / Hugging Face Spaces):
```bash
gunicorn --bind 0.0.0.0:7860 --workers 1 --threads 2 --timeout 600 --keep-alive 75 app:app
```

---

## Layout

| Path | Purpose |
| --- | --- |
| `app.py` | Flask application, async job runner, static UI & API routes |
| `requirements.txt` | Lean CPU-only Python dependencies |
| `reconstructors/base.py` | `PointCloudData`, `MeshData`, and `BaseReconstructor` contracts |
| `reconstructors/nksr_gpu.py` | NKSR Selective Fill GPU stub (lazy CUDA check) |
| `reconstructors/s2df_gpu.py` | S²DF Open Surfaces GPU stub (lazy CUDA check) |
| `reconstructors/point2cad_gpu.py` | Point2CAD B-Rep GPU stub (lazy CUDA check) |
| `scripts/benchmark.py` | Multi-method benchmark harness & showcase `.glb` exporter |
| `scripts/pipeline_cli.py` | Standalone command-line pipeline script |
| `uploads/` | Temporary uploaded scans (removed after processing) |
| `static/meshes/` | Generated mesh outputs served by Flask |
| `static/showcase/` | Precomputed comparison `.glb` assets and `manifest.json` |

---

## Core API Endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/` | Web UI / service index |
| `GET` | `/health` | Service status check |
| `POST` | `/process` | Upload a scan and start an async reconstruction job (`202` with `job_id`) |
| `GET` | `/process/status/<job_id>` | Poll job progress, completed steps, errors, and output mesh metadata |
| `GET` | `/static/meshes/<filename>` | Download or load a generated mesh |
| `GET` | `/static/showcase/<filename>` | Load showcase comparison `.glb` files and `manifest.json` |

See [`../docs/SETUP.md`](../docs/SETUP.md) for local setup and [`../docs/gpu-handoff/CONTEXT.md`](../docs/gpu-handoff/CONTEXT.md) for GPU backend contracts.

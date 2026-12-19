"""E57 Meshify Flask API and web server.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import importlib.util
import json
import mimetypes
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Flask, jsonify, render_template, request, send_from_directory
from werkzeug.utils import secure_filename

from pipeline import (
    HAS_OPEN3D,
    HAS_PYE57,
    PIPELINE_STEPS,
    profile_scan,
    run_reconstruction_pipeline,
)
from reconstructors import list_reconstructors

APP_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = APP_DIR / "uploads"
MESH_DIR = APP_DIR / "static" / "meshes"
SAMPLE_DIR = APP_DIR / "static" / "samples"
SHOWCASE_DIR = APP_DIR / "static" / "showcase"
SAMPLE_SCAN_PATH = SAMPLE_DIR / "industrial_pump_sample.ply"
SHOWCASE_MANIFEST_PATH = SHOWCASE_DIR / "manifest.json"

ALLOWED_EXTENSIONS = {".e57", ".ply"}
MESH_TTL_SECONDS = int(os.environ.get("MESH_TTL_SECONDS", "3600"))
MAX_JOBS = 100
MAX_CONTENT_LENGTH = int(os.environ.get("MAX_UPLOAD_MB", "512")) * 1024 * 1024

mimetypes.add_type("model/gltf-binary", ".glb")

for _d in (UPLOAD_DIR, MESH_DIR, SAMPLE_DIR, SHOWCASE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _detect_cuda() -> bool:
    if importlib.util.find_spec("torch") is None:
        return False
    try:
        import torch  # type: ignore

        return bool(torch.cuda.is_available())
    except Exception:
        return False


CUDA_AVAILABLE = _detect_cuda()

app = Flask(
    __name__,
    template_folder=str(APP_DIR / "templates"),
    static_folder=str(APP_DIR / "static"),
)
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH

_jobs_lock = threading.Lock()
_jobs: Dict[str, Dict[str, Any]] = {}


@app.after_request
def _add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


def _cleanup_expired_assets() -> None:
    """Remove expired mesh bundles, orphaned uploads, and excess job records."""
    now = time.time()
    cutoff = now - MESH_TTL_SECONDS

    # Prune old files in meshes/ and uploads/
    for folder in (MESH_DIR, UPLOAD_DIR):
        if not folder.exists():
            continue
        for entry in folder.iterdir():
            if entry.name == ".gitkeep":
                continue
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
            except OSError:
                pass

    with _jobs_lock:
        expired_ids = [
            jid
            for jid, j in _jobs.items()
            if j.get("created_at", now) < cutoff
        ]
        for jid in expired_ids:
            _jobs.pop(jid, None)
        if len(_jobs) > MAX_JOBS:
            ordered = sorted(_jobs.items(), key=lambda kv: kv[1].get("created_at", 0.0))
            for jid, _ in ordered[: len(_jobs) - MAX_JOBS]:
                _jobs.pop(jid, None)


def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: Optional[int] = None) -> Optional[int]:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _save_upload(file_storage) -> Path:
    raw_name = file_storage.filename or ""
    clean_name = secure_filename(raw_name)
    if not clean_name:
        raise ValueError("Uploaded file has an empty or invalid filename.")
    ext = Path(clean_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: .e57, .ply")
    unique_name = f"{uuid.uuid4().hex[:12]}_{clean_name}"
    dest = UPLOAD_DIR / unique_name
    file_storage.save(str(dest))
    return dest


def _set_job(job_id: str, **updates: Any) -> None:
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id].update(updates)
            _jobs[job_id]["updated_at"] = time.time()


def _run_job_worker(
    job_id: str,
    scan_path: Path,
    delete_source: bool,
    base_name: str,
    method: str,
    quality: str,
    params: Dict[str, Any],
) -> None:
    completed: List[str] = []
    timings: Dict[str, float] = {}

    def on_progress(step_id: str, _label: str, elapsed: float) -> None:
        if elapsed == 0.0:
            _set_job(job_id, status="running", current_step=step_id)
        else:
            if step_id not in completed:
                completed.append(step_id)
            timings[step_id] = elapsed
            _set_job(
                job_id,
                completed_steps=list(completed),
                step_timings=dict(timings),
            )

    try:
        result = run_reconstruction_pipeline(
            file_path=scan_path,
            output_dir=MESH_DIR,
            base_name=base_name,
            method=method,
            quality=quality,
            params=params,
            on_progress=on_progress,
        )

        downloads: Dict[str, str] = {}
        file_sizes: Dict[str, int] = {}
        for fmt, meta in result.get("exports", {}).items():
            filename = meta["filename"]
            downloads[fmt] = f"/static/meshes/{filename}"
            file_sizes[fmt] = int(meta["size_bytes"])

        topo = result.get("topology") or {}
        conf = result.get("confidence") or {}

        public_result = {
            "method": result.get("method", method),
            "method_display_name": result.get("method_display_name", method),
            "quality": result.get("quality", quality),
            "mesh_file": f"{base_name}.glb" if "glb" in downloads else base_name,
            "preview_glb_url": downloads.get("glb"),
            "downloads": downloads,
            "file_sizes": file_sizes,
            "points_raw": int(result.get("raw_point_count", 0)),
            "points_processed": int(result.get("processed_point_count", 0)),
            "outliers_removed": int(result.get("outliers_removed", 0)),
            "vertices": int(result.get("vertex_count", 0)),
            "triangles": int(result.get("face_count", 0)),
            "boundary_edges": int(topo.get("boundary_edges", 0)),
            "non_manifold_edges": int(topo.get("non_manifold_edges", 0)),
            "is_watertight": bool(topo.get("is_watertight", False)),
            "confidence_mean": float(conf.get("mean", 0.0)),
            "confidence_p10": float(conf.get("p10", 0.0)),
            "confidence_high_pct": float(conf.get("high_pct", 0.0)),
            "elapsed_seconds": float(result.get("total_time_seconds", 0.0)),
            "step_timings": result.get("step_timings", timings),
            "profile": result.get("profile"),
        }

        _set_job(
            job_id,
            status="complete",
            current_step=None,
            completed_steps=[s["id"] for s in PIPELINE_STEPS],
            step_timings=result.get("step_timings", timings),
            profile=result.get("profile"),
            result=public_result,
            error=None,
        )
    except Exception as exc:
        _set_job(
            job_id,
            status="error",
            current_step=None,
            error=str(exc),
        )
    finally:
        if delete_source and scan_path.exists():
            try:
                scan_path.unlink(missing_ok=True)
            except OSError:
                pass
        _cleanup_expired_assets()


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.route("/health", methods=["GET"])
def health():
    return jsonify(
        {
            "status": "online",
            "service": "E57 Meshify",
            "author": "Maneet Bhuyan",
            "version": "2.0.0",
            "cuda_available": CUDA_AVAILABLE,
            "open3d_available": HAS_OPEN3D,
            "pye57_available": HAS_PYE57,
            "methods": list_reconstructors(),
            "sample_available": SAMPLE_SCAN_PATH.exists(),
        }
    )


@app.route("/api/profile", methods=["POST"])
def api_profile():
    _cleanup_expired_assets()
    temp_path: Optional[Path] = None
    try:
        json_body = request.get_json(silent=True) or {}
        use_sample = _is_truthy(
            json_body.get("use_sample") or request.form.get("use_sample")
        )
        if use_sample:
            if not SAMPLE_SCAN_PATH.exists():
                return jsonify({"error": "Sample scan is not available."}), 404
            target = SAMPLE_SCAN_PATH
        else:
            if "file" not in request.files:
                return jsonify({"error": "Provide a multipart 'file' or {'use_sample': true}."}), 400
            temp_path = _save_upload(request.files["file"])
            target = temp_path

        prof = profile_scan(target)
        return jsonify(prof)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


@app.route("/process", methods=["POST"])
def process_scan():
    _cleanup_expired_assets()
    json_body = request.get_json(silent=True) or {}
    data_src = request.form if request.form else json_body

    use_sample = _is_truthy(data_src.get("use_sample"))
    delete_source = False
    scan_path: Optional[Path] = None

    try:
        if use_sample:
            if not SAMPLE_SCAN_PATH.exists():
                return jsonify({"error": "Sample scan is not available."}), 404
            scan_path = SAMPLE_SCAN_PATH
            source_stem = "industrial_pump_sample"
        else:
            if "file" not in request.files:
                return jsonify({"error": "Missing file upload (expected form field 'file')."}), 400
            scan_path = _save_upload(request.files["file"])
            delete_source = True
            source_stem = Path(secure_filename(request.files["file"].filename or "scan")).stem or "scan"
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400

    method = str(data_src.get("method") or ("poisson" if HAS_OPEN3D else "voxel_delaunay")).strip().lower()
    quality = str(data_src.get("quality") or "medium").strip().lower()
    if quality not in ("low", "medium", "high"):
        quality = "medium"

    params: Dict[str, Any] = {"quality": quality}
    for key, caster in (
        ("outlier_std_ratio", _safe_float),
        ("density_trim_quantile", _safe_float),
        ("voxel_scale", _safe_float),
        ("bpa_multiplier", _safe_float),
        ("smoothing_iterations", _safe_int),
        ("poisson_depth", _safe_int),
        ("target_points", _safe_int),
        ("voxel_size", _safe_float),
    ):
        val = caster(data_src.get(key))
        if val is not None:
            params[key] = val

    job_id = uuid.uuid4().hex[:12]
    safe_stem = secure_filename(source_stem)[:36] or "scan"
    base_name = f"{safe_stem}_{method}_{job_id[:6]}"

    now = time.time()
    with _jobs_lock:
        _jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "method": method,
            "quality": quality,
            "filename": scan_path.name,
            "current_step": None,
            "completed_steps": [],
            "step_timings": {},
            "steps": PIPELINE_STEPS,
            "profile": None,
            "result": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }

    worker = threading.Thread(
        target=_run_job_worker,
        args=(job_id, scan_path, delete_source, base_name, method, quality, params),
        daemon=True,
    )
    worker.start()

    return (
        jsonify(
            {
                "job_id": job_id,
                "status": "running",
                "message": "Processing started.",
                "status_url": f"/process/status/{job_id}",
                "steps": PIPELINE_STEPS,
            }
        ),
        202,
    )


@app.route("/process/status/<job_id>", methods=["GET"])
def process_status(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return jsonify({"error": f"Unknown job_id '{job_id}'."}), 404
        return jsonify(dict(job))


@app.route("/api/showcase", methods=["GET"])
def api_showcase():
    if not SHOWCASE_MANIFEST_PATH.exists():
        return jsonify(
            {
                "sample_name": "Industrial Pump Manifold",
                "methods": [],
                "available_count": 0,
            }
        )
    try:
        data = json.loads(SHOWCASE_MANIFEST_PATH.read_text(encoding="utf-8"))
        for entry in data.get("methods", []):
            if "metrics" not in entry and entry.get("status") == "ready":
                topo = entry.get("topology") or {}
                conf = entry.get("confidence") or {}
                size_bytes = entry.get("size_bytes")
                entry["metrics"] = {
                    "runtime_s": entry.get("total_time_seconds"),
                    "vertices": entry.get("vertex_count"),
                    "triangles": entry.get("face_count"),
                    "is_watertight": topo.get("is_watertight"),
                    "boundary_edges": topo.get("boundary_edges"),
                    "confidence_mean": conf.get("mean"),
                    "confidence_p10": conf.get("p10"),
                    "chamfer_error": entry.get("chamfer_error"),
                    "hausdorff_p95": entry.get("hausdorff_p95"),
                    "peak_ram_mb": entry.get("peak_ram_mb"),
                    "peak_vram_mb": entry.get("peak_vram_mb"),
                    "file_size_mb": round(size_bytes / (1024 * 1024), 3) if isinstance(size_bytes, (int, float)) else None,
                }
        return jsonify(data)
    except Exception as exc:
        return jsonify({"error": f"Failed to load showcase manifest: {exc}"}), 500


@app.route("/static/meshes/<path:filename>", methods=["GET"])
def serve_mesh(filename: str):
    mimetype = "model/gltf-binary" if filename.lower().endswith(".glb") else None
    return send_from_directory(str(MESH_DIR), filename, mimetype=mimetype)


@app.route("/static/showcase/<path:filename>", methods=["GET"])
def serve_showcase(filename: str):
    mimetype = "model/gltf-binary" if filename.lower().endswith(".glb") else None
    return send_from_directory(str(SHOWCASE_DIR), filename, mimetype=mimetype)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)

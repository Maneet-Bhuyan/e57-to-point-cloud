"""Command-line interface for the E57 Meshify reconstruction pipeline.

Author: Maneet Bhuyan
License: MIT
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from pipeline import profile_scan, run_reconstruction_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pipeline_cli",
        description="Profile and reconstruct .e57 or .ply point clouds into multi-format meshes.",
    )
    parser.add_argument(
        "--input", "-i", required=True, help="Path to input .e57 or .ply scan file."
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        default=str(BACKEND_DIR / "static" / "meshes"),
        help="Directory to write exported mesh files (GLB, OBJ, PLY, STL).",
    )
    parser.add_argument(
        "--name",
        "-n",
        default=None,
        help="Base output filename (without extension). Defaults to input stem.",
    )
    parser.add_argument(
        "--method",
        "-m",
        default="voxel_delaunay",
        help="Reconstruction method (poisson, voxel_delaunay, bpa, nksr, s2df, point2cad).",
    )
    parser.add_argument(
        "--quality",
        "-q",
        choices=("low", "medium", "high"),
        default="medium",
        help="Quality preset.",
    )
    parser.add_argument(
        "--smoothing",
        type=int,
        default=None,
        help="Taubin smoothing iterations (default: auto-recommended).",
    )
    parser.add_argument(
        "--voxel-scale",
        type=float,
        default=None,
        help="Voxel scale multiplier for voxel_delaunay.",
    )
    parser.add_argument(
        "--density-trim",
        type=float,
        default=None,
        help="Density trim quantile for Poisson reconstruction (0.0 - 0.45).",
    )
    parser.add_argument(
        "--profile-only",
        action="store_true",
        help="Only inspect and print the Auto-Scan Profiler JSON.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    input_path = Path(args.input).resolve()
    if not input_path.exists():
        print(f"Error: input file not found: {input_path}", file=sys.stderr)
        return 1

    if args.profile_only:
        prof = profile_scan(input_path)
        print(json.dumps(prof, indent=2))
        return 0

    base_name = args.name or f"{input_path.stem}_{args.method}"
    params = {"quality": args.quality}
    if args.smoothing is not None:
        params["smoothing_iterations"] = args.smoothing
    if args.voxel_scale is not None:
        params["voxel_scale"] = args.voxel_scale
    if args.density_trim is not None:
        params["density_trim_quantile"] = args.density_trim

    def progress(step_id: str, label: str, elapsed: float) -> None:
        if elapsed == 0.0:
            print(f"[...] {label} ({step_id})")
        else:
            print(f"[OK ] {label} ({elapsed:.3f}s)")

    result = run_reconstruction_pipeline(
        file_path=input_path,
        output_dir=args.output_dir,
        base_name=base_name,
        method=args.method,
        quality=args.quality,
        params=params,
        on_progress=progress,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

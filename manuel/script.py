"""Memory-safe, JSON-driven PDAL pipeline runner for large point clouds.

All processing stages, metrics/filters, tiling limits, gap-filling, and analysis
options are configured solely in ``pipeline.json`` (or a JSON path passed via CLI).
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CONFIG_FILE = Path(__file__).with_name("pipeline.json")
INTERNAL_CORE_DIM = "PdalTileCoreFlag"

# Stages guaranteed to run in O(1) constant RAM under PDAL --stream mode.
STRICT_O1_STREAMABLE_STAGES = {
    # Readers
    "readers.las",
    "readers.copc",
    "readers.text",
    "readers.bpf",
    "readers.ply",
    # Filters
    "filters.assign",
    "filters.crop",
    "filters.decimation",
    "filters.expression",
    "filters.expressionstats",
    "filters.ferry",
    "filters.head",
    "filters.merge",
    "filters.projpipeline",
    "filters.range",
    "filters.reprojection",
    "filters.returns",
    "filters.stats",
    "filters.tail",
    "filters.transformation",
    # Writers
    "writers.bpf",
    "writers.las",
    "writers.null",
    "writers.text",
}

COORD_TRANSFORM_STAGES = {
    "filters.reprojection",
    "filters.transformation",
    "filters.projpipeline",
}

STANDARD_LAS_DIMS = {
    "X",
    "Y",
    "Z",
    "Intensity",
    "ReturnNumber",
    "NumberOfReturns",
    "ScanDirectionFlag",
    "EdgeOfFlightLine",
    "Classification",
    "Synthetic",
    "KeyPoint",
    "Withheld",
    "Overlap",
    "ScanAngleRank",
    "UserData",
    "PointSourceId",
    "GpsTime",
    "ScanChannel",
    "ClassFlags",
    "Red",
    "Green",
    "Blue",
    "Infrared",
    "WavePacketDescriptorIndex",
    "ByteOffsetToWaveformData",
    "WaveformPacketSize",
    "ReturnPointWaveformLocation",
    "ParametricDx",
    "ParametricDy",
    "ParametricDz",
}

EXT_TO_READER = {
    ".las": "readers.las",
    ".laz": "readers.las",
    ".e57": "readers.e57",
    ".ply": "readers.ply",
    ".bpf": "readers.bpf",
    ".txt": "readers.text",
    ".csv": "readers.text",
    ".xyz": "readers.text",
    ".pts": "readers.pts",
    ".pcd": "readers.pcd",
}

EXT_TO_WRITER = {
    ".las": "writers.las",
    ".laz": "writers.las",
    ".tif": "writers.gdal",
    ".tiff": "writers.gdal",
    ".ply": "writers.ply",
    ".bpf": "writers.bpf",
    ".txt": "writers.text",
    ".csv": "writers.text",
    ".xyz": "writers.text",
    ".pcd": "writers.pcd",
}

ASPRS_CLASS_NAMES = {
    0: "Created / Never Classified",
    1: "Unclassified",
    2: "Ground",
    3: "Low Vegetation",
    4: "Medium Vegetation",
    5: "High Vegetation",
    6: "Building",
    7: "Low Point (Noise)",
    8: "Reserved / Model Key",
    9: "Water",
    10: "Rail",
    11: "Road Surface",
    12: "Reserved / Overlap",
    13: "Wire - Guard",
    14: "Wire - Conductor",
    15: "Transmission Tower",
    16: "Wire - Structure Connector",
    17: "Bridge Deck",
    18: "High Noise",
}

DEFAULT_TILING: Dict[str, Any] = {
    "enabled": True,
    "tile_size": 50.0,
    "buffer": 10.0,
    "max_points_per_tile": 2_000_000,
    "min_tile_size": 5.0,
    "max_tiles_per_pass": 150,
    "merge_batch_size": 150,
    "auto_stream": True,
    "max_workers": 1,
    "tile_compression": False,
    "on_tile_error": "fail",  # "fail" | "skip"
    "temp_dir": None,
    "keep_temp": False,
}

DEFAULT_ANALYSIS: Dict[str, Any] = {
    "enabled": True,
    "report_file": "analysis_report.json",
    "dimensions": None,  # None or "" -> all dimensions (including computed metrics)
    "count": "Classification",
    "enumerate": None,
}

DEFAULT_GAP_FILL: Dict[str, Any] = {
    "enabled": False,
    "grid_resolution": 0.08,
    "tin_resolution": 0.20,
    "min_gap_distance": 0.30,
    "max_gap_distance": 5.0,
    "max_triangle_edge": 11.0,
    "max_triangle_slope": 0.28,
    "max_triangle_z_span": 0.80,
    "jitter_ratio": 0.22,
    "rgb_k_neighbors": 6,
    "ground_class": 2,
    "synthetic_class": 2,
}

DEFAULT_ROAD_CLEANUP: Dict[str, Any] = {
    "enabled": False,
    "ground_class": 2,
    "voxel_outlier": {
        "enabled": True,
        "voxel_size": 0.45,
        "min_neighbors": 5,
    },
    "multipath": {
        "enabled": True,
        "grid_resolution": 0.50,
        "column_drop_threshold": 0.25,
        "column_min_points": 8,
        "pocket_drop_threshold": 0.30,
        "pocket_max_area": 15.0,
    },
    "vehicle_removal": {
        "enabled": True,
        "use_temporal": True,
        "temporal_cell_size": 0.40,
        "temporal_min_gap_seconds": 10.0,
        "temporal_min_hag": 0.35,
        "voxel_size": 0.30,
        "upper_min_hag": 0.95,
        "min_height": 1.05,
        "max_height": 4.30,
        "max_base_hag": 1.20,
        "min_area": 0.35,
        "max_area": 48.0,
        "max_width": 3.8,
        "max_length": 16.0,
        "max_ground_slope": 0.22,
        "footprint_dilation_cells": 1,
        "lower_clean_min_hag": 0.10,
    },
    "rgb_reflection_cleaning": {
        "enabled": True,
        "max_ground_slope": 0.12,
        "max_ground_hag": 0.12,
        "bg_cell_size": 1.0,
        "bg_median_radius": 5,
        "lane_intensity_min": 9500.0,
        "lane_intensity_ratio": 1.85,
        "chroma_delta": 0.095,
        "dark_luma_delta": -0.075,
        "bright_luma_delta": 0.10,
        "color_dist_threshold": 0.15,
        "penumbra_dilation_m": 0.45,
        "penumbra_dark_luma_delta": -0.035,
        "penumbra_bright_luma_delta": 0.055,
        "penumbra_chroma_delta": 0.065,
        "clean_stripe_chroma_delta": 0.15,
        "k_neighbors": 8,
    },
    "classify_vegetation": {
        "enabled": True,
        "exg_threshold": 0.065,
        "green_red_margin": 0.025,
        "green_blue_margin": 0.030,
        "low_max_hag": 0.50,
        "med_max_hag": 2.00,
    },
    "road_only_output": None,
}

OOM_ERROR_MARKERS = (
    "bad_alloc",
    "bad array new length",
    "out of memory",
    "not enough memory",
    "memoryerror",
    "cannot allocate memory",
    "failed to allocate",
)

# Windows / POSIX abnormal crash exit codes often caused by OOM or heap exhaustion.
OOM_EXIT_CODES = {
    -9,           # SIGKILL (Linux OOM killer)
    137,          # 128 + SIGKILL
    3221225477,   # 0xC0000005 STATUS_ACCESS_VIOLATION
    -1073741819,  # signed 0xC0000005
    3221225725,   # 0xC00000FD STATUS_STACK_OVERFLOW
    -1073741571,  # signed 0xC00000FD
    3221226505,   # 0xC0000409 STATUS_STACK_BUFFER_OVERRUN
    -1073740791,  # signed 0xC0000409
    3221225495,   # 0xC0000017 STATUS_NO_MEMORY
    -1073741801,  # signed 0xC0000017
}


@dataclass
class TileSpec:
    path: Path
    xmin: float
    xmax: float
    ymin: float
    ymax: float
    edge_length: float
    tile_id: str
    depth: int = 0


@dataclass
class LasHeaderInfo:
    point_count: int
    minx: float
    maxx: float
    miny: float
    maxy: float
    minz: float
    maxz: float
    scale_x: float
    scale_y: float
    scale_z: float
    offset_x: float
    offset_y: float
    offset_z: float
    version_major: int
    version_minor: int


class PdalExecutionError(RuntimeError):
    def __init__(self, message: str, returncode: int, stderr: str):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr

    @property
    def is_oom(self) -> bool:
        low = (self.stderr or "").lower()
        if any(marker in low for marker in OOM_ERROR_MARKERS):
            return True
        return self.returncode in OOM_EXIT_CODES


class DimensionStatsAccumulator:
    """Exact streaming/parallel statistics merger (Chan's algorithm)."""

    def __init__(self, name: str):
        self.name = name
        self.count: int = 0
        self.minimum: float = math.inf
        self.maximum: float = -math.inf
        self.mean: float = 0.0
        self.m2: float = 0.0
        self.value_counts: Dict[str, int] = {}
        self.unique_values: set = set()
        self.has_counts: bool = False
        self.has_values: bool = False

    def merge(self, stat: Dict[str, Any]) -> None:
        n_b = int(stat.get("count", 0))
        if n_b <= 0:
            return

        min_b = float(stat["minimum"])
        max_b = float(stat["maximum"])
        mean_b = float(stat["average"])
        var_b = float(stat.get("variance", 0.0))
        m2_b = max(0.0, var_b * max(n_b - 1, 0))

        if self.count == 0:
            self.count = n_b
            self.minimum = min_b
            self.maximum = max_b
            self.mean = mean_b
            self.m2 = m2_b
        else:
            n_a = self.count
            n_total = n_a + n_b
            delta = mean_b - self.mean
            self.mean = (n_a * self.mean + n_b * mean_b) / n_total
            self.m2 = self.m2 + m2_b + (delta * delta) * (n_a * n_b / n_total)
            self.count = n_total
            if min_b < self.minimum:
                self.minimum = min_b
            if max_b > self.maximum:
                self.maximum = max_b

        if "counts" in stat and isinstance(stat["counts"], list):
            self.has_counts = True
            for entry in stat["counts"]:
                if isinstance(entry, str) and "/" in entry:
                    val_str, cnt_str = entry.rsplit("/", 1)
                    key = normalize_numeric_label(val_str)
                    self.value_counts[key] = self.value_counts.get(key, 0) + int(cnt_str)

        if "values" in stat and isinstance(stat["values"], list):
            self.has_values = True
            for v in stat["values"]:
                self.unique_values.add(v)

    def to_dict(self) -> Dict[str, Any]:
        variance = (self.m2 / (self.count - 1)) if self.count > 1 else 0.0
        stddev = math.sqrt(max(0.0, variance))
        out: Dict[str, Any] = {
            "name": self.name,
            "count": self.count,
            "minimum": self.minimum if self.count > 0 else None,
            "maximum": self.maximum if self.count > 0 else None,
            "average": self.mean if self.count > 0 else None,
            "stddev": stddev if self.count > 0 else None,
            "variance": variance if self.count > 0 else None,
        }
        if self.has_counts:
            sorted_keys = sorted(self.value_counts.keys(), key=numeric_sort_key)
            out["value_counts"] = {k: self.value_counts[k] for k in sorted_keys}
            out["counts"] = [f"{k}/{self.value_counts[k]}" for k in sorted_keys]
        if self.has_values:
            out["values"] = sorted(self.unique_values)
        return out


class StatsGroupAccumulator:
    """Merges PDAL filters.stats metadata across arbitrarily many tiles."""

    def __init__(self, label: str):
        self.label = label
        self.dims: Dict[str, DimensionStatsAccumulator] = {}
        self.bbox: Optional[Dict[str, float]] = None

    def merge_metadata(self, stats_meta: Dict[str, Any]) -> None:
        if not isinstance(stats_meta, dict):
            return

        for stat in stats_meta.get("statistic", []):
            name = stat.get("name")
            if not name or name == INTERNAL_CORE_DIM:
                continue
            if name not in self.dims:
                self.dims[name] = DimensionStatsAccumulator(name)
            self.dims[name].merge(stat)

        native_bbox = (
            stats_meta.get("bbox", {})
            .get("native", {})
            .get("bbox")
        )
        if isinstance(native_bbox, dict) and "minx" in native_bbox:
            if self.bbox is None:
                self.bbox = {k: float(v) for k, v in native_bbox.items()}
            else:
                for axis in ("x", "y", "z"):
                    self.bbox[f"min{axis}"] = min(
                        self.bbox[f"min{axis}"], float(native_bbox[f"min{axis}"])
                    )
                    self.bbox[f"max{axis}"] = max(
                        self.bbox[f"max{axis}"], float(native_bbox[f"max{axis}"])
                    )

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "stage": self.label,
            "statistic": [acc.to_dict() for acc in self.dims.values()],
        }
        if self.bbox is not None:
            result["bbox"] = self.bbox
        return result


def normalize_numeric_label(raw: str) -> str:
    raw = raw.strip()
    try:
        val = float(raw)
        if val.is_integer():
            return str(int(val))
        return f"{val:g}"
    except ValueError:
        return raw


def numeric_sort_key(label: str) -> Tuple[int, float, str]:
    try:
        return (0, float(label), label)
    except ValueError:
        return (1, 0.0, label)


def format_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{seconds:.1f}s"
    mins, secs = divmod(int(seconds), 60)
    if mins < 60:
        return f"{mins}m {secs:02d}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins:02d}m {secs:02d}s"


def ensure_conda_dll_dirs() -> None:
    """Register conda Library/bin DLL directories on Windows when invoked without conda activate."""
    if sys.platform != "win32":
        return
    py_dir = Path(sys.executable).resolve().parent
    for sub in (py_dir / "Library" / "bin", py_dir / "DLLs"):
        if sub.is_dir():
            sub_str = str(sub)
            try:
                os.add_dll_directory(sub_str)  # type: ignore[attr-defined]
            except (AttributeError, OSError):
                pass
            cur_path = os.environ.get("PATH", "")
            if sub_str.lower() not in cur_path.lower():
                os.environ["PATH"] = sub_str + os.pathsep + cur_path


def deep_merge_dict(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge override dict into a deep copy of base."""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge_dict(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def find_pdal_executable() -> str:
    """Prefer the PDAL binary inside the active Python/conda environment."""
    py_dir = Path(sys.executable).resolve().parent
    candidates = [
        py_dir / "Library" / "bin" / "pdal.exe",  # Windows conda env
        py_dir / "Scripts" / "pdal.exe",
        py_dir / "pdal.exe",
        py_dir / "pdal",                          # POSIX conda/venv
        py_dir.parent / "bin" / "pdal",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    found = shutil.which("pdal")
    if found:
        return found

    raise FileNotFoundError(
        "PDAL CLI ('pdal') bulunamadı. Lütfen PDAL yüklü ortamı aktifleştirin."
    )


def build_pdal_env(pdal_exe: str) -> Dict[str, str]:
    """Ensure PROJ_DATA / GDAL_DATA match the selected PDAL installation."""
    env = os.environ.copy()
    pdal_path = Path(pdal_exe).resolve()

    share_candidates = [
        pdal_path.parent.parent / "share",
        Path(sys.executable).resolve().parent / "Library" / "share",
        Path(sys.executable).resolve().parent.parent / "share",
    ]
    for share_dir in share_candidates:
        proj_dir = share_dir / "proj"
        if (proj_dir / "proj.db").is_file():
            env["PROJ_DATA"] = str(proj_dir)
            env["PROJ_LIB"] = str(proj_dir)
            os.environ["PROJ_DATA"] = str(proj_dir)
            os.environ["PROJ_LIB"] = str(proj_dir)
            break

    for share_dir in share_candidates:
        gdal_dir = share_dir / "gdal"
        if gdal_dir.is_dir():
            env["GDAL_DATA"] = str(gdal_dir)
            os.environ["GDAL_DATA"] = str(gdal_dir)
            break

    return env


def run_pdal_cmd(
    pdal_exe: str,
    args: Sequence[str],
    env: Dict[str, str],
    stdin_text: Optional[str] = None,
) -> subprocess.CompletedProcess:
    cmd = [pdal_exe, *args]
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        text=True,
        capture_output=True,
        env=env,
    )
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "").strip()
        raise PdalExecutionError(
            f"PDAL komutu başarısız oldu (kod {proc.returncode}): {err_msg}",
            returncode=proc.returncode,
            stderr=err_msg,
        )
    return proc


def read_las_header(path: Path) -> Optional[LasHeaderInfo]:
    """Read LAS/LAZ 1.0-1.4 header directly in O(1) without loading any points."""
    try:
        with path.open("rb") as f:
            header = f.read(375)
        if len(header) < 227 or header[:4] != b"LASF":
            return None

        ver_major = header[24]
        ver_minor = header[25]
        legacy_count = struct.unpack_from("<I", header, 107)[0]
        scale_x, scale_y, scale_z, off_x, off_y, off_z = struct.unpack_from(
            "<6d", header, 131
        )
        maxx, minx, maxy, miny, maxz, minz = struct.unpack_from("<6d", header, 179)

        point_count = legacy_count
        if ver_major == 1 and ver_minor >= 4 and len(header) >= 255:
            ext_count = struct.unpack_from("<Q", header, 247)[0]
            if ext_count > 0 or legacy_count == 0:
                point_count = ext_count

        return LasHeaderInfo(
            point_count=int(point_count),
            minx=minx,
            maxx=maxx,
            miny=miny,
            maxy=maxy,
            minz=minz,
            maxz=maxz,
            scale_x=scale_x,
            scale_y=scale_y,
            scale_z=scale_z,
            offset_x=off_x,
            offset_y=off_y,
            offset_z=off_z,
            version_major=ver_major,
            version_minor=ver_minor,
        )
    except OSError:
        return None


def inspect_input_summary(
    pdal_exe: str, env: Dict[str, str], input_path: Path
) -> Dict[str, Any]:
    """Get input bounds and point count without loading points into RAM."""
    hdr = read_las_header(input_path)
    if hdr is not None and hdr.maxx >= hdr.minx and hdr.maxy >= hdr.miny:
        return {
            "num_points": hdr.point_count,
            "bounds": {
                "minx": hdr.minx,
                "maxx": hdr.maxx,
                "miny": hdr.miny,
                "maxy": hdr.maxy,
                "minz": hdr.minz,
                "maxz": hdr.maxz,
            },
            "is_las": True,
            "header": hdr,
        }

    proc = run_pdal_cmd(
        pdal_exe, ["info", "--summary", str(input_path)], env=env
    )
    summary = json.loads(proc.stdout)["summary"]
    return {
        "num_points": int(summary.get("num_points", 0)),
        "bounds": summary.get("bounds"),
        "is_las": input_path.suffix.lower() in {".las", ".laz"},
        "header": None,
    }


PDAL_SCHEMA_TYPE_MAP = {
    ("floating", 4): "float",
    ("floating", 8): "double",
    ("signed", 1): "int8",
    ("signed", 2): "int16",
    ("signed", 4): "int32",
    ("signed", 8): "int64",
    ("unsigned", 1): "uint8",
    ("unsigned", 2): "uint16",
    ("unsigned", 4): "uint32",
    ("unsigned", 8): "uint64",
}


def get_schema_extra_dims(
    pdal_exe: str, env: Dict[str, str], file_path: Path
) -> List[str]:
    """Return PDAL `name=type` specs for extra dimensions (excluding internal core tag)."""
    proc = run_pdal_cmd(
        pdal_exe, ["info", "--schema", str(file_path)], env=env
    )
    schema = json.loads(proc.stdout).get("schema", {})
    specs: List[str] = []
    for d in schema.get("dimensions", []):
        name = d.get("name", "")
        if not name or name in STANDARD_LAS_DIMS or name == INTERNAL_CORE_DIM:
            continue
        dtype = PDAL_SCHEMA_TYPE_MAP.get(
            (str(d.get("type", "")).lower(), int(d.get("size", 8))),
            "double",
        )
        specs.append(f"{name}={dtype}")
    return specs


def infer_stage_from_string(path_str: str, is_writer: bool) -> Dict[str, Any]:
    lower = path_str.lower()
    if lower.endswith(".copc.laz"):
        stage_type = "writers.copc" if is_writer else "readers.copc"
    else:
        ext = Path(path_str).suffix.lower()
        mapping = EXT_TO_WRITER if is_writer else EXT_TO_READER
        if ext not in mapping:
            raise ValueError(
                f"Uzantıdan PDAL stage türü belirlenemedi: {path_str!r}. "
                "Lütfen pipeline.json içinde açık 'type' belirtin."
            )
        stage_type = mapping[ext]
    stage: Dict[str, Any] = {"type": stage_type, "filename": path_str}
    if stage_type == "writers.las":
        stage["compression"] = lower.endswith(".laz")
    return stage


def resolve_path(raw_path: str, base_dir: Path) -> Path:
    p = Path(raw_path)
    if not p.is_absolute():
        p = base_dir / p
    return p.resolve()


def load_and_normalize_config(
    config_path: Path,
) -> Tuple[
    List[Dict[str, Any]],
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
]:
    """Load pipeline.json and normalize stages, tiling, analysis, gap_fill, and road_cleanup configs."""
    with config_path.open("r", encoding="utf-8") as f:
        raw = json.load(f)

    if isinstance(raw, list):
        raw_stages = raw
        raw_tiling: Dict[str, Any] = {}
        raw_analysis: Dict[str, Any] = {}
        raw_gap_fill: Dict[str, Any] = {}
        raw_road_cleanup: Dict[str, Any] = {}
    elif isinstance(raw, dict):
        if "pipeline" not in raw or not isinstance(raw["pipeline"], list):
            raise ValueError(
                "pipeline.json içinde geçerli bir 'pipeline' listesi bulunmalıdır."
            )
        raw_stages = raw["pipeline"]
        raw_tiling = raw.get("tiling") or {}
        raw_analysis = raw.get("analysis") or {}
        raw_gap_fill = raw.get("gap_fill") or {}
        raw_road_cleanup = raw.get("road_cleanup") or {}
    else:
        raise ValueError("pipeline.json bir JSON nesnesi veya listesi olmalıdır.")

    tiling = deep_merge_dict(DEFAULT_TILING, raw_tiling)
    analysis = deep_merge_dict(DEFAULT_ANALYSIS, raw_analysis)
    gap_fill = deep_merge_dict(DEFAULT_GAP_FILL, raw_gap_fill)
    road_cleanup = deep_merge_dict(DEFAULT_ROAD_CLEANUP, raw_road_cleanup)

    base_dir = config_path.parent
    if road_cleanup.get("road_only_output"):
        road_cleanup["road_only_output"] = str(
            resolve_path(str(road_cleanup["road_only_output"]), base_dir)
        )

    stages: List[Dict[str, Any]] = []
    disabled_tag_map: Dict[str, List[str]] = {}
    last_active_tag: Optional[str] = None

    total_raw = len(raw_stages)
    for idx, item in enumerate(raw_stages):
        if isinstance(item, str):
            is_writer = idx == total_raw - 1 and total_raw > 1
            stage = infer_stage_from_string(item, is_writer=is_writer)
        elif isinstance(item, dict):
            stage = copy.deepcopy(item)
        else:
            raise ValueError(f"Geçersiz stage tanımı (indeks {idx}): {item!r}")

        enabled = stage.pop("enabled", True)
        if not enabled:
            tag = stage.get("tag")
            if tag:
                stage_inputs = stage.get("inputs")
                if isinstance(stage_inputs, str):
                    disabled_tag_map[tag] = [stage_inputs]
                elif isinstance(stage_inputs, list):
                    disabled_tag_map[tag] = list(stage_inputs)
                elif last_active_tag:
                    disabled_tag_map[tag] = [last_active_tag]
            continue

        if "type" not in stage:
            raise ValueError(f"Stage tanımında 'type' alanı eksik (indeks {idx}).")

        if "inputs" in stage and disabled_tag_map:
            raw_inputs = (
                [stage["inputs"]]
                if isinstance(stage["inputs"], str)
                else list(stage["inputs"])
            )
            remapped: List[str] = []
            for inp in raw_inputs:
                remapped.extend(disabled_tag_map.get(inp, [inp]))
            stage["inputs"] = remapped

        stage_type = stage["type"]
        if (stage_type.startswith("readers.") or stage_type.startswith("writers.")) and (
            "filename" in stage and isinstance(stage["filename"], str)
        ):
            stage["filename"] = str(resolve_path(stage["filename"], base_dir))

        if stage.get("tag"):
            last_active_tag = stage["tag"]

        stages.append(stage)

    if not stages:
        raise ValueError("pipeline.json içinde aktif stage bulunamadı.")

    if not any(s["type"].startswith("readers.") for s in stages):
        raise ValueError("pipeline.json içinde en az bir reader stage bulunmalıdır.")

    return stages, tiling, analysis, gap_fill, road_cleanup


def _fast_grid_median(ix: Any, iy: Any, vals: Any, nx: int, ny: int) -> Tuple[Any, Any, Any, Any]:
    """Vectorized per-cell median, p25, p75, and count on a 2D grid."""
    import numpy as np

    cid = iy.astype(np.int64) * nx + ix.astype(np.int64)
    order = np.lexsort((vals, cid))
    cid_s = cid[order]
    val_s = vals[order]
    uniq, starts, counts = np.unique(cid_s, return_index=True, return_counts=True)
    med_vals = val_s[starts + (counts // 2)]
    p75_vals = val_s[starts + np.minimum(counts - 1, (counts * 3) // 4)]
    p25_vals = val_s[starts + (counts // 4)]

    grid_med = np.full((ny, nx), np.nan, dtype=np.float64)
    grid_p25 = np.full((ny, nx), np.nan, dtype=np.float64)
    grid_p75 = np.full((ny, nx), np.nan, dtype=np.float64)
    grid_cnt = np.zeros((ny, nx), dtype=np.int32)
    uy, ux = np.divmod(uniq, nx)
    grid_med[uy, ux] = med_vals
    grid_p25[uy, ux] = p25_vals
    grid_p75[uy, ux] = p75_vals
    grid_cnt[uy, ux] = counts
    return grid_med, grid_p25, grid_p75, grid_cnt


def _fast_grid_mean(ix: Any, iy: Any, vals: Any, nx: int, ny: int) -> Tuple[Any, Any]:
    """O(N) per-cell mean and count using np.bincount."""
    import numpy as np

    cid = iy.astype(np.int64) * nx + ix.astype(np.int64)
    n_cells = nx * ny
    cnt = np.bincount(cid, minlength=n_cells)
    sums = np.bincount(cid, weights=vals, minlength=n_cells)
    mean = np.full(n_cells, np.nan, dtype=np.float64)
    nz = cnt > 0
    mean[nz] = sums[nz] / cnt[nz]
    return mean.reshape((ny, nx)), cnt.reshape((ny, nx)).astype(np.int32)


def _nan_median_filter_2d(grid: Any, radius: int) -> Any:
    """Fill NaNs via nearest-neighbor then apply fast 2D box median filter."""
    import numpy as np
    from scipy.ndimage import distance_transform_edt, median_filter

    valid = ~np.isnan(grid)
    if not np.any(valid):
        return grid.copy()
    _, idx = distance_transform_edt(~valid, return_indices=True)
    filled = grid[idx[0], idx[1]]
    return median_filter(filled, size=2 * radius + 1, mode="nearest")


def _fast_3d_voxel_outlier_mask(
    x: Any,
    y: Any,
    z: Any,
    voxel_size: float = 0.45,
    min_neighbors: int = 5,
) -> Any:
    """Fast O(N) 3D voxel-neighborhood outlier detector (preserves variable-density asphalt)."""
    import numpy as np

    n = len(x)
    if n == 0 or min_neighbors <= 1:
        return np.zeros(n, dtype=bool)

    vx = np.floor((x - x.min()) / voxel_size).astype(np.int64)
    vy = np.floor((y - y.min()) / voxel_size).astype(np.int64)
    vz = np.floor((z - z.min()) / voxel_size).astype(np.int64)

    # Guard against extreme outlier Z/X/Y overflowing bit-packed 21-bit voxel indices
    max_idx = (1 << 20) - 2
    out_of_range = (vx > max_idx) | (vy > max_idx) | (vz > max_idx)
    if np.any(out_of_range):
        # Flag extreme coordinate outliers immediately, check the rest normally
        mask = out_of_range.copy()
        in_idx = np.nonzero(~out_of_range)[0]
        if len(in_idx) > 0:
            mask[in_idx] = _fast_3d_voxel_outlier_mask(
                x[in_idx], y[in_idx], z[in_idx], voxel_size, min_neighbors
            )
        return mask

    shift_y = 21
    shift_z = 42
    keys = vx + (vy << shift_y) + (vz << shift_z)
    uniq_k, inv, counts = np.unique(keys, return_inverse=True, return_counts=True)

    need_check = counts < min_neighbors
    if not np.any(need_check):
        return np.zeros(n, dtype=bool)

    check_idx = np.nonzero(need_check)[0]
    ck = uniq_k[check_idx]
    mask_21 = (1 << shift_y) - 1
    cx = ck & mask_21
    cy = (ck >> shift_y) & mask_21
    cz = ck >> shift_z
    nbr_sum = counts[check_idx].copy()

    for dx in (-1, 0, 1):
        nx_c = cx + dx
        for dy in (-1, 0, 1):
            ny_c = cy + dy
            for dz in (-1, 0, 1):
                if dx == 0 and dy == 0 and dz == 0:
                    continue
                nz_c = cz + dz
                valid = (nx_c >= 0) & (ny_c >= 0) & (nz_c >= 0)
                if not np.any(valid):
                    continue
                q_keys = nx_c[valid] + (ny_c[valid] << shift_y) + (nz_c[valid] << shift_z)
                pos = np.searchsorted(uniq_k, q_keys)
                pos_clip = np.minimum(pos, len(uniq_k) - 1)
                hit = uniq_k[pos_clip] == q_keys
                if np.any(hit):
                    v_idx = np.nonzero(valid)[0][hit]
                    nbr_sum[v_idx] += counts[pos_clip[hit]]

    outlier_voxel = np.zeros(len(uniq_k), dtype=bool)
    outlier_voxel[check_idx] = nbr_sum < min_neighbors
    return outlier_voxel[inv]


def _compute_two_sided_enclosed_mask(occ: Any, max_rad_cells: int) -> Any:
    """True for cells enclosed by binary_fill_holes OR bounded on opposite sides (N+S or E+W)."""
    import numpy as np
    from scipy.ndimage import binary_fill_holes

    h, w = occ.shape
    enc = binary_fill_holes(occ)

    rows = np.arange(h, dtype=np.int32)[:, None]
    last_top = np.maximum.accumulate(np.where(occ, rows, -10**6), axis=0)
    next_bot = np.minimum.accumulate(np.where(occ, rows, 10**6)[::-1, :], axis=0)[::-1, :]
    ns_ok = ((rows - last_top) <= max_rad_cells) & ((next_bot - rows) <= max_rad_cells)

    cols = np.arange(w, dtype=np.int32)[None, :]
    last_left = np.maximum.accumulate(np.where(occ, cols, -10**6), axis=1)
    next_right = np.minimum.accumulate(np.where(occ, cols, 10**6)[:, ::-1], axis=1)[:, ::-1]
    ew_ok = ((cols - last_left) <= max_rad_cells) & ((next_right - cols) <= max_rad_cells)

    return enc | ns_ok | ew_ok


def compute_las_stats_metadata(
    las_obj: Any, analysis: Dict[str, Any]
) -> Dict[str, Any]:
    """Compute PDAL filters.stats-compatible metadata directly from a final LasData object."""
    import numpy as np

    n = len(las_obj.points)
    if n == 0:
        return {"statistic": []}

    count_raw = analysis.get("count") or "Classification"
    if isinstance(count_raw, str):
        count_set = {d.strip() for d in count_raw.split(",") if d.strip()}
    elif isinstance(count_raw, list):
        count_set = {str(d).strip() for d in count_raw if str(d).strip()}
    else:
        count_set = {"Classification"}
    count_set.add("Synthetic")

    dim_specs = [
        ("X", "x"),
        ("Y", "y"),
        ("Z", "z"),
        ("Intensity", "intensity"),
        ("ReturnNumber", "return_number"),
        ("NumberOfReturns", "number_of_returns"),
        ("Classification", "classification"),
        ("Synthetic", "synthetic"),
        ("Red", "red"),
        ("Green", "green"),
        ("Blue", "blue"),
        ("GpsTime", "gps_time"),
    ]

    user_dims = analysis.get("dimensions")
    if isinstance(user_dims, str) and user_dims.strip():
        allowed = {d.strip() for d in user_dims.split(",") if d.strip()} | count_set
    elif isinstance(user_dims, list) and user_dims:
        allowed = {str(d).strip() for d in user_dims if str(d).strip()} | count_set
    else:
        allowed = None

    stats_list: List[Dict[str, Any]] = []
    bbox: Dict[str, float] = {}

    for pdal_name, las_attr in dim_specs:
        if allowed is not None and pdal_name not in allowed:
            continue
        if not hasattr(las_obj, las_attr):
            continue
        arr = np.asarray(getattr(las_obj, las_attr), dtype=np.float64)
        vmin = float(arr.min())
        vmax = float(arr.max())
        vmean = float(arr.mean())
        vvar = float(arr.var(ddof=1)) if n > 1 else 0.0
        entry: Dict[str, Any] = {
            "name": pdal_name,
            "count": n,
            "minimum": vmin,
            "maximum": vmax,
            "average": vmean,
            "stddev": math.sqrt(max(0.0, vvar)),
            "variance": vvar,
        }
        if pdal_name in count_set:
            u_vals, u_cnts = np.unique(arr, return_counts=True)
            entry["counts"] = [
                f"{normalize_numeric_label(str(v))}/{int(c)}"
                for v, c in zip(u_vals, u_cnts)
            ]
        stats_list.append(entry)
        if pdal_name == "X":
            bbox["minx"], bbox["maxx"] = vmin, vmax
        elif pdal_name == "Y":
            bbox["miny"], bbox["maxy"] = vmin, vmax
        elif pdal_name == "Z":
            bbox["minz"], bbox["maxz"] = vmin, vmax

    meta: Dict[str, Any] = {"statistic": stats_list}
    if len(bbox) == 6:
        meta["bbox"] = {"native": {"bbox": bbox}}
    return meta


def postprocess_tile(
    tile_path: Path,
    tile: TileSpec,
    road_cfg: Dict[str, Any],
    gap_cfg: Dict[str, Any],
    analysis: Dict[str, Any],
    strip_buffer: bool = True,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
    road_only_tile_path: Optional[Path] = None,
) -> Tuple[Dict[str, int], Optional[Dict[str, Any]]]:
    """Run vectorized per-tile cleanup (3D outliers, multipath, moving/parked vehicles,
    vegetation classification, asphalt RGB reflection cleaning), seamless gridded-TIN
    gap filling, guaranteed buffer stripping, and optional road-only export."""
    ensure_conda_dll_dirs()
    import laspy
    import numpy as np
    from scipy.interpolate import LinearNDInterpolator
    from scipy.ndimage import binary_dilation, distance_transform_edt, label
    from scipy.spatial import Delaunay, QhullError, cKDTree

    pp_stats: Dict[str, int] = {
        "outliers_3d_removed": 0,
        "multipath_removed": 0,
        "vehicles_removed": 0,
        "rgb_reflections_cleaned": 0,
        "gap_points_added": 0,
    }

    las = laspy.read(tile_path)
    n_orig = len(las.points)
    if n_orig == 0:
        return pp_stats, None

    x = np.asarray(las.x, dtype=np.float64)
    y = np.asarray(las.y, dtype=np.float64)
    z = np.asarray(las.z, dtype=np.float64)

    do_road = bool(road_cfg.get("enabled", False))
    do_gap = bool(gap_cfg.get("enabled", False))
    ground_class = int(
        road_cfg.get("ground_class", gap_cfg.get("ground_class", 2))
    )

    # Even for tiny tiles (< 10 points), ALWAYS strip buffer cleanly!
    if n_orig < 10:
        core_mask = (
            (x >= tile.xmin)
            & (x < tile.xmax)
            & (y >= tile.ymin)
            & (y < tile.ymax)
        ) if strip_buffer else np.ones(n_orig, dtype=bool)
        out_las = laspy.LasData(copy.deepcopy(las.header))
        out_las.points = las.points[core_mask]
        out_las.write(tile_path)
        if road_only_tile_path is not None and len(out_las.points) > 0:
            cls_s = np.asarray(out_las.classification)
            rm = cls_s == ground_class
            if np.any(rm):
                road_only_tile_path.parent.mkdir(parents=True, exist_ok=True)
                r_las = laspy.LasData(copy.deepcopy(out_las.header))
                r_las.points = out_las.points[rm]
                r_las.write(road_only_tile_path)
        stats_meta = (
            compute_las_stats_metadata(out_las, analysis)
            if analysis.get("enabled", False)
            else None
        )
        return pp_stats, stats_meta

    cls = np.asarray(las.classification, dtype=np.uint8).copy()
    has_rgb = hasattr(las, "red") and hasattr(las, "green") and hasattr(las, "blue")
    r = np.asarray(las.red, dtype=np.float64).copy() if has_rgb else None
    g = np.asarray(las.green, dtype=np.float64).copy() if has_rgb else None
    b = np.asarray(las.blue, dtype=np.float64).copy() if has_rgb else None
    has_int = hasattr(las, "intensity")
    inten = np.asarray(las.intensity, dtype=np.float64) if has_int else None
    has_gps = hasattr(las, "gps_time")
    gps = np.asarray(las.gps_time, dtype=np.float64) if has_gps else None

    keep = np.ones(n_orig, dtype=bool)
    in_core_bounds = (
        (x >= tile.xmin)
        & (x < tile.xmax)
        & (y >= tile.ymin)
        & (y < tile.ymax)
    ) if strip_buffer else np.ones(n_orig, dtype=bool)

    # ------------------------------------------------------------------
    # STEP 1: Fast 3D Voxel Radius Outlier Removal
    # ------------------------------------------------------------------
    if do_road:
        vox_cfg = road_cfg.get("voxel_outlier") or {}
        if vox_cfg.get("enabled", True):
            out_3d = _fast_3d_voxel_outlier_mask(
                x,
                y,
                z,
                voxel_size=float(vox_cfg.get("voxel_size", 0.45)),
                min_neighbors=int(vox_cfg.get("min_neighbors", 5)),
            )
            keep[out_3d] = False
            pp_stats["outliers_3d_removed"] = int((out_3d & in_core_bounds).sum())

    if not np.any(keep):
        out_las = laspy.LasData(copy.deepcopy(las.header))
        out_las.points = las.points[keep]
        out_las.write(tile_path)
        return pp_stats, None

    xmin_all = float(x[keep].min())
    xmax_all = float(x[keep].max())
    ymin_all = float(y[keep].min())
    ymax_all = float(y[keep].max())

    # ------------------------------------------------------------------
    # STEP 2: Multipath / Below-Ground Cleaning & Ground Surface Model
    # ------------------------------------------------------------------
    mp_cfg = (road_cfg.get("multipath") or {}) if do_road else {}
    g_res = float(mp_cfg.get("grid_resolution", 0.50))
    gx0 = math.floor((xmin_all - origin_x) / g_res) * g_res + origin_x
    gy0 = math.floor((ymin_all - origin_y) / g_res) * g_res + origin_y
    gnx = max(1, int(math.floor((xmax_all - gx0) / g_res)) + 1)
    gny = max(1, int(math.floor((ymax_all - gy0) / g_res)) + 1)
    gix = np.clip(np.floor((x - gx0) / g_res).astype(np.int32), 0, gnx - 1)
    giy = np.clip(np.floor((y - gy0) / g_res).astype(np.int32), 0, gny - 1)

    gnd_mask = (cls == ground_class) & keep
    if gnd_mask.sum() >= 20:
        z_med, _, z_p75, g_cnt = _fast_grid_median(
            gix[gnd_mask], giy[gnd_mask], z[gnd_mask], gnx, gny
        )
        pocket_cells = np.zeros((gny, gnx), dtype=bool)
        if do_road and mp_cfg.get("enabled", True):
            col_drop = float(mp_cfg.get("column_drop_threshold", 0.25))
            col_min = int(mp_cfg.get("column_min_points", 8))
            pock_drop = float(mp_cfg.get("pocket_drop_threshold", 0.30))
            pock_max_cells = max(
                1, int(round(float(mp_cfg.get("pocket_max_area", 15.0)) / (g_res * g_res)))
            )

            col_multipath = (
                keep & (g_cnt[giy, gix] >= col_min) & (z < z_p75[giy, gix] - col_drop)
            )
            z_smooth = _nan_median_filter_2d(z_med, radius=3)
            depressed_cells = (~np.isnan(z_med)) & (z_med < z_smooth - pock_drop)
            lbl_d, n_d = label(depressed_cells)
            if n_d > 0:
                sizes = np.bincount(lbl_d.ravel())
                for cid_i in range(1, n_d + 1):
                    if sizes[cid_i] <= pock_max_cells:
                        comp = lbl_d == cid_i
                        ring = binary_dilation(comp, iterations=2) & (~comp)
                        ring_valid = ring & (~np.isnan(z_med))
                        if ring_valid.sum() >= 6:
                            if float(np.nanmedian(z_med[comp])) < (
                                float(np.nanmedian(z_med[ring_valid])) - pock_drop
                            ):
                                pocket_cells |= comp
            pocket_multipath = (
                keep & pocket_cells[giy, gix] & (z < z_smooth[giy, gix] - col_drop)
            )
            multipath_mask = col_multipath | pocket_multipath
            keep[multipath_mask] = False
            pp_stats["multipath_removed"] = int((multipath_mask & in_core_bounds).sum())

            gnd_mask = (cls == ground_class) & keep
            if gnd_mask.sum() >= 10:
                z_med, _, _, g_cnt = _fast_grid_median(
                    gix[gnd_mask], giy[gnd_mask], z[gnd_mask], gnx, gny
                )

        valid_g = ~np.isnan(z_med)
        if np.any(valid_g):
            _, nn_idx = distance_transform_edt(~valid_g, return_indices=True)
            z_ground_grid = z_med[nn_idx[0], nn_idx[1]]
            if np.any(pocket_cells):
                rescue = (
                    keep
                    & (cls != ground_class)
                    & pocket_cells[giy, gix]
                    & (np.abs(z - z_ground_grid[giy, gix]) <= 0.12)
                )
                cls[rescue] = ground_class
        else:
            z_ground_grid = np.full((gny, gnx), float(np.median(z[keep])), dtype=np.float64)
    else:
        z_ground_grid = np.full((gny, gnx), float(np.median(z[keep])), dtype=np.float64)

    hag = z - z_ground_grid[giy, gix]
    if gny >= 2 and gnx >= 2:
        gy_grad, gx_grad = np.gradient(z_ground_grid, g_res)
        g_slope = np.hypot(gx_grad, gy_grad)
    else:
        g_slope = np.zeros((gny, gnx), dtype=np.float64)

    # ------------------------------------------------------------------
    # STEP 3: 3D Vehicle Removal (Moving + Parked Vehicles)
    # ------------------------------------------------------------------
    if do_road:
        veh_cfg = road_cfg.get("vehicle_removal") or {}
        if veh_cfg.get("enabled", True):
            veh_removed = np.zeros(n_orig, dtype=bool)
            max_h_veh = float(veh_cfg.get("max_height", 4.30))

            # 3a. Multi-pass temporal moving vehicle removal
            if (
                veh_cfg.get("use_temporal", True)
                and has_gps
                and float(gps[keep].max() - gps[keep].min()) > 30.0
            ):
                t_res = float(veh_cfg.get("temporal_cell_size", 0.40))
                min_dt = float(veh_cfg.get("temporal_min_gap_seconds", 10.0))
                t_min_hag = float(veh_cfg.get("temporal_min_hag", 0.35))
                tnx = max(1, int(math.floor((xmax_all - xmin_all) / t_res)) + 1)
                tny = max(1, int(math.floor((ymax_all - ymin_all) / t_res)) + 1)
                tix = np.clip(np.floor((x - xmin_all) / t_res).astype(np.int32), 0, tnx - 1)
                tiy = np.clip(np.floor((y - ymin_all) / t_res).astype(np.int32), 0, tny - 1)

                bare_g = keep & (cls == ground_class) & (np.abs(hag) <= 0.10)
                if np.any(bare_g):
                    g_tmin = np.full((tny, tnx), np.inf, dtype=np.float64)
                    g_tmax = np.full((tny, tnx), -np.inf, dtype=np.float64)
                    np.minimum.at(g_tmin, (tiy[bare_g], tix[bare_g]), gps[bare_g])
                    np.maximum.at(g_tmax, (tiy[bare_g], tix[bare_g]), gps[bare_g])

                    elev_cand = (
                        keep
                        & (cls != ground_class)
                        & (hag >= t_min_hag)
                        & (hag <= max_h_veh)
                        & (g_slope[giy, gix] < 0.18)
                    )
                    if np.any(elev_cand):
                        tall_cells = np.zeros((tny, tnx), dtype=bool)
                        tall_pts = keep & (hag > max_h_veh + 0.20)
                        if np.any(tall_pts):
                            tall_cells[tiy[tall_pts], tix[tall_pts]] = True
                            tall_cells = binary_dilation(tall_cells, iterations=1)

                        diff_pass = (
                            (np.isfinite(g_tmin[tiy, tix]) & (np.abs(gps - g_tmin[tiy, tix]) > min_dt))
                            | (np.isfinite(g_tmax[tiy, tix]) & (np.abs(gps - g_tmax[tiy, tix]) > min_dt))
                        )
                        e_tmin = np.full((tny, tnx), np.inf, dtype=np.float64)
                        e_tmax = np.full((tny, tnx), -np.inf, dtype=np.float64)
                        np.minimum.at(e_tmin, (tiy[elev_cand], tix[elev_cand]), gps[elev_cand])
                        np.maximum.at(e_tmax, (tiy[elev_cand], tix[elev_cand]), gps[elev_cand])
                        static_elev = (e_tmax - e_tmin) > min_dt

                        moving_veh = (
                            elev_cand
                            & diff_pass
                            & (~static_elev[tiy, tix])
                            & (~tall_cells[tiy, tix])
                        )
                        veh_removed |= moving_veh

            # 3b. Geometric 3D OBB cluster detector (parked + single-pass moving vehicles)
            vres = float(veh_cfg.get("voxel_size", 0.30))
            upper_min_hag = float(veh_cfg.get("upper_min_hag", 0.95))
            min_h_veh = float(veh_cfg.get("min_height", 1.05))
            max_base_hag = float(veh_cfg.get("max_base_hag", 1.20))
            min_area = float(veh_cfg.get("min_area", 0.35))
            max_area = float(veh_cfg.get("max_area", 48.0))
            max_w_veh = float(veh_cfg.get("max_width", 3.8))
            max_l_veh = float(veh_cfg.get("max_length", 16.0))
            max_g_slope = float(veh_cfg.get("max_ground_slope", 0.22))
            dil_cells = int(veh_cfg.get("footprint_dilation_cells", 1))
            lower_min_hag = float(veh_cfg.get("lower_clean_min_hag", 0.10))

            vnx = max(1, int(math.floor((xmax_all - xmin_all) / vres)) + 1)
            vny = max(1, int(math.floor((ymax_all - ymin_all) / vres)) + 1)
            vix = np.clip(np.floor((x - xmin_all) / vres).astype(np.int32), 0, vnx - 1)
            viy = np.clip(np.floor((y - ymin_all) / vres).astype(np.int32), 0, vny - 1)

            upper_ng = keep & (~veh_removed) & (cls != ground_class) & (hag >= upper_min_hag)
            if np.any(upper_ng):
                u_grid = np.zeros((vny, vnx), dtype=bool)
                u_grid[viy[upper_ng], vix[upper_ng]] = True
                u_max_hag = np.full((vny, vnx), -np.inf, dtype=np.float64)
                np.maximum.at(u_max_hag, (viy[upper_ng], vix[upper_ng]), hag[upper_ng])

                all_ng = keep & (~veh_removed) & (cls != ground_class) & (hag >= 0.15)
                u_min_hag = np.full((vny, vnx), np.inf, dtype=np.float64)
                if np.any(all_ng):
                    np.minimum.at(u_min_hag, (viy[all_ng], vix[all_ng]), hag[all_ng])

                if has_rgb:
                    exg = (2.0 * g - r - b) / 65535.0
                    u_exg_sum = np.zeros((vny, vnx), dtype=np.float64)
                    u_exg_cnt = np.zeros((vny, vnx), dtype=np.int32)
                    np.add.at(u_exg_sum, (viy[upper_ng], vix[upper_ng]), exg[upper_ng])
                    np.add.at(u_exg_cnt, (viy[upper_ng], vix[upper_ng]), 1)
                    u_exg = np.divide(u_exg_sum, np.maximum(u_exg_cnt, 1))
                else:
                    u_exg = np.zeros((vny, vnx), dtype=np.float64)

                lbl_v, n_v = label(u_grid, structure=np.ones((3, 3), dtype=int))
                veh_cells = np.zeros((vny, vnx), dtype=bool)
                if n_v > 0:
                    ys_c, xs_c = np.nonzero(u_grid)
                    c_ids = lbl_v[ys_c, xs_c]
                    ord_v = np.argsort(c_ids)
                    c_ids_s = c_ids[ord_v]
                    ys_s, xs_s = ys_c[ord_v], xs_c[ord_v]
                    _, st_v, cnt_v = np.unique(
                        c_ids_s, return_index=True, return_counts=True
                    )
                    cell_area = vres * vres
                    for s_i, n_i in zip(st_v, cnt_v):
                        area = n_i * cell_area
                        if area < min_area or area > max_area:
                            continue
                        cy = ys_s[s_i : s_i + n_i]
                        cx = xs_s[s_i : s_i + n_i]
                        max_h = float(u_max_hag[cy, cx].max())
                        if max_h > max_h_veh or max_h < min_h_veh:
                            continue
                        min_h = float(u_min_hag[cy, cx].min())
                        if min_h > max_base_hag:
                            continue
                        if float(np.median(u_exg[cy, cx])) > 0.045:
                            continue
                        gx_c = np.clip(
                            np.floor((xmin_all + cx * vres - gx0) / g_res).astype(np.int32),
                            0,
                            gnx - 1,
                        )
                        gy_c = np.clip(
                            np.floor((ymin_all + cy * vres - gy0) / g_res).astype(np.int32),
                            0,
                            gny - 1,
                        )
                        if float(np.median(g_slope[gy_c, gx_c])) > max_g_slope:
                            continue
                        pts_2d = np.column_stack((cx * vres, cy * vres))
                        if len(pts_2d) >= 3:
                            centered = pts_2d - pts_2d.mean(axis=0)
                            cov = np.cov(centered.T)
                            _, eigvecs = np.linalg.eigh(cov)
                            proj = centered @ eigvecs
                            span_w = float(proj[:, 0].max() - proj[:, 0].min()) + vres
                            span_l = float(proj[:, 1].max() - proj[:, 1].min()) + vres
                        else:
                            span_w, span_l = vres, float(n_i) * vres
                        if span_l > max_l_veh or span_w > max_w_veh:
                            continue
                        if span_l < 0.90 and span_w < 0.90:
                            continue
                        veh_cells[cy, cx] = True

                if np.any(veh_cells):
                    veh_foot = (
                        binary_dilation(veh_cells, iterations=dil_cells)
                        if dil_cells > 0
                        else veh_cells
                    )
                    geom_veh = (
                        keep
                        & (~veh_removed)
                        & veh_foot[viy, vix]
                        & (hag > lower_min_hag)
                        & (hag <= max_h_veh)
                    )
                    veh_removed |= geom_veh

            keep[veh_removed] = False
            pp_stats["vehicles_removed"] = int((veh_removed & in_core_bounds).sum())

    # ------------------------------------------------------------------
    # STEP 4: ASPRS Vegetation vs Structure Classification
    # ------------------------------------------------------------------
    if do_road:
        veg_cfg = road_cfg.get("classify_vegetation") or {}
        if veg_cfg.get("enabled", True) and has_rgb:
            ng_keep = keep & (cls != ground_class)
            if np.any(ng_keep):
                rn = r[ng_keep] / 65535.0
                gn = g[ng_keep] / 65535.0
                bn = b[ng_keep] / 65535.0
                exg_ng = 2.0 * gn - rn - bn
                exg_thr = float(veg_cfg.get("exg_threshold", 0.065))
                gr_margin = float(veg_cfg.get("green_red_margin", 0.025))
                gb_margin = float(veg_cfg.get("green_blue_margin", 0.030))
                low_max = float(veg_cfg.get("low_max_hag", 0.50))
                med_max = float(veg_cfg.get("med_max_hag", 2.00))

                is_veg = (
                    (gn > rn + gr_margin)
                    & (gn > bn + gb_margin)
                    & (exg_ng > exg_thr)
                )
                h_ng = hag[ng_keep]
                new_cls = np.ones(int(ng_keep.sum()), dtype=np.uint8)
                new_cls[is_veg & (h_ng < low_max)] = 3
                new_cls[is_veg & (h_ng >= low_max) & (h_ng < med_max)] = 4
                new_cls[is_veg & (h_ng >= med_max)] = 5
                cls[ng_keep] = new_cls

    # ------------------------------------------------------------------
    # STEP 5: Road RGB Vehicle-Reflection / Shadow Cleaning (with Hysteresis!)
    # ------------------------------------------------------------------
    if do_road and has_rgb and has_int:
        rgb_cfg = road_cfg.get("rgb_reflection_cleaning") or {}
        if rgb_cfg.get("enabled", True):
            max_r_slope = float(rgb_cfg.get("max_ground_slope", 0.12))
            max_r_hag = float(rgb_cfg.get("max_ground_hag", 0.12))
            flat_gnd = (
                keep
                & (cls == ground_class)
                & (g_slope[giy, gix] < max_r_slope)
                & (np.abs(hag) <= max_r_hag)
            )
            if flat_gnd.sum() >= 300:
                c_res = float(rgb_cfg.get("bg_cell_size", 1.0))
                bg_rad = int(rgb_cfg.get("bg_median_radius", 5))
                cx0 = math.floor((xmin_all - origin_x) / c_res) * c_res + origin_x
                cy0 = math.floor((ymin_all - origin_y) / c_res) * c_res + origin_y
                cnx = max(1, int(math.floor((xmax_all - cx0) / c_res)) + 1)
                cny = max(1, int(math.floor((ymax_all - cy0) / c_res)) + 1)
                cix = np.clip(np.floor((x - cx0) / c_res).astype(np.int32), 0, cnx - 1)
                ciy = np.clip(np.floor((y - cy0) / c_res).astype(np.int32), 0, cny - 1)

                i_med, _ = _fast_grid_mean(
                    cix[flat_gnd], ciy[flat_gnd], inten[flat_gnd], cnx, cny
                )
                i_bg = _nan_median_filter_2d(i_med, radius=bg_rad)
                pt_i_bg = i_bg[ciy, cix]
                lane_i_min = float(rgb_cfg.get("lane_intensity_min", 9500.0))
                lane_i_ratio = float(rgb_cfg.get("lane_intensity_ratio", 1.85))
                is_lane_paint = inten > np.maximum(lane_i_min, pt_i_bg * lane_i_ratio)

                chroma_all = (
                    np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
                ) / 65535.0
                luma_all = (0.299 * r + 0.587 * g + 0.114 * b) / 65535.0
                bare_asphalt = flat_gnd & (~is_lane_paint)
                ref_asphalt = (
                    bare_asphalt
                    & (chroma_all < 0.14)
                    & (luma_all > 0.25)
                    & (luma_all < 0.65)
                )
                if ref_asphalt.sum() < 200:
                    ref_asphalt = bare_asphalt

                if ref_asphalt.sum() >= 50:
                    r_med, _ = _fast_grid_mean(
                        cix[ref_asphalt], ciy[ref_asphalt], r[ref_asphalt], cnx, cny
                    )
                    g_med, _ = _fast_grid_mean(
                        cix[ref_asphalt], ciy[ref_asphalt], g[ref_asphalt], cnx, cny
                    )
                    b_med, _ = _fast_grid_mean(
                        cix[ref_asphalt], ciy[ref_asphalt], b[ref_asphalt], cnx, cny
                    )

                    r_bg = _nan_median_filter_2d(r_med, radius=bg_rad)
                    g_bg = _nan_median_filter_2d(g_med, radius=bg_rad)
                    b_bg = _nan_median_filter_2d(b_med, radius=bg_rad)

                    pr_bg = r_bg[ciy, cix]
                    pg_bg = g_bg[ciy, cix]
                    pb_bg = b_bg[ciy, cix]
                    pl_bg = (0.299 * pr_bg + 0.587 * pg_bg + 0.114 * pb_bg) / 65535.0
                    pc_bg = (
                        np.maximum(np.maximum(pr_bg, pg_bg), pb_bg)
                        - np.minimum(np.minimum(pr_bg, pg_bg), pb_bg)
                    ) / 65535.0

                    dl = luma_all - pl_bg
                    dc = chroma_all - pc_bg
                    color_dist = (
                        np.sqrt((r - pr_bg) ** 2 + (g - pg_bg) ** 2 + (b - pb_bg) ** 2)
                        / 65535.0
                    )

                    bad_core = bare_asphalt & (
                        (dc > float(rgb_cfg.get("chroma_delta", 0.095)))
                        | (dl < float(rgb_cfg.get("dark_luma_delta", -0.075)))
                        | (dl > float(rgb_cfg.get("bright_luma_delta", 0.10)))
                        | (color_dist > float(rgb_cfg.get("color_dist_threshold", 0.15)))
                    )

                    # Hysteresis dilation: grow strong shadow/reflection cores into soft penumbra edges
                    pen_m = float(rgb_cfg.get("penumbra_dilation_m", 0.45))
                    if np.any(bad_core) and pen_m > 0:
                        p_res = 0.25
                        pnx = max(1, int(math.floor((xmax_all - xmin_all) / p_res)) + 1)
                        pny = max(1, int(math.floor((ymax_all - ymin_all) / p_res)) + 1)
                        pix = np.clip(
                            np.floor((x - xmin_all) / p_res).astype(np.int32), 0, pnx - 1
                        )
                        piy = np.clip(
                            np.floor((y - ymin_all) / p_res).astype(np.int32), 0, pny - 1
                        )
                        core_grid = np.zeros((pny, pnx), dtype=bool)
                        core_grid[piy[bad_core], pix[bad_core]] = True
                        pen_iters = max(1, int(round(pen_m / p_res)))
                        near_core = binary_dilation(core_grid, iterations=pen_iters)
                        bad_penumbra = (
                            bare_asphalt
                            & near_core[piy, pix]
                            & (
                                (dl < float(rgb_cfg.get("penumbra_dark_luma_delta", -0.035)))
                                | (dl > float(rgb_cfg.get("penumbra_bright_luma_delta", 0.055)))
                                | (dc > float(rgb_cfg.get("penumbra_chroma_delta", 0.065)))
                            )
                        )
                        bad_rgb_asphalt = bad_core | bad_penumbra
                    else:
                        bad_rgb_asphalt = bad_core

                    stripe_dc = float(rgb_cfg.get("clean_stripe_chroma_delta", 0.15))
                    bad_rgb_stripe = flat_gnd & is_lane_paint & (dc > stripe_dc)

                    if np.any(bad_rgb_asphalt):
                        clean_asphalt = bare_asphalt & (~bad_rgb_asphalt)
                        if clean_asphalt.sum() >= 50:
                            cr_med, _ = _fast_grid_mean(
                                gix[clean_asphalt],
                                giy[clean_asphalt],
                                r[clean_asphalt],
                                gnx,
                                gny,
                            )
                            cg_med, _ = _fast_grid_mean(
                                gix[clean_asphalt],
                                giy[clean_asphalt],
                                g[clean_asphalt],
                                gnx,
                                gny,
                            )
                            cb_med, _ = _fast_grid_mean(
                                gix[clean_asphalt],
                                giy[clean_asphalt],
                                b[clean_asphalt],
                                gnx,
                                gny,
                            )
                            valid_c = ~np.isnan(cr_med)
                            vy, vx = np.nonzero(valid_c)
                            if len(vx) > 0:
                                cell_xy = np.column_stack(
                                    (gx0 + (vx + 0.5) * g_res, gy0 + (vy + 0.5) * g_res)
                                )
                                cell_rgb = np.column_stack(
                                    (cr_med[vy, vx], cg_med[vy, vx], cb_med[vy, vx])
                                )
                                tree_c = cKDTree(cell_xy)
                                k_c = min(int(rgb_cfg.get("k_neighbors", 8)), len(cell_xy))
                                dists_c, idx_c = tree_c.query(
                                    np.column_stack(
                                        (x[bad_rgb_asphalt], y[bad_rgb_asphalt])
                                    ),
                                    k=k_c,
                                )
                                if k_c == 1:
                                    dists_c = dists_c[:, None]
                                    idx_c = idx_c[:, None]
                                w = 1.0 / np.maximum(dists_c, 0.1)
                                w /= w.sum(axis=1, keepdims=True)
                                new_rgb = np.einsum("ij,ijk->ik", w, cell_rgb[idx_c])
                                i_rel = np.clip(
                                    (inten[bad_rgb_asphalt] - pt_i_bg[bad_rgb_asphalt])
                                    / np.maximum(pt_i_bg[bad_rgb_asphalt], 1000.0),
                                    -0.15,
                                    0.15,
                                )
                                factor = 1.0 + 0.12 * i_rel
                                r[bad_rgb_asphalt] = np.clip(new_rgb[:, 0] * factor, 0, 65535)
                                g[bad_rgb_asphalt] = np.clip(new_rgb[:, 1] * factor, 0, 65535)
                                b[bad_rgb_asphalt] = np.clip(new_rgb[:, 2] * factor, 0, 65535)
                                pp_stats["rgb_reflections_cleaned"] += int(
                                    (bad_rgb_asphalt & in_core_bounds).sum()
                                )

                    if np.any(bad_rgb_stripe):
                        lum = np.clip(
                            0.299 * r[bad_rgb_stripe]
                            + 0.587 * g[bad_rgb_stripe]
                            + 0.114 * b[bad_rgb_stripe],
                            35000.0,
                            62000.0,
                        )
                        r[bad_rgb_stripe] = lum
                        g[bad_rgb_stripe] = lum * 0.98
                        b[bad_rgb_stripe] = lum * 0.93
                        pp_stats["rgb_reflections_cleaned"] += int(
                            (bad_rgb_stripe & in_core_bounds).sum()
                        )

    # ------------------------------------------------------------------
    # STEP 6: Seamless Gridded-TIN Road Gap Filling (Ground Class Only!)
    # ------------------------------------------------------------------
    syn_xy = np.empty((0, 2), dtype=np.float64)
    syn_z = np.empty((0,), dtype=np.float64)
    syn_rgb = None
    syn_int = None
    syn_gps = None

    if do_gap:
        gap_ground_cls = int(gap_cfg.get("ground_class", ground_class))
        syn_class = int(gap_cfg.get("synthetic_class", gap_ground_cls))
        f_res = float(gap_cfg.get("grid_resolution", 0.08))
        tin_res = float(gap_cfg.get("tin_resolution", max(0.20, f_res)))
        min_gap_dist = float(gap_cfg.get("min_gap_distance", 0.30))
        max_gap_dist = float(gap_cfg.get("max_gap_distance", 5.0))
        max_tri_edge = float(
            gap_cfg.get("max_triangle_edge", max(max_gap_dist * 2.2, 8.0))
        )
        max_tri_slope = float(gap_cfg.get("max_triangle_slope", 0.28))
        max_tri_z_span = float(gap_cfg.get("max_triangle_z_span", 0.80))
        jitter_ratio = float(gap_cfg.get("jitter_ratio", 0.22))
        k_rgb = int(gap_cfg.get("rgb_k_neighbors", 6))

        gnd_clean = keep & (cls == gap_ground_cls)
        if gnd_clean.sum() >= 20 and f_res > 0:
            fx0 = math.floor((xmin_all - origin_x) / f_res) * f_res + origin_x
            fy0 = math.floor((ymin_all - origin_y) / f_res) * f_res + origin_y
            fnx = max(1, int(math.floor((xmax_all - fx0) / f_res)) + 1)
            fny = max(1, int(math.floor((ymax_all - fy0) / f_res)) + 1)
            fix = np.clip(
                np.floor((x[gnd_clean] - fx0) / f_res).astype(np.int32), 0, fnx - 1
            )
            fiy = np.clip(
                np.floor((y[gnd_clean] - fy0) / f_res).astype(np.int32), 0, fny - 1
            )

            occ_fine = np.zeros((fny, fnx), dtype=bool)
            occ_fine[fiy, fix] = True

            dist_m = distance_transform_edt(~occ_fine) * f_res
            max_rad_cells = max(1, int(math.ceil(max_gap_dist / f_res)))
            enclosed = _compute_two_sided_enclosed_mask(occ_fine, max_rad_cells)
            cand_empty = enclosed & (~occ_fine)

            lbl_h, n_h = label(cand_empty)
            valid_hole_mask = np.zeros_like(cand_empty)
            if n_h > 0:
                hy_all, hx_all = np.nonzero(cand_empty)
                h_ids = lbl_h[hy_all, hx_all]
                max_d_per_comp = np.zeros(n_h + 1, dtype=np.float64)
                np.maximum.at(max_d_per_comp, h_ids, dist_m[hy_all, hx_all])
                keep_comp = np.zeros(n_h + 1, dtype=bool)
                keep_comp[1:] = (max_d_per_comp[1:] >= min_gap_dist) & (
                    max_d_per_comp[1:] <= max_gap_dist
                )
                valid_hole_mask[hy_all, hx_all] = keep_comp[h_ids]

            gx_coords = fx0 + (np.arange(fnx) + 0.5) * f_res
            gy_coords = fy0 + (np.arange(fny) + 0.5) * f_res
            core_col = (gx_coords >= tile.xmin) & (gx_coords < tile.xmax)
            core_row = (gy_coords >= tile.ymin) & (gy_coords < tile.ymax)
            valid_hole_core = valid_hole_mask & core_row[:, None] & core_col[None, :]

            gap_iy, gap_ix = np.nonzero(valid_hole_core)
            if len(gap_ix) > 0:
                tx0 = math.floor((xmin_all - origin_x) / tin_res) * tin_res + origin_x
                ty0 = math.floor((ymin_all - origin_y) / tin_res) * tin_res + origin_y
                tnx = max(1, int(math.floor((xmax_all - tx0) / tin_res)) + 1)
                tny = max(1, int(math.floor((ymax_all - ty0) / tin_res)) + 1)
                tix_g = np.clip(
                    np.floor((x[gnd_clean] - tx0) / tin_res).astype(np.int32), 0, tnx - 1
                )
                tiy_g = np.clip(
                    np.floor((y[gnd_clean] - ty0) / tin_res).astype(np.int32), 0, tny - 1
                )
                tz_med, _, _, t_cnt = _fast_grid_median(
                    tix_g, tiy_g, z[gnd_clean], tnx, tny
                )
                t_occ = t_cnt > 0

                h_tx = np.clip(
                    np.floor((gx_coords[gap_ix] - tx0) / tin_res).astype(np.int32),
                    0,
                    tnx - 1,
                )
                h_ty = np.clip(
                    np.floor((gy_coords[gap_iy] - ty0) / tin_res).astype(np.int32),
                    0,
                    tny - 1,
                )
                near_h = np.zeros((tny, tnx), dtype=bool)
                near_h[h_ty, h_tx] = True
                near_h = binary_dilation(
                    near_h, iterations=max(4, int(round(3.5 / tin_res)))
                )
                tri_occ = t_occ & near_h

                ty, tx = np.nonzero(tri_occ)
                if len(tx) >= 4:
                    tri_xy = np.column_stack(
                        (tx0 + (tx + 0.5) * tin_res, ty0 + (ty + 0.5) * tin_res)
                    )
                    tri_z = tz_med[ty, tx]

                    if jitter_ratio > 0:
                        seed = abs(hash((tile.tile_id, len(gap_ix)))) % (2**32)
                        rng = np.random.default_rng(seed)
                        j_lim = jitter_ratio * f_res
                        cand_x = np.clip(
                            gx_coords[gap_ix] + rng.uniform(-j_lim, j_lim, size=len(gap_ix)),
                            tile.xmin + 1e-4,
                            tile.xmax - 1e-4,
                        )
                        cand_y = np.clip(
                            gy_coords[gap_iy] + rng.uniform(-j_lim, j_lim, size=len(gap_iy)),
                            tile.ymin + 1e-4,
                            tile.ymax - 1e-4,
                        )
                    else:
                        cand_x = gx_coords[gap_ix]
                        cand_y = gy_coords[gap_iy]
                    cand_xy = np.column_stack((cand_x, cand_y))

                    try:
                        tri = Delaunay(tri_xy)
                    except QhullError as qexc:
                        print(
                            f"  [UYARI] tile {tile.tile_id} gap_fill Delaunay atlandi: {qexc}"
                        )
                        tri = None

                    if tri is not None:
                        simplex_idx = tri.find_simplex(cand_xy)
                        in_tri = simplex_idx >= 0
                        if np.any(in_tri):
                            verts = tri.simplices[simplex_idx[in_tri]]
                            p0, p1, p2 = (
                                tri_xy[verts[:, 0]],
                                tri_xy[verts[:, 1]],
                                tri_xy[verts[:, 2]],
                            )
                            z0, z1, z2 = (
                                tri_z[verts[:, 0]],
                                tri_z[verts[:, 1]],
                                tri_z[verts[:, 2]],
                            )
                            e0 = np.hypot(p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1])
                            e1 = np.hypot(p2[:, 0] - p1[:, 0], p2[:, 1] - p1[:, 1])
                            e2 = np.hypot(p0[:, 0] - p2[:, 0], p0[:, 1] - p2[:, 1])
                            max_e = np.maximum(np.maximum(e0, e1), e2)
                            s0 = np.abs(z1 - z0) / np.maximum(e0, 0.05)
                            s1 = np.abs(z2 - z1) / np.maximum(e1, 0.05)
                            s2 = np.abs(z0 - z2) / np.maximum(e2, 0.05)
                            max_s = np.maximum(np.maximum(s0, s1), s2)
                            z_span = np.maximum(np.maximum(z0, z1), z2) - np.minimum(
                                np.minimum(z0, z1), z2
                            )

                            valid_tri = (
                                (max_e <= max_tri_edge)
                                & (max_s <= max_tri_slope)
                                & (z_span <= max_tri_z_span)
                            )
                            interp = LinearNDInterpolator(tri, tri_z)
                            cand_z = interp(cand_xy[in_tri])
                            ok = valid_tri & (~np.isnan(cand_z))
                            syn_xy = cand_xy[in_tri][ok]
                            syn_z = cand_z[ok]

                            if len(syn_xy) > 0:
                                if has_int:
                                    ti_med, _ = _fast_grid_mean(
                                        tix_g, tiy_g, inten[gnd_clean], tnx, tny
                                    )
                                    tri_i = ti_med[ty, tx]
                                    non_paint_tri = tri_i < np.maximum(
                                        9500.0, float(np.nanmedian(tri_i)) * 1.8
                                    )
                                    if non_paint_tri.sum() >= 20:
                                        color_xy = tri_xy[non_paint_tri]
                                        color_ty, color_tx = (
                                            ty[non_paint_tri],
                                            tx[non_paint_tri],
                                        )
                                        color_i = tri_i[non_paint_tri]
                                    else:
                                        color_xy, color_ty, color_tx, color_i = (
                                            tri_xy,
                                            ty,
                                            tx,
                                            tri_i,
                                        )
                                else:
                                    color_xy, color_ty, color_tx, color_i = (
                                        tri_xy,
                                        ty,
                                        tx,
                                        None,
                                    )

                                tree_g = cKDTree(color_xy)
                                k_nn = min(max(1, k_rgb), len(color_xy))
                                d_nn, i_nn = tree_g.query(syn_xy, k=k_nn)
                                if k_nn == 1:
                                    d_nn = d_nn[:, None]
                                    i_nn = i_nn[:, None]
                                w_nn = 1.0 / np.maximum(d_nn, 0.05)
                                w_nn /= w_nn.sum(axis=1, keepdims=True)

                                if color_i is not None:
                                    syn_int = np.einsum("ij,ij->i", w_nn, color_i[i_nn])
                                if has_rgb:
                                    tr_m, _ = _fast_grid_mean(
                                        tix_g, tiy_g, r[gnd_clean], tnx, tny
                                    )
                                    tg_m, _ = _fast_grid_mean(
                                        tix_g, tiy_g, g[gnd_clean], tnx, tny
                                    )
                                    tb_m, _ = _fast_grid_mean(
                                        tix_g, tiy_g, b[gnd_clean], tnx, tny
                                    )
                                    c_rgb = np.column_stack(
                                        (
                                            tr_m[color_ty, color_tx],
                                            tg_m[color_ty, color_tx],
                                            tb_m[color_ty, color_tx],
                                        )
                                    )
                                    syn_rgb = np.einsum("ij,ijk->ik", w_nn, c_rgb[i_nn])
                                if has_gps:
                                    tt_m, _ = _fast_grid_mean(
                                        tix_g, tiy_g, gps[gnd_clean], tnx, tny
                                    )
                                    syn_gps = tt_m[color_ty, color_tx][i_nn[:, 0]]

    n_syn = len(syn_xy)
    pp_stats["gap_points_added"] = n_syn

    # ------------------------------------------------------------------
    # STEP 7: Assemble Core Points + Synthetic Points & Write Outputs
    # ------------------------------------------------------------------
    core_mask = keep & in_core_bounds
    n_core = int(core_mask.sum())

    las.classification = cls
    if has_rgb:
        las.red = np.clip(np.round(r), 0, 65535).astype(np.uint16)
        las.green = np.clip(np.round(g), 0, 65535).astype(np.uint16)
        las.blue = np.clip(np.round(b), 0, 65535).astype(np.uint16)

    out_header = copy.deepcopy(las.header)
    combined = laspy.ScaleAwarePointRecord.zeros(n_core + n_syn, header=out_header)
    if n_core > 0:
        core_pts = las.points[core_mask]
        combined.array[:n_core] = core_pts.array
    if n_syn > 0:
        syn_cls_val = int(gap_cfg.get("synthetic_class", ground_class))
        new_pts = laspy.ScaleAwarePointRecord.zeros(n_syn, header=out_header)
        new_pts.x = syn_xy[:, 0]
        new_pts.y = syn_xy[:, 1]
        new_pts.z = syn_z
        new_pts.classification = np.full(n_syn, syn_cls_val, dtype=np.uint8)
        if hasattr(new_pts, "synthetic"):
            new_pts.synthetic = np.ones(n_syn, dtype=bool)
        if hasattr(new_pts, "return_number"):
            new_pts.return_number = np.ones(n_syn, dtype=np.uint8)
        if hasattr(new_pts, "number_of_returns"):
            new_pts.number_of_returns = np.ones(n_syn, dtype=np.uint8)
        if syn_rgb is not None:
            new_pts.red = np.clip(np.round(syn_rgb[:, 0]), 0, 65535).astype(np.uint16)
            new_pts.green = np.clip(np.round(syn_rgb[:, 1]), 0, 65535).astype(np.uint16)
            new_pts.blue = np.clip(np.round(syn_rgb[:, 2]), 0, 65535).astype(np.uint16)
        if syn_int is not None:
            new_pts.intensity = np.clip(np.round(syn_int), 0, 65535).astype(np.uint16)
        if syn_gps is not None:
            new_pts.gps_time = syn_gps
        combined.array[n_core:] = new_pts.array

    out_las = laspy.LasData(out_header)
    out_las.points = combined
    out_las.write(tile_path)

    # Optional clean road-only surface output (Class == ground_class, including gap-filled points!)
    if road_only_tile_path is not None and len(out_las.points) > 0:
        out_cls = np.asarray(out_las.classification)
        road_mask = out_cls == ground_class
        if np.any(road_mask):
            road_only_tile_path.parent.mkdir(parents=True, exist_ok=True)
            road_header = copy.deepcopy(out_header)
            road_las = laspy.LasData(road_header)
            road_las.points = out_las.points[road_mask]
            road_las.write(road_only_tile_path)

    stats_meta = (
        compute_las_stats_metadata(out_las, analysis)
        if analysis.get("enabled", False)
        else None
    )
    return pp_stats, stats_meta


def fill_tile_gaps(
    tile_path: Path,
    tile: TileSpec,
    gap_cfg: Dict[str, Any],
    strip_buffer: bool = True,
) -> None:
    """Backwards-compatible wrapper around postprocess_tile for gap-filling only."""
    postprocess_tile(
        tile_path=tile_path,
        tile=tile,
        road_cfg={"enabled": False},
        gap_cfg=gap_cfg,
        analysis={"enabled": False},
        strip_buffer=strip_buffer,
    )


def is_strictly_o1_streamable(stages: Sequence[Dict[str, Any]]) -> bool:
    """Return True if all stages execute in constant O(1) memory in PDAL --stream mode."""
    for stage in stages:
        if stage["type"] not in STRICT_O1_STREAMABLE_STAGES:
            return False
    return True


def check_pdal_streamable(
    pdal_exe: str, env: Dict[str, str], stages: Sequence[Dict[str, Any]]
) -> bool:
    """Verify with PDAL itself whether the pipeline is streamable."""
    try:
        import pdal  # type: ignore

        p = pdal.Pipeline(json.dumps({"pipeline": list(stages)}))
        return bool(p.streamable)
    except Exception:
        return is_strictly_o1_streamable(stages)


def has_coord_transform(stages: Sequence[Dict[str, Any]]) -> bool:
    return any(s["type"] in COORD_TRANSFORM_STAGES for s in stages)


def combine_where(existing: Optional[str], extra: str) -> str:
    if existing and existing.strip():
        return f"({existing.strip()}) && ({extra})"
    return extra


def make_auto_stats_stage(analysis: Dict[str, Any]) -> Dict[str, Any]:
    stage: Dict[str, Any] = {"type": "filters.stats"}
    dims = analysis.get("dimensions")
    if isinstance(dims, str) and dims.strip():
        stage["dimensions"] = dims.strip()
    elif isinstance(dims, list) and dims:
        stage["dimensions"] = ",".join(str(d) for d in dims)

    count_dims = analysis.get("count")
    if isinstance(count_dims, str) and count_dims.strip():
        stage["count"] = count_dims.strip()
    elif isinstance(count_dims, list) and count_dims:
        stage["count"] = ",".join(str(d) for d in count_dims)

    enum_dims = analysis.get("enumerate")
    if isinstance(enum_dims, str) and enum_dims.strip():
        stage["enumerate"] = enum_dims.strip()
    elif isinstance(enum_dims, list) and enum_dims:
        stage["enumerate"] = ",".join(str(d) for d in enum_dims)

    if "dimensions" in stage:
        dim_set = [d.strip() for d in stage["dimensions"].split(",") if d.strip()]
        for opt in ("count", "enumerate"):
            if opt in stage:
                for d in stage[opt].split(","):
                    d = d.strip()
                    if d and d not in dim_set:
                        dim_set.append(d)
        stage["dimensions"] = ",".join(dim_set)

    return stage


def extract_stats_list_from_metadata(metadata_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract ordered filters.stats stage metadata entries from PDAL --metadata output."""
    stages_meta = metadata_json.get("stages", {})
    raw_stats = stages_meta.get("filters.stats")
    if raw_stats is None:
        return []
    if isinstance(raw_stats, list):
        return [item for item in raw_stats if isinstance(item, dict)]
    if isinstance(raw_stats, dict):
        return [raw_stats]
    return []


def prepare_direct_stages(
    stages: List[Dict[str, Any]],
    analysis: Dict[str, Any],
    input_is_las: bool,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Prepare pipeline stages for direct (streaming or non-tiled) execution."""
    out_stages = copy.deepcopy(stages)
    coord_changed = has_coord_transform(out_stages)

    for stage in out_stages:
        if stage["type"] == "writers.las":
            Path(stage["filename"]).parent.mkdir(parents=True, exist_ok=True)
            if not coord_changed and input_is_las:
                if (
                    "forward" not in stage
                    and "scale_x" not in stage
                    and "offset_x" not in stage
                ):
                    stage["forward"] = "all"
            elif coord_changed:
                is_geographic = any(
                    s["type"] == "filters.reprojection"
                    and any(
                        code in str(s.get("out_srs", "")).upper()
                        for code in ("EPSG:4326", "EPSG:4269", "EPSG:4979", "CRS84")
                    )
                    for s in out_stages
                )
                for axis in ("x", "y", "z"):
                    stage.setdefault(f"offset_{axis}", "auto")
                if is_geographic:
                    stage.setdefault("scale_x", 1e-7)
                    stage.setdefault("scale_y", 1e-7)
                    stage.setdefault("scale_z", 0.001)
                else:
                    stage.setdefault("scale_x", 0.001)
                    stage.setdefault("scale_y", 0.001)
                    stage.setdefault("scale_z", 0.001)
        elif stage["type"].startswith("writers.") and "filename" in stage:
            Path(stage["filename"]).parent.mkdir(parents=True, exist_ok=True)

    user_stats_indices = [
        i for i, s in enumerate(out_stages) if s["type"] == "filters.stats"
    ]
    stats_labels: List[str] = [
        out_stages[i].get("tag") or f"filters.stats[{idx}]"
        for idx, i in enumerate(user_stats_indices)
    ]

    if analysis.get("enabled", False) and not user_stats_indices:
        auto_stats = make_auto_stats_stage(analysis)
        last_writer_idx = None
        for i, s in enumerate(out_stages):
            if s["type"].startswith("writers."):
                last_writer_idx = i
        if last_writer_idx is not None:
            out_stages.insert(last_writer_idx, auto_stats)
        else:
            out_stages.append(auto_stats)
        stats_labels.append("analysis.stats")

    return out_stages, stats_labels


def build_tile_cli_reader_args(reader_stage: Dict[str, Any]) -> List[str]:
    """Forward safe reader options (count, start, override_srs, etc.) to `pdal tile`."""
    reader_type = reader_stage["type"]
    skip_keys = {"type", "filename", "tag", "inputs"}
    args: List[str] = []
    for k, v in reader_stage.items():
        if k in skip_keys or v is None:
            continue
        if isinstance(v, bool):
            val = "true" if v else "false"
        else:
            val = str(v)
        args.append(f"--{reader_type}.{k}={val}")
    return args


def run_pdal_tile_pass(
    pdal_exe: str,
    env: Dict[str, str],
    input_file: Path,
    out_dir: Path,
    tile_length: float,
    buffer: float,
    origin_x: float,
    origin_y: float,
    tile_ext: str,
    input_is_las: bool,
    extra_reader_args: Optional[Sequence[str]] = None,
) -> List[Tuple[int, int, Path]]:
    """Run one streaming `pdal tile` pass and return (ix, iy, tile_path) tuples."""
    out_dir.mkdir(parents=True, exist_ok=True)
    template = out_dir / f"tile_#.{tile_ext}"
    cmd_args = [
        "tile",
        str(input_file),
        str(template),
        "--length",
        f"{tile_length:.10g}",
        "--buffer",
        f"{buffer:.10g}",
        "--origin_x",
        f"{origin_x:.10f}",
        "--origin_y",
        f"{origin_y:.10f}",
    ]
    if input_is_las:
        cmd_args.append("--writers.las.forward=all")
        cmd_args.append("--writers.las.extra_dims=all")
    if extra_reader_args:
        cmd_args.extend(extra_reader_args)

    run_pdal_cmd(pdal_exe, cmd_args, env=env)

    pattern = re.compile(rf"^tile_(-?\d+)_(-?\d+)\.{re.escape(tile_ext)}$")
    tiles: List[Tuple[int, int, Path]] = []
    for f in sorted(out_dir.iterdir()):
        m = pattern.match(f.name)
        if m:
            tiles.append((int(m.group(1)), int(m.group(2)), f))
    return tiles


def subdivide_tile(
    pdal_exe: str,
    env: Dict[str, str],
    tile: TileSpec,
    buffer: float,
    tile_ext: str,
    sub_root: Path,
    keep_temp: bool,
) -> List[TileSpec]:
    """Split an overly dense tile into up to 4 quadrants preserving full buffer."""
    sub_len = tile.edge_length / 2.0
    sub_dir = sub_root / f"sub_{tile.tile_id}_d{tile.depth + 1}"
    sub_dir.mkdir(parents=True, exist_ok=True)

    children: List[TileSpec] = []

    if buffer < sub_len / 2.0:
        raw_subs = run_pdal_tile_pass(
            pdal_exe=pdal_exe,
            env=env,
            input_file=tile.path,
            out_dir=sub_dir,
            tile_length=sub_len,
            buffer=buffer,
            origin_x=tile.xmin,
            origin_y=tile.ymin,
            tile_ext=tile_ext,
            input_is_las=True,
        )

        for qx, qy, sub_path in raw_subs:
            if qx not in (0, 1) or qy not in (0, 1):
                sub_path.unlink(missing_ok=True)
                continue
            c_xmin = tile.xmin + qx * sub_len
            c_xmax = tile.xmin + (qx + 1) * sub_len
            c_ymin = tile.ymin + qy * sub_len
            c_ymax = tile.ymin + (qy + 1) * sub_len
            children.append(
                TileSpec(
                    path=sub_path,
                    xmin=c_xmin,
                    xmax=c_xmax,
                    ymin=c_ymin,
                    ymax=c_ymax,
                    edge_length=sub_len,
                    tile_id=f"{tile.tile_id}_q{qx}{qy}",
                    depth=tile.depth + 1,
                )
            )
    else:
        for qx in (0, 1):
            for qy in (0, 1):
                c_xmin = tile.xmin + qx * sub_len
                c_xmax = tile.xmin + (qx + 1) * sub_len
                c_ymin = tile.ymin + qy * sub_len
                c_ymax = tile.ymin + (qy + 1) * sub_len
                sub_path = sub_dir / f"tile_{qx}_{qy}.{tile_ext}"
                bounds_str = (
                    f"([{c_xmin - buffer:.10f}, {c_xmax + buffer:.10f}], "
                    f"[{c_ymin - buffer:.10f}, {c_ymax + buffer:.10f}])"
                )
                crop_pipe = [
                    {"type": "readers.las", "filename": str(tile.path)},
                    {"type": "filters.crop", "bounds": bounds_str},
                    {
                        "type": "writers.las",
                        "filename": str(sub_path),
                        "compression": tile_ext == "laz",
                        "forward": "all",
                        "extra_dims": "all",
                    },
                ]
                run_pdal_cmd(
                    pdal_exe,
                    ["pipeline", "--stdin", "--stream"],
                    env=env,
                    stdin_text=json.dumps({"pipeline": crop_pipe}),
                )
                hdr = read_las_header(sub_path)
                if hdr is not None and hdr.point_count == 0:
                    sub_path.unlink(missing_ok=True)
                    continue
                children.append(
                    TileSpec(
                        path=sub_path,
                        xmin=c_xmin,
                        xmax=c_xmax,
                        ymin=c_ymin,
                        ymax=c_ymax,
                        edge_length=sub_len,
                        tile_id=f"{tile.tile_id}_q{qx}{qy}",
                        depth=tile.depth + 1,
                    )
                )

    if not keep_temp:
        tile.path.unlink(missing_ok=True)

    return children


def build_per_tile_pipeline(
    template_stages: Sequence[Dict[str, Any]],
    tile: TileSpec,
    buffer: float,
    coord_changed: bool,
    input_is_las: bool,
    writer_output_paths: Dict[int, Path],
    analysis: Dict[str, Any],
    strip_buffer: bool = True,
    skip_auto_stats: bool = False,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Build the PDAL pipeline JSON for a single tile with optional buffer stripping."""
    use_core_tag = buffer > 0 and coord_changed
    bounds_expr = (
        f"X >= {tile.xmin:.10f} && X < {tile.xmax:.10f} "
        f"&& Y >= {tile.ymin:.10f} && Y < {tile.ymax:.10f}"
    )
    core_expr = f"{INTERNAL_CORE_DIM} == 1" if use_core_tag else bounds_expr

    tile_stages: List[Dict[str, Any]] = []
    stats_labels: List[str] = []
    reader_replaced = False
    user_stats_count = 0

    for idx, orig_stage in enumerate(template_stages):
        stage = copy.deepcopy(orig_stage)
        stype = stage["type"]

        if stype.startswith("readers.") and not reader_replaced:
            reader_replaced = True
            orig_tag = stage.get("tag")
            tile_reader: Dict[str, Any] = {
                "type": "readers.las",
                "filename": str(tile.path),
            }
            if orig_tag and not use_core_tag:
                tile_reader["tag"] = orig_tag
            tile_stages.append(tile_reader)

            if use_core_tag:
                tile_stages.append(
                    {
                        "type": "filters.ferry",
                        "dimensions": f"=>{INTERNAL_CORE_DIM}",
                    }
                )
                assign_stage: Dict[str, Any] = {
                    "type": "filters.assign",
                    "value": f"{INTERNAL_CORE_DIM} = 1",
                    "where": bounds_expr,
                    "where_merge": "true",
                }
                if orig_tag:
                    assign_stage["tag"] = orig_tag
                tile_stages.append(assign_stage)
            continue

        if stype == "filters.stats":
            if buffer > 0:
                stage["where"] = combine_where(stage.get("where"), core_expr)
                stage["where_merge"] = "true"
            stats_labels.append(stage.get("tag") or f"filters.stats[{user_stats_count}]")
            user_stats_count += 1
            tile_stages.append(stage)
            continue

        if idx in writer_output_paths:
            temp_out = writer_output_paths[idx]
            temp_out.parent.mkdir(parents=True, exist_ok=True)
            temp_writer: Dict[str, Any] = {
                "type": "writers.las",
                "filename": str(temp_out),
                "compression": False,
                "minor_version": 4,
                "extra_dims": "all",
            }
            if not coord_changed and input_is_las:
                temp_writer["forward"] = "all"
            else:
                for axis in ("x", "y", "z"):
                    temp_writer[f"scale_{axis}"] = stage.get(f"scale_{axis}", "auto")
                    temp_writer[f"offset_{axis}"] = stage.get(f"offset_{axis}", "auto")

            user_where = stage.get("where")
            if buffer > 0 and strip_buffer:
                temp_writer["where"] = combine_where(user_where, core_expr)
                temp_writer["where_merge"] = "true"
            elif user_where:
                temp_writer["where"] = user_where
                temp_writer["where_merge"] = stage.get("where_merge", "true")

            if "inputs" in stage:
                temp_writer["inputs"] = stage["inputs"]
            if "tag" in stage:
                temp_writer["tag"] = stage["tag"]

            tile_stages.append(temp_writer)
            continue

        tile_stages.append(stage)

    if analysis.get("enabled", False) and user_stats_count == 0 and not skip_auto_stats:
        auto_stats = make_auto_stats_stage(analysis)
        if buffer > 0:
            auto_stats["where"] = core_expr
            auto_stats["where_merge"] = "true"
        last_writer_pos = None
        for pos, s in enumerate(tile_stages):
            if s["type"].startswith("writers."):
                last_writer_pos = pos
        if last_writer_pos is not None:
            tile_stages.insert(last_writer_pos, auto_stats)
        else:
            tile_stages.append(auto_stats)
        stats_labels.append("analysis.stats")

    return tile_stages, stats_labels


def compute_global_las_scale_offset(
    tile_files: Sequence[Path],
) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    """Compute safe global LAS scale and offset from tile headers to avoid int32 overflow."""
    minx = miny = minz = math.inf
    maxx = maxy = maxz = -math.inf
    sx = sy = sz = math.inf

    for f in tile_files:
        hdr = read_las_header(f)
        if hdr is None or hdr.point_count == 0:
            continue
        minx = min(minx, hdr.minx)
        maxx = max(maxx, hdr.maxx)
        miny = min(miny, hdr.miny)
        maxy = max(maxy, hdr.maxy)
        minz = min(minz, hdr.minz)
        maxz = max(maxz, hdr.maxz)
        if hdr.scale_x > 0:
            sx = min(sx, hdr.scale_x)
        if hdr.scale_y > 0:
            sy = min(sy, hdr.scale_y)
        if hdr.scale_z > 0:
            sz = min(sz, hdr.scale_z)

    if not math.isfinite(minx):
        return (0.001, 0.001, 0.001), (0.0, 0.0, 0.0)

    off_x = (minx + maxx) / 2.0
    off_y = (miny + maxy) / 2.0
    off_z = (minz + maxz) / 2.0

    def safe_scale(span: float, candidate: float) -> float:
        min_safe = (span / 2.0) / 1_500_000_000.0 if span > 0 else 1e-4
        base = candidate if math.isfinite(candidate) and candidate > 0 else 1e-4
        scale = max(base, min_safe)
        if scale > base:
            exp = math.ceil(math.log10(scale))
            return 10.0 ** exp
        return scale

    return (
        (
            safe_scale(maxx - minx, sx),
            safe_scale(maxy - miny, sy),
            safe_scale(maxz - minz, sz),
        ),
        (off_x, off_y, off_z),
    )


def streaming_merge_tiles(
    pdal_exe: str,
    env: Dict[str, str],
    tile_files: List[Path],
    target_writer: Dict[str, Any],
    batch_size: int,
    batch_dir: Path,
    coord_changed: bool,
    input_is_las: bool,
    keep_temp: bool,
) -> int:
    """Merge processed tiles into the target writer using bounded-RAM streaming batches."""
    non_empty: List[Path] = []
    total_points = 0
    for f in tile_files:
        if not f.exists():
            continue
        hdr = read_las_header(f)
        if hdr is not None:
            if hdr.point_count > 0:
                non_empty.append(f)
                total_points += hdr.point_count
            elif not keep_temp:
                f.unlink(missing_ok=True)
        else:
            non_empty.append(f)

    out_path = Path(target_writer["filename"])
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not non_empty:
        print(f"  [UYARI] '{out_path.name}' için yazılacak nokta kalmadı (0 nokta).")
        return 0

    user_extra_dims = get_schema_extra_dims(pdal_exe, env, non_empty[0])

    current_files = list(non_empty)
    round_idx = 0
    batch_dir.mkdir(parents=True, exist_ok=True)

    while len(current_files) > batch_size:
        round_idx += 1
        next_files: List[Path] = []
        for b_idx in range(0, len(current_files), batch_size):
            chunk = current_files[b_idx : b_idx + batch_size]
            if len(chunk) == 1:
                next_files.append(chunk[0])
                continue
            batch_out = batch_dir / f"batch_r{round_idx}_{b_idx // batch_size}.las"
            batch_writer: Dict[str, Any] = {
                "type": "writers.las",
                "filename": str(batch_out),
                "compression": False,
                "minor_version": 4,
            }
            if user_extra_dims:
                batch_writer["extra_dims"] = ",".join(user_extra_dims)
            if not coord_changed and input_is_las:
                batch_writer["forward"] = "all"
            else:
                (sx, sy, sz), (ox, oy, oz) = compute_global_las_scale_offset(chunk)
                batch_writer.update(
                    {
                        "scale_x": sx,
                        "scale_y": sy,
                        "scale_z": sz,
                        "offset_x": ox,
                        "offset_y": oy,
                        "offset_z": oz,
                    }
                )

            batch_pipe = (
                [{"type": "readers.las", "filename": str(f)} for f in chunk]
                + [{"type": "filters.merge"}, batch_writer]
            )
            run_pdal_cmd(
                pdal_exe,
                ["pipeline", "--stdin", "--stream"],
                env=env,
                stdin_text=json.dumps({"pipeline": batch_pipe}),
            )
            next_files.append(batch_out)
            if not keep_temp:
                for old_f in chunk:
                    old_f.unlink(missing_ok=True)
        current_files = next_files

    final_writer = copy.deepcopy(target_writer)
    final_writer.pop("inputs", None)
    final_writer.pop("where", None)
    final_writer.pop("where_merge", None)

    wtype = final_writer["type"]
    if wtype == "writers.las":
        if not coord_changed and input_is_las:
            if (
                "forward" not in final_writer
                and "scale_x" not in final_writer
                and "offset_x" not in final_writer
            ):
                final_writer["forward"] = "all"
        else:
            (sx, sy, sz), (ox, oy, oz) = compute_global_las_scale_offset(current_files)
            final_writer.setdefault("scale_x", sx)
            final_writer.setdefault("scale_y", sy)
            final_writer.setdefault("scale_z", sz)
            final_writer.setdefault("offset_x", ox)
            final_writer.setdefault("offset_y", oy)
            final_writer.setdefault("offset_z", oz)

        if user_extra_dims:
            if "extra_dims" not in final_writer or final_writer["extra_dims"] == "all":
                final_writer["extra_dims"] = ",".join(user_extra_dims)
            if "minor_version" not in final_writer:
                final_writer["minor_version"] = 4
        elif final_writer.get("extra_dims") == "all":
            final_writer.pop("extra_dims", None)

    merge_pipe = (
        [{"type": "readers.las", "filename": str(f)} for f in current_files]
        + [{"type": "filters.merge"}, final_writer]
    )

    streamable = check_pdal_streamable(pdal_exe, env, merge_pipe)
    cli_args = ["pipeline", "--stdin"]
    if streamable:
        cli_args.append("--stream")
    else:
        print(
            f"  [BILGI] '{wtype}' akış modunu (stream) desteklemiyor; "
            "standart modda birleştiriliyor."
        )

    run_pdal_cmd(
        pdal_exe,
        cli_args,
        env=env,
        stdin_text=json.dumps({"pipeline": merge_pipe}),
    )

    if not keep_temp:
        for f in current_files:
            f.unlink(missing_ok=True)

    return total_points


def print_analysis_summary(
    stats_groups: Sequence[StatsGroupAccumulator],
    mode: str,
    input_points: int,
    writer_results: Dict[str, int],
    elapsed: float,
    tile_stats: Optional[Dict[str, int]] = None,
    postprocess_stats: Optional[Dict[str, int]] = None,
) -> None:
    print("\n" + "=" * 72)
    print("ANALIZ OZETI")
    print("=" * 72)
    print(f"Calisma modu    : {mode}")
    print(f"Girdi nokta     : {input_points:,}")
    if tile_stats:
        print(
            f"Tile istatistigi: {tile_stats['processed']} islendi"
            + (
                f", {tile_stats['subdivided']} yogunluktan bolundu"
                if tile_stats.get("subdivided")
                else ""
            )
            + (
                f", {tile_stats['oom_retries']} OOM sonrasi bolunerek kurtarildi"
                if tile_stats.get("oom_retries")
                else ""
            )
            + (
                f", {tile_stats['skipped']} atlandi"
                if tile_stats.get("skipped")
                else ""
            )
        )
    if postprocess_stats and any(postprocess_stats.values()):
        print(
            "Temizlik ozeti  : "
            f"3D outlier={postprocess_stats.get('outliers_3d_removed', 0):,}, "
            f"multipath={postprocess_stats.get('multipath_removed', 0):,}, "
            f"arac={postprocess_stats.get('vehicles_removed', 0):,}, "
            f"RGB yansima={postprocess_stats.get('rgb_reflections_cleaned', 0):,}, "
            f"bosluk dolgu=+{postprocess_stats.get('gap_points_added', 0):,}"
        )
    for out_file, pts in writer_results.items():
        print(f"Cikti           : {out_file} ({pts:,} nokta)")
    print(f"Toplam sure     : {format_duration(elapsed)}")

    for group in stats_groups:
        data = group.to_dict()
        stats_list = data.get("statistic", [])
        if not stats_list:
            continue

        print("-" * 72)
        print(f"Istatistik ({group.label}):")
        highlight = [
            s
            for s in stats_list
            if s["name"] in {"X", "Y", "Z", "Intensity", "Classification"}
            or s["name"] not in STANDARD_LAS_DIMS
        ]
        if not highlight:
            highlight = stats_list[:8]

        print(
            f"  {'Boyut':<22} {'Nokta':>12} {'Min':>12} {'Max':>12} {'Ortalama':>12} {'StdSapma':>10}"
        )
        for s in highlight:
            if s["count"] == 0:
                continue
            print(
                f"  {s['name']:<22} {s['count']:>12,} "
                f"{s['minimum']:>12.3f} {s['maximum']:>12.3f} "
                f"{s['average']:>12.3f} {s['stddev']:>10.3f}"
            )

        for s in stats_list:
            vc = s.get("value_counts")
            if vc:
                total = s["count"] or 1
                print(f"\n  {s['name']} dagilimi:")
                for k, cnt in vc.items():
                    pct = (cnt / total) * 100.0
                    label = ""
                    if s["name"] == "Classification":
                        try:
                            cls_name = ASPRS_CLASS_NAMES.get(int(float(k)), "")
                            if cls_name:
                                label = f" ({cls_name})"
                        except ValueError:
                            pass
                    print(f"    [{k:>3}]{label:<28} : {cnt:>12,} ({pct:5.2f}%)")

    print("=" * 72)


def save_analysis_report(
    report_path: Path,
    config_path: Path,
    mode: str,
    input_files: Sequence[str],
    input_points: int,
    writer_results: Dict[str, int],
    stats_groups: Sequence[StatsGroupAccumulator],
    elapsed: float,
    tile_stats: Optional[Dict[str, int]] = None,
    postprocess_stats: Optional[Dict[str, int]] = None,
) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {
        "config_file": str(config_path),
        "mode": mode,
        "input_files": list(input_files),
        "input_points": input_points,
        "outputs": writer_results,
        "elapsed_seconds": round(elapsed, 3),
        "statistics": [g.to_dict() for g in stats_groups],
    }
    if tile_stats is not None:
        payload["tiling_summary"] = tile_stats
    if postprocess_stats is not None and any(postprocess_stats.values()):
        payload["postprocess_summary"] = postprocess_stats

    with report_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"Analiz raporu kaydedildi: {report_path}")


def run_direct_mode(
    pdal_exe: str,
    env: Dict[str, str],
    stages: List[Dict[str, Any]],
    analysis: Dict[str, Any],
    input_is_las: bool,
    use_stream: bool,
    temp_root: Path,
) -> Tuple[List[StatsGroupAccumulator], Dict[str, int]]:
    direct_stages, stats_labels = prepare_direct_stages(
        stages, analysis, input_is_las=input_is_las
    )
    meta_file = temp_root / "direct_metadata.json"

    cli_args = ["pipeline", "--stdin", "--metadata", str(meta_file)]
    if use_stream:
        cli_args.append("--stream")

    run_pdal_cmd(
        pdal_exe,
        cli_args,
        env=env,
        stdin_text=json.dumps({"pipeline": direct_stages}),
    )

    accumulators = [StatsGroupAccumulator(lbl) for lbl in stats_labels]
    if meta_file.exists():
        meta_json = json.loads(meta_file.read_text(encoding="utf-8"))
        extracted = extract_stats_list_from_metadata(meta_json)
        for acc, item in zip(accumulators, extracted):
            acc.merge_metadata(item)

    writer_results: Dict[str, int] = {}
    for stage in direct_stages:
        if stage["type"].startswith("writers.") and "filename" in stage:
            out_p = Path(stage["filename"])
            hdr = read_las_header(out_p) if out_p.exists() else None
            if hdr is not None:
                writer_results[str(out_p)] = hdr.point_count
            elif accumulators:
                first_dims = accumulators[-1].to_dict().get("statistic", [])
                writer_results[str(out_p)] = first_dims[0]["count"] if first_dims else 0
            else:
                writer_results[str(out_p)] = 0

    return accumulators, writer_results


def run_tiled_mode(
    pdal_exe: str,
    env: Dict[str, str],
    stages: List[Dict[str, Any]],
    tiling: Dict[str, Any],
    analysis: Dict[str, Any],
    gap_fill: Dict[str, Any],
    road_cleanup: Dict[str, Any],
    temp_root: Path,
) -> Tuple[List[StatsGroupAccumulator], Dict[str, int], Dict[str, int], Dict[str, int]]:
    tile_size = float(tiling["tile_size"])
    buffer = float(tiling.get("buffer", 0.0))
    max_points_per_tile = int(tiling.get("max_points_per_tile", 2_000_000))
    min_tile_size = float(tiling.get("min_tile_size", 5.0))
    max_tiles_per_pass = max(16, int(tiling.get("max_tiles_per_pass", 150)))
    merge_batch_size = max(10, int(tiling.get("merge_batch_size", 150)))
    max_workers = max(1, int(tiling.get("max_workers", 1)))
    tile_ext = "laz" if tiling.get("tile_compression", False) else "las"
    on_tile_error = str(tiling.get("on_tile_error", "fail")).lower()
    keep_temp = bool(tiling.get("keep_temp", False))

    if tile_size <= 0:
        raise ValueError("tiling.tile_size sıfırdan büyük olmalıdır.")
    if buffer < 0:
        raise ValueError("tiling.buffer negatif olamaz.")

    working_stages = copy.deepcopy(stages)
    reader_indices = [
        i for i, s in enumerate(working_stages) if s["type"].startswith("readers.")
    ]

    if len(reader_indices) > 1:
        print(
            f"Coklu girdi ({len(reader_indices)} dosya) akis modunda birlestiriliyor..."
        )
        combined_input = temp_root / "combined_input.las"
        first_is_las = all(
            working_stages[i]["type"] in {"readers.las", "readers.copc"}
            for i in reader_indices
        )
        merge_writer: Dict[str, Any] = {
            "type": "writers.las",
            "filename": str(combined_input),
            "compression": False,
            "minor_version": 4,
            "extra_dims": "all",
        }
        if first_is_las:
            merge_writer["forward"] = "all"
        combine_pipe = [working_stages[i] for i in reader_indices] + [
            {"type": "filters.merge"},
            merge_writer,
        ]
        run_pdal_cmd(
            pdal_exe,
            ["pipeline", "--stdin", "--stream"],
            env=env,
            stdin_text=json.dumps({"pipeline": combine_pipe}),
        )
        first_reader = {"type": "readers.las", "filename": str(combined_input)}
        new_stages: List[Dict[str, Any]] = [first_reader]
        dropped_initial_merge = False
        for i, s in enumerate(working_stages):
            if i in reader_indices:
                continue
            if not dropped_initial_merge and s["type"] == "filters.merge":
                dropped_initial_merge = True
                continue
            new_stages.append(s)
        working_stages = new_stages
        reader_stage = first_reader
    else:
        reader_stage = working_stages[reader_indices[0]]

    input_file = Path(reader_stage["filename"])
    summary = inspect_input_summary(pdal_exe, env, input_file)
    bounds = summary.get("bounds")
    input_is_las = bool(summary.get("is_las"))
    coord_changed = has_coord_transform(working_stages)
    use_road_cleanup = bool(road_cleanup.get("enabled", False)) and not coord_changed
    use_gap_fill = bool(gap_fill.get("enabled", False)) and not coord_changed
    use_postprocess = use_road_cleanup or use_gap_fill
    reader_cli_args = build_tile_cli_reader_args(reader_stage)

    if (gap_fill.get("enabled", False) or road_cleanup.get("enabled", False)) and coord_changed:
        print(
            "  [UYARI] Koordinat donusumu aktif oldugu icin road_cleanup / gap_fill atlandi."
        )

    writer_indices = [
        i for i, s in enumerate(working_stages) if s["type"].startswith("writers.")
    ]
    primary_writer_idx = writer_indices[0] if writer_indices else None
    road_only_out_path = (
        Path(str(road_cleanup["road_only_output"]))
        if (use_postprocess and road_cleanup.get("road_only_output") and primary_writer_idx is not None)
        else None
    )

    if bounds:
        origin_x = float(math.floor(bounds["minx"]))
        origin_y = float(math.floor(bounds["miny"]))
        max_ix = int(math.floor((bounds["maxx"] - origin_x) / tile_size))
        max_iy = int(math.floor((bounds["maxy"] - origin_y) / tile_size))
        nx = max(1, max_ix + 1)
        ny = max(1, max_iy + 1)
        est_cells = nx * ny
    else:
        origin_x = 0.0
        origin_y = 0.0
        max_ix = None
        max_iy = None
        est_cells = 1

    raw_tile_dir = temp_root / "tiles"
    sub_tile_dir = temp_root / "subtiles"
    results_dir = temp_root / "results"
    meta_dir = temp_root / "meta"
    batch_dir = temp_root / "merge_batches"
    for d in (raw_tile_dir, sub_tile_dir, results_dir, meta_dir, batch_dir):
        d.mkdir(parents=True, exist_ok=True)

    need_crop_fine = buffer >= tile_size / 2.0
    coarse_factor = 1
    if est_cells > max_tiles_per_pass or need_crop_fine:
        min_factor_for_cells = (
            max(2, math.ceil(math.sqrt(est_cells / max_tiles_per_pass)))
            if est_cells > max_tiles_per_pass
            else 1
        )
        min_factor_for_buf = (
            max(2, math.floor((2.0 * buffer) / tile_size) + 1)
            if need_crop_fine
            else 1
        )
        coarse_factor = max(min_factor_for_cells, min_factor_for_buf)
        coarse_len = tile_size * coarse_factor
        print(
            f"Iki asamali hiyerarsik tiling baslatiliyor "
            f"(~{est_cells} hucre, kaba={coarse_len:g}, ince={tile_size:g}, buffer={buffer:g})..."
        )
        coarse_dir = temp_root / "coarse_tiles"
        raw_coarse = run_pdal_tile_pass(
            pdal_exe=pdal_exe,
            env=env,
            input_file=input_file,
            out_dir=coarse_dir,
            tile_length=coarse_len,
            buffer=buffer,
            origin_x=origin_x,
            origin_y=origin_y,
            tile_ext=tile_ext,
            input_is_las=input_is_las,
            extra_reader_args=reader_cli_args,
        )
        max_cx = int(math.floor((bounds["maxx"] - origin_x) / coarse_len)) if bounds else None
        max_cy = int(math.floor((bounds["maxy"] - origin_y) / coarse_len)) if bounds else None
        coarse_tiles: List[Tuple[int, int, Path]] = []
        for cx, cy, cp in raw_coarse:
            if max_cx is not None and (cx < 0 or cx > max_cx or cy < 0 or cy > max_cy):
                if not keep_temp:
                    cp.unlink(missing_ok=True)
                continue
            coarse_tiles.append((cx, cy, cp))
        direct_tiles: List[Tuple[int, int, Path]] = []
        print(f"Kaba tiling tamamlandi: {len(coarse_tiles)} aktif kaba bolge.")
    else:
        print(
            f"Nokta bulutu tile'lara ayriliyor "
            f"(tile_size={tile_size:g}, buffer={buffer:g}, format=.{tile_ext})..."
        )
        raw_direct = run_pdal_tile_pass(
            pdal_exe=pdal_exe,
            env=env,
            input_file=input_file,
            out_dir=raw_tile_dir,
            tile_length=tile_size,
            buffer=buffer,
            origin_x=origin_x,
            origin_y=origin_y,
            tile_ext=tile_ext,
            input_is_las=input_is_las,
            extra_reader_args=reader_cli_args,
        )
        direct_tiles = []
        for ix, iy, fp in raw_direct:
            if max_ix is not None and (ix < 0 or ix > max_ix or iy < 0 or iy > max_iy):
                if not keep_temp:
                    fp.unlink(missing_ok=True)
                continue
            direct_tiles.append((ix, iy, fp))
        coarse_tiles = []
        print(f"Tiling tamamlandi: {len(direct_tiles)} aktif tile olusturuldu.")

    stats_accumulators: Optional[List[StatsGroupAccumulator]] = None
    writer_tile_outputs: Dict[int, List[Path]] = {w_idx: [] for w_idx in writer_indices}
    road_only_tile_outputs: List[Path] = []
    tile_counters = {
        "processed": 0,
        "subdivided": 0,
        "oom_retries": 0,
        "skipped": 0,
    }
    postprocess_counters = {
        "outliers_3d_removed": 0,
        "multipath_removed": 0,
        "vehicles_removed": 0,
        "rgb_reflections_cleaned": 0,
        "gap_points_added": 0,
    }
    lock = threading.Lock()
    t_proc_start = time.time()

    def build_fine_specs_from_tuples(
        tuples: Sequence[Tuple[int, int, Path]],
    ) -> List[TileSpec]:
        specs: List[TileSpec] = []
        for ix, iy, tpath in tuples:
            specs.append(
                TileSpec(
                    path=tpath,
                    xmin=origin_x + ix * tile_size,
                    xmax=origin_x + (ix + 1) * tile_size,
                    ymin=origin_y + iy * tile_size,
                    ymax=origin_y + (iy + 1) * tile_size,
                    edge_length=tile_size,
                    tile_id=f"{ix}_{iy}",
                    depth=0,
                )
            )
        return specs

    def tile_has_no_core_points(spec: TileSpec, hdr: Optional[LasHeaderInfo]) -> bool:
        if hdr is None:
            return False
        if hdr.point_count == 0:
            return True
        return (
            hdr.maxx < spec.xmin
            or hdr.minx >= spec.xmax
            or hdr.maxy < spec.ymin
            or hdr.miny >= spec.ymax
        )

    def expand_dense_tiles(initial_specs: Sequence[TileSpec]) -> List[TileSpec]:
        ready: List[TileSpec] = []
        queue: deque[TileSpec] = deque(initial_specs)
        while queue:
            spec = queue.popleft()
            hdr = read_las_header(spec.path)
            if tile_has_no_core_points(spec, hdr):
                if not keep_temp:
                    spec.path.unlink(missing_ok=True)
                continue
            pts = hdr.point_count if hdr is not None else 0
            if (
                max_points_per_tile > 0
                and pts > max_points_per_tile
                and spec.edge_length > min_tile_size
            ):
                tile_counters["subdivided"] += 1
                print(
                    f"  [BOLME] tile {spec.tile_id} ({pts:,} nokta > limit {max_points_per_tile:,}) "
                    f"-> {spec.edge_length / 2.0:g} boyutunda alt tile'lara bolunuyor..."
                )
                children = subdivide_tile(
                    pdal_exe=pdal_exe,
                    env=env,
                    tile=spec,
                    buffer=buffer,
                    tile_ext=tile_ext,
                    sub_root=sub_tile_dir,
                    keep_temp=keep_temp,
                )
                for child in children:
                    queue.append(child)
            else:
                ready.append(spec)
        return ready

    def process_single_tile_with_oom_fallback(
        spec: TileSpec,
    ) -> Tuple[
        Dict[int, List[Path]],
        List[Path],
        List[Tuple[List[str], List[Dict[str, Any]]]],
        int,
        Dict[str, int],
    ]:
        local_outputs: Dict[int, List[Path]] = {w_idx: [] for w_idx in writer_indices}
        local_road_outputs: List[Path] = []
        local_stats_batches: List[Tuple[List[str], List[Dict[str, Any]]]] = []
        local_pp_totals: Dict[str, int] = {k: 0 for k in postprocess_counters}
        processed_count = 0

        pending: deque[TileSpec] = deque([spec])
        while pending:
            cur = pending.popleft()
            hdr = read_las_header(cur.path)
            if tile_has_no_core_points(cur, hdr):
                if not keep_temp:
                    cur.path.unlink(missing_ok=True)
                continue
            pts = hdr.point_count if hdr is not None else 0

            tile_out_map = {
                w_idx: results_dir / f"w{w_pos}" / f"tile_{cur.tile_id}.las"
                for w_pos, w_idx in enumerate(writer_indices)
            }
            tile_road_path = (
                results_dir / "road_only" / f"tile_{cur.tile_id}.las"
                if road_only_out_path is not None
                else None
            )
            tile_meta_path = meta_dir / f"meta_{cur.tile_id}.json"

            tile_pipe, labels = build_per_tile_pipeline(
                template_stages=working_stages,
                tile=cur,
                buffer=buffer,
                coord_changed=coord_changed,
                input_is_las=input_is_las,
                writer_output_paths=tile_out_map,
                analysis=analysis,
                strip_buffer=not use_postprocess,
                skip_auto_stats=use_postprocess,
            )

            cli_args = ["pipeline", "--stdin"]
            if labels:
                cli_args.extend(["--metadata", str(tile_meta_path)])
            if coord_changed:
                cli_args.append("--nostream")

            try:
                run_pdal_cmd(
                    pdal_exe,
                    cli_args,
                    env=env,
                    stdin_text=json.dumps({"pipeline": tile_pipe}),
                )

                cur_stats_labels: List[str] = []
                cur_stats_items: List[Dict[str, Any]] = []
                if labels and tile_meta_path.exists():
                    meta_json = json.loads(tile_meta_path.read_text(encoding="utf-8"))
                    cur_stats_labels.extend(labels)
                    cur_stats_items.extend(extract_stats_list_from_metadata(meta_json))

                cur_pp_stats: Dict[str, int] = {k: 0 for k in postprocess_counters}
                for w_idx, out_p in tile_out_map.items():
                    if not out_p.exists():
                        continue
                    if use_postprocess:
                        r_path = tile_road_path if (w_idx == primary_writer_idx) else None
                        pp_s, post_meta = postprocess_tile(
                            tile_path=out_p,
                            tile=cur,
                            road_cfg=road_cleanup if use_road_cleanup else {"enabled": False},
                            gap_cfg=gap_fill if use_gap_fill else {"enabled": False},
                            analysis=analysis if (w_idx == primary_writer_idx and not labels) else {"enabled": False},
                            strip_buffer=(buffer > 0),
                            origin_x=origin_x,
                            origin_y=origin_y,
                            road_only_tile_path=r_path,
                        )
                        if w_idx == primary_writer_idx:
                            for k, v in pp_s.items():
                                cur_pp_stats[k] = cur_pp_stats.get(k, 0) + int(v)
                            if post_meta is not None:
                                cur_stats_labels.append("analysis.stats")
                                cur_stats_items.append(post_meta)
            except (PdalExecutionError, MemoryError) as exc:
                for p in tile_out_map.values():
                    p.unlink(missing_ok=True)
                if tile_road_path is not None:
                    tile_road_path.unlink(missing_ok=True)
                tile_meta_path.unlink(missing_ok=True)

                is_oom = isinstance(exc, MemoryError) or (
                    isinstance(exc, PdalExecutionError) and exc.is_oom
                )
                if is_oom and cur.edge_length > min_tile_size:
                    with lock:
                        tile_counters["oom_retries"] += 1
                    print(
                        f"  [OOM KURTARMA] tile {cur.tile_id} ({pts:,} nokta) bellek sinirina takildi; "
                        f"{cur.edge_length / 2.0:g} alt tile'lara bolunup yeniden deneniyor..."
                    )
                    children = subdivide_tile(
                        pdal_exe=pdal_exe,
                        env=env,
                        tile=cur,
                        buffer=buffer,
                        tile_ext=tile_ext,
                        sub_root=sub_tile_dir,
                        keep_temp=keep_temp,
                    )
                    for child in children:
                        pending.append(child)
                    continue

                if on_tile_error == "skip":
                    with lock:
                        tile_counters["skipped"] += 1
                    print(
                        f"  [UYARI] tile {cur.tile_id} islenemedi ve atlandi: {exc}"
                    )
                    if not keep_temp:
                        cur.path.unlink(missing_ok=True)
                    continue

                raise RuntimeError(
                    f"Tile {cur.tile_id} (X:[{cur.xmin:.2f},{cur.xmax:.2f}], "
                    f"Y:[{cur.ymin:.2f},{cur.ymax:.2f}], {pts:,} nokta) islenirken hata: {exc}"
                ) from exc

            if tile_meta_path.exists() and not keep_temp:
                tile_meta_path.unlink(missing_ok=True)

            if cur_stats_labels:
                local_stats_batches.append((cur_stats_labels, cur_stats_items))
            for k, v in cur_pp_stats.items():
                local_pp_totals[k] += v

            for w_idx, out_p in tile_out_map.items():
                if out_p.exists():
                    local_outputs[w_idx].append(out_p)
            if tile_road_path is not None and tile_road_path.exists():
                local_road_outputs.append(tile_road_path)

            if not keep_temp:
                cur.path.unlink(missing_ok=True)

            processed_count += 1

        return (
            local_outputs,
            local_road_outputs,
            local_stats_batches,
            processed_count,
            local_pp_totals,
        )

    def run_tile_batch(specs: List[TileSpec], batch_label: str = "") -> None:
        nonlocal stats_accumulators
        if not specs:
            return
        total = len(specs)
        done = 0

        def record_result(
            spec: TileSpec,
            t0: float,
            local_outputs: Dict[int, List[Path]],
            local_road_outputs: List[Path],
            local_stats_batches: List[Tuple[List[str], List[Dict[str, Any]]]],
            processed_count: int,
            local_pp_totals: Dict[str, int],
        ) -> None:
            nonlocal done, stats_accumulators
            with lock:
                done += 1
                tile_counters["processed"] += processed_count
                for w_idx, paths in local_outputs.items():
                    writer_tile_outputs[w_idx].extend(paths)
                if local_road_outputs:
                    road_only_tile_outputs.extend(local_road_outputs)
                for k, v in local_pp_totals.items():
                    postprocess_counters[k] += v
                for labels, extracted in local_stats_batches:
                    if stats_accumulators is None:
                        stats_accumulators = [
                            StatsGroupAccumulator(lbl) for lbl in labels
                        ]
                    for acc, item in zip(stats_accumulators, extracted):
                        acc.merge_metadata(item)
                elapsed = time.time() - t_proc_start
                dt = time.time() - t0
                prefix = f"[{batch_label} {done}/{total}]" if batch_label else f"[{done}/{total}]"
                eta = (
                    format_duration((elapsed / done) * (total - done))
                    if not batch_label and done > 0
                    else ""
                )
                eta_str = f" | kalan ~{eta}" if eta else ""
                print(
                    f"  {prefix} tile {spec.tile_id} tamamlandi ({dt:.1f}s){eta_str}",
                    flush=True,
                )

        if max_workers == 1:
            for spec in specs:
                t0 = time.time()
                res = process_single_tile_with_oom_fallback(spec)
                record_result(spec, t0, *res)
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_map = {}
                for spec in specs:
                    t0 = time.time()
                    fut = executor.submit(process_single_tile_with_oom_fallback, spec)
                    future_map[fut] = (spec, t0)
                for fut in as_completed(future_map):
                    spec, t0 = future_map[fut]
                    res = fut.result()
                    record_result(spec, t0, *res)

    if coarse_factor > 1:
        total_coarse = len(coarse_tiles)
        for c_pos, (cx, cy, c_path) in enumerate(coarse_tiles, start=1):
            fine_dir = raw_tile_dir / f"coarse_{cx}_{cy}"
            fine_dir.mkdir(parents=True, exist_ok=True)
            ix_min, ix_max = cx * coarse_factor, (cx + 1) * coarse_factor
            iy_min, iy_max = cy * coarse_factor, (cy + 1) * coarse_factor
            valid_fine: List[Tuple[int, int, Path]] = []

            if need_crop_fine:
                for ix in range(ix_min, ix_max):
                    for iy in range(iy_min, iy_max):
                        if max_ix is not None and (ix < 0 or ix > max_ix or iy < 0 or iy > max_iy):
                            continue
                        fxmin = origin_x + ix * tile_size
                        fxmax = origin_x + (ix + 1) * tile_size
                        fymin = origin_y + iy * tile_size
                        fymax = origin_y + (iy + 1) * tile_size
                        fp = fine_dir / f"tile_{ix}_{iy}.{tile_ext}"
                        bounds_str = (
                            f"([{fxmin - buffer:.10f}, {fxmax + buffer:.10f}], "
                            f"[{fymin - buffer:.10f}, {fymax + buffer:.10f}])"
                        )
                        crop_pipe = [
                            {"type": "readers.las", "filename": str(c_path)},
                            {"type": "filters.crop", "bounds": bounds_str},
                            {
                                "type": "writers.las",
                                "filename": str(fp),
                                "compression": tile_ext == "laz",
                                "forward": "all",
                                "extra_dims": "all",
                            },
                        ]
                        run_pdal_cmd(
                            pdal_exe,
                            ["pipeline", "--stdin", "--stream"],
                            env=env,
                            stdin_text=json.dumps({"pipeline": crop_pipe}),
                        )
                        hdr = read_las_header(fp)
                        if hdr is not None and hdr.point_count == 0:
                            fp.unlink(missing_ok=True)
                            continue
                        valid_fine.append((ix, iy, fp))
            else:
                fine_tuples = run_pdal_tile_pass(
                    pdal_exe=pdal_exe,
                    env=env,
                    input_file=c_path,
                    out_dir=fine_dir,
                    tile_length=tile_size,
                    buffer=buffer,
                    origin_x=origin_x,
                    origin_y=origin_y,
                    tile_ext=tile_ext,
                    input_is_las=True,
                )
                for ix, iy, fp in fine_tuples:
                    if (
                        ix_min <= ix < ix_max
                        and iy_min <= iy < iy_max
                        and (max_ix is None or (0 <= ix <= max_ix and 0 <= iy <= max_iy))
                    ):
                        valid_fine.append((ix, iy, fp))
                    else:
                        fp.unlink(missing_ok=True)

            if not keep_temp:
                c_path.unlink(missing_ok=True)

            ready_specs = expand_dense_tiles(build_fine_specs_from_tuples(valid_fine))
            run_tile_batch(
                ready_specs, batch_label=f"bolge {c_pos}/{total_coarse}"
            )
    else:
        ready_specs = expand_dense_tiles(build_fine_specs_from_tuples(direct_tiles))
        if not ready_specs:
            raise RuntimeError("Islenecek tile dosyasi olusturulamadi.")
        print(f"Islenecek toplam tile sayisi: {len(ready_specs)} (workers={max_workers})")
        run_tile_batch(ready_specs)

    writer_results: Dict[str, int] = {}
    for w_pos, w_idx in enumerate(writer_indices):
        target_writer = working_stages[w_idx]
        out_name = target_writer.get("filename", f"writer_{w_pos}")
        tile_list = writer_tile_outputs[w_idx]
        print(
            f"Birlestiriliyor ({len(tile_list)} tile -> {Path(out_name).name}, akis modu)..."
        )
        merged_pts = streaming_merge_tiles(
            pdal_exe=pdal_exe,
            env=env,
            tile_files=tile_list,
            target_writer=target_writer,
            batch_size=merge_batch_size,
            batch_dir=batch_dir / f"w{w_pos}",
            coord_changed=coord_changed,
            input_is_las=input_is_las,
            keep_temp=keep_temp,
        )
        writer_results[str(out_name)] = merged_pts

    if road_only_out_path is not None and road_only_tile_outputs:
        road_writer: Dict[str, Any] = {
            "type": "writers.las",
            "filename": str(road_only_out_path),
            "compression": road_only_out_path.suffix.lower() == ".laz",
        }
        print(
            f"Temiz yol yuzeyi birlestiriliyor ({len(road_only_tile_outputs)} tile -> {road_only_out_path.name}, akis modu)..."
        )
        road_pts = streaming_merge_tiles(
            pdal_exe=pdal_exe,
            env=env,
            tile_files=road_only_tile_outputs,
            target_writer=road_writer,
            batch_size=merge_batch_size,
            batch_dir=batch_dir / "road_only",
            coord_changed=coord_changed,
            input_is_las=input_is_las,
            keep_temp=keep_temp,
        )
        writer_results[str(road_only_out_path)] = road_pts

    return stats_accumulators or [], writer_results, tile_counters, postprocess_counters


def main(config_override: Optional[Path] = None) -> None:
    t_start = time.time()
    ensure_conda_dll_dirs()
    config_path = (
        config_override.resolve()
        if config_override is not None
        else (
            Path(sys.argv[1]).resolve()
            if len(sys.argv) > 1
            else CONFIG_FILE.resolve()
        )
    )
    if not config_path.is_file():
        raise FileNotFoundError(f"Konfigurasyon dosyasi bulunamadi: {config_path}")

    stages, tiling, analysis, gap_fill, road_cleanup = load_and_normalize_config(
        config_path
    )
    pdal_exe = find_pdal_executable()
    env = build_pdal_env(pdal_exe)

    readers = [s for s in stages if s["type"].startswith("readers.")]
    input_files: List[str] = []
    total_input_points = 0
    all_inputs_las = True
    for r in readers:
        if "filename" not in r:
            continue
        p = Path(r["filename"])
        if not p.exists():
            raise FileNotFoundError(f"Girdi dosyasi bulunamadi: {p}")
        input_files.append(str(p))
        info = inspect_input_summary(pdal_exe, env, p)
        total_input_points += int(info.get("num_points", 0))
        all_inputs_las = all_inputs_las and bool(info.get("is_las"))

    print(f"Konfigurasyon : {config_path}")
    print(f"PDAL          : {pdal_exe}")
    print(f"Girdi         : {', '.join(input_files)} ({total_input_points:,} nokta)")

    tiling_enabled = tiling.get("enabled", True)
    auto_stream = bool(tiling.get("auto_stream", True))
    gap_fill_enabled = bool(gap_fill.get("enabled", False))
    road_cleanup_enabled = bool(road_cleanup.get("enabled", False))
    postprocess_enabled = gap_fill_enabled or road_cleanup_enabled
    o1_streamable = is_strictly_o1_streamable(stages) and check_pdal_streamable(
        pdal_exe, env, stages
    )

    custom_temp = tiling.get("temp_dir")
    keep_temp = bool(tiling.get("keep_temp", False))
    base_temp_parent: Optional[Path] = None
    if custom_temp:
        base_temp_parent = resolve_path(str(custom_temp), config_path.parent)
        base_temp_parent.mkdir(parents=True, exist_ok=True)

    temp_dir_obj = None
    if keep_temp:
        temp_root = Path(
            tempfile.mkdtemp(
                prefix="pdal_run_",
                dir=str(base_temp_parent) if base_temp_parent else None,
            )
        )
        print(f"Gecici dizin (korunacak): {temp_root}")
    else:
        temp_dir_obj = tempfile.TemporaryDirectory(
            prefix="pdal_run_",
            dir=str(base_temp_parent) if base_temp_parent else None,
        )
        temp_root = Path(temp_dir_obj.name)

    try:
        tile_stats: Optional[Dict[str, int]] = None
        postprocess_stats: Optional[Dict[str, int]] = None

        if not tiling_enabled:
            if postprocess_enabled:
                print(
                    "  [UYARI] tiling.enabled=false iken road_cleanup / gap_fill adimlari calismaz."
                )
            can_stream = check_pdal_streamable(pdal_exe, env, stages)
            mode = "direct-stream" if can_stream else "direct-standard"
            print(f"Calisma modu: {mode} (tiling kapali)")
            stats_groups, writer_results = run_direct_mode(
                pdal_exe=pdal_exe,
                env=env,
                stages=stages,
                analysis=analysis,
                input_is_las=all_inputs_las,
                use_stream=can_stream,
                temp_root=temp_root,
            )
        elif auto_stream and o1_streamable and not postprocess_enabled:
            mode = "auto-stream (O(1) RAM)"
            print(
                "Calisma modu: auto-stream (tum stage'ler sabit bellek akisini destekliyor; "
                "tiling gerekmeden isleniyor)"
            )
            stats_groups, writer_results = run_direct_mode(
                pdal_exe=pdal_exe,
                env=env,
                stages=stages,
                analysis=analysis,
                input_is_las=all_inputs_las,
                use_stream=True,
                temp_root=temp_root,
            )
        else:
            extras = []
            if road_cleanup_enabled:
                extras.append("road_cleanup")
            if gap_fill_enabled:
                extras.append("gap_fill")
            mode = "tiled-streaming+" + "+".join(extras) if extras else "tiled-streaming"
            stats_groups, writer_results, tile_stats, postprocess_stats = run_tiled_mode(
                pdal_exe=pdal_exe,
                env=env,
                stages=stages,
                tiling=tiling,
                analysis=analysis,
                gap_fill=gap_fill,
                road_cleanup=road_cleanup,
                temp_root=temp_root,
            )

        elapsed = time.time() - t_start
        print_analysis_summary(
            stats_groups=stats_groups,
            mode=mode,
            input_points=total_input_points,
            writer_results=writer_results,
            elapsed=elapsed,
            tile_stats=tile_stats,
            postprocess_stats=postprocess_stats,
        )

        report_file = analysis.get("report_file")
        if analysis.get("enabled", False) and report_file:
            report_path = resolve_path(str(report_file), config_path.parent)
            save_analysis_report(
                report_path=report_path,
                config_path=config_path,
                mode=mode,
                input_files=input_files,
                input_points=total_input_points,
                writer_results=writer_results,
                stats_groups=stats_groups,
                elapsed=elapsed,
                tile_stats=tile_stats,
                postprocess_stats=postprocess_stats,
            )
    finally:
        if temp_dir_obj is not None:
            temp_dir_obj.cleanup()


if __name__ == "__main__":
    main()
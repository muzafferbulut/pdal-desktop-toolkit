"""Memory-safe, JSON-driven PDAL pipeline runner for large point clouds.

All processing stages, metrics/filters, tiling limits, and analysis options
are configured solely in ``pipeline.json`` (or a JSON path passed via CLI).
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
# Note: Filters like filters.voxeldownsize or writers.gdal are streamable in PDAL,
# but hold spatial hash tables / raster grids in RAM and can still OOM on huge files
# unless managed carefully, so they are intentionally excluded from auto_stream.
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

    # Check typical conda Library/share or POSIX share layouts next to pdal binary.
    share_candidates = [
        pdal_path.parent.parent / "share",            # <env>/Library/share or <env>/share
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
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    """Load pipeline.json and normalize stages, tiling config, and analysis config."""
    with config_path.open("r", encoding="utf-8") as f:
        raw = json.load(f)

    if isinstance(raw, list):
        raw_stages = raw
        raw_tiling: Dict[str, Any] = {}
        raw_analysis: Dict[str, Any] = {}
    elif isinstance(raw, dict):
        if "pipeline" not in raw or not isinstance(raw["pipeline"], list):
            raise ValueError(
                "pipeline.json içinde geçerli bir 'pipeline' listesi bulunmalıdır."
            )
        raw_stages = raw["pipeline"]
        raw_tiling = raw.get("tiling") or {}
        raw_analysis = raw.get("analysis") or {}
    else:
        raise ValueError("pipeline.json bir JSON nesnesi veya listesi olmalıdır.")

    tiling = copy.deepcopy(DEFAULT_TILING)
    tiling.update(raw_tiling)

    analysis = copy.deepcopy(DEFAULT_ANALYSIS)
    analysis.update(raw_analysis)

    base_dir = config_path.parent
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

        # Optional stage toggle: `"enabled": false` cleanly skips the stage.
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

        # Remap any inputs that pointed to a disabled stage's tag.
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

    return stages, tiling, analysis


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
        # Fallback to strict allowlist if python-pdal is unavailable.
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

    # PDAL requires count/enumerate dims to be included if dimensions is explicitly restricted.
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

    # Preserve input header precision/CRS on LAS writers when safe and not overridden.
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
        # Insert right before the last writer (or at the end if no writers).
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

    # PDAL's `pdal tile` requires buffer < length / 2.
    # When buffer >= sub_len / 2, extract each buffered quadrant via streaming filters.crop.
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
            # Discard buffer-fringe ghost tiles outside the parent tile's [0..1]x[0..1] core.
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
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Build the PDAL pipeline JSON for a single tile with exact buffer stripping."""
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

        # Replace primary reader with tile reader.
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

        # Ensure stats only aggregate core points without removing buffer from downstream stages.
        if stype == "filters.stats":
            if buffer > 0:
                stage["where"] = combine_where(stage.get("where"), core_expr)
                stage["where_merge"] = "true"
            stats_labels.append(stage.get("tag") or f"filters.stats[{user_stats_count}]")
            user_stats_count += 1
            tile_stages.append(stage)
            continue

        # Replace each writer with a temporary uncompressed LAS writer for this tile.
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
                # Standard mode auto-scale/offset preserves maximum precision for any CRS (incl. EPSG:4326).
                for axis in ("x", "y", "z"):
                    temp_writer[f"scale_{axis}"] = stage.get(f"scale_{axis}", "auto")
                    temp_writer[f"offset_{axis}"] = stage.get(f"offset_{axis}", "auto")

            user_where = stage.get("where")
            if buffer > 0:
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

    # Inject automatic analysis stats stage if enabled and user did not include filters.stats.
    if analysis.get("enabled", False) and user_stats_count == 0:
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

    # Ensure max(|coord - offset| / scale) fits comfortably inside signed 32-bit int (~2.14e9).
    def safe_scale(span: float, candidate: float) -> float:
        min_safe = (span / 2.0) / 1_500_000_000.0 if span > 0 else 1e-4
        base = candidate if math.isfinite(candidate) and candidate > 0 else 1e-4
        scale = max(base, min_safe)
        # Round up to a clean decimal power if bumped for overflow safety.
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

    # Detect user-created extra dimensions (excluding internal core tag).
    user_extra_dims = get_schema_extra_dims(pdal_exe, env, non_empty[0])

    # Batched intermediate streaming merges if there are many tile files.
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

    # Final merge into the user's configured writer stage.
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

        # Preserve user extra dimensions without leaking INTERNAL_CORE_DIM.
        if user_extra_dims:
            if "extra_dims" not in final_writer or final_writer["extra_dims"] == "all":
                final_writer["extra_dims"] = ",".join(user_extra_dims)
            if "minor_version" not in final_writer:
                final_writer["minor_version"] = 4
        elif final_writer.get("extra_dims") == "all":
            # Avoid accidentally forwarding internal tile tag if no user extra dims exist.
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
    temp_root: Path,
) -> Tuple[List[StatsGroupAccumulator], Dict[str, int], Dict[str, int]]:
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

    # If multiple readers exist, stream-merge them first into one combined temp LAS.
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
        # Keep only a single placeholder reader and drop leading filters.merge if present.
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
    reader_cli_args = build_tile_cli_reader_args(reader_stage)

    writer_indices = [
        i for i, s in enumerate(working_stages) if s["type"].startswith("writers.")
    ]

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

    # Hierarchical coarse->fine tiling when the grid has too many cells for one pass
    # OR when buffer >= tile_size / 2 (which PDAL's `pdal tile` rejects directly).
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

    # Prepare stats accumulators and per-writer result file tracking.
    stats_accumulators: Optional[List[StatsGroupAccumulator]] = None
    writer_tile_outputs: Dict[int, List[Path]] = {w_idx: [] for w_idx in writer_indices}
    tile_counters = {
        "processed": 0,
        "subdivided": 0,
        "oom_retries": 0,
        "skipped": 0,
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
        """Recursively split any tile exceeding max_points_per_tile before running filters."""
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
    ) -> Tuple[Dict[int, List[Path]], List[Tuple[List[str], List[Dict[str, Any]]]], int]:
        """Process one tile; if it hits an OOM error, automatically subdivide and retry."""
        local_outputs: Dict[int, List[Path]] = {w_idx: [] for w_idx in writer_indices}
        local_stats_batches: List[Tuple[List[str], List[Dict[str, Any]]]] = []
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
            tile_meta_path = meta_dir / f"meta_{cur.tile_id}.json"

            tile_pipe, labels = build_per_tile_pipeline(
                template_stages=working_stages,
                tile=cur,
                buffer=buffer,
                coord_changed=coord_changed,
                input_is_las=input_is_las,
                writer_output_paths=tile_out_map,
                analysis=analysis,
            )

            cli_args = ["pipeline", "--stdin"]
            if labels:
                cli_args.extend(["--metadata", str(tile_meta_path)])
            if coord_changed:
                # Standard mode ensures accurate auto-scale/offset on reprojected tiles.
                cli_args.append("--nostream")

            try:
                run_pdal_cmd(
                    pdal_exe,
                    cli_args,
                    env=env,
                    stdin_text=json.dumps({"pipeline": tile_pipe}),
                )
            except PdalExecutionError as exc:
                # Clean up partial outputs from failed attempt.
                for p in tile_out_map.values():
                    p.unlink(missing_ok=True)
                tile_meta_path.unlink(missing_ok=True)

                if exc.is_oom and cur.edge_length > min_tile_size:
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

            # Collect stats metadata immediately and delete temp metadata file.
            if labels and tile_meta_path.exists():
                meta_json = json.loads(tile_meta_path.read_text(encoding="utf-8"))
                extracted = extract_stats_list_from_metadata(meta_json)
                local_stats_batches.append((labels, extracted))
                if not keep_temp:
                    tile_meta_path.unlink(missing_ok=True)

            for w_idx, out_p in tile_out_map.items():
                if out_p.exists():
                    local_outputs[w_idx].append(out_p)

            if not keep_temp:
                cur.path.unlink(missing_ok=True)

            processed_count += 1

        return local_outputs, local_stats_batches, processed_count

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
            local_stats_batches: List[Tuple[List[str], List[Dict[str, Any]]]],
            processed_count: int,
        ) -> None:
            nonlocal done, stats_accumulators
            with lock:
                done += 1
                tile_counters["processed"] += processed_count
                for w_idx, paths in local_outputs.items():
                    writer_tile_outputs[w_idx].extend(paths)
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
                # Filter out buffer-fringe ghost fine tiles belonging to neighboring coarse cells.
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

    # Stream-merge each writer's processed tile outputs into its final target file.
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

    return stats_accumulators or [], writer_results, tile_counters


def main(config_override: Optional[Path] = None) -> None:
    t_start = time.time()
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

    stages, tiling, analysis = load_and_normalize_config(config_path)
    pdal_exe = find_pdal_executable()
    env = build_pdal_env(pdal_exe)

    # Validate input files exist and inspect input summary.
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
            tempfile.mkdtemp(prefix="pdal_run_", dir=str(base_temp_parent) if base_temp_parent else None)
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

        if not tiling_enabled:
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
        elif auto_stream and o1_streamable:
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
            mode = "tiled-streaming"
            stats_groups, writer_results, tile_stats = run_tiled_mode(
                pdal_exe=pdal_exe,
                env=env,
                stages=stages,
                tiling=tiling,
                analysis=analysis,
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
            )
    finally:
        if temp_dir_obj is not None:
            temp_dir_obj.cleanup()


if __name__ == "__main__":
    main()

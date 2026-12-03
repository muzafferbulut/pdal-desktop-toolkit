"""Memory-safe PDAL pipeline executor with O(1) streaming and adaptive spatial tiling.

For pipelines composed solely of O(1) streamable PDAL stages, execution runs directly via
``pdal.Pipeline.execute_streaming()``. For pipelines containing non-streamable stages
(such as ``filters.smrf``, ``filters.elm``, ``filters.outlier``, ``filters.pmf``,
``filters.hag_*``, ``filters.normal``) on large point clouds, the input is automatically
partitioned into buffered spatial tiles with adaptive quadtree subdivision, processed
in bounded RAM, and recombined via O(1) streaming merge or exact Chan statistics merging.
"""

from __future__ import annotations

import copy
import json
import math
import os
import struct
import tempfile
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pdal

from core.logger import get_logger
from core.pdal_utils import parse_pdal_metadata
from core.task_manager import CancellationToken

_log = get_logger("processing.tiled_executor")

INTERNAL_CORE_DIM = "PdalTileCoreFlag"

# Stages guaranteed to run in O(1) constant RAM under PDAL streaming mode.
STRICT_O1_STREAMABLE_STAGES = frozenset(
    {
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
        "writers.gdal",
        "writers.las",
        "writers.null",
        "writers.text",
    }
)

COORD_TRANSFORM_STAGES = frozenset(
    {
        "filters.reprojection",
        "filters.transformation",
        "filters.projpipeline",
    }
)

OOM_ERROR_MARKERS = (
    "bad_alloc",
    "bad array new length",
    "out of memory",
    "not enough memory",
    "memoryerror",
    "cannot allocate memory",
    "failed to allocate",
)


@dataclass(frozen=True)
class TilingConfig:
    """Configuration for adaptive spatial tiling and streaming execution."""

    enabled: bool = True
    tile_size: float = 50.0
    buffer: float = 10.0
    max_points_per_tile: int = 2_000_000
    min_tile_size: float = 5.0
    max_initial_tiles: int = 256
    merge_batch_size: int = 100
    stream_chunk_size: int = 100_000
    max_subdivision_depth: int = 8


@dataclass(frozen=True)
class LasHeaderInfo:
    """O(1) binary LAS/LAZ 1.0-1.4 header metadata."""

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


@dataclass
class _TileSpec:
    xmin: float
    xmax: float
    ymin: float
    ymax: float
    is_min_x: bool
    is_max_x: bool
    is_min_y: bool
    is_max_y: bool
    tile_id: str
    depth: int = 0
    source_override: Optional[Path] = None

    @property
    def edge_length(self) -> float:
        return max(self.xmax - self.xmin, self.ymax - self.ymin)


@dataclass
class TiledExecutionResult:
    """Structured result returned by ``TiledPipelineExecutor``."""

    status: bool
    mode: str = "direct"  # "streaming" | "direct" | "tiled" | "cancelled"
    count: int = 0
    tiles_processed: int = 0
    output_path: Optional[str] = None
    stats_data: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    cancelled: bool = False


def read_las_header(path: Path | str) -> Optional[LasHeaderInfo]:
    """Read LAS/LAZ 1.0-1.4 header directly in O(1) without loading point records."""
    try:
        p = Path(path)
        with p.open("rb") as f:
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
            minx=float(minx),
            maxx=float(maxx),
            miny=float(miny),
            maxy=float(maxy),
            minz=float(minz),
            maxz=float(maxz),
            scale_x=float(scale_x),
            scale_y=float(scale_y),
            scale_z=float(scale_z),
            offset_x=float(off_x),
            offset_y=float(off_y),
            offset_z=float(off_z),
            version_major=int(ver_major),
            version_minor=int(ver_minor),
        )
    except (OSError, struct.error):
        return None


def _normalize_numeric_label(raw: str) -> str:
    raw = raw.strip()
    try:
        val = float(raw)
        if val.is_integer():
            return str(int(val))
        return f"{val:g}"
    except ValueError:
        return raw


def _numeric_sort_key(label: str) -> Tuple[int, float, str]:
    try:
        return (0, float(label), label)
    except ValueError:
        return (1, 0.0, label)


class DimensionStatsAccumulator:
    """Exact streaming/parallel dimension statistics merger (Chan's algorithm)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.count: int = 0
        self.minimum: float = math.inf
        self.maximum: float = -math.inf
        self.mean: float = 0.0
        self.m2: float = 0.0
        self.value_counts: Dict[str, int] = {}
        self.unique_values: set[Any] = set()
        self.has_counts: bool = False
        self.has_values: bool = False

    def merge(self, stat: Dict[str, Any]) -> None:
        n_b = int(stat.get("count", 0) or 0)
        if n_b <= 0:
            return

        min_b = float(stat["minimum"])
        max_b = float(stat["maximum"])
        mean_b = float(stat["average"])
        var_b = float(stat.get("variance", 0.0) or 0.0)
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
                    key = _normalize_numeric_label(val_str)
                    self.value_counts[key] = self.value_counts.get(key, 0) + int(
                        float(cnt_str)
                    )

        if "values" in stat and isinstance(stat["values"], list):
            self.has_values = True
            for val in stat["values"]:
                self.unique_values.add(val)

    def to_dict(self) -> Dict[str, Any]:
        variance = (self.m2 / (self.count - 1)) if self.count > 1 else 0.0
        stddev = math.sqrt(max(0.0, variance))
        out: Dict[str, Any] = {
            "name": self.name,
            "count": self.count,
            "minimum": self.minimum if self.count > 0 else 0.0,
            "maximum": self.maximum if self.count > 0 else 0.0,
            "average": self.mean if self.count > 0 else 0.0,
            "stddev": stddev if self.count > 0 else 0.0,
            "variance": variance if self.count > 0 else 0.0,
        }
        if self.has_counts:
            sorted_keys = sorted(self.value_counts.keys(), key=_numeric_sort_key)
            out["counts"] = [f"{k}/{self.value_counts[k]}" for k in sorted_keys]
        if self.has_values:
            out["values"] = sorted(self.unique_values)
        return out


class StatsGroupAccumulator:
    """Merges PDAL ``filters.stats`` metadata across arbitrarily many spatial tiles."""

    def __init__(self) -> None:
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
            stats_meta.get("bbox", {}).get("native", {}).get("bbox")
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
            "statistic": [acc.to_dict() for acc in self.dims.values()],
        }
        if self.bbox is not None:
            result["bbox"] = {"native": {"bbox": self.bbox}}
        return result


def flatten_stages(pipeline_config: Sequence[Any]) -> List[Dict[str, Any]]:
    """Flatten nested stage lists into a clean list of stage dicts."""
    result: List[Dict[str, Any]] = []
    for item in pipeline_config:
        if isinstance(item, dict):
            result.append(copy.deepcopy(item))
        elif isinstance(item, list):
            for sub in item:
                if isinstance(sub, dict):
                    result.append(copy.deepcopy(sub))
    return result


def is_pipeline_o1_streamable(stages: Sequence[Dict[str, Any]]) -> bool:
    """Return True if every stage in ``stages`` is guaranteed O(1) streamable."""
    if not stages:
        return False
    for stage in stages:
        stage_type = str(stage.get("type", "")).lower()
        if stage_type not in STRICT_O1_STREAMABLE_STAGES:
            return False
    return True


def _is_oom_error(exc: Exception) -> bool:
    if isinstance(exc, MemoryError):
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in OOM_ERROR_MARKERS)


def _split_pipeline_sections(
    stages: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split a linear pipeline into (reader_stages, processing_stages, writer_stages)."""
    reader_stages: List[Dict[str, Any]] = []
    idx = 0
    while idx < len(stages):
        st_type = str(stages[idx].get("type", "")).lower()
        if st_type.startswith("readers."):
            reader_stages.append(stages[idx])
            idx += 1
        elif st_type == "filters.merge" and reader_stages and idx == len(reader_stages):
            reader_stages.append(stages[idx])
            idx += 1
            break
        else:
            break

    writer_stages: List[Dict[str, Any]] = []
    end = len(stages)
    while end > idx:
        st_type = str(stages[end - 1].get("type", "")).lower()
        if st_type.startswith("writers."):
            writer_stages.insert(0, stages[end - 1])
            end -= 1
        else:
            break

    processing_stages = stages[idx:end]
    return reader_stages, processing_stages, writer_stages


def _inspect_local_readers(
    reader_stages: Sequence[Dict[str, Any]],
) -> Optional[Tuple[int, Tuple[float, float, float, float]]]:
    """Inspect LAS/LAZ readers in O(1) to return (total_points, (minx, maxx, miny, maxy))."""
    file_readers = [
        s
        for s in reader_stages
        if str(s.get("type", "")).lower() in {"readers.las", "readers.copc"}
        and s.get("filename")
    ]
    if not file_readers:
        return None
    # Do not tile if any non-LAS/COPC reader is present (e.g. readers.pgpointcloud).
    for s in reader_stages:
        st = str(s.get("type", "")).lower()
        if st.startswith("readers.") and st not in {"readers.las", "readers.copc"}:
            return None

    total_points = 0
    minx = math.inf
    maxx = -math.inf
    miny = math.inf
    maxy = -math.inf

    for stage in file_readers:
        hdr = read_las_header(str(stage["filename"]))
        if hdr is None or hdr.maxx < hdr.minx or hdr.maxy < hdr.miny:
            return None
        total_points += hdr.point_count
        minx = min(minx, hdr.minx)
        maxx = max(maxx, hdr.maxx)
        miny = min(miny, hdr.miny)
        maxy = max(maxy, hdr.maxy)

    if not all(math.isfinite(v) for v in (minx, maxx, miny, maxy)):
        return None
    return total_points, (minx, maxx, miny, maxy)


def _strip_stage_tags(stages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for st in stages:
        copy_st = copy.deepcopy(st)
        copy_st.pop("tag", None)
        copy_st.pop("inputs", None)
        cleaned.append(copy_st)
    return cleaned


class TiledPipelineExecutor:
    """Executes PDAL pipelines safely across small and arbitrarily large point clouds."""

    def __init__(self, config: Optional[TilingConfig] = None) -> None:
        self.config = config or TilingConfig()

    def _check_cancelled(self, cancel_token: Optional[CancellationToken]) -> bool:
        return cancel_token is not None and cancel_token.is_cancelled

    def _emit_progress(
        self, progress_cb: Optional[Callable[[int], None]], value: int
    ) -> None:
        if progress_cb is not None:
            try:
                progress_cb(value)
            except Exception:
                pass

    def _emit_status(
        self, status_cb: Optional[Callable[[str], None]], message: str
    ) -> None:
        if status_cb is not None:
            try:
                status_cb(message)
            except Exception:
                pass

    def _build_initial_tiles(
        self, bounds: Tuple[float, float, float, float]
    ) -> List[_TileSpec]:
        minx, maxx, miny, maxy = bounds
        span_x = max(maxx - minx, 1e-6)
        span_y = max(maxy - miny, 1e-6)

        tile_size = max(self.config.tile_size, self.config.min_tile_size)
        nx = max(1, math.ceil(span_x / tile_size))
        ny = max(1, math.ceil(span_y / tile_size))

        # Scale up initial tile size if raw grid would exceed max_initial_tiles.
        if nx * ny > self.config.max_initial_tiles:
            area = span_x * span_y
            tile_size = max(
                tile_size,
                math.sqrt(area / float(self.config.max_initial_tiles)),
            )
            nx = max(1, math.ceil(span_x / tile_size))
            ny = max(1, math.ceil(span_y / tile_size))

        dx = span_x / nx
        dy = span_y / ny

        tiles: List[_TileSpec] = []
        for ix in range(nx):
            tx0 = minx + ix * dx
            tx1 = maxx if ix == nx - 1 else minx + (ix + 1) * dx
            for iy in range(ny):
                ty0 = miny + iy * dy
                ty1 = maxy if iy == ny - 1 else miny + (iy + 1) * dy
                tiles.append(
                    _TileSpec(
                        xmin=tx0,
                        xmax=tx1,
                        ymin=ty0,
                        ymax=ty1,
                        is_min_x=(ix == 0),
                        is_max_x=(ix == nx - 1),
                        is_min_y=(iy == 0),
                        is_max_y=(iy == ny - 1),
                        tile_id=f"t_{ix}_{iy}",
                        depth=0,
                    )
                )
        return tiles

    @staticmethod
    def _subdivide_tile(
        tile: _TileSpec, parent_raw_file: Optional[Path]
    ) -> List[_TileSpec]:
        mx = 0.5 * (tile.xmin + tile.xmax)
        my = 0.5 * (tile.ymin + tile.ymax)
        d = tile.depth + 1
        return [
            _TileSpec(
                tile.xmin, mx, tile.ymin, my, tile.is_min_x, False, tile.is_min_y, False, f"{tile.tile_id}_0", d, parent_raw_file
            ),
            _TileSpec(
                mx, tile.xmax, tile.ymin, my, False, tile.is_max_x, tile.is_min_y, False, f"{tile.tile_id}_1", d, parent_raw_file
            ),
            _TileSpec(
                tile.xmin, mx, my, tile.ymax, tile.is_min_x, False, False, tile.is_max_y, f"{tile.tile_id}_2", d, parent_raw_file
            ),
            _TileSpec(
                mx, tile.xmax, my, tile.ymax, False, tile.is_max_x, False, tile.is_max_y, f"{tile.tile_id}_3", d, parent_raw_file
            ),
        ]

    @staticmethod
    def _core_expression(tile: _TileSpec) -> Optional[str]:
        """Exact half-open partition expression; omits outer dataset edges to avoid float clipping."""
        clauses: List[str] = []
        if not tile.is_min_x:
            clauses.append(f"X >= {tile.xmin!r}")
        if not tile.is_max_x:
            clauses.append(f"X < {tile.xmax!r}")
        if not tile.is_min_y:
            clauses.append(f"Y >= {tile.ymin!r}")
        if not tile.is_max_y:
            clauses.append(f"Y < {tile.ymax!r}")
        return " && ".join(clauses) if clauses else None

    def _extract_buffered_tile(
        self,
        tile: _TileSpec,
        reader_stages: Sequence[Dict[str, Any]],
        raw_tile_path: Path,
    ) -> int:
        buf = max(0.0, self.config.buffer)
        bx0 = tile.xmin - buf
        bx1 = tile.xmax + buf
        by0 = tile.ymin - buf
        by1 = tile.ymax + buf
        bounds_str = f"([{bx0!r},{bx1!r}],[{by0!r},{by1!r}])"

        if tile.source_override is not None:
            stages: List[Dict[str, Any]] = [
                {"type": "readers.las", "filename": str(tile.source_override)}
            ]
        else:
            stages = _strip_stage_tags(reader_stages)

        stages.append({"type": "filters.crop", "bounds": bounds_str})
        stages.append(
            {
                "type": "writers.las",
                "filename": str(raw_tile_path),
                "compression": False,
                "forward": "all",
                "extra_dims": "all",
            }
        )

        pipeline = pdal.Pipeline(json.dumps(stages))
        if pipeline.streamable:
            return int(pipeline.execute_streaming(chunk_size=self.config.stream_chunk_size))
        return int(pipeline.execute())

    def _build_tile_processing_stages(
        self,
        raw_tile_path: Path,
        processing_stages: Sequence[Dict[str, Any]],
        tile: _TileSpec,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Build per-tile processing stages with exact half-open core extraction."""
        clean_proc = _strip_stage_tags(processing_stages)
        has_coord_transform = any(
            str(s.get("type", "")).lower() in COORD_TRANSFORM_STAGES
            for s in clean_proc
        )
        core_expr = self._core_expression(tile)

        stages: List[Dict[str, Any]] = [
            {"type": "readers.las", "filename": str(raw_tile_path)}
        ]

        if core_expr is None:
            stages.extend(clean_proc)
            return stages, has_coord_transform

        if has_coord_transform:
            stages.append(
                {"type": "filters.ferry", "dimensions": f"=>{INTERNAL_CORE_DIM}"}
            )
            stages.append(
                {"type": "filters.assign", "value": f"{INTERNAL_CORE_DIM} = 0"}
            )
            stages.append(
                {
                    "type": "filters.assign",
                    "value": f"{INTERNAL_CORE_DIM} = 1 WHERE {core_expr}",
                }
            )
            stages.extend(clean_proc)
            stages.append(
                {
                    "type": "filters.expression",
                    "expression": f"{INTERNAL_CORE_DIM} == 1",
                }
            )
        else:
            stages.extend(clean_proc)
            stages.append(
                {"type": "filters.expression", "expression": core_expr}
            )

        return stages, has_coord_transform

    def _streaming_merge_las_tiles(
        self,
        tile_files: List[Path],
        dest_path: Path,
        work_dir: Path,
        cancel_token: Optional[CancellationToken] = None,
    ) -> int:
        """Merge arbitrarily many tile LAS files into ``dest_path`` in O(1) RAM."""
        if not tile_files:
            raise RuntimeError("Pipeline produced no output points across all tiles.")

        batch_size = max(2, self.config.merge_batch_size)
        current_files = list(tile_files)
        round_idx = 0

        while len(current_files) > batch_size:
            next_files: List[Path] = []
            for start in range(0, len(current_files), batch_size):
                if self._check_cancelled(cancel_token):
                    raise InterruptedError("Operation cancelled.")
                group = current_files[start : start + batch_size]
                inter_path = work_dir / f"merge_r{round_idx}_{start}.las"
                stages: List[Dict[str, Any]] = [
                    {"type": "readers.las", "filename": str(p)} for p in group
                ]
                stages.append({"type": "filters.merge"})
                stages.append(
                    {
                        "type": "writers.las",
                        "filename": str(inter_path),
                        "compression": False,
                        "extra_dims": "all",
                    }
                )
                pipe = pdal.Pipeline(json.dumps(stages))
                pipe.execute_streaming(chunk_size=self.config.stream_chunk_size)
                next_files.append(inter_path)
                for p in group:
                    try:
                        p.unlink()
                    except OSError:
                        pass
            current_files = next_files
            round_idx += 1

        if self._check_cancelled(cancel_token):
            raise InterruptedError("Operation cancelled.")

        final_stages: List[Dict[str, Any]] = [
            {"type": "readers.las", "filename": str(p)} for p in current_files
        ]
        if len(current_files) > 1:
            final_stages.append({"type": "filters.merge"})
        final_stages.append(
            {
                "type": "writers.las",
                "filename": str(dest_path),
                "compression": dest_path.suffix.lower() == ".laz",
                "extra_dims": "all",
            }
        )
        pipe = pdal.Pipeline(json.dumps(final_stages))
        return int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))

    def _run_tiled_processing(
        self,
        reader_stages: List[Dict[str, Any]],
        processing_stages: List[Dict[str, Any]],
        bounds: Tuple[float, float, float, float],
        work_dir: Path,
        on_tile_ready: Callable[[_TileSpec, List[Dict[str, Any]], Path], int],
        cancel_token: Optional[CancellationToken] = None,
        progress_cb: Optional[Callable[[int], None]] = None,
        status_cb: Optional[Callable[[str], None]] = None,
    ) -> Tuple[int, int]:
        """Adaptively extract buffered tiles and invoke ``on_tile_ready`` on each bounded tile."""
        initial_tiles = self._build_initial_tiles(bounds)
        queue: deque[_TileSpec] = deque(initial_tiles)
        total_estimated = len(initial_tiles)
        completed_units = 0
        tiles_processed = 0
        total_out_points = 0
        parent_refcounts: Dict[Path, int] = {}

        self._emit_status(
            status_cb,
            f"Large dataset detected: processing in adaptive spatial tiles ({len(initial_tiles)} initial tiles)...",
        )

        while queue:
            if self._check_cancelled(cancel_token):
                raise InterruptedError("Operation cancelled.")

            tile = queue.popleft()
            raw_tile_path = work_dir / f"raw_{tile.tile_id}.las"
            subdivided = False

            try:
                raw_count = self._extract_buffered_tile(tile, reader_stages, raw_tile_path)

                if raw_count == 0:
                    completed_units += 1
                    self._emit_progress(
                        progress_cb,
                        min(85, 5 + int((completed_units / max(1, total_estimated)) * 80)),
                    )
                    continue

                can_subdivide = (
                    tile.edge_length > self.config.min_tile_size
                    and tile.depth < self.config.max_subdivision_depth
                )
                if raw_count > self.config.max_points_per_tile and can_subdivide:
                    children = self._subdivide_tile(tile, raw_tile_path)
                    parent_refcounts[raw_tile_path] = len(children)
                    for child in reversed(children):
                        queue.appendleft(child)
                    total_estimated += len(children) - 1
                    subdivided = True
                    continue

                tile_stages, _ = self._build_tile_processing_stages(
                    raw_tile_path, processing_stages, tile
                )

                try:
                    out_count = on_tile_ready(tile, tile_stages, work_dir)
                except Exception as exc:
                    if _is_oom_error(exc) and can_subdivide:
                        _log.warning(
                            "OOM on tile %s (%d pts); subdividing into 4 child tiles.",
                            tile.tile_id,
                            raw_count,
                        )
                        children = self._subdivide_tile(tile, raw_tile_path)
                        parent_refcounts[raw_tile_path] = len(children)
                        for child in reversed(children):
                            queue.appendleft(child)
                        total_estimated += len(children) - 1
                        subdivided = True
                        continue
                    raise

                total_out_points += out_count
                tiles_processed += 1
                completed_units += 1
                pct = min(85, 5 + int((completed_units / max(1, total_estimated)) * 80))
                self._emit_progress(progress_cb, pct)
            finally:
                if not subdivided and raw_tile_path.exists():
                    try:
                        raw_tile_path.unlink()
                    except OSError:
                        pass
                if tile.source_override is not None and tile.source_override in parent_refcounts:
                    parent_refcounts[tile.source_override] -= 1
                    if parent_refcounts[tile.source_override] <= 0:
                        parent_refcounts.pop(tile.source_override, None)
                        try:
                            tile.source_override.unlink()
                        except OSError:
                            pass

        return total_out_points, tiles_processed

    def execute_to_file(
        self,
        pipeline_config: Sequence[Any],
        output_path: str | Path,
        cancel_token: Optional[CancellationToken] = None,
        progress_cb: Optional[Callable[[int], None]] = None,
        status_cb: Optional[Callable[[str], None]] = None,
    ) -> TiledExecutionResult:
        """Export a PDAL pipeline to LAS/LAZ atomically using streaming or adaptive tiling."""
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        suffix = dest.suffix or ".las"
        tmp_out: Optional[Path] = None

        try:
            if self._check_cancelled(cancel_token):
                return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)

            stages = flatten_stages(pipeline_config)
            reader_stages, proc_stages, _ = _split_pipeline_sections(stages)

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{dest.stem}_", suffix=suffix, dir=dest.parent
            )
            os.close(fd)
            tmp_out = Path(tmp_name)

            writer_stage: Dict[str, Any] = {
                "type": "writers.las",
                "filename": str(tmp_out),
                "extra_dims": "all",
                "compression": suffix.lower() == ".laz",
            }
            full_stages = reader_stages + proc_stages + [writer_stage]

            # 1. Fast path: O(1) streaming when all stages support constant-RAM streaming.
            if is_pipeline_o1_streamable(full_stages):
                self._emit_progress(progress_cb, -1)
                self._emit_status(status_cb, "Exporting via O(1) constant-memory streaming...")
                pipe = pdal.Pipeline(json.dumps(full_stages))
                if pipe.streamable:
                    count = int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))
                    if self._check_cancelled(cancel_token):
                        return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)
                    os.replace(tmp_out, dest)
                    tmp_out = None
                    self._emit_progress(progress_cb, 100)
                    return TiledExecutionResult(
                        status=True, mode="streaming", count=count, output_path=str(dest)
                    )

            # 2. Adaptive tiled path for large datasets with non-streamable stages.
            inspection = _inspect_local_readers(reader_stages)
            should_tile = (
                self.config.enabled
                and inspection is not None
                and inspection[0] > self.config.max_points_per_tile
            )

            if should_tile and inspection is not None:
                _, bounds = inspection
                processed_tiles: List[Path] = []
                with tempfile.TemporaryDirectory(prefix="pdal_tiles_") as td:
                    work_dir = Path(td)

                    def _process_export_tile(
                        tile: _TileSpec, tile_stages: List[Dict[str, Any]], wdir: Path
                    ) -> int:
                        out_tile = wdir / f"out_{tile.tile_id}.las"
                        run_stages = list(tile_stages) + [
                            {
                                "type": "writers.las",
                                "filename": str(out_tile),
                                "compression": False,
                                "extra_dims": "all",
                            }
                        ]
                        pipe = pdal.Pipeline(json.dumps(run_stages))
                        cnt = int(pipe.execute())
                        if cnt > 0 and out_tile.exists():
                            processed_tiles.append(out_tile)
                        elif out_tile.exists():
                            out_tile.unlink()
                        return cnt

                    _, tiles_done = self._run_tiled_processing(
                        reader_stages=reader_stages,
                        processing_stages=proc_stages,
                        bounds=bounds,
                        work_dir=work_dir,
                        on_tile_ready=_process_export_tile,
                        cancel_token=cancel_token,
                        progress_cb=progress_cb,
                        status_cb=status_cb,
                    )

                    self._emit_progress(progress_cb, 90)
                    self._emit_status(
                        status_cb,
                        f"Merging {len(processed_tiles)} processed tiles via O(1) streaming...",
                    )
                    final_count = self._streaming_merge_las_tiles(
                        processed_tiles, tmp_out, work_dir, cancel_token=cancel_token
                    )

                os.replace(tmp_out, dest)
                tmp_out = None
                self._emit_progress(progress_cb, 100)
                return TiledExecutionResult(
                    status=True,
                    mode="tiled",
                    count=final_count,
                    tiles_processed=tiles_done,
                    output_path=str(dest),
                )

            # 3. Direct path for small datasets (<= max_points_per_tile) or non-file readers.
            self._emit_progress(progress_cb, -1)
            pipe = pdal.Pipeline(json.dumps(full_stages))
            if pipe.streamable:
                count = int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))
                mode = "streaming"
            else:
                count = int(pipe.execute())
                mode = "direct"

            if self._check_cancelled(cancel_token):
                return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)

            os.replace(tmp_out, dest)
            tmp_out = None
            self._emit_progress(progress_cb, 100)
            return TiledExecutionResult(
                status=True, mode=mode, count=count, output_path=str(dest)
            )

        except InterruptedError:
            return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)
        except Exception as exc:
            _log.exception("Tiled export failed for '%s'", dest)
            return TiledExecutionResult(status=False, error=str(exc))
        finally:
            if tmp_out is not None and tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

    def execute_stats(
        self,
        pipeline_config: Sequence[Any],
        cancel_token: Optional[CancellationToken] = None,
        progress_cb: Optional[Callable[[int], None]] = None,
        status_cb: Optional[Callable[[str], None]] = None,
    ) -> TiledExecutionResult:
        """Compute exact PDAL statistics using O(1) streaming or tiled Chan aggregation."""
        try:
            if self._check_cancelled(cancel_token):
                return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)

            stages = flatten_stages(pipeline_config)
            reader_stages, proc_stages, _ = _split_pipeline_sections(stages)

            # Separate trailing filters.stats config (or create a default one with Classification counts).
            stats_stage: Dict[str, Any] = {
                "type": "filters.stats",
                "count": "Classification",
            }
            if proc_stages and str(proc_stages[-1].get("type", "")).lower() == "filters.stats":
                stats_stage = copy.deepcopy(proc_stages.pop())
                if "count" not in stats_stage:
                    stats_stage["count"] = "Classification"

            full_stages = reader_stages + proc_stages + [stats_stage]

            # 1. Fast path: O(1) streaming stats.
            if is_pipeline_o1_streamable(full_stages):
                self._emit_progress(progress_cb, -1)
                self._emit_status(status_cb, "Computing statistics via O(1) streaming...")
                pipe = pdal.Pipeline(json.dumps(full_stages))
                if pipe.streamable:
                    count = int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))
                    if self._check_cancelled(cancel_token):
                        return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)
                    meta = parse_pdal_metadata(pipe.metadata)
                    stats_data = meta.get("metadata", {}).get("filters.stats", {})
                    self._emit_progress(progress_cb, 100)
                    return TiledExecutionResult(
                        status=True, mode="streaming", count=count, stats_data=stats_data
                    )

            # 2. Adaptive tiled stats aggregation for large non-streamable pipelines.
            inspection = _inspect_local_readers(reader_stages)
            should_tile = (
                self.config.enabled
                and inspection is not None
                and inspection[0] > self.config.max_points_per_tile
            )

            if should_tile and inspection is not None:
                _, bounds = inspection
                accumulator = StatsGroupAccumulator()

                with tempfile.TemporaryDirectory(prefix="pdal_stats_tiles_") as td:
                    work_dir = Path(td)

                    def _process_stats_tile(
                        tile: _TileSpec, tile_stages: List[Dict[str, Any]], wdir: Path
                    ) -> int:
                        run_stages = list(tile_stages) + [copy.deepcopy(stats_stage)]
                        pipe = pdal.Pipeline(json.dumps(run_stages))
                        cnt = int(pipe.execute())
                        if cnt > 0:
                            meta = parse_pdal_metadata(pipe.metadata)
                            tile_stats = meta.get("metadata", {}).get("filters.stats", {})
                            accumulator.merge_metadata(tile_stats)
                        return cnt

                    total_count, tiles_done = self._run_tiled_processing(
                        reader_stages=reader_stages,
                        processing_stages=proc_stages,
                        bounds=bounds,
                        work_dir=work_dir,
                        on_tile_ready=_process_stats_tile,
                        cancel_token=cancel_token,
                        progress_cb=progress_cb,
                        status_cb=status_cb,
                    )

                self._emit_progress(progress_cb, 100)
                return TiledExecutionResult(
                    status=True,
                    mode="tiled",
                    count=total_count,
                    tiles_processed=tiles_done,
                    stats_data=accumulator.to_dict(),
                )

            # 3. Direct path for small datasets or remote DB readers.
            self._emit_progress(progress_cb, -1)
            pipe = pdal.Pipeline(json.dumps(full_stages))
            if pipe.streamable:
                count = int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))
                mode = "streaming"
            else:
                count = int(pipe.execute())
                mode = "direct"

            if self._check_cancelled(cancel_token):
                return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)

            meta = parse_pdal_metadata(pipe.metadata)
            stats_data = meta.get("metadata", {}).get("filters.stats", {})
            self._emit_progress(progress_cb, 100)
            return TiledExecutionResult(
                status=True, mode=mode, count=count, stats_data=stats_data
            )

        except InterruptedError:
            return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)
        except Exception as exc:
            _log.exception("Tiled statistics calculation failed")
            return TiledExecutionResult(status=False, error=str(exc))

    def execute_to_gdal(
        self,
        pipeline_config: Sequence[Any],
        output_path: str | Path,
        cancel_token: Optional[CancellationToken] = None,
        progress_cb: Optional[Callable[[int], None]] = None,
        status_cb: Optional[Callable[[str], None]] = None,
    ) -> TiledExecutionResult:
        """Generate a DEM/DSM GeoTIFF atomically via streaming or tiled pre-processing."""
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        suffix = dest.suffix or ".tif"
        tmp_out: Optional[Path] = None

        try:
            if self._check_cancelled(cancel_token):
                return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)

            stages = flatten_stages(pipeline_config)
            reader_stages, proc_stages, writer_stages = _split_pipeline_sections(stages)

            gdal_writer = next(
                (
                    copy.deepcopy(w)
                    for w in writer_stages
                    if str(w.get("type", "")).lower() == "writers.gdal"
                ),
                None,
            )
            if gdal_writer is None:
                raise ValueError("Pipeline must include a 'writers.gdal' stage.")

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{dest.stem}_", suffix=suffix, dir=dest.parent
            )
            os.close(fd)
            tmp_out = Path(tmp_name)
            gdal_writer["filename"] = str(tmp_out)

            full_stages = reader_stages + proc_stages + [gdal_writer]

            # 1. Fast path: O(1) streaming GDAL rasterization.
            if is_pipeline_o1_streamable(full_stages):
                self._emit_progress(progress_cb, -1)
                self._emit_status(status_cb, "Generating elevation raster via O(1) streaming...")
                pipe = pdal.Pipeline(json.dumps(full_stages))
                if pipe.streamable:
                    count = int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))
                    if self._check_cancelled(cancel_token):
                        return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)
                    os.replace(tmp_out, dest)
                    tmp_out = None
                    self._emit_progress(progress_cb, 100)
                    return TiledExecutionResult(
                        status=True, mode="streaming", count=count, output_path=str(dest)
                    )

            # 2. Tiled pre-processing followed by streaming GDAL rasterization.
            inspection = _inspect_local_readers(reader_stages)
            should_tile = (
                self.config.enabled
                and inspection is not None
                and inspection[0] > self.config.max_points_per_tile
            )

            if should_tile and inspection is not None:
                _, bounds = inspection
                processed_tiles: List[Path] = []
                with tempfile.TemporaryDirectory(prefix="pdal_gdal_tiles_") as td:
                    work_dir = Path(td)

                    def _process_gdal_tile(
                        tile: _TileSpec, tile_stages: List[Dict[str, Any]], wdir: Path
                    ) -> int:
                        out_tile = wdir / f"gdal_{tile.tile_id}.las"
                        run_stages = list(tile_stages) + [
                            {
                                "type": "writers.las",
                                "filename": str(out_tile),
                                "compression": False,
                                "extra_dims": "all",
                            }
                        ]
                        pipe = pdal.Pipeline(json.dumps(run_stages))
                        cnt = int(pipe.execute())
                        if cnt > 0 and out_tile.exists():
                            processed_tiles.append(out_tile)
                        elif out_tile.exists():
                            out_tile.unlink()
                        return cnt

                    _, tiles_done = self._run_tiled_processing(
                        reader_stages=reader_stages,
                        processing_stages=proc_stages,
                        bounds=bounds,
                        work_dir=work_dir,
                        on_tile_ready=_process_gdal_tile,
                        cancel_token=cancel_token,
                        progress_cb=progress_cb,
                        status_cb=status_cb,
                    )

                    if not processed_tiles:
                        raise RuntimeError("No points remained to generate elevation model.")

                    self._emit_progress(progress_cb, 90)
                    self._emit_status(status_cb, "Rasterizing processed tiles to GeoTIFF...")

                    # Merge tiles first if count exceeds batch_size so GDAL reads cleanly.
                    if len(processed_tiles) > self.config.merge_batch_size:
                        merged_las = work_dir / "merged_for_gdal.las"
                        self._streaming_merge_las_tiles(
                            processed_tiles, merged_las, work_dir, cancel_token=cancel_token
                        )
                        raster_inputs = [{"type": "readers.las", "filename": str(merged_las)}]
                    else:
                        raster_inputs = [
                            {"type": "readers.las", "filename": str(p)}
                            for p in processed_tiles
                        ]
                        if len(processed_tiles) > 1:
                            raster_inputs.append({"type": "filters.merge"})

                    raster_pipe = pdal.Pipeline(json.dumps(raster_inputs + [gdal_writer]))
                    if raster_pipe.streamable:
                        count = int(
                            raster_pipe.execute_streaming(
                                chunk_size=self.config.stream_chunk_size
                            )
                        )
                    else:
                        count = int(raster_pipe.execute())

                os.replace(tmp_out, dest)
                tmp_out = None
                self._emit_progress(progress_cb, 100)
                return TiledExecutionResult(
                    status=True,
                    mode="tiled",
                    count=count,
                    tiles_processed=tiles_done,
                    output_path=str(dest),
                )

            # 3. Direct path for small datasets.
            self._emit_progress(progress_cb, -1)
            pipe = pdal.Pipeline(json.dumps(full_stages))
            if pipe.streamable:
                count = int(pipe.execute_streaming(chunk_size=self.config.stream_chunk_size))
                mode = "streaming"
            else:
                count = int(pipe.execute())
                mode = "direct"

            if self._check_cancelled(cancel_token):
                return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)

            os.replace(tmp_out, dest)
            tmp_out = None
            self._emit_progress(progress_cb, 100)
            return TiledExecutionResult(
                status=True, mode=mode, count=count, output_path=str(dest)
            )

        except InterruptedError:
            return TiledExecutionResult(status=False, mode="cancelled", cancelled=True)
        except Exception as exc:
            _log.exception("Tiled GDAL generation failed for '%s'", dest)
            return TiledExecutionResult(status=False, error=str(exc))
        finally:
            if tmp_out is not None and tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

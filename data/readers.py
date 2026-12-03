"""Thread-safe LAS/LAZ/COPC reader with O(1) header probing and constant-RAM streaming decimation."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import pdal

from core.geo_utils import GeoUtils
from core.logger import get_logger
from core.pdal_utils import extract_point_cloud_dict, parse_pdal_metadata
from core.processing.tiled_executor import read_las_header
from core.render_utils import RenderUtils
from data.data_handler import IBasicReader, IDataSampler, IMetadataExtractor

_log = get_logger("data.readers")


def _reader_type_for_path(file_path: str) -> str:
    """Select readers.copc for COPC LAZ files and readers.las otherwise."""
    return "readers.copc" if str(file_path).lower().endswith(".copc.laz") else "readers.las"


class LasLazReader(IBasicReader, IMetadataExtractor, IDataSampler):
    """Thread-safe LAS/LAZ/COPC reader (per-thread state; constant-RAM streaming for large files)."""

    # Above this point count, decimate via O(1) streaming to a small temp file first so
    # multi-hundred-million-point files never load all points into a C++ PointTable.
    STREAM_DECIMATE_THRESHOLD = 2_000_000
    STREAM_CHUNK_SIZE = 100_000

    def __init__(self, stream_threshold: Optional[int] = None) -> None:
        self._local = threading.local()
        self.stream_threshold = (
            int(stream_threshold)
            if stream_threshold is not None
            else self.STREAM_DECIMATE_THRESHOLD
        )

    def _probe_metadata(self, file_path: str) -> Dict[str, Any]:
        """Read header/SRS metadata once with count=10 and cache per thread for current file."""
        cached_path = getattr(self._local, "meta_path", None)
        cached_meta = getattr(self._local, "meta_dict", None)
        if cached_path == file_path and cached_meta is not None:
            return cached_meta

        reader_type = _reader_type_for_path(file_path)
        probe_config = {
            "pipeline": [{"type": reader_type, "filename": str(file_path), "count": 10}]
        }
        pipeline = pdal.Pipeline(json.dumps(probe_config))
        pipeline.execute()
        meta_dict = parse_pdal_metadata(pipeline.metadata)
        self._local.meta_path = file_path
        self._local.meta_dict = meta_dict
        return meta_dict

    def _get_total_points(self, file_path: str) -> int:
        """Determine total point count in O(1) via LAS binary header, falling back to PDAL probe."""
        hdr = read_las_header(file_path)
        if hdr is not None and hdr.point_count > 0:
            return hdr.point_count

        meta_dict = self._probe_metadata(file_path)
        readers_meta = meta_dict.get("metadata", {})
        for key in ("readers.las", "readers.copc"):
            section = readers_meta.get(key)
            if isinstance(section, dict) and "count" in section:
                return int(section["count"])
        return 0

    def _calculate_step_and_total(self, file_path: str) -> tuple[int, int]:
        """Return ``(step, total_points)`` for interactive display decimation."""
        try:
            total_points = self._get_total_points(file_path)
            if total_points <= 0 or total_points <= RenderUtils.MAX_VISIBLE_POINTS:
                return 1, total_points
            step = max(1, math.ceil(total_points / RenderUtils.MAX_VISIBLE_POINTS))
            return step, total_points
        except Exception as exc:
            _log.warning(
                "Could not read point count for '%s' (falling back to step=10): %s",
                file_path,
                exc,
            )
            return 10, 0

    def _calculate_step(self, file_path: str) -> int:
        step, _ = self._calculate_step_and_total(file_path)
        return step

    def _read_streaming_sample(
        self, file_path: str, reader_type: str, step: int
    ) -> tuple[int, Dict[Any, Any]]:
        """Stream-decimate a very large file in O(1) RAM via a compact temp preview LAS."""
        tmp_path: Optional[Path] = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix="pdal_preview_", suffix=".las")
            os.close(fd)
            tmp_path = Path(tmp_name)

            stream_stages: list[Dict[str, Any]] = [
                {"type": reader_type, "filename": str(file_path)},
                {"type": "filters.decimation", "step": step},
                {
                    "type": "writers.las",
                    "filename": str(tmp_path),
                    "compression": False,
                },
            ]
            stream_pipe = pdal.Pipeline(json.dumps({"pipeline": stream_stages}))
            if stream_pipe.streamable:
                stream_pipe.execute_streaming(chunk_size=self.STREAM_CHUNK_SIZE)
            else:
                stream_pipe.execute()

            load_pipe = pdal.Pipeline(
                json.dumps({"pipeline": [{"type": "readers.las", "filename": str(tmp_path)}]})
            )
            count = int(load_pipe.execute())
            if not load_pipe.arrays or len(load_pipe.arrays[0]) == 0:
                return 0, {}
            return count, extract_point_cloud_dict(load_pipe.arrays[0])
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def read(self, file_path: str) -> Dict[str, Any]:
        path_obj = Path(file_path)
        if not path_obj.is_file():
            return {"status": False, "error": f"File not found: {file_path}"}

        self._local.file_path = file_path
        self._local.meta_path = None
        self._local.meta_dict = None
        self._local.sample_data = None

        reader_type = _reader_type_for_path(file_path)
        dynamic_step, total_points = self._calculate_step_and_total(file_path)
        try:
            if dynamic_step > 1 and total_points > self.stream_threshold:
                _log.info(
                    "Streaming decimation for '%s' (%d pts, step=%d)",
                    path_obj.name,
                    total_points,
                    dynamic_step,
                )
                count, sample = self._read_streaming_sample(
                    file_path, reader_type, dynamic_step
                )
                if count == 0 or not sample:
                    return {"status": False, "error": "Point cloud contains no points."}
                self._local.sample_data = sample
                return {"status": True, "count": count, "streamed": True}

            pipeline_stages: list[Dict[str, Any]] = [
                {"type": reader_type, "filename": str(file_path)}
            ]
            if dynamic_step > 1:
                pipeline_stages.append({"type": "filters.decimation", "step": dynamic_step})

            pipeline = pdal.Pipeline(json.dumps({"pipeline": pipeline_stages}))
            count = int(pipeline.execute())
            if not pipeline.arrays or len(pipeline.arrays[0]) == 0:
                return {"status": False, "error": "Point cloud contains no points."}

            # Extract NumPy arrays immediately so C++ PDAL PointTable is released.
            self._local.sample_data = extract_point_cloud_dict(pipeline.arrays[0])
            return {"status": True, "count": count, "streamed": False}
        except PermissionError as exc:
            _log.error("Permission denied reading '%s': %s", file_path, exc)
            return {"status": False, "error": f"Permission denied while reading file: {file_path}"}
        except OSError as exc:
            _log.error("I/O error reading '%s': %s", file_path, exc)
            return {"status": False, "error": f"File access error: {exc}"}
        except Exception as exc:
            _log.error("PDAL read error for '%s': %s", file_path, exc)
            return {"status": False, "error": f"PDAL error while reading file: {exc}"}

    def get_metadata(self, file_path: str) -> Dict[str, Any]:
        target_path = file_path or getattr(self._local, "file_path", None)
        if not target_path:
            return {"status": False, "error": "No file path provided for metadata extraction."}
        try:
            metadata_dict = self._probe_metadata(target_path)
            return {"status": True, "metadata": metadata_dict}
        except Exception as exc:
            _log.error("Metadata extraction failed for '%s': %s", target_path, exc)
            return {"status": False, "error": str(exc)}

    @staticmethod
    def _extract_reader_section(meta_root: Dict[str, Any]) -> Dict[str, Any]:
        for key in ("readers.las", "readers.copc"):
            section = meta_root.get(key)
            if isinstance(section, dict):
                return section
        return {}

    def get_summary_metadata(self, full_metadata: Dict[str, Any]) -> Dict[str, Any]:
        try:
            meta_root = full_metadata.get("metadata", {}).get("metadata", {})
            readers_las = self._extract_reader_section(meta_root)
            spatial_ref = readers_las.get("spatialreference", "")
            crs_result = GeoUtils.parse_crs_info(spatial_ref)
            epsg_code = crs_result.get("epsg")
            unit_name = crs_result.get("unit", "N/A")

            minx = readers_las.get("minx")
            maxx = readers_las.get("maxx")
            miny = readers_las.get("miny")
            maxy = readers_las.get("maxy")
            minz = readers_las.get("minz")
            maxz = readers_las.get("maxz")
            x_range = (
                f"[{minx:.2f} to {maxx:.2f}]"
                if minx is not None and maxx is not None
                else "N/A"
            )
            y_range = (
                f"[{miny:.2f} to {maxy:.2f}]"
                if miny is not None and maxy is not None
                else "N/A"
            )
            z_range = (
                f"[{minz:.2f} to {maxz:.2f}]"
                if minz is not None and maxz is not None
                else "N/A"
            )

            return {
                "status": True,
                "points": readers_las.get("count", "N/A"),
                "software_id": readers_las.get("software_id", "N/A"),
                "is_compressed": readers_las.get("compressed", "N/A"),
                "crs_name": readers_las.get("srs", {}).get("json", {}).get("name", "N/A"),
                "epsg": epsg_code if epsg_code else "N/A",
                "unit": unit_name,
                "x_range": x_range,
                "y_range": y_range,
                "z_range": z_range,
            }
        except Exception as exc:
            _log.error("Failed to build summary metadata: %s", exc)
            return {"status": False, "error": str(exc)}

    def get_bounds(self, file_path: str) -> Dict[str, Any]:
        target_path = file_path or getattr(self._local, "file_path", None)
        if not target_path:
            return {"status": False, "error": "No file path provided for bounds extraction."}

        meta_res = self.get_metadata(target_path)
        if not meta_res["status"]:
            return meta_res

        try:
            readers_las = self._extract_reader_section(meta_res["metadata"].get("metadata", {}))
            bounds = {
                "minx": readers_las.get("minx"),
                "miny": readers_las.get("miny"),
                "maxx": readers_las.get("maxx"),
                "maxy": readers_las.get("maxy"),
            }

            spatial_ref = readers_las.get("spatialreference")
            crs_result = GeoUtils.parse_crs_info(spatial_ref)
            source_epsg: Optional[int] = crs_result.get("epsg")

            if source_epsg:
                transformed = GeoUtils.transform_bbox(bounds, source_epsg, 4326)
                return (
                    {"status": True, **transformed}
                    if transformed.get("status")
                    else transformed
                )
            return {"status": True, **bounds}
        except Exception as exc:
            _log.error("Bounds extraction failed for '%s': %s", target_path, exc)
            return {"status": False, "error": f"Bounds error: {exc}"}

    def get_sample_data(self) -> Dict[str, Any]:
        sample = getattr(self._local, "sample_data", None)
        if sample is None:
            return {"status": False, "error": "Sample data is not initialized. Call read() first."}
        self._local.sample_data = None
        return sample

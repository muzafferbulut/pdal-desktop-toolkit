"""Background point cloud merge worker with O(1) header probing and streaming preview."""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pdal
from PyQt5.QtCore import QObject, pyqtSignal

from core.logger import get_logger
from core.pdal_utils import extract_point_cloud_dict, parse_pdal_metadata
from core.processing.tiled_executor import read_las_header
from core.render_utils import RenderUtils
from core.task_manager import CancellationToken

_log = get_logger("workers.merge")


class MergeWorker(QObject):
    # Signal payload: output_name, bounds, full_meta, summary_meta, vis_data, source_config
    finished = pyqtSignal(str, dict, dict, dict, dict, list)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    STREAM_MERGE_THRESHOLD = 2_000_000
    STREAM_CHUNK_SIZE = 100_000

    def __init__(
        self,
        file_paths: List[str],
        output_name: str = "Merged",
        cancel_token: Optional[CancellationToken] = None,
        stream_threshold: Optional[int] = None,
    ) -> None:
        super().__init__()
        self.file_paths = list(file_paths)
        self.output_name = output_name
        self._cancel_token = cancel_token or CancellationToken()
        self.stream_threshold = (
            int(stream_threshold)
            if stream_threshold is not None
            else self.STREAM_MERGE_THRESHOLD
        )

    def cancel(self) -> None:
        self._cancel_token.cancel()

    @staticmethod
    def _reader_type(file_path: str) -> str:
        return "readers.copc" if file_path.lower().endswith(".copc.laz") else "readers.las"

    @staticmethod
    def _get_file_count(file_path: str) -> int:
        """Read header point count in O(1) without loading point records."""
        hdr = read_las_header(file_path)
        if hdr is not None and hdr.point_count > 0:
            return hdr.point_count

        try:
            pipeline = pdal.Pipeline(
                json.dumps([{"type": MergeWorker._reader_type(file_path), "filename": file_path, "count": 0}])
            )
            pipeline.execute()
            meta = parse_pdal_metadata(pipeline.metadata)
            readers_map = meta.get("metadata", {})
            for key, val in readers_map.items():
                if key.startswith("readers.") and isinstance(val, dict) and "count" in val:
                    return int(val["count"])
            _log.warning("Point count not present in metadata for '%s'; defaulting to conservative cap.", file_path)
            return RenderUtils.MAX_VISIBLE_POINTS * 10
        except Exception as exc:
            _log.warning("Failed to probe point count for '%s': %s", file_path, exc)
            return RenderUtils.MAX_VISIBLE_POINTS * 10

    def _run_streaming_preview(
        self, display_config: List[Dict[str, Any]]
    ) -> tuple[int, np.ndarray, Dict[str, Any]]:
        """Stream-merge and decimate large multi-file sets in O(1) RAM via a compact temp LAS."""
        tmp_path: Optional[Path] = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix="pdal_merge_preview_", suffix=".las")
            os.close(fd)
            tmp_path = Path(tmp_name)

            stream_stages = list(display_config) + [
                {
                    "type": "writers.las",
                    "filename": str(tmp_path),
                    "compression": False,
                }
            ]
            stream_pipe = pdal.Pipeline(json.dumps(stream_stages))
            if stream_pipe.streamable:
                stream_pipe.execute_streaming(chunk_size=self.STREAM_CHUNK_SIZE)
            else:
                stream_pipe.execute()

            load_pipe = pdal.Pipeline(
                json.dumps([{"type": "readers.las", "filename": str(tmp_path)}])
            )
            count = int(load_pipe.execute())
            if not load_pipe.arrays or len(load_pipe.arrays[0]) == 0:
                raise RuntimeError("Merge produced no points.")
            return count, load_pipe.arrays[0], parse_pdal_metadata(load_pipe.metadata)
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def run(self) -> None:
        try:
            self.progress.emit(10)
            total_points = 0
            for path in self.file_paths:
                if self._cancel_token.is_cancelled:
                    self.cancelled.emit()
                    return
                total_points += self._get_file_count(path)

            step = (
                max(1, math.ceil(total_points / RenderUtils.MAX_VISIBLE_POINTS))
                if total_points > RenderUtils.MAX_VISIBLE_POINTS
                else 1
            )

            self.progress.emit(20)

            source_config: List[Dict[str, Any]] = [
                {"type": self._reader_type(p), "filename": p} for p in self.file_paths
            ]
            source_config.append({"type": "filters.merge"})

            display_config: List[Dict[str, Any]] = list(source_config)
            if step > 1:
                display_config.append({"type": "filters.decimation", "step": step})

            self.progress.emit(-1)
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            if step > 1 and total_points > self.stream_threshold:
                _log.info(
                    "Streaming merge preview for %d files (%d pts, step=%d)",
                    len(self.file_paths),
                    total_points,
                    step,
                )
                count, arrays, meta_dict = self._run_streaming_preview(display_config)
            else:
                pipeline = pdal.Pipeline(json.dumps(display_config))
                count = int(pipeline.execute())
                if not pipeline.arrays or len(pipeline.arrays[0]) == 0:
                    raise RuntimeError("Merge produced no points.")
                arrays = pipeline.arrays[0]
                meta_dict = parse_pdal_metadata(pipeline.metadata)

            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            self.progress.emit(70)
            vis_data = extract_point_cloud_dict(arrays)

            minx, maxx = float(np.min(arrays["X"])), float(np.max(arrays["X"]))
            miny, maxy = float(np.min(arrays["Y"])), float(np.max(arrays["Y"]))
            minz, maxz = float(np.min(arrays["Z"])), float(np.max(arrays["Z"]))

            bounds: Dict[str, Any] = {
                "minx": minx,
                "maxx": maxx,
                "miny": miny,
                "maxy": maxy,
                "status": True,
            }

            summary_metadata: Dict[str, Any] = {
                "points": count,
                "total_original_points": total_points,
                "is_compressed": "N/A",
                "crs_name": "Merged CRS",
                "epsg": "N/A",
                "software_id": "PDAL Merge",
                "x_range": f"[{minx:.2f} to {maxx:.2f}]",
                "y_range": f"[{miny:.2f} to {maxy:.2f}]",
                "z_range": f"[{minz:.2f} to {maxz:.2f}]",
                "unit": "N/A",
                "status": True,
            }

            full_metadata = {"metadata": meta_dict}

            self.progress.emit(100)
            self.finished.emit(
                self.output_name,
                bounds,
                full_metadata,
                summary_metadata,
                vis_data,
                source_config,
            )

        except Exception as exc:
            _log.exception("Merge operation failed")
            self.progress.emit(0)
            self.error.emit(f"Merge operation failed: {exc}")

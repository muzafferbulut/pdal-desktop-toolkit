"""Atomic JSON and memory-safe streaming/tiled LAS/LAZ file writers."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.database.credentials import strip_secrets_from_pipeline
from core.logger import get_logger
from core.paths import atomic_write_json
from core.processing.tiled_executor import TiledPipelineExecutor, TilingConfig
from data.data_handler import IDataWriter

PIPELINE_JSON_SCHEMA_VERSION = 1

_log = get_logger("data.writers")


class PipelineWriter(IDataWriter):
    """Writes PDAL pipeline JSON atomically with credential redaction."""

    def write(self, file_path: str, data: Any, **kwargs: Any) -> Dict[str, Any]:
        try:
            dest = str(file_path)
            if not dest.lower().endswith(".json"):
                dest += ".json"

            sanitized = strip_secrets_from_pipeline(data)
            atomic_write_json(dest, sanitized, indent=4)
            return {"status": True, "path": dest}
        except PermissionError as exc:
            _log.error("Permission denied writing '%s': %s", file_path, exc)
            return {"status": False, "error": f"Permission denied while writing to: {file_path}"}
        except OSError as exc:
            _log.error("I/O error writing '%s': %s", file_path, exc)
            return {"status": False, "error": f"Could not write file (disk/access error): {exc}"}
        except Exception as exc:
            _log.error("Unexpected error writing '%s': %s", file_path, exc)
            return {"status": False, "error": str(exc)}


class LasWriter(IDataWriter):
    """Exports point clouds to LAS/LAZ atomically using O(1) streaming or adaptive tiling."""

    STREAM_CHUNK_SIZE = 100_000

    def __init__(self, tiling_config: Optional[TilingConfig] = None) -> None:
        self._tiling_config = tiling_config or TilingConfig(
            stream_chunk_size=self.STREAM_CHUNK_SIZE
        )

    def write(self, file_path: str, data: Any, **kwargs: Any) -> Dict[str, Any]:
        tiling_cfg = kwargs.get("tiling_config") or self._tiling_config
        cancel_token = kwargs.get("cancel_token")
        progress_cb = kwargs.get("progress_cb")
        status_cb = kwargs.get("status_cb")

        executor = TiledPipelineExecutor(config=tiling_cfg)
        result = executor.execute_to_file(
            pipeline_config=list(data),
            output_path=file_path,
            cancel_token=cancel_token,
            progress_cb=progress_cb,
            status_cb=status_cb,
        )

        if result.cancelled:
            return {"status": False, "cancelled": True, "error": "Export cancelled."}
        if not result.status:
            return {"status": False, "error": result.error or "Export failed."}

        return {
            "status": True,
            "count": result.count,
            "path": result.output_path or str(file_path),
            "mode": result.mode,
            "tiles": result.tiles_processed,
        }


class MetadataWriter(PipelineWriter):
    """Writes metadata JSON atomically."""

    def write(self, file_path: str, data: Any, **kwargs: Any) -> Dict[str, Any]:
        return super().write(file_path, data, **kwargs)

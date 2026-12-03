"""Background DEM/DSM raster generation worker with streaming, adaptive tiling, and atomic writes."""

from __future__ import annotations

from typing import Any, List, Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.logger import get_logger
from core.processing.tiled_executor import TiledPipelineExecutor, TilingConfig
from core.task_manager import CancellationToken

_log = get_logger("workers.model")


class ModelWorker(QObject):
    finished = pyqtSignal(str, str)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        pipeline_config: List[Any],
        output_path: str,
        cancel_token: Optional[CancellationToken] = None,
        tiling_config: Optional[TilingConfig] = None,
    ) -> None:
        super().__init__()
        self.pipeline_config = pipeline_config
        self.output_path = output_path
        self._cancel_token = cancel_token or CancellationToken()
        self._tiling_config = tiling_config

    def cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            self.progress.emit(10)
            executor = TiledPipelineExecutor(config=self._tiling_config)
            result = executor.execute_to_gdal(
                pipeline_config=self.pipeline_config,
                output_path=self.output_path,
                cancel_token=self._cancel_token,
                progress_cb=self.progress.emit,
            )

            if result.cancelled or self._cancel_token.is_cancelled:
                self.progress.emit(0)
                self.cancelled.emit()
                return

            if not result.status:
                self.progress.emit(0)
                self.error.emit(result.error or "Elevation model generation failed.")
                return

            self.progress.emit(100)
            mode_note = (
                f" ({result.tiles_processed} tiles)"
                if result.mode == "tiled" and result.tiles_processed
                else f" ({result.mode})"
            )
            msg = (
                f"Elevation model generated successfully{mode_note}.\n"
                f"Processed {result.count:,} points."
            )
            self.finished.emit(msg, result.output_path or str(self.output_path))

        except Exception as exc:
            _log.exception("Elevation model generation failed for '%s'", self.output_path)
            self.progress.emit(0)
            self.error.emit(f"Elevation model generation failed: {exc}")

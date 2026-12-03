"""Background PDAL statistics worker using O(1) streaming or tiled Chan aggregation."""

from __future__ import annotations

from typing import Any, List, Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.logger import get_logger
from core.processing.tiled_executor import TiledPipelineExecutor, TilingConfig
from core.task_manager import CancellationToken

_log = get_logger("workers.stats")


class StatsWorker(QObject):
    finished = pyqtSignal(str, dict)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        file_path: str,
        pipeline_config: List[Any],
        cancel_token: Optional[CancellationToken] = None,
        tiling_config: Optional[TilingConfig] = None,
    ) -> None:
        super().__init__()
        self.file_path = file_path
        self.pipeline_config = pipeline_config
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
            result = executor.execute_stats(
                pipeline_config=self.pipeline_config,
                cancel_token=self._cancel_token,
                progress_cb=self.progress.emit,
            )

            if result.cancelled or self._cancel_token.is_cancelled:
                self.progress.emit(0)
                self.cancelled.emit()
                return

            if not result.status:
                self.progress.emit(0)
                self.error.emit(result.error or "Statistics calculation failed.")
                return

            self.progress.emit(100)
            self.finished.emit(self.file_path, result.stats_data or {})

        except Exception as exc:
            _log.exception("Statistics calculation failed for '%s'", self.file_path)
            self.progress.emit(0)
            self.error.emit(f"Statistics calculation failed: {exc}")

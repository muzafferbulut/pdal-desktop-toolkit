"""Background point cloud export worker with adaptive tiling, progress, and cancellation."""

from __future__ import annotations

import inspect
from typing import Any, List, Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.logger import get_logger
from core.processing.tiled_executor import TilingConfig
from core.task_manager import CancellationToken
from data.data_handler import IDataWriter
from data.writers import LasWriter

_log = get_logger("workers.export")


class ExportWorker(QObject):
    finished = pyqtSignal(str)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        file_path: str,
        pipeline_config: List[Any],
        writer: Optional[IDataWriter] = None,
        cancel_token: Optional[CancellationToken] = None,
        tiling_config: Optional[TilingConfig] = None,
    ) -> None:
        super().__init__()
        self.file_path = file_path
        self.pipeline_config = pipeline_config
        self.writer: IDataWriter = writer or LasWriter(tiling_config=tiling_config)
        self._cancel_token = cancel_token or CancellationToken()
        self._tiling_config = tiling_config

    def cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            self.progress.emit(-1)

            sig = inspect.signature(self.writer.write)
            accepts_kwargs = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if accepts_kwargs:
                result = self.writer.write(
                    self.file_path,
                    self.pipeline_config,
                    cancel_token=self._cancel_token,
                    progress_cb=self.progress.emit,
                    tiling_config=self._tiling_config,
                )
            else:
                result = self.writer.write(self.file_path, self.pipeline_config)

            if self._cancel_token.is_cancelled or result.get("cancelled"):
                self.progress.emit(0)
                self.cancelled.emit()
                return

            if result.get("status"):
                self.progress.emit(100)
                count = result.get("count", 0)
                mode = result.get("mode", "direct")
                tiles = result.get("tiles", 0)
                mode_note = (
                    f"\nMode: Adaptive Tiled ({tiles} tiles)"
                    if mode == "tiled" and tiles
                    else f"\nMode: {mode.capitalize()}"
                )
                msg = (
                    f"Export successful.\nFile: {self.file_path}\n"
                    f"Points Written: {count:,}{mode_note}"
                )
                self.finished.emit(msg)
            else:
                self.progress.emit(0)
                self.error.emit(str(result.get("error", "Export failed.")))

        except Exception as exc:
            _log.exception("Critical export error for '%s'", self.file_path)
            self.progress.emit(0)
            self.error.emit(f"Export failed: {exc}")

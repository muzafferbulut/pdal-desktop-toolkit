"""Background reader worker with cancellation support and clean error reporting."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.logger import Logger, get_logger
from core.task_manager import CancellationToken
from data.data_handler import IBasicReader, IDataSampler, IMetadataExtractor

_log = get_logger("workers.read")


class ReaderWorker(QObject):
    finished = pyqtSignal(str, dict, dict, dict, dict)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        file_path: str,
        basic_reader: IBasicReader,
        metadata_extractor: IMetadataExtractor,
        data_sampler: IDataSampler,
        logger: Optional[Logger] = None,
        cancel_token: Optional[CancellationToken] = None,
    ) -> None:
        super().__init__()
        self.file_path = file_path
        self.basic_reader = basic_reader
        self.metadata_extractor = metadata_extractor
        self.data_sampler = data_sampler
        self.logger = logger
        self._cancel_token = cancel_token or CancellationToken()

    def cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            self.progress.emit(-1)
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            result = self.basic_reader.read(self.file_path)
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            if not result.get("status"):
                self.progress.emit(0)
                error_message = result.get(
                    "error", "An unspecified error occurred while reading the file."
                )
                self.error.emit(f"Reader failed: {error_message}")
                return

            self.progress.emit(30)
            bounds = self.data_sampler.get_bounds(self.file_path)
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            self.progress.emit(50)
            full_metadata = self.metadata_extractor.get_metadata(self.file_path)
            self.progress.emit(70)
            summary_metadata = self.metadata_extractor.get_summary_metadata(full_metadata)
            self.progress.emit(85)
            sample_data = self.data_sampler.get_sample_data()

            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return

            self.progress.emit(100)
            self.finished.emit(
                self.file_path,
                bounds,
                full_metadata,
                summary_metadata,
                sample_data,
            )
        except Exception as exc:
            _log.exception("Unexpected error reading '%s'", self.file_path)
            self.progress.emit(0)
            self.error.emit(f"Failed to read file: {exc}")

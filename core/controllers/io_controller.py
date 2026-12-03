"""I/O controller managing atomic exports, versioned JSON configs, and preset persistence."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.controllers.data_controller import DataController
from core.database.repository import Repository
from core.database.workers import DbCallableWorker
from core.export_worker import ExportWorker
from core.logger import Logger, get_logger
from core.paths import atomic_write_json
from core.task_manager import TaskManager
from data.data_handler import IDataWriter
from data.writers import LasWriter, MetadataWriter, PipelineWriter

BATCH_CONFIG_SCHEMA_VERSION = 1

_log = get_logger("controllers.io")


class IOController(QObject):
    export_success = pyqtSignal(str)
    progress_update = pyqtSignal(int)
    status_message = pyqtSignal(str, int)
    log_message = pyqtSignal(str, str)

    def __init__(
        self,
        data_controller: DataController,
        logger: Logger,
        task_manager: Optional[TaskManager] = None,
        repository: Optional[Repository] = None,
        pipeline_writer: Optional[IDataWriter] = None,
        metadata_writer: Optional[IDataWriter] = None,
        las_writer: Optional[IDataWriter] = None,
    ) -> None:
        super().__init__()
        self.data_controller = data_controller
        self.logger = logger
        self.task_manager = task_manager or TaskManager(self)
        self.repository = repository or Repository()
        self._pipeline_writer = pipeline_writer or PipelineWriter()
        self._metadata_writer = metadata_writer or MetadataWriter()
        self._las_writer = las_writer or LasWriter()

    def export_layer(self, file_path: str, save_path: str) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            self.log_message.emit("WARNING", f"Export failed: Layer not found ({file_path}).")
            return

        if not save_path:
            self.log_message.emit("WARNING", "Export path was not selected.")
            return

        file_name = os.path.basename(file_path)
        pipeline_config = self.data_controller.resolve_pipeline_for_execution(context)

        self.log_message.emit("INFO", f"Exporting layer '{file_name}' to '{save_path}'...")
        self._start_export_worker(save_path, pipeline_config, context)

    def save_pipeline(self, file_path: str, save_path: str) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        # Always redact credentials before writing pipeline JSON to disk.
        pipeline_json = context.get_full_pipeline_json(redact_secrets=True)
        payload = {
            "schema_version": BATCH_CONFIG_SCHEMA_VERSION,
            "pipeline": pipeline_json,
        }
        result = self._pipeline_writer.write(save_path, payload)

        if result.get("status"):
            context.is_dirty = False
            self.log_message.emit("INFO", f"Pipeline configuration exported to: {save_path}")
            self.status_message.emit("Pipeline configuration saved.", 3000)
        else:
            error_msg = result.get("error")
            self.log_message.emit("ERROR", f"Pipeline save failed: {error_msg}")

    def save_metadata(self, file_path: str, save_path: str) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        file_name = os.path.basename(file_path)
        metadata_to_save = context.full_metadata if context.full_metadata else context.metadata

        if not context.full_metadata:
            self.log_message.emit(
                "WARNING",
                f"Full metadata not available for '{file_name}'. Saving summary instead.",
            )

        result = self._metadata_writer.write(save_path, metadata_to_save)

        if result.get("status"):
            self.log_message.emit("INFO", f"Metadata successfully saved: {save_path}")
            self.status_message.emit("Metadata saved successfully.", 3000)
        else:
            error_msg = result.get("error")
            self.log_message.emit("ERROR", f"Metadata save failed: {error_msg}")

    def _start_export_worker(
        self,
        save_path: str,
        pipeline_config: List[Any],
        context: Any = None,
    ) -> None:
        self.progress_update.emit(1)
        self.status_message.emit("Exporting layer...", 0)

        worker = ExportWorker(save_path, pipeline_config, writer=self._las_writer)

        def _on_done(msg: str) -> None:
            if context is not None:
                context.is_dirty = False
            self._on_export_finished(msg)

        worker.finished.connect(_on_done)
        worker.error.connect(self._on_worker_error)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.progress.connect(self.progress_update.emit)

        self.task_manager.run_worker(worker)

    def _on_export_finished(self, message: str) -> None:
        self.progress_update.emit(100)
        self.status_message.emit("Export completed.", 5000)
        self.log_message.emit("INFO", "Export operation completed successfully.")
        self.export_success.emit(message)

    def _on_worker_cancelled(self) -> None:
        self.progress_update.emit(0)
        self.status_message.emit("Export cancelled.", 3000)
        self.log_message.emit("INFO", "Export operation cancelled by user.")

    def _on_worker_error(self, error_msg: str) -> None:
        _log.error("IO worker error: %s", error_msg)
        self.progress_update.emit(0)
        self.status_message.emit("Error: Export failed.", 5000)
        self.log_message.emit("ERROR", f"IO error: {error_msg}")

    def save_batch_config(self, file_path: str, config_data: List[Dict[str, Any]]) -> bool:
        try:
            dest = str(file_path)
            if not dest.lower().endswith(".json"):
                dest += ".json"

            payload = {
                "schema_version": BATCH_CONFIG_SCHEMA_VERSION,
                "stages": config_data,
            }
            atomic_write_json(dest, payload, indent=4)

            self.log_message.emit("INFO", f"Batch configuration saved: {dest}")
            self.status_message.emit("Batch configuration saved.", 3000)
            return True
        except Exception as exc:
            _log.error("Failed to save batch config '%s': %s", file_path, exc)
            self.log_message.emit("ERROR", f"Failed to save batch configuration: {exc}")
            return False

    def load_batch_config(self, file_path: str) -> List[Dict[str, Any]]:
        try:
            with Path(file_path).open("r", encoding="utf-8") as f:
                raw = json.load(f)

            if isinstance(raw, dict) and isinstance(raw.get("stages"), list):
                stages = raw["stages"]
            elif isinstance(raw, list):
                stages = raw
            else:
                raise ValueError("Invalid batch configuration schema: expected a list of stages.")

            valid_stages = [
                item
                for item in stages
                if isinstance(item, dict) and isinstance(item.get("tool_name"), str)
            ]
            if len(valid_stages) != len(stages):
                raise ValueError("One or more batch stage entries are malformed.")

            self.log_message.emit("INFO", f"Batch configuration loaded: {file_path}")
            return valid_stages
        except Exception as exc:
            _log.error("Failed to load batch config '%s': %s", file_path, exc)
            self.log_message.emit("ERROR", f"Failed to load batch configuration: {exc}")
            return []

    def run_async_db_op(
        self,
        fn: Callable[[], Any],
        on_success: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> DbCallableWorker:
        """Execute a repository/DB call off the main UI thread via TaskManager."""
        worker = DbCallableWorker(fn)
        if on_success is not None:
            worker.finished_success.connect(on_success)
        if on_error is not None:
            worker.finished_error.connect(on_error)
        self.task_manager.track_qthread(worker)
        return worker

    def save_batch_to_db(
        self,
        name: str,
        config_data: List[Dict[str, Any]],
        description: str = "",
        on_done: Optional[Callable[[bool], None]] = None,
    ) -> None:
        def _task() -> bool:
            return self.repository.save_batch_preset(name, config_data, description)

        def _after(success: bool) -> None:
            if success:
                self.log_message.emit("INFO", f"Batch preset saved to database: '{name}'")
                self.status_message.emit("Preset saved.", 3000)
            else:
                self.log_message.emit("ERROR", "Failed to save preset to database.")
            if on_done is not None:
                on_done(success)

        self.run_async_db_op(_task, on_success=_after, on_error=self._on_worker_error)

    def get_batch_presets_from_db_async(
        self,
        on_loaded: Callable[[List[Dict[str, Any]]], None],
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.run_async_db_op(
            self.repository.get_all_presets,
            on_success=on_loaded,
            on_error=on_error or self._on_worker_error,
        )

    def get_batch_presets_from_db(self) -> List[Dict[str, Any]]:
        return self.repository.get_all_presets()

    def delete_batch_preset(
        self,
        preset_id: int,
        on_done: Optional[Callable[[bool], None]] = None,
    ) -> None:
        def _after(success: bool) -> None:
            if success:
                self.log_message.emit("INFO", "Preset deleted.")
            else:
                self.log_message.emit("ERROR", "Failed to delete preset.")
            if on_done is not None:
                on_done(success)

        self.run_async_db_op(
            lambda: self.repository.delete_preset(preset_id),
            on_success=_after,
            on_error=self._on_worker_error,
        )

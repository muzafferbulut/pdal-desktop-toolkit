"""Processing controller for filters, batch pipelines, statistics, and elevation models."""

from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Union

from PyQt5.QtCore import QObject, pyqtSignal

from core.controllers.data_controller import DataController
from core.filter_worker import FilterWorker
from core.layer_context import PipelineStage
from core.logger import Logger, get_logger
from core.model_worker import ModelWorker
from core.pipeline_builder import PipelineBuilder
from core.render_utils import RenderUtils
from core.stats_worker import StatsWorker
from core.task_manager import TaskManager

_log = get_logger("controllers.process")


class ProcessController(QObject):
    """Coordinates filtering, batch pipelines, statistics, and DEM/DSM generation."""

    layer_updated = pyqtSignal(str)             # file_path
    stage_added = pyqtSignal(str, str, str)     # file_path, stage_name, details
    stats_ready = pyqtSignal(str, dict)         # file_path, stats_data
    progress_update = pyqtSignal(int)
    status_message = pyqtSignal(str, int)
    log_message = pyqtSignal(str, str)          # level, message

    def __init__(
        self,
        data_controller: DataController,
        logger: Logger,
        task_manager: Optional[TaskManager] = None,
    ) -> None:
        super().__init__()
        self.data_controller = data_controller
        self.logger = logger
        self.task_manager = task_manager or TaskManager(self)

    def apply_filter(
        self, file_path: str, tool_name: str, user_params: Dict[str, Any]
    ) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            self.log_message.emit("WARNING", f"Layer not found: {file_path}")
            return

        new_stage = PipelineBuilder.create_stage(tool_name, user_params)
        if not new_stage:
            self.log_message.emit("ERROR", f"Could not create stage for '{tool_name}'.")
            return

        previous_data = context.get_latest_data()

        if previous_data is not None:
            self.log_message.emit("INFO", f"Running filter (cached): {new_stage.display_text}...")
            pipeline_config: List[Any] = new_stage.stages
            input_data: Optional[Dict[Any, Any]] = previous_data
        else:
            self.log_message.emit("INFO", f"Running filter (full): {new_stage.display_text}...")
            pipeline_config = self.data_controller.resolve_pipeline_for_execution(context)
            pipeline_config.extend(new_stage.stages)
            input_data = None

        self._start_filter_worker(
            file_path, pipeline_config, new_stage, input_data=input_data
        )

    def remove_stage(self, file_path: str, stage_index: int) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        if not (0 <= stage_index < len(context.stages)):
            self.log_message.emit("WARNING", "Stage index out of bounds.")
            return

        stage_name = context.stages[stage_index].name
        context.remove_stage(stage_index)

        for stage in context.stages:
            stage.cached_data = None

        self.log_message.emit(
            "INFO", f"Stage '{stage_name}' removed. Recalculating pipeline..."
        )
        new_pipeline = self.data_controller.resolve_pipeline_for_execution(context)

        # Keep display point budget bounded when recalculating from raw file source.
        total_pts = context.metadata.get("points")
        if isinstance(total_pts, int) and total_pts > RenderUtils.MAX_VISIBLE_POINTS:
            step = max(1, math.ceil(total_pts / RenderUtils.MAX_VISIBLE_POINTS))
            if step > 1:
                new_pipeline.insert(1, {"type": "filters.decimation", "step": step})

        self._start_filter_worker(file_path, new_pipeline, stage_object=None)

    def calculate_statistics(self, file_path: str) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        pipeline_config = self.data_controller.resolve_pipeline_for_execution(context)
        pipeline_config.append(
            {
                "type": "filters.stats",
                "count": "Classification",
                "enumerate": "Classification",
            }
        )
        self.status_message.emit("Calculating statistics...", 0)
        self.progress_update.emit(10)

        worker = StatsWorker(file_path, pipeline_config)
        worker.finished.connect(self._on_stats_finished)
        worker.error.connect(self._on_worker_error)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.progress.connect(self.progress_update.emit)

        self.task_manager.run_worker(worker)

    def generate_model(self, file_path: str, params: Dict[str, Any]) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        save_path = str(params.get("filename", "")).strip()
        if not save_path:
            self.log_message.emit("WARNING", "Output file path is required for model generation.")
            return

        try:
            resolution = float(params.get("resolution", 0))
            if resolution <= 0:
                raise ValueError("Resolution must be positive.")
        except (TypeError, ValueError) as exc:
            self.log_message.emit("ERROR", f"Invalid model resolution: {exc}")
            return

        output_type = str(params.get("output_type", "idw"))
        pipeline_config = self.data_controller.resolve_pipeline_for_execution(context)

        writer_stage: Dict[str, Any] = {
            "type": "writers.gdal",
            "filename": save_path,
            "resolution": resolution,
            "output_type": output_type,
            "radius": resolution * 1.414,
        }
        if output_type == "idw":
            writer_stage["power"] = 2.0

        pipeline_config.append(writer_stage)

        self.status_message.emit("Generating elevation model...", 0)
        self.progress_update.emit(10)
        self.log_message.emit(
            "INFO", f"Starting elevation model generation ({output_type}) -> {save_path}"
        )

        worker = ModelWorker(pipeline_config, save_path)
        worker.finished.connect(self._on_model_finished)
        worker.error.connect(self._on_worker_error)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.progress.connect(self.progress_update.emit)

        self.task_manager.run_worker(worker)

    def apply_batch_process(self, file_path: str, stages: List[PipelineStage]) -> None:
        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        if not stages:
            self.log_message.emit("WARNING", "Batch queue is empty.")
            return

        previous_data = context.get_latest_data()
        if previous_data is not None:
            batch_pipeline: List[Any] = []
            input_data: Optional[Dict[Any, Any]] = previous_data
        else:
            batch_pipeline = self.data_controller.resolve_pipeline_for_execution(context)
            input_data = None

        stage_names: List[str] = []
        for i, stage in enumerate(stages):
            sub_stages = stage.stages
            if not sub_stages:
                continue
            # Tag the final sub-stage dict so multi-stage tools (SMRF/CSF/PMF/Outlier) work uniformly.
            sub_stages[-1]["tag"] = f"batch_stage_{i}"
            batch_pipeline.append(sub_stages if len(sub_stages) > 1 else sub_stages[0])
            stage_names.append(stage.name)

        self.log_message.emit("INFO", "=== Batch Process Started ===")
        self.log_message.emit("INFO", f"Queue: {' -> '.join(stage_names)}")

        self._start_filter_worker(
            file_path, batch_pipeline, stage_object=stages, input_data=input_data
        )

    def _start_filter_worker(
        self,
        file_path: str,
        pipeline_config: List[Any],
        stage_object: Optional[Union[PipelineStage, List[PipelineStage]]],
        input_data: Optional[Dict[Any, Any]] = None,
    ) -> None:
        self.progress_update.emit(1)
        self.status_message.emit("Applying filter...", 0)

        context = self.data_controller.get_layer(file_path)
        input_count = 0
        if input_data:
            input_count = int(input_data.get("count", 0))
        elif context is not None and context.current_render_data is not None:
            if isinstance(context.current_render_data, dict):
                input_count = int(context.current_render_data.get("count", 0))
            else:
                input_count = len(context.current_render_data)

        worker = FilterWorker(
            file_path,
            pipeline_config,
            stage_object,
            input_count,
            input_data=input_data,
        )
        worker.finished.connect(self._on_filter_finished)
        worker.error.connect(self._on_worker_error)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.progress.connect(self.progress_update.emit)
        worker.stage_progress.connect(
            lambda idx, tag, in_c, out_c, st=stage_object: self._handle_stage_progress(
                idx, tag, in_c, out_c, st
            )
        )

        self.task_manager.run_worker(worker)

    def _handle_stage_progress(
        self,
        index: int,
        tag: str,
        in_count: int,
        out_count: int,
        stages: Any,
    ) -> None:
        try:
            tag_parts = tag.split("_")
            stage_idx = int(tag_parts[-1]) if tag_parts[-1].isdigit() else index

            if isinstance(stages, list) and 0 <= stage_idx < len(stages):
                current_stage = stages[stage_idx]
                stage_name = current_stage.name
                details = current_stage.display_text.replace(stage_name, "").strip()
                msg = (
                    f"Stage {stage_idx + 1}: {stage_name} {details} | "
                    f"In: {in_count:,} -> Out: {out_count:,}"
                )
                self.log_message.emit("INFO", msg)
        except Exception as exc:
            _log.warning("Failed to format stage progress log: %s", exc)

    def _on_filter_finished(
        self,
        file_path: str,
        result_data: Dict[Any, Any],
        metadata: Dict[str, Any],
        stage_object: Any,
        input_count: int,
    ) -> None:
        self.progress_update.emit(100)
        self.status_message.emit("Operation completed.", 3000)

        context = self.data_controller.get_layer(file_path)
        if not context:
            return

        context.current_render_data = result_data

        if isinstance(stage_object, list):
            for stage in stage_object:
                context.add_stage(stage)
                self.stage_added.emit(file_path, stage.name, stage.display_text)
            self.log_message.emit("INFO", "=== Batch Process Completed ===")
        elif stage_object:
            stage_object.cached_data = result_data
            context.add_stage(stage_object)
            output_count = int(result_data.get("count", 0))
            clean_details = (
                stage_object.display_text.replace(stage_object.name, "")
                .strip()
                .strip("()")
            )
            log_msg = (
                f"Filter Applied: {stage_object.name} {clean_details} | "
                f"In: {input_count:,} -> Out: {output_count:,}"
            )
            self.log_message.emit("INFO", log_msg)
            self.stage_added.emit(file_path, stage_object.name, clean_details)
        else:
            output_count = int(result_data.get("count", 0))
            self.log_message.emit(
                "INFO", f"Pipeline refreshed. Current points: {output_count:,}"
            )

        self.layer_updated.emit(file_path)

    def _on_stats_finished(self, file_path: str, stats_data: Dict[str, Any]) -> None:
        self.progress_update.emit(100)
        self.status_message.emit("Statistics ready.", 3000)
        self.stats_ready.emit(file_path, stats_data)

    def _on_model_finished(self, message: str, file_path: str) -> None:
        self.progress_update.emit(100)
        file_name = os.path.basename(file_path)
        self.status_message.emit(f"Model generated: {file_name}", 5000)
        self.log_message.emit("INFO", message)

    def _on_worker_cancelled(self) -> None:
        self.progress_update.emit(0)
        self.status_message.emit("Process cancelled.", 3000)
        self.log_message.emit("INFO", "Processing cancelled by user.")

    def _on_worker_error(self, error_msg: str) -> None:
        _log.error("Processing worker error: %s", error_msg)
        self.progress_update.emit(0)
        self.status_message.emit("Error: Process failed.", 5000)
        self.log_message.emit("ERROR", error_msg)

"""Background PDAL filter/batch worker supporting multi-stage lists and cancellation."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import numpy as np
import pdal
from PyQt5.QtCore import QObject, pyqtSignal

from core.enums import Dimensions
from core.logger import get_logger
from core.pdal_utils import extract_point_cloud_dict, parse_pdal_metadata
from core.task_manager import CancellationToken

_log = get_logger("workers.filter")


class FilterWorker(QObject):
    finished = pyqtSignal(str, dict, dict, object, int)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)
    stage_progress = pyqtSignal(int, str, int, int)

    def __init__(
        self,
        file_path: str,
        pipeline_config: List[Any],
        stage: object,
        input_count: int,
        input_data: Optional[Dict[Any, Any]] = None,
        cancel_token: Optional[CancellationToken] = None,
    ) -> None:
        super().__init__()
        self.file_path = file_path
        self.pipeline_config = pipeline_config
        self.stage = stage
        self.input_count = input_count
        self.input_data = input_data
        self._cancel_token = cancel_token or CancellationToken()
        self.is_interrupted = False

    def cancel(self) -> None:
        self.is_interrupted = True
        self._cancel_token.cancel()

    def _is_cancelled(self) -> bool:
        return self.is_interrupted or self._cancel_token.is_cancelled

    @staticmethod
    def _dict_to_structured_array(data_dict: Dict[Any, Any]) -> Optional[np.ndarray]:
        if not data_dict:
            return None

        count = int(data_dict.get("count", 0))
        if count == 0 and Dimensions.X in data_dict:
            count = len(data_dict[Dimensions.X])

        if count == 0:
            return None

        possible_fields = [
            (Dimensions.X, "X", "f8"),
            (Dimensions.Y, "Y", "f8"),
            (Dimensions.Z, "Z", "f8"),
            (Dimensions.INTENSITY, "Intensity", "u2"),
            (Dimensions.CLASSIFICATION, "Classification", "u1"),
            (Dimensions.RED, "Red", "u2"),
            (Dimensions.GREEN, "Green", "u2"),
            (Dimensions.BLUE, "Blue", "u2"),
        ]

        dtype_specs = []
        valid_fields = []
        for key, name, fmt in possible_fields:
            if key in data_dict and len(data_dict[key]) == count:
                dtype_specs.append((name, fmt))
                valid_fields.append((key, name))

        if not dtype_specs:
            return None

        structured_arr = np.zeros(count, dtype=dtype_specs)
        for key, name in valid_fields:
            structured_arr[name] = data_dict[key]

        return structured_arr

    @staticmethod
    def _extract_stage_tag(stage_conf: Any) -> Optional[str]:
        """Extract tag from either a single stage dict or the last dict in a multi-stage list."""
        if isinstance(stage_conf, dict):
            tag = stage_conf.get("tag")
            return str(tag) if tag else None
        if isinstance(stage_conf, list):
            for item in reversed(stage_conf):
                if isinstance(item, dict) and item.get("tag"):
                    return str(item["tag"])
        return None

    def run(self) -> None:
        try:
            self.progress.emit(10)

            current_arrays: List[np.ndarray] = []
            if self.input_data:
                struct_arr = self._dict_to_structured_array(self.input_data)
                if struct_arr is not None:
                    current_arrays = [struct_arr]

            current_count = self.input_count
            total_stages = max(1, len(self.pipeline_config))
            last_pipeline: Optional[pdal.Pipeline] = None

            for i, stage_conf in enumerate(self.pipeline_config):
                if self._is_cancelled():
                    self.progress.emit(0)
                    self.cancelled.emit()
                    return

                payload = json.dumps(
                    stage_conf if isinstance(stage_conf, list) else [stage_conf]
                )

                if current_arrays:
                    pipeline = pdal.Pipeline(payload, arrays=current_arrays)
                else:
                    pipeline = pdal.Pipeline(payload)

                pipeline.execute()

                if self._is_cancelled():
                    self.progress.emit(0)
                    self.cancelled.emit()
                    return

                current_arrays = pipeline.arrays
                last_pipeline = pipeline

                new_count = (
                    sum(len(arr) for arr in current_arrays) if current_arrays else 0
                )

                percent = int((i + 1) / total_stages * 80) + 10
                self.progress.emit(percent)

                tag = self._extract_stage_tag(stage_conf)
                if tag:
                    self.stage_progress.emit(i, tag, current_count, new_count)

                current_count = new_count

            if not last_pipeline or not last_pipeline.arrays:
                raise RuntimeError("Pipeline produced no point data.")

            arrays = np.concatenate(last_pipeline.arrays)
            if len(arrays) == 0:
                raise RuntimeError("Filter removed all points; no data remaining.")

            metadata = parse_pdal_metadata(last_pipeline.metadata)
            extracted_data = extract_point_cloud_dict(arrays)

            self.progress.emit(100)
            self.finished.emit(
                self.file_path,
                extracted_data,
                metadata,
                self.stage,
                self.input_count,
            )

        except Exception as exc:
            _log.exception("FilterWorker failed for '%s'", self.file_path)
            self.progress.emit(0)
            self.error.emit(f"Filter execution failed: {exc}")

"""Layer state and pipeline stage context for loaded point cloud datasets."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

import numpy as np

from core.database.credentials import strip_secrets_from_pipeline
from core.enums import Dimensions
from core.pdal_utils import normalize_stage_config


@dataclass
class PipelineStage:
    name: str
    params: Dict[str, Any]
    config: Union[Dict[str, Any], List[Dict[str, Any]]]
    is_active: bool = True
    cached_data: Optional[Dict[Any, np.ndarray]] = None

    def __post_init__(self) -> None:
        self.config = normalize_stage_config(self.config)

    @property
    def stages(self) -> List[Dict[str, Any]]:
        """Always return a fresh list of stage dictionaries."""
        return [copy.deepcopy(s) for s in self.config]  # type: ignore[union-attr]

    @property
    def display_text(self) -> str:
        params_str = ", ".join(f"{k}:{v}" for k, v in self.params.items())
        return f"{self.name} ({params_str})" if params_str else self.name


class LayerContext:
    MAX_CACHE_SIZE = 2

    def __init__(
        self,
        file_path: str,
        initial_metadata: Dict[str, Any],
        full_metadata: Optional[Dict[str, Any]] = None,
        reader_config: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None,
    ) -> None:
        self.file_path = file_path
        self.metadata = initial_metadata
        self.full_metadata = full_metadata

        self.reader_config: Union[Dict[str, Any], List[Dict[str, Any]]] = reader_config or {
            "type": "readers.las",
            "filename": self.file_path,
        }

        self.stages: List[PipelineStage] = []
        self.active_style: str = Dimensions.Z
        self.current_render_data: Optional[Dict[Any, Any]] = None
        self.is_visible: bool = True
        self.bounds: Optional[Dict[str, Any]] = None
        self.is_database: bool = False
        self.db_connection_meta: Optional[Dict[str, Any]] = None
        self.is_dirty: bool = False

    def add_stage(self, stage: PipelineStage) -> None:
        self.stages.append(stage)
        self.is_dirty = True
        self._manage_cache()

    def _manage_cache(self) -> None:
        cached_count = sum(1 for s in self.stages if s.cached_data is not None)
        if cached_count <= self.MAX_CACHE_SIZE:
            return

        to_remove = cached_count - self.MAX_CACHE_SIZE
        removed = 0
        for stage in self.stages:
            if stage.cached_data is not None:
                stage.cached_data = None
                removed += 1
                if removed >= to_remove:
                    break

    def get_full_pipeline_json(self, redact_secrets: bool = False) -> List[Dict[str, Any]]:
        if isinstance(self.reader_config, list):
            pipeline = copy.deepcopy(self.reader_config)
        else:
            pipeline = [copy.deepcopy(self.reader_config)]

        for stage in self.stages:
            if stage.is_active:
                pipeline.extend(stage.stages)

        if redact_secrets:
            return strip_secrets_from_pipeline(pipeline)
        return pipeline

    def remove_stage(self, index: int) -> None:
        if 0 <= index < len(self.stages):
            del self.stages[index]
            self.is_dirty = True

    def get_latest_data(self) -> Optional[Dict[Any, Any]]:
        for stage in reversed(self.stages):
            if stage.is_active and stage.cached_data is not None:
                return stage.cached_data
        return self.current_render_data

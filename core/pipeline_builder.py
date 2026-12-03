"""Factory for creating PipelineStage instances from registered PDAL tools."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core.layer_context import PipelineStage
from core.logger import get_logger
from core.tools.registry import ToolRegistry

_log = get_logger("pipeline_builder")


class PipelineBuilder:
    """Resolves registered tools, default parameters, and PipelineStage configs."""

    @staticmethod
    def get_default_params(tool_name: str) -> Dict[str, Any]:
        try:
            tool_class = ToolRegistry.get_tool(tool_name)
            tool_instance = tool_class()
            return tool_instance.get_default_params()
        except ValueError as exc:
            _log.warning("Could not load defaults for tool '%s': %s", tool_name, exc)
            return {}

    @staticmethod
    def create_stage(tool_name: str, params: Dict[str, Any]) -> Optional[PipelineStage]:
        try:
            tool_class = ToolRegistry.get_tool(tool_name)
            tool_instance = tool_class()
            pdal_config = tool_instance.build_config(params)

            return PipelineStage(
                name=tool_name,
                params=params,
                config=pdal_config,
                is_active=True,
            )
        except Exception as exc:
            _log.error("Failed to create stage for tool '%s': %s", tool_name, exc)
            return None

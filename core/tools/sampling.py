"""Point cloud sampling and decimation PDAL tools."""

from __future__ import annotations

from typing import Any, Dict, List

from core.tools.base import BaseTool
from core.tools.registry import register_tool


@register_tool
class DecimationFilter(BaseTool):
    name = "Decimation (Step)"
    group = "Sampling"
    description = "Keeps every Nth point. Fast downsampling."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"step": 10}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.decimation", "step": int(params.get("step", 10))}]


@register_tool
class VoxelDownsizeFilter(BaseTool):
    name = "Voxel Grid"
    group = "Sampling"
    description = "Reduces density using a Voxel Grid (Uniform distribution)."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"cell_size": 0.5}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.voxeldownsize", "cell": float(params.get("cell_size", 0.5))}]


@register_tool
class FarthestPointSamplingFilter(BaseTool):
    name = "Farthest Point (FPS)"
    group = "Sampling"
    description = "Selects points maximizing distance between them (High quality, Slow)."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"sample_size": 10000}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.fps", "count": int(params.get("sample_size", 10000))}]


@register_tool
class HeadFilter(BaseTool):
    name = "Head (First N)"
    group = "Sampling"
    description = "Returns the first N points."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"count": 1000}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.head", "count": int(params.get("count", 1000))}]


@register_tool
class TailFilter(BaseTool):
    name = "Tail (Last N)"
    group = "Sampling"
    description = "Returns the last N points."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"count": 1000}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.tail", "count": int(params.get("count", 1000))}]

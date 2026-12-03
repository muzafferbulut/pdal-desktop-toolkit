"""Ground classification PDAL tools (SMRF, PMF, CSF)."""

from __future__ import annotations

from typing import Any, Dict, List

from core.tools.base import BaseTool
from core.tools.registry import register_tool


@register_tool
class SmrfFilter(BaseTool):
    name = "SMRF (Simple Morph.)"
    group = "Ground Classification"
    description = (
        "Simple Morphological Filter. "
        "Classifies ground (Class 2). Use 'Extract Ground' to keep only ground points."
    )
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "slope": 0.2,
            "threshold": 0.15,
            "window": 18.0,
            "action": ["Classify Only", "Extract Ground"],
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        action = params.get("action", "Classify Only")
        smrf_stage: Dict[str, Any] = {
            "type": "filters.smrf",
            "slope": float(params.get("slope", 0.2)),
            "threshold": float(params.get("threshold", 0.15)),
            "window": float(params.get("window", 18.0)),
        }
        if action == "Extract Ground":
            return [
                smrf_stage,
                {"type": "filters.range", "limits": "Classification[2:2]"},
            ]
        return [smrf_stage]


@register_tool
class PmfFilter(BaseTool):
    name = "PMF (Progressive Morph.)"
    group = "Ground Classification"
    description = "Progressive Morphological Filter."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "max_window_size": 33,
            "slope": 1.0,
            "max_distance": 2.0,
            "action": ["Classify Only", "Extract Ground"],
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        action = params.get("action", "Classify Only")
        pmf_stage: Dict[str, Any] = {
            "type": "filters.pmf",
            "max_window_size": int(params.get("max_window_size", 33)),
            "slope": float(params.get("slope", 1.0)),
            "max_distance": float(params.get("max_distance", 2.0)),
        }
        if action == "Extract Ground":
            return [
                pmf_stage,
                {"type": "filters.range", "limits": "Classification[2:2]"},
            ]
        return [pmf_stage]


@register_tool
class CsfFilter(BaseTool):
    name = "CSF (Cloth Simulation)"
    group = "Ground Classification"
    description = "Cloth Simulation Filter. Very robust for terrain extraction."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "resolution": 1.0,
            "threshold": 0.5,
            "rigidness": 2,
            "action": ["Classify Only", "Extract Ground"],
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        action = params.get("action", "Classify Only")
        csf_stage: Dict[str, Any] = {
            "type": "filters.csf",
            "resolution": float(params.get("resolution", 1.0)),
            "threshold": float(params.get("threshold", 0.5)),
            "rigidness": int(params.get("rigidness", 2)),
        }
        if action == "Extract Ground":
            return [
                csf_stage,
                {"type": "filters.range", "limits": "Classification[2:2]"},
            ]
        return [csf_stage]

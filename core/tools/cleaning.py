"""Noise cleaning and outlier detection PDAL tools."""

from __future__ import annotations

from typing import Any, Dict, List

from core.tools.base import BaseTool
from core.tools.registry import register_tool


@register_tool
class OutlierFilter(BaseTool):
    name = "Outliers (Statistical)"
    group = "Cleaning & Noise"
    description = (
        "Classify or remove noise using statistical analysis (Mean/Stdev). "
        "Use 'Clean Data' mode to directly delete noise points."
    )
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "mean_k": 8,
            "multiplier": 2.0,
            "mode": ["Classify Only", "Clean Data"],
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        mode = params.get("mode", "Classify Only")
        outlier_stage: Dict[str, Any] = {
            "type": "filters.outlier",
            "method": "statistical",
            "mean_k": int(params.get("mean_k", 8)),
            "multiplier": float(params.get("multiplier", 2.0)),
            "class": 7,
        }
        if mode == "Clean Data":
            return [
                outlier_stage,
                {"type": "filters.range", "limits": "Classification![7:7]"},
            ]
        return [outlier_stage]


@register_tool
class IqrFilter(BaseTool):
    name = "IQR (Box Plot)"
    group = "Cleaning & Noise"
    description = (
        "Removes outliers using the Interquartile Range (IQR) method. "
        "More robust to extreme outliers than standard deviation."
    )
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "dimension": "Z",
            "k": 1.5,
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.iqr",
                "dimension": str(params.get("dimension", "Z")),
                "k": float(params.get("k", 1.5)),
            }
        ]


@register_tool
class LofFilter(BaseTool):
    name = "LOF (Local Density)"
    group = "Cleaning & Noise"
    description = "Local Outlier Factor (LOF). Detects local outliers based on density."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"minpts": 10}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.lof",
                "minpts": int(params.get("minpts", 10)),
            }
        ]

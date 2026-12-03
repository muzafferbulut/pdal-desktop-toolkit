"""Attribute filtering, expression, ferry, and assignment PDAL tools."""

from __future__ import annotations

from typing import Any, Dict, List

from core.tools.base import BaseTool
from core.tools.registry import register_tool


@register_tool
class RangeFilter(BaseTool):
    name = "Range Filter"
    group = "Attributes & Values"
    description = "Keeps points satisfying criteria. Ex: 'Classification![7:7]'"
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"limits": "Classification![7:7]"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.range",
                "limits": str(params.get("limits", "Classification![7:7]")),
            }
        ]


@register_tool
class ExpressionFilter(BaseTool):
    name = "Expression (Math)"
    group = "Attributes & Values"
    description = "Passes points satisfying a formula. Ex: 'Z > 100'"
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"expression": "Z > 100"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.expression",
                "expression": str(params.get("expression", "Z > 100")),
            }
        ]


@register_tool
class FerryFilter(BaseTool):
    name = "Ferry (Copy Dim)"
    group = "Attributes & Values"
    description = "Copies data from source to target dimension. Ex: Z => Z_ORIG"
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "source_dimension": "Z",
            "target_dimension": "Z_COPY",
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        source = str(params.get("source_dimension", "Z"))
        target = str(params.get("target_dimension", "Z_COPY"))
        return [{"type": "filters.ferry", "dimensions": f"{source} => {target}"}]


@register_tool
class AssignFilter(BaseTool):
    name = "Assign Value"
    group = "Attributes & Values"
    description = "Assigns values based on conditions. Ex: 'Classification[0:2]=1'"
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"value": "Classification[0:2]=1"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.assign",
                "value": str(params.get("value", "Classification[0:2]=1")),
            }
        ]

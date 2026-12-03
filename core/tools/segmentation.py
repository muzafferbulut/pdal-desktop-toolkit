"""Point cloud clustering and segmentation PDAL tools."""

from __future__ import annotations

from typing import Any, Dict, List

from core.tools.base import BaseTool
from core.tools.registry import register_tool


@register_tool
class DbscanFilter(BaseTool):
    name = "DBSCAN (Density)"
    group = "Segmentation"
    description = "Density-Based Clustering. Extracts clusters based on density."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "min_points": 5,
            "eps": 0.5,
            "dimensions": "X,Y,Z",
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.dbscan",
                "min_points": int(params.get("min_points", 5)),
                "eps": float(params.get("eps", 0.5)),
                "dimensions": str(params.get("dimensions", "X,Y,Z")),
            }
        ]


@register_tool
class ClusterFilter(BaseTool):
    name = "Euclidean Cluster"
    group = "Segmentation"
    description = "Groups points within a distance tolerance."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {
            "tolerance": 1.0,
            "min_points": 10,
            "dimensions": "X,Y,Z",
        }

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.cluster",
                "tolerance": float(params.get("tolerance", 1.0)),
                "min_points": int(params.get("min_points", 10)),
                "dimensions": str(params.get("dimensions", "X,Y,Z")),
            }
        ]


@register_tool
class SupervoxelFilter(BaseTool):
    name = "Supervoxel"
    group = "Segmentation"
    description = "Segments cloud into perceptually homogeneous supervoxels."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"Info": "Requires Normals first."}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.supervoxel"}]

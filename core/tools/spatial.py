"""Coordinate, spatial, surface, and feature analysis PDAL tools."""

from __future__ import annotations

from typing import Any, Dict, List

from core.tools.base import BaseTool
from core.tools.registry import register_tool


@register_tool
class SetCRSFilter(BaseTool):
    name = "Set CRS (Metadata)"
    group = "Coordinates"
    description = "Tags data with a CRS (No transformation). Default: EPSG:3857"
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"in_srs": "EPSG:3857"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        srs = str(params.get("in_srs", "EPSG:3857"))
        return [{"type": "filters.reprojection", "in_srs": srs, "out_srs": srs}]


@register_tool
class ReprojectionFilter(BaseTool):
    name = "Reprojection (Transform)"
    group = "Coordinates"
    description = "Transforms coordinates. Ex: WGS84 (4326) -> Web Mercator (3857)."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"in_srs": "EPSG:4326", "out_srs": "EPSG:3857"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "filters.reprojection",
                "in_srs": str(params.get("in_srs", "EPSG:4326")),
                "out_srs": str(params.get("out_srs", "EPSG:3857")),
            }
        ]


@register_tool
class CropFilter(BaseTool):
    name = "Crop (BBox)"
    group = "Spatial Tools"
    description = "Crops the point cloud using a bounding box."
    supports_batch = False

    def get_default_params(self) -> Dict[str, Any]:
        return {"bounds": "([0, 100], [0, 100])"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.crop", "bounds": str(params.get("bounds", ""))}]


@register_tool
class MergeFilter(BaseTool):
    name = "Merge Layers"
    group = "Spatial Tools"
    description = "Merges multiple input files into a single layer."
    supports_batch = False

    def get_default_params(self) -> Dict[str, Any]:
        return {}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.merge"}]


@register_tool
class ElevationModel(BaseTool):
    name = "Elevation Model (DEM)"
    group = "Spatial Tools"
    description = "Generates a Raster DEM/DSM."
    supports_batch = False

    def get_default_params(self) -> Dict[str, Any]:
        return {}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.dem"}]


@register_tool
class StatsFilter(BaseTool):
    name = "Statistics"
    group = "Analysis & Features"
    description = "Calculates statistical info (min, max, mean)."
    supports_batch = False

    def get_default_params(self) -> Dict[str, Any]:
        return {"dimensions": "", "enumerate": "Classification"}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        config: Dict[str, Any] = {"type": "filters.stats"}
        dims = str(params.get("dimensions", "")).strip()
        enums = str(params.get("enumerate", "Classification")).strip()
        if dims:
            config["dimensions"] = dims
        if enums:
            config["enumerate"] = enums
        return [config]


@register_tool
class NormalFilter(BaseTool):
    name = "Calculate Normals"
    group = "Analysis & Features"
    description = "Calculates surface normal vectors (NormalX, NormalY, NormalZ)."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"knn": 10}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.normal", "knn": int(params.get("knn", 10))}]


@register_tool
class EigenvaluesFilter(BaseTool):
    name = "Calculate Eigenvalues"
    group = "Analysis & Features"
    description = "Calculates covariance eigenvalues (Linearity, Planarity)."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {"knn": 10}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.eigenvalues", "knn": int(params.get("knn", 10))}]


@register_tool
class DelaunayFilter(BaseTool):
    name = "Delaunay (Surface)"
    group = "Spatial Tools"
    description = "Creates a triangulated surface (Mesh) from points using Delaunay 2D algorithm."
    supports_batch = True

    def get_default_params(self) -> Dict[str, Any]:
        return {}

    def build_config(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"type": "filters.delaunay"}]

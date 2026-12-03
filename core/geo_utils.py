"""CRS parsing and bounding-box coordinate transformation utilities."""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Optional

from pyproj import CRS, Transformer

from core.logger import get_logger

_log = get_logger("geo_utils")


class GeoUtils:
    """Handles WKT CRS parsing and 4-corner bounding-box reprojection."""

    @staticmethod
    def transform_bbox(
        bounds: Dict[str, Any], from_epsg: int, to_epsg: int = 4326
    ) -> Dict[str, Any]:
        """Transform a 2D bounding box accurately across CRSs using all 4 edges."""
        if not isinstance(bounds, dict):
            return {"status": False, "error": "Invalid bounds dictionary."}

        raw = (
            bounds.get("minx"),
            bounds.get("miny"),
            bounds.get("maxx"),
            bounds.get("maxy"),
        )
        if any(v is None for v in raw):
            return {"status": False, "error": "Bounds contain missing coordinates."}

        try:
            minx, miny, maxx, maxy = (float(v) for v in raw)
            if not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
                return {"status": False, "error": "Bounds contain non-finite coordinates."}

            transformer = Transformer.from_crs(
                f"EPSG:{int(from_epsg)}",
                f"EPSG:{int(to_epsg)}",
                always_xy=True,
            )
            t_minx, t_miny, t_maxx, t_maxy = transformer.transform_bounds(
                minx, miny, maxx, maxy
            )
            return {
                "status": True,
                "minx": float(t_minx),
                "maxx": float(t_maxx),
                "miny": float(t_miny),
                "maxy": float(t_maxy),
            }
        except Exception as exc:
            _log.warning(
                "CRS bbox transformation failed (EPSG:%s -> EPSG:%s): %s",
                from_epsg,
                to_epsg,
                exc,
            )
            return {"status": False, "error": f"CRS transformation failed: {exc}"}

    @staticmethod
    def parse_crs_info(spatial_ref: str) -> Dict[str, Any]:
        """Parse a WKT string into normalized integer EPSG code, unit name, and pyproj CRS."""
        if not spatial_ref or not isinstance(spatial_ref, str):
            return {"epsg": None, "unit": "N/A", "crs": None}

        try:
            crs = CRS.from_wkt(spatial_ref)
            epsg_code: Optional[int] = crs.to_epsg()

            if epsg_code is None:
                epsg_match = re.findall(r'AUTHORITY\["EPSG","(\d+)"\]', spatial_ref)
                epsg_code = int(epsg_match[-1]) if epsg_match else None

            unit_name: Optional[str] = crs.axis_info[0].unit_name if crs.axis_info else None
            if unit_name is None:
                unit_match = re.search(r'UNIT\["([^"]+)",', spatial_ref)
                unit_name = unit_match.group(1) if unit_match else "N/A"

            return {"epsg": epsg_code, "unit": unit_name or "N/A", "crs": crs}
        except Exception as exc:
            _log.debug("Failed to parse CRS WKT: %s", exc)
            return {"epsg": None, "unit": "N/A", "crs": None}

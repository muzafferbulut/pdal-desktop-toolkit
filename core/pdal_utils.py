"""Shared PDAL metadata parsing and structured-array extraction helpers (SSOT)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Union

import numpy as np

from core.enums import Dimensions
from core.logger import get_logger

_log = get_logger("pdal_utils")


def parse_pdal_metadata(raw_metadata: Any) -> Dict[str, Any]:
    """Normalize PDAL `pipeline.metadata` (dict or JSON string) into a Python dict."""
    if isinstance(raw_metadata, dict):
        return raw_metadata
    if isinstance(raw_metadata, str) and raw_metadata.strip():
        try:
            parsed = json.loads(raw_metadata)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError as exc:
            _log.warning("Failed to parse PDAL metadata JSON: %s", exc)
            return {}
    return {}


def normalize_stage_config(
    config: Union[Dict[str, Any], List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Ensure any PDAL stage configuration is represented as a list of stage dicts."""
    if isinstance(config, list):
        return [dict(item) for item in config if isinstance(item, dict)]
    if isinstance(config, dict):
        return [dict(config)]
    raise TypeError(f"Expected dict or list of dicts for PDAL stage config, got {type(config).__name__}")


def extract_point_cloud_dict(arrays: np.ndarray) -> Dict[Any, Any]:
    """Extract standard point cloud dimensions from a PDAL NumPy structured array."""
    dims = arrays.dtype.names or ()
    extracted: Dict[Any, Any] = {
        Dimensions.X: arrays[Dimensions.X.value],
        Dimensions.Y: arrays[Dimensions.Y.value],
        Dimensions.Z: arrays[Dimensions.Z.value],
        "count": len(arrays),
        "status": True,
    }

    if Dimensions.INTENSITY.value in dims:
        extracted[Dimensions.INTENSITY] = arrays[Dimensions.INTENSITY.value]

    if (
        Dimensions.RED.value in dims
        and Dimensions.GREEN.value in dims
        and Dimensions.BLUE.value in dims
    ):
        extracted[Dimensions.RED] = arrays[Dimensions.RED.value]
        extracted[Dimensions.GREEN] = arrays[Dimensions.GREEN.value]
        extracted[Dimensions.BLUE] = arrays[Dimensions.BLUE.value]

    if Dimensions.CLASSIFICATION.value in dims:
        extracted[Dimensions.CLASSIFICATION] = arrays[Dimensions.CLASSIFICATION.value]

    return extracted

"""Point cloud rendering constants and ASPRS classification labels."""

from __future__ import annotations

from typing import Any


class RenderUtils:
    # Maximum display points kept in memory for interactive 3D rendering (1 million).
    MAX_VISIBLE_POINTS = 1_000_000

    # ASPRS Standard LAS Classification Codes
    LAS_LABELS = {
        0: "Created, never classified",
        1: "Unclassified",
        2: "Ground",
        3: "Low Vegetation",
        4: "Medium Vegetation",
        5: "High Vegetation",
        6: "Building",
        7: "Low Point (Noise)",
        8: "Model Key-point",
        9: "Water",
        10: "Rail",
        11: "Road Surface",
        12: "Overlap",
        13: "Wire - Guard (Shield)",
        14: "Wire - Conductor (Phase)",
        15: "Transmission Tower",
        16: "Wire-Structure Connector",
        17: "Bridge Deck",
        18: "High Noise",
    }

    @staticmethod
    def get_label(class_id: Any) -> str:
        """Return the ASPRS label corresponding to a numeric LAS class ID."""
        try:
            cid = int(float(class_id))
            return RenderUtils.LAS_LABELS.get(cid, f"Class {cid}")
        except (ValueError, TypeError):
            return str(class_id)

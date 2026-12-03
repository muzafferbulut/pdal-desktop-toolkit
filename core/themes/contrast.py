"""WCAG 2.1 relative luminance and color contrast calculation utilities."""

from __future__ import annotations

from typing import Tuple


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    """Parse a ``#RRGGBB`` or ``#RGB`` hex color into an ``(r, g, b)`` tuple."""
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(c * 2 for c in cleaned)
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance in ``[0.0, 1.0]``."""
    r, g, b = hex_to_rgb(hex_color)
    channels = []
    for ch in (r, g, b):
        srgb = ch / 255.0
        if srgb <= 0.03928:
            channels.append(srgb / 12.92)
        else:
            channels.append(((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Return WCAG 2.1 contrast ratio between ``fg_hex`` and ``bg_hex`` (1.0 to 21.0)."""
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)

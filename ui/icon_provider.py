"""Centralized CWD-independent icon provider with fallback aliases."""

from __future__ import annotations

from typing import Dict

from PyQt5.QtGui import QIcon

from core.logger import get_logger
from core.paths import get_icon_path

_log = get_logger("ui.icon_provider")

# Map legacy or missing icon filenames to existing bundled assets.
_ICON_ALIASES: Dict[str, str] = {
    "layer_shape.png": "contour.png",
    "chart.png": "profile_tool.png",
    "calculator.png": "volume.png",
}


def resolve_icon_filename(name: str) -> str:
    """Resolve icon filename or alias (accepts with or without `.png` extension)."""
    clean = name.strip()
    if "/" in clean or "\\" in clean:
        clean = clean.replace("\\", "/").rsplit("/", 1)[-1]
    if not clean.lower().endswith((".png", ".svg", ".ico")):
        clean = f"{clean}.png"
    return _ICON_ALIASES.get(clean, clean)


def get_icon(name: str) -> QIcon:
    """Return a QIcon resolved relative to ``ui/resources/icons/`` independent of CWD."""
    resolved = resolve_icon_filename(name)
    path = get_icon_path(resolved)
    if path.is_file():
        return QIcon(str(path))
    _log.warning("Bundled icon not found: '%s' (resolved: '%s')", name, path)
    return QIcon()

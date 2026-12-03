"""Platform-independent path resolution, atomic file writes, and runtime env helpers."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir, user_log_dir

APP_NAME = "PDALToolkit"
APP_AUTHOR = "PDALToolkit"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESOURCES_DIR = PROJECT_ROOT / "ui" / "resources"


def get_app_data_dir() -> Path:
    """Return the OS-standard writable application data directory."""
    override = os.environ.get("PDAL_TOOLKIT_DATA_DIR")
    path = Path(override) if override else Path(user_data_dir(APP_NAME, APP_AUTHOR))
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_app_log_dir() -> Path:
    """Return the OS-standard writable application log directory."""
    override = os.environ.get("PDAL_TOOLKIT_LOG_DIR")
    path = Path(override) if override else Path(user_log_dir(APP_NAME, APP_AUTHOR))
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_database_path() -> Path:
    """Return the local SQLite database path inside the user data directory."""
    return get_app_data_dir() / "app.db"


def get_resource_path(*parts: str) -> Path:
    """Resolve a bundled resource under `ui/resources/` independent of CWD."""
    return RESOURCES_DIR.joinpath(*parts)


def get_icon_path(filename: str) -> Path:
    """Resolve a bundled icon under `ui/resources/icons/` independent of CWD."""
    return get_resource_path("icons", filename)


def atomic_write_text(
    target_path: Path | str,
    content: str,
    encoding: str = "utf-8",
) -> None:
    """Write text atomically via a sibling temporary file + os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_json(
    target_path: Path | str,
    data: Any,
    indent: int = 4,
) -> None:
    """Serialize JSON and write atomically to disk."""
    serialized = json.dumps(data, indent=indent, ensure_ascii=False)
    atomic_write_text(target_path, serialized, encoding="utf-8")


def configure_geospatial_env() -> None:
    """Align PROJ_DATA, GDAL_DATA, and conda DLL search paths with the active environment."""
    py_dir = Path(sys.executable).resolve().parent

    # Ensure conda's Library/bin DLLs (freetype, proj, gdal, etc.) are resolvable even
    # when python.exe is invoked directly without `conda activate`.
    conda_lib_bin = py_dir / "Library" / "bin"
    if conda_lib_bin.is_dir():
        bin_str = str(conda_lib_bin)
        current_path = os.environ.get("PATH", "")
        if bin_str.lower() not in current_path.lower().split(os.pathsep):
            os.environ["PATH"] = f"{bin_str}{os.pathsep}{current_path}"
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(bin_str)
            except OSError:
                pass

    share_candidates = [
        py_dir / "Library" / "share",
        py_dir.parent / "share",
    ]
    for share_dir in share_candidates:
        proj_dir = share_dir / "proj"
        if (proj_dir / "proj.db").is_file():
            os.environ["PROJ_DATA"] = str(proj_dir)
            os.environ["PROJ_LIB"] = str(proj_dir)
            break

    for share_dir in share_candidates:
        gdal_dir = share_dir / "gdal"
        if gdal_dir.is_dir():
            os.environ["GDAL_DATA"] = str(gdal_dir)
            break

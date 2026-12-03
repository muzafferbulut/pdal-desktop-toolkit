"""Background 3D geometry workers (volume, contours, elevation profile) and interactive LOD helpers."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import numpy as np
import pyvista as pv
from PyQt5.QtCore import QObject, pyqtSignal

from core.logger import get_logger
from core.task_manager import CancellationToken

_log = get_logger("processing.geometry")

INTERACTIVE_LOD_THRESHOLD = 200_000
INTERACTIVE_LOD_TARGET_POINTS = 150_000
MAX_DELAUNAY_POINTS = 150_000


def build_interactive_lod_mesh(
    point_cloud: pv.PolyData,
    max_points: int = INTERACTIVE_LOD_TARGET_POINTS,
) -> Optional[pv.PolyData]:
    """Create a stride-decimated PolyData preserving all point_data arrays for smooth interaction."""
    n_points = int(point_cloud.n_points)
    if n_points <= max_points or max_points <= 0:
        return None

    step = max(2, n_points // max_points)
    indices = np.arange(0, n_points, step, dtype=np.int64)
    lod_mesh = pv.PolyData(np.asarray(point_cloud.points[indices]))
    for array_name in point_cloud.point_data.keys():
        lod_mesh.point_data[array_name] = np.asarray(point_cloud.point_data[array_name][indices])
    return lod_mesh


def _has_surface_faces(mesh: pv.PolyData) -> bool:
    """Return True if ``mesh`` contains polygon/triangle faces (not just 0D vertex cells)."""
    return len(mesh.faces) > 0


def _ensure_triangulated_surface(mesh: pv.PolyData) -> pv.PolyData:
    """Return a triangulated surface; cap point count before Delaunay 2D to prevent hangs/OOM."""
    if _has_surface_faces(mesh):
        return mesh
    working = mesh
    if working.n_points > MAX_DELAUNAY_POINTS:
        step = max(2, working.n_points // MAX_DELAUNAY_POINTS)
        _log.info(
            "Decimating %d points (step=%d) prior to 2D Delaunay triangulation.",
            working.n_points,
            step,
        )
        indices = np.arange(0, working.n_points, step, dtype=np.int64)
        sub = pv.PolyData(np.asarray(working.points[indices]))
        for name in working.point_data.keys():
            sub.point_data[name] = np.asarray(working.point_data[name][indices])
        working = sub
    return working.delaunay_2d()


def compute_volume_metrics(mesh: pv.PolyData, base_z: float) -> Tuple[float, float]:
    """Compute exact prism cut/fill volume and 2D projected area relative to ``base_z``."""
    surface = _ensure_triangulated_surface(mesh).triangulate()
    faces = np.asarray(surface.faces)
    if faces.size == 0:
        return 0.0, 0.0

    triangles = faces.reshape(-1, 4)[:, 1:4]
    pts = np.asarray(surface.points, dtype=np.float64)
    p0 = pts[triangles[:, 0]]
    p1 = pts[triangles[:, 1]]
    p2 = pts[triangles[:, 2]]

    # 2D horizontal projected triangle areas: 0.5 * |(p1 - p0) x (p2 - p0)|_z
    proj_areas = 0.5 * np.abs(
        (p1[:, 0] - p0[:, 0]) * (p2[:, 1] - p0[:, 1])
        - (p2[:, 0] - p0[:, 0]) * (p1[:, 1] - p0[:, 1])
    )
    avg_z = (p0[:, 2] + p1[:, 2] + p2[:, 2]) / 3.0
    volumes = (avg_z - float(base_z)) * proj_areas
    return float(np.sum(volumes)), float(np.sum(proj_areas))


def compute_contour_mesh(
    mesh: pv.PolyData, interval: float, start_z: float
) -> Tuple[Optional[pv.PolyData], int]:
    """Generate elevation contour lines as a PyVista PolyData."""
    if interval <= 0:
        raise ValueError("Contour interval must be positive.")

    surface = _ensure_triangulated_surface(mesh)
    if "Elevation" not in surface.point_data:
        surface.point_data["Elevation"] = np.asarray(surface.points[:, 2], dtype=np.float64)

    z_max = float(surface.bounds[5])
    iso_values = np.arange(float(start_z), z_max, float(interval))
    if len(iso_values) == 0:
        return None, 0

    contours = surface.contour(isosurfaces=iso_values, scalars="Elevation")
    return contours, int(len(iso_values))


def compute_profile_metrics(
    mesh: pv.PolyData,
    p1: np.ndarray,
    p2: np.ndarray,
    steps: int = 100,
) -> Optional[Dict[str, Any]]:
    """Compute draped elevation profile along segment ``p1 -> p2``."""
    p1_arr = np.asarray(p1, dtype=np.float64)
    p2_arr = np.asarray(p2, dtype=np.float64)
    valid_points: list[np.ndarray] = []

    if _has_surface_faces(mesh):
        bounds = mesh.bounds
        z_start = bounds[5] + (bounds[5] - bounds[4]) + 100.0
        z_end = bounds[4] - 100.0
        xs = np.linspace(p1_arr[0], p2_arr[0], steps)
        ys = np.linspace(p1_arr[1], p2_arr[1], steps)

        for x, y in zip(xs, ys):
            pts, _ = mesh.ray_trace([x, y, z_start], [x, y, z_end])
            if len(pts) > 0:
                valid_points.append(np.asarray(pts[0], dtype=np.float64))
    else:
        # Project nearby points onto the 2D profile corridor for realistic point cloud cross-sections.
        pts = np.asarray(mesh.points, dtype=np.float64)
        seg = p2_arr[:2] - p1_arr[:2]
        seg_len = float(np.linalg.norm(seg))
        if len(pts) > 0 and seg_len > 1e-6:
            seg_dir = seg / seg_len
            rel = pts[:, :2] - p1_arr[:2]
            along = rel @ seg_dir
            perp = np.abs(rel[:, 0] * seg_dir[1] - rel[:, 1] * seg_dir[0])
            corridor_half_width = max(0.5, seg_len / max(20.0, float(steps)))
            mask = (along >= 0.0) & (along <= seg_len) & (perp <= corridor_half_width)
            if np.count_nonzero(mask) >= 2:
                bin_edges = np.linspace(0.0, seg_len, steps + 1)
                along_sel = along[mask]
                z_sel = pts[mask, 2]
                bin_idx = np.clip(
                    np.searchsorted(bin_edges, along_sel, side="right") - 1, 0, steps - 1
                )
                for b in range(steps):
                    in_bin = z_sel[bin_idx == b]
                    if len(in_bin) > 0:
                        t = (b + 0.5) / steps
                        xy = p1_arr[:2] + t * seg
                        valid_points.append(
                            np.array([xy[0], xy[1], float(np.median(in_bin))], dtype=np.float64)
                        )

        if len(valid_points) < 2:
            ts = np.linspace(0.0, 1.0, steps)
            valid_points = list(p1_arr + np.outer(ts, p2_arr - p1_arr))

    if len(valid_points) < 2:
        return None

    points_array = np.asarray(valid_points, dtype=np.float64)
    diffs = np.diff(points_array, axis=0)
    dists = np.linalg.norm(diffs, axis=1)
    cum_dist = np.insert(np.cumsum(dists), 0, 0.0)

    p_start = points_array[0]
    p_end = points_array[-1]
    dx = float(p_end[0] - p_start[0])
    dy = float(p_end[1] - p_start[1])
    dz = float(p_end[2] - p_start[2])

    dist_2d = float(np.hypot(dx, dy))
    dist_3d = float(np.sqrt(dx * dx + dy * dy + dz * dz))
    slope_rad = float(np.arctan(dz / dist_2d)) if dist_2d != 0.0 else 0.0
    slope_deg = float(np.degrees(slope_rad))
    slope_pct = float((dz / dist_2d) * 100.0) if dist_2d != 0.0 else 0.0

    return {
        "points": points_array,
        "dist_2d": dist_2d,
        "dist_3d": dist_3d,
        "slope_deg": slope_deg,
        "slope_pct": slope_pct,
        "x_data": cum_dist,
        "y_data": points_array[:, 2],
    }


class VolumeAnalysisWorker(QObject):
    """Runs volume/area calculation off the GUI thread."""

    finished = pyqtSignal(str, float, float, float)  # file_path, base_z, volume, area
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        file_path: str,
        mesh: pv.PolyData,
        base_z: float,
        cancel_token: Optional[CancellationToken] = None,
    ) -> None:
        super().__init__()
        self.file_path = file_path
        self.mesh = mesh.copy(deep=True)
        self.base_z = float(base_z)
        self._cancel_token = cancel_token or CancellationToken()

    def cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return
            self.progress.emit(-1)
            volume, area = compute_volume_metrics(self.mesh, self.base_z)
            if self._cancel_token.is_cancelled:
                self.progress.emit(0)
                self.cancelled.emit()
                return
            self.progress.emit(100)
            self.finished.emit(self.file_path, self.base_z, volume, area)
        except Exception as exc:
            _log.exception("Background volume analysis failed for '%s'", self.file_path)
            self.progress.emit(0)
            self.error.emit(f"Volume calculation failed: {exc}")


class ContourAnalysisWorker(QObject):
    """Runs contour surface/isoline generation off the GUI thread."""

    finished = pyqtSignal(str, object, int)  # file_path, contours_polydata_or_None, level_count
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        file_path: str,
        mesh: pv.PolyData,
        interval: float,
        start_z: float,
        cancel_token: Optional[CancellationToken] = None,
    ) -> None:
        super().__init__()
        self.file_path = file_path
        self.mesh = mesh.copy(deep=True)
        self.interval = float(interval)
        self.start_z = float(start_z)
        self._cancel_token = cancel_token or CancellationToken()

    def cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return
            self.progress.emit(-1)
            contours, count = compute_contour_mesh(self.mesh, self.interval, self.start_z)
            if self._cancel_token.is_cancelled:
                self.progress.emit(0)
                self.cancelled.emit()
                return
            self.progress.emit(100)
            self.finished.emit(self.file_path, contours, count)
        except Exception as exc:
            _log.exception("Background contour generation failed for '%s'", self.file_path)
            self.progress.emit(0)
            self.error.emit(f"Contour generation failed: {exc}")


class ProfileAnalysisWorker(QObject):
    """Runs draped cross-section profile calculation off the GUI thread."""

    finished = pyqtSignal(object)  # result dict or None
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)

    def __init__(
        self,
        mesh: pv.PolyData,
        p1: np.ndarray,
        p2: np.ndarray,
        steps: int = 100,
        cancel_token: Optional[CancellationToken] = None,
    ) -> None:
        super().__init__()
        self.mesh = mesh.copy(deep=True)
        self.p1 = np.asarray(p1, dtype=np.float64)
        self.p2 = np.asarray(p2, dtype=np.float64)
        self.steps = int(steps)
        self._cancel_token = cancel_token or CancellationToken()

    def cancel(self) -> None:
        self._cancel_token.cancel()

    def run(self) -> None:
        try:
            if self._cancel_token.is_cancelled:
                self.cancelled.emit()
                return
            self.progress.emit(-1)
            result = compute_profile_metrics(self.mesh, self.p1, self.p2, steps=self.steps)
            if self._cancel_token.is_cancelled:
                self.progress.emit(0)
                self.cancelled.emit()
                return
            self.progress.emit(100)
            self.finished.emit(result)
        except Exception as exc:
            _log.exception("Background profile calculation failed")
            self.progress.emit(0)
            self.error.emit(f"Profile calculation failed: {exc}")

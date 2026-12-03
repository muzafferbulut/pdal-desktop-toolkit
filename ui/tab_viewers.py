from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtCore import (
    pyqtSlot,
    QObject,
    pyqtSignal,
    QTimer,
    QUrl,
    Qt,
)
from PyQt5.QtWidgets import QVBoxLayout, QFrame
from ui.profile_dialog import ProfileDialog
from core.logger import get_logger
from core.paths import get_resource_path
from core.processing.geometry_worker import (
    INTERACTIVE_LOD_THRESHOLD,
    ContourAnalysisWorker,
    ProfileAnalysisWorker,
    VolumeAnalysisWorker,
    build_interactive_lod_mesh,
    compute_contour_mesh,
    compute_profile_metrics,
    compute_volume_metrics,
)
from core.render_utils import RenderUtils
from pyvistaqt import QtInteractor
from core.enums import Dimensions
import pyvista as pv
import numpy as np
import json
import math

_log = get_logger("ui.tab_viewers")


def _extract_valid_bounds(bounds: dict):
    """Validate and convert bounding-box coordinates to finite floats."""
    if not isinstance(bounds, dict):
        return None
    raw = (
        bounds.get("minx"),
        bounds.get("miny"),
        bounds.get("maxx"),
        bounds.get("maxy"),
    )
    if any(v is None for v in raw):
        return None
    try:
        vals = tuple(float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    return vals


class MapBridge(QObject):

    area_drawn = pyqtSignal(float, float, float, float)
    wkt_drawn = pyqtSignal(str)

    @pyqtSlot(float, float, float, float)
    def areaSelected(self, minx, miny, maxx, maxy):
        self.area_drawn.emit(minx, miny, maxx, maxy)

    @pyqtSlot(str)
    def geometrySelected(self, wkt):
        self.wkt_drawn.emit(wkt)


class GISMapView(QWebEngineView):

    def __init__(self, parent=None):
        super().__init__(parent)

        self.bridge = MapBridge()
        self.channel = QWebChannel()
        self.channel.registerObject("handler", self.bridge)
        self.page().setWebChannel(self.channel)

        map_file_path = str(get_resource_path("map_template.html"))
        map_url = QUrl.fromLocalFile(map_file_path)
        self.setUrl(map_url)

        self.map_is_loaded = False
        self.pending_style = None

        self.loadFinished.connect(self._on_load_finished)

    def _on_load_finished(self):
        self.map_is_loaded = True

        if self.pending_style:
            self._apply_map_style(self.pending_style)

    def on_theme_change(self, theme):
        map_style = theme.map_style
        self.pending_style = map_style

        if self.map_is_loaded:
            self._apply_map_style(map_style)

    def _apply_map_style(self, style_name: str):
        js_command = f"window.setMapTileLayer({json.dumps(str(style_name))});"
        self.page().runJavaScript(js_command)

    def draw_bbox(self, layer_id: str, bounds: dict):
        if not self.map_is_loaded:
            return
        coords = _extract_valid_bounds(bounds)
        if coords is None:
            return
        minx, miny, maxx, maxy = coords
        js_command = (
            f"window.drawBBoxJS({json.dumps(str(layer_id))}, "
            f"{minx!r}, {miny!r}, {maxx!r}, {maxy!r});"
        )
        self.page().runJavaScript(js_command)

    def clear_bbox(self, layer_id: str = None):
        if not self.map_is_loaded:
            return
        js_id = json.dumps(str(layer_id)) if layer_id else "null"
        js_command = f"window.clearBBoxJS({js_id});"
        self.page().runJavaScript(js_command)

    def zoom_only(self, bounds: dict):
        if not self.map_is_loaded:
            return
        coords = _extract_valid_bounds(bounds)
        if coords is None:
            return
        minx, miny, maxx, maxy = coords
        js_command = f"window.zoomOnlyJS({minx!r}, {miny!r}, {maxx!r}, {maxy!r});"
        self.page().runJavaScript(js_command)


class ThreeDView(QFrame):

    right_click_signal = pyqtSignal()
    status_message_signal = pyqtSignal(str, int)

    def __init__(self, parent=None, task_manager=None):
        super().__init__(parent)
        self.task_manager = task_manager

        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self.layout)

        self.plotter = QtInteractor(self)
        self.layout.addWidget(self.plotter)

        self.layer_actors = {}
        self.layer_lod_actors = {}
        self.layer_meshes = {}
        self.layer_visibility = {}
        self.current_mesh = None
        self.profile_points = []
        self._lod_active = False

        self._lod_restore_timer = QTimer(self)
        self._lod_restore_timer.setSingleShot(True)
        self._lod_restore_timer.setInterval(150)
        self._lod_restore_timer.timeout.connect(self._restore_full_detail)

        self.plotter.set_background("#42535C", top="#BBE2F1")
        self.plotter.camera_position = "iso"
        self.plotter.show_axes()

        self.plotter.iren.add_observer("RightButtonPressEvent", self._on_right_click)
        self.plotter.iren.add_observer("StartInteractionEvent", self._on_interaction_start)
        self.plotter.iren.add_observer("EndInteractionEvent", self._on_interaction_end)

    def render_point_cloud(
        self,
        file_path: str,
        data_dict: dict,
        color_by: str = "Elevation",
        reset_view: bool = True,
        render_mode: str = "points"
    ):
        point_cloud = self._create_point_cloud(data_dict)
        if point_cloud is None:
            return

        is_surface = False
        if render_mode == "surface":
            try:
                point_cloud = point_cloud.delaunay_2d()
                point_cloud = point_cloud.compute_normals(cell_normals=True, point_normals=True, auto_orient_normals=True)
                is_surface = True
            except Exception as exc:
                _log.warning("Surface generation failed for %s: %s", file_path, exc)

        self.layer_meshes[file_path] = point_cloud

        style_params = self._resolve_style_parameters(point_cloud, data_dict, color_by)
        scalars = style_params["scalars"]
        rgb = style_params["rgb"]
        
        self._cleanup_scene_for_layer(file_path)

        clim = self._calculate_robust_clim(point_cloud, scalars, rgb, style_params["is_categorical"])

        self._add_mesh_to_scene(
            file_path, 
            point_cloud, 
            style_params, 
            clim, 
            reset_view,
            is_surface=is_surface
        )

    def _create_point_cloud(self, data_dict: dict) -> pv.PolyData:
        x = data_dict.get(Dimensions.X)
        y = data_dict.get(Dimensions.Y)
        z = data_dict.get(Dimensions.Z)

        if x is None:
            return None

        points = np.column_stack((x, y, z))
        point_cloud = pv.PolyData(points)
        point_cloud["Elevation"] = z

        if Dimensions.INTENSITY in data_dict:
            point_cloud["Intensity"] = data_dict[Dimensions.INTENSITY]
        if Dimensions.CLASSIFICATION in data_dict:
            point_cloud["Classification"] = data_dict[Dimensions.CLASSIFICATION]
            
        return point_cloud

    def _resolve_style_parameters(self, point_cloud, data_dict, color_by) -> dict:
        params = {
            "scalars": "Elevation",
            "rgb": False,
            "cmap": "viridis",
            "annotations": {},
            "is_categorical": False
        }

        if color_by == Dimensions.INTENSITY and Dimensions.INTENSITY in data_dict:
            params["scalars"] = "Intensity"
            params["cmap"] = "gray"
        
        elif color_by == Dimensions.CLASSIFICATION and Dimensions.CLASSIFICATION in data_dict:
            params["scalars"] = "Classification"
            params["cmap"] = "tab10"
            params["is_categorical"] = True
            
            cls_data = data_dict[Dimensions.CLASSIFICATION]
            unique_classes = np.unique(cls_data)
            for c in unique_classes:
                params["annotations"][float(c)] = RenderUtils.get_label(c)
                
        elif color_by == Dimensions.RGB and Dimensions.RED in data_dict:
            self._inject_rgb_data(point_cloud, data_dict)
            params["scalars"] = "RGB"
            params["rgb"] = True
            
        return params

    def _inject_rgb_data(self, point_cloud, data_dict):
        r = data_dict[Dimensions.RED]
        g = data_dict[Dimensions.GREEN]
        b = data_dict[Dimensions.BLUE]
        
        max_val = max(r.max(), g.max(), b.max())
        if max_val > 255:
            scale = 255.0 / max_val
            r = (r * scale).astype(np.uint8)
            g = (g * scale).astype(np.uint8)
            b = (b * scale).astype(np.uint8)
        else:
            r = r.astype(np.uint8)
            g = g.astype(np.uint8)
            b = b.astype(np.uint8)

        rgb_array = np.column_stack((r, g, b))
        point_cloud.point_data["RGB"] = rgb_array

    def _cleanup_scene_for_layer(self, file_path):
        if hasattr(self.plotter, "clear_scalar_bars"):
            self.plotter.clear_scalar_bars()
        else:
            bars = getattr(self.plotter, "scalar_bars", None)
            if bars is None:
                bars = getattr(self.plotter, "_scalar_bars", {})
            for title in list(bars.keys()):
                self.plotter.remove_scalar_bar(title)

        self.plotter.add_axes()
        
        if file_path in self.layer_actors:
            self.plotter.remove_actor(self.layer_actors[file_path])
        if file_path in self.layer_lod_actors:
            self.plotter.remove_actor(self.layer_lod_actors.pop(file_path))

    def _calculate_robust_clim(self, point_cloud, scalars, rgb, is_categorical):
        if rgb or is_categorical or scalars not in point_cloud.point_data:
            return None
            
        values = point_cloud.point_data[scalars]
        try:
            low, high = np.percentile(values, [2, 98])
            if low == high:
                high += 0.001
            return [low, high]
        except (ValueError, IndexError, TypeError) as exc:
            _log.debug("Could not compute percentile clim for %s: %s", scalars, exc)
            return None

    def _add_mesh_to_scene(self, file_path, point_cloud, params, clim, reset_view, is_surface=False):
        scalar_bar_args = {
            "title": None,
            "vertical": True,
            "position_x": 0.95,
            "position_y": 0.06,
            "height": 0.25,
            "width": 0.03,
            "label_font_size": 11,
        }

        try:
            new_actor = self.plotter.add_mesh(
                point_cloud,
                scalars=params["scalars"],
                rgba=params["rgb"],
                render_points_as_spheres=False,
                point_size=1 if is_surface else 2,
                show_edges=False,
                lighting=(not is_surface),
                cmap=params["cmap"] if not params["rgb"] else None,
                name=file_path,
                scalar_bar_args=scalar_bar_args if not params["rgb"] else None,
                categories=bool(params["annotations"]),
                show_scalar_bar=not params["rgb"],
                annotations=params["annotations"] if params["annotations"] else None,
                clim=clim
            )
            self.layer_actors[file_path] = new_actor
            self.layer_visibility[file_path] = True

            # Build a lightweight interactive LOD proxy for smooth camera navigation on dense layers.
            if not is_surface and point_cloud.n_points > INTERACTIVE_LOD_THRESHOLD:
                lod_mesh = build_interactive_lod_mesh(point_cloud)
                if lod_mesh is not None:
                    lod_actor = self.plotter.add_mesh(
                        lod_mesh,
                        scalars=params["scalars"],
                        rgba=params["rgb"],
                        render_points_as_spheres=False,
                        point_size=2,
                        show_edges=False,
                        lighting=True,
                        cmap=params["cmap"] if not params["rgb"] else None,
                        name=f"{file_path}__lod",
                        categories=bool(params["annotations"]),
                        show_scalar_bar=False,
                        clim=clim,
                    )
                    lod_actor.SetVisibility(False)
                    self.layer_lod_actors[file_path] = lod_actor

            if params["rgb"]:
                if hasattr(self.plotter, "clear_scalar_bars"):
                    self.plotter.clear_scalar_bars()
                else:
                    bars = getattr(self.plotter, "scalar_bars", getattr(self.plotter, "_scalar_bars", {}))
                    for title in list(bars.keys()):
                        self.plotter.remove_scalar_bar(title)

            self.current_mesh = point_cloud

            if reset_view:
                self.plotter.reset_camera()

            self.plotter.render()

        except Exception as e:
            _log.exception("3D render error: %s", e)

    def toggle_profile_tool(self, enabled: bool):
        self.profile_points = []
        
        if enabled:
            self.setCursor(Qt.CrossCursor)
            self.plotter.enable_point_picking(
                callback=self._on_profile_pick,
                show_message=False,
                color='red',
                point_size=10,
                show_point=False, 
            )
            self.status_message_signal.emit("Profile Tool: Click to select Start Point.", 0)
        else:
            self.setCursor(Qt.ArrowCursor)
            self.plotter.disable_picking()
            self.plotter.remove_actor("profile_line")
            self.plotter.remove_actor("marker_start")
            self.plotter.remove_actor("marker_end")
            
            self.status_message_signal.emit("Profile Tool disabled.", 3000)

    def _on_profile_pick(self, point, *args):
        """Kullanıcı bir noktaya tıkladığında çalışır."""
        if point is None: 
            return

        if len(self.profile_points) == 0:
            self.plotter.remove_actor("profile_line")
            self.plotter.remove_actor("marker_start")
            self.plotter.remove_actor("marker_end")

        self.profile_points.append(point)
        marker_name = "marker_start" if len(self.profile_points) == 1 else "marker_end"
        self.plotter.add_mesh(
            pv.PolyData(point),
            color="red",
            point_size=10,
            render_points_as_spheres=True,
            name=marker_name
        )

        if len(self.profile_points) == 1:
            self.status_message_signal.emit("Start point selected. Now click End Point.", 0)
            
        elif len(self.profile_points) == 2:
            p1 = np.array(self.profile_points[0])
            p2 = np.array(self.profile_points[1])
            
            self._calculate_and_show_profile(p1, p2)
            self.profile_points = []
            self.status_message_signal.emit("Profile created. Ready for new selection.", 0)

    def _calculate_and_show_profile(self, p1, p2):
        if not self.current_mesh:
            return

        if self.task_manager is not None:
            self.status_message_signal.emit("Calculating elevation profile...", 0)
            worker = ProfileAnalysisWorker(self.current_mesh, p1, p2)
            worker.finished.connect(self._display_profile_result)
            worker.error.connect(
                lambda msg: self.status_message_signal.emit(msg, 5000)
            )
            self.task_manager.run_worker(worker)
            return

        try:
            result = compute_profile_metrics(self.current_mesh, p1, p2)
            self._display_profile_result(result)
        except Exception as exc:
            _log.error("Profile calculation error: %s", exc)

    def _display_profile_result(self, result):
        if not result:
            self.status_message_signal.emit("Insufficient points for profile.", 3000)
            return

        try:
            points_array = result["points"]
            draped_line = pv.PolyData(points_array)
            cells = np.full((len(points_array) - 1, 3), 2, dtype=np.int_)
            cells[:, 1] = np.arange(0, len(points_array) - 1, dtype=np.int_)
            cells[:, 2] = np.arange(1, len(points_array), dtype=np.int_)
            draped_line.lines = cells

            self.plotter.add_mesh(
                draped_line,
                color="red",
                line_width=5,
                name="profile_line",
                render_lines_as_tubes=True,
            )
            self.plotter.render()

            dialog = ProfileDialog(
                result["dist_2d"],
                result["dist_3d"],
                result["slope_deg"],
                result["slope_pct"],
                result["x_data"],
                result["y_data"],
                self,
            )
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.show()
            self.status_message_signal.emit("Profile created. Ready for new selection.", 3000)
        except Exception as exc:
            _log.error("Failed to display profile result: %s", exc)

    def _on_interaction_start(self, obj, event):
        if not self.layer_lod_actors:
            return
        self._lod_restore_timer.stop()
        if self._lod_active:
            return
        self._lod_active = True
        for path, lod_actor in self.layer_lod_actors.items():
            if self.layer_visibility.get(path, True):
                full_actor = self.layer_actors.get(path)
                if full_actor is not None:
                    full_actor.SetVisibility(False)
                lod_actor.SetVisibility(True)

    def _on_interaction_end(self, obj, event):
        if self._lod_active:
            self._lod_restore_timer.start()

    def _restore_full_detail(self):
        if not self._lod_active:
            return
        self._lod_active = False
        for path, lod_actor in self.layer_lod_actors.items():
            lod_actor.SetVisibility(False)
            full_actor = self.layer_actors.get(path)
            if full_actor is not None:
                full_actor.SetVisibility(self.layer_visibility.get(path, True))
        if self.plotter:
            self.plotter.render()

    def zoom_to_mesh(self, file_path: str):
        if hasattr(self, "layer_actors") and file_path in self.layer_actors:
            actor = self.layer_actors[file_path]
            if actor:
                self.plotter.reset_camera(render=True, bounds=actor.GetBounds())

    def set_layer_visibility(self, file_path: str, is_visible: bool):
        if self.layer_actors is None or file_path not in self.layer_actors:
            return

        visible = bool(is_visible)
        self.layer_visibility[file_path] = visible
        actor = self.layer_actors[file_path]
        lod_actor = self.layer_lod_actors.get(file_path)

        if self._lod_active and lod_actor is not None:
            actor.SetVisibility(False)
            lod_actor.SetVisibility(visible)
        else:
            if lod_actor is not None:
                lod_actor.SetVisibility(False)
            if actor:
                actor.SetVisibility(visible)
        self.plotter.render()

    def on_theme_change(self, theme):
        colors = theme.three_d_background

        if self.plotter:
            self.plotter.set_background(colors=colors["bottom"], top=colors["top"])

    def enable_crop_gizmo(self, bounds=None, callback=None):
        if not self.plotter:
            return

        self.plotter.clear_box_widgets()

        if bounds is None and self.current_mesh:
            bounds = self.current_mesh.bounds

        if bounds:
            self.plotter.add_box_widget(
                callback=callback, bounds=bounds, color="orange",
                rotation_enabled=False
            )

    def disable_crop_gizmo(self):
        if self.plotter:
            self.plotter.clear_box_widgets()

    def clear_scene(self):
        """Remove all actors, LOD proxies, and cached meshes from the 3D viewport."""
        self._lod_restore_timer.stop()
        self._lod_active = False
        self.layer_actors.clear()
        self.layer_lod_actors.clear()
        self.layer_meshes.clear()
        self.layer_visibility.clear()
        self.current_mesh = None
        if self.plotter:
            self.plotter.clear()

    def close_plotter(self):
        """Release VTK/OpenGL resources deterministically on application exit."""
        self._lod_restore_timer.stop()
        if self.plotter:
            try:
                self.plotter.close()
            except Exception as exc:
                _log.warning("Error closing 3D plotter: %s", exc)

    def remove_layer_actor(self, file_path: str):
        if file_path in self.layer_actors:
            self.plotter.remove_actor(self.layer_actors.pop(file_path))
        if file_path in self.layer_lod_actors:
            self.plotter.remove_actor(self.layer_lod_actors.pop(file_path))
        self.layer_visibility.pop(file_path, None)
        self.layer_meshes.pop(file_path, None)
        if not self.layer_meshes:
            self.current_mesh = None
        self.plotter.render()

    def _on_right_click(self, obj, event):
        self.right_click_signal.emit()

    def get_layer_bounds(self, file_path):
        """Return (minx, maxx, miny, maxy, minz, maxz) bounds for the given layer."""
        if file_path in self.layer_actors:
            return self.layer_actors[file_path].GetBounds()
        return None

    def start_volume_analysis(
        self, file_path, base_z, on_finished, on_error=None, on_progress=None
    ):
        """Run volume/area computation asynchronously via TaskManager when available."""
        target_mesh = self.layer_meshes.get(file_path, self.current_mesh)
        if not target_mesh:
            if on_error:
                on_error("No 3D mesh available for volume analysis.")
            return

        if self.task_manager is not None:
            self.status_message_signal.emit("Calculating volume in background...", 0)
            worker = VolumeAnalysisWorker(file_path, target_mesh, base_z)
            worker.finished.connect(on_finished)
            if on_error:
                worker.error.connect(on_error)
            if on_progress:
                worker.progress.connect(on_progress)
            self.task_manager.run_worker(worker)
            return

        volume, area = self.calculate_volume(file_path, base_z)
        if volume is not None:
            on_finished(file_path, float(base_z), volume, area)
        elif on_error:
            on_error("Volume calculation failed.")

    def calculate_volume(self, file_path, base_z):
        """Compute cut/fill volume and surface area relative to base_z for the given layer."""
        target_mesh = self.layer_meshes.get(file_path, self.current_mesh)
        if not target_mesh:
            return None, None

        try:
            return compute_volume_metrics(target_mesh, base_z)
        except Exception as exc:
            _log.error("Volume calculation error for %s: %s", file_path, exc)
            return None, None

    def start_contour_analysis(
        self, file_path, interval, start_z, on_progress=None, on_error=None
    ):
        """Generate contour lines asynchronously via TaskManager when available."""
        target_mesh = self.layer_meshes.get(file_path, self.current_mesh)
        if not target_mesh:
            return

        if interval <= 0:
            self.status_message_signal.emit("Contour interval must be positive.", 3000)
            return

        if self.task_manager is not None:
            self.status_message_signal.emit("Generating contour lines in background...", 0)
            worker = ContourAnalysisWorker(file_path, target_mesh, interval, start_z)
            worker.finished.connect(self.apply_contours)
            worker.error.connect(
                on_error
                if on_error
                else (lambda msg: self.status_message_signal.emit(msg, 5000))
            )
            if on_progress:
                worker.progress.connect(on_progress)
            self.task_manager.run_worker(worker)
            return

        self.generate_contours(file_path, interval, start_z)

    def apply_contours(self, file_path, contours, level_count: int):
        """Render precomputed contour PolyData onto the 3D scene."""
        if contours is None or level_count == 0:
            self.status_message_signal.emit("No contour levels within elevation range.", 3000)
            return

        contour_actor_name = f"{file_path}_contours"
        self.plotter.remove_actor(contour_actor_name)
        from core.themes.manager import ThemeManager

        active_theme = ThemeManager.get_current_theme()
        contour_color = (
            active_theme.resolved_palette().get("contour_color", "#ffffff")
            if active_theme is not None
            else "#ffffff"
        )
        self.plotter.add_mesh(
            contours,
            color=contour_color,
            line_width=2,
            name=contour_actor_name,
            render_lines_as_tubes=True,
        )
        self.status_message_signal.emit(f"Generated {level_count} contour lines.", 3000)
        self.plotter.render()

    def generate_contours(self, file_path, interval, start_z):
        """Generate contour lines on the specified layer."""
        target_mesh = self.layer_meshes.get(file_path, self.current_mesh)
        if not target_mesh:
            return

        if interval <= 0:
            self.status_message_signal.emit("Contour interval must be positive.", 3000)
            return

        try:
            contours, level_count = compute_contour_mesh(target_mesh, interval, start_z)
            self.apply_contours(file_path, contours, level_count)
        except Exception as exc:
            _log.error("Contour generation error for %s: %s", file_path, exc)
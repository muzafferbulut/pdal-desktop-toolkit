from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtCore import (
    pyqtSlot,
    QObject,
    pyqtSignal,
    QUrl,
    Qt
)
from PyQt5.QtWidgets import QVBoxLayout, QFrame
from ui.profile_dialog import ProfileDialog
from core.render_utils import RenderUtils
from pyvistaqt import QtInteractor
from core.enums import Dimensions
import pyvista as pv
import numpy as np
import json
import os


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

        current_dir = os.path.dirname(os.path.abspath(__file__))
        map_file_path = os.path.join(current_dir, "resources", "map_template.html")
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

    def _apply_map_style(self, style_name):
        js_command = f"window.setMapTileLayer('{style_name}');"
        self.page().runJavaScript(js_command)

    def draw_bbox(self, layer_id: str, bounds: dict):
        if not self.map_is_loaded:
            return
        minx, miny, maxx, maxy = (
            bounds.get("minx"),
            bounds.get("miny"),
            bounds.get("maxx"),
            bounds.get("maxy"),
        )
        if None in [minx, miny, maxx, maxy]:
            return

        js_command = f"window.drawBBoxJS({json.dumps(layer_id)}, {minx}, {miny}, {maxx}, {maxy});"
        self.page().runJavaScript(js_command)

    def clear_bbox(self, layer_id: str = None):
        if not self.map_is_loaded:
            return
        js_id = json.dumps(layer_id) if layer_id else "null"
        js_command = f"window.clearBBoxJS({js_id});"
        self.page().runJavaScript(js_command)

    def zoom_only(self, bounds: dict):
        if not self.map_is_loaded:
            return
        js_command = f"window.zoomOnlyJS({bounds['minx']}, {bounds['miny']}, {bounds['maxx']}, {bounds['maxy']});"
        self.page().runJavaScript(js_command)


class ThreeDView(QFrame):

    right_click_signal = pyqtSignal()
    status_message_signal = pyqtSignal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)

        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self.layout)

        self.plotter = QtInteractor(self)
        self.layout.addWidget(self.plotter)

        self.layer_actors = {}
        self.current_mesh = None
        self.profile_points = []

        self.plotter.set_background("#42535C", top="#BBE2F1")
        self.plotter.camera_position = "iso"
        self.plotter.show_axes()

        self.plotter.iren.add_observer("RightButtonPressEvent", self._on_right_click)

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
            except Exception as e:
                print(f"Surface generation error: {e}")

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

    def _calculate_robust_clim(self, point_cloud, scalars, rgb, is_categorical):
        if rgb or is_categorical or scalars not in point_cloud.point_data:
            return None
            
        values = point_cloud.point_data[scalars]
        try:
            low, high = np.percentile(values, [2, 98])
            if low == high: high += 0.001
            return [low, high]
        except:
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
            print(f"Render Error: {e}")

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

        try:
            valid_points = []

            if self.current_mesh.n_cells > 0:
                bounds = self.current_mesh.bounds
                z_start = bounds[5] + (bounds[5] - bounds[4]) + 100
                z_end = bounds[4] - 100
                steps = 100
                xs = np.linspace(p1[0], p2[0], steps)
                ys = np.linspace(p1[1], p2[1], steps)
                
                for x, y in zip(xs, ys):
                    start = [x, y, z_start]
                    end = [x, y, z_end]
                    pts, _ = self.current_mesh.ray_trace(start, end)
                    if len(pts) > 0:
                        valid_points.append(pts[0])
            else:
                steps = 100
                ts = np.linspace(0, 1, steps)
                valid_points = p1 + np.outer(ts, p2 - p1)
                
            if len(valid_points) < 2:
                return

            points_array = np.array(valid_points)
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
                render_lines_as_tubes=True
            )
            diffs = np.diff(points_array, axis=0)
            dists = np.linalg.norm(diffs, axis=1)
            cum_dist = np.insert(np.cumsum(dists), 0, 0)
            
            x_data = cum_dist
            y_data = points_array[:, 2]

            p_start = points_array[0]
            p_end = points_array[-1]
            dx = p_end[0] - p_start[0]
            dy = p_end[1] - p_start[1]
            dz = p_end[2] - p_start[2]
            
            dist_2d = np.sqrt(dx**2 + dy**2)
            dist_3d = np.sqrt(dx**2 + dy**2 + dz**2)
            
            slope_rad = np.arctan(dz / dist_2d) if dist_2d != 0 else 0
            slope_deg = np.degrees(slope_rad)
            slope_pct = (dz / dist_2d) * 100 if dist_2d != 0 else 0

            dialog = ProfileDialog(dist_2d, dist_3d, slope_deg, slope_pct, x_data, y_data, self)
            dialog.show()
            
        except Exception as e:
            print(f"Profile Error: {e}")

    def zoom_to_mesh(self, file_path: str):
        if hasattr(self, "layer_actors") and file_path in self.layer_actors:
            actor = self.layer_actors[file_path]
            if actor:
                self.plotter.reset_camera(render=True, bounds=actor.GetBounds())

    def set_layer_visibility(self, file_path: str, is_visible: bool):
        if self.layer_actors is None or file_path not in self.layer_actors:
            return

        actor = self.layer_actors[file_path]
        if actor:
            actor.SetVisibility(is_visible)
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

    def resizeEvent(self, event):
        if self.plotter:
            self.plotter.setUpdatesEnabled(False)

        super().resizeEvent(event)

    def remove_layer_actor(self, file_path: str):
        if file_path in self.layer_actors:
            self.plotter.remove_actor(self.layer_actors[file_path])
            del self.layer_actors[file_path]
            self.plotter.render()

    def _on_right_click(self, obj, event):
        self.right_click_signal.emit()

    def get_layer_bounds(self, file_path):
        """Seçili katmanın sınırlarını (min/max x,y,z) döndürür."""
        if file_path in self.layer_actors:
            return self.layer_actors[file_path].GetBounds()
        return None

    def calculate_volume(self, file_path, base_z):
        """Seçili mesh ile verilen taban kotu arasındaki hacmi hesaplar."""
        if not self.current_mesh:
            return None, None

        try:
            target_mesh = self.current_mesh
            if target_mesh.n_cells == 0:
                target_mesh = target_mesh.delaunay_2d()
            
            sized = target_mesh.compute_cell_sizes()
            cell_areas = sized.cell_data["Area"]
            
            centers = target_mesh.cell_centers().points
            avg_z = centers[:, 2]
            volumes = (avg_z - base_z) * cell_areas
            
            total_volume = np.sum(volumes)
            total_area = np.sum(cell_areas)
            
            return total_volume, total_area

        except Exception as e:
            print(f"Volume Error: {e}")
            return None, None
        
    def generate_contours(self, file_path, interval, start_z):
        """Seçili katman üzerinde eş yükselti eğrileri oluşturur."""
        if not self.current_mesh:
            return

        try:
            # 1. Mesh Hazırlığı (Nokta ise Yüzey yap)
            target_mesh = self.current_mesh
            if target_mesh.n_cells == 0:
                print("Generating temporary surface for contours...")
                target_mesh = target_mesh.delaunay_2d()

            # 2. Kotları Hesapla (Range)
            z_min, z_max = target_mesh.bounds[4], target_mesh.bounds[5]
            
            # Kullanıcının verdiği start_z'den başla, tepeye kadar interval ile git
            # np.arange(başlangıç, bitiş, adım)
            iso_values = np.arange(start_z, z_max, interval)
            
            if len(iso_values) == 0:
                print("No contour levels within range.")
                return

            # 3. Eğrileri Oluştur (Contour Filter)
            contours = target_mesh.contour(isosurfaces=iso_values, scalars="Elevation")
            
            # 4. Sahneye Ekle
            # Mevcut contours varsa sil (Temiz çalışalım)
            contour_actor_name = f"{file_path}_contours"
            self.plotter.remove_actor(contour_actor_name)
            
            self.plotter.add_mesh(
                contours,
                color="white",       # Çizgiler beyaz olsun (koyu temada iyi durur)
                line_width=2,        # Çizgi kalınlığı
                name=contour_actor_name,
                render_lines_as_tubes=True # Daha belirgin olması için
            )
            
            # Bilgi ver (Status bar için sinyal gönderiyoruz)
            self.status_message_signal.emit(f"Generated {len(iso_values)} contour lines.", 3000)
            self.plotter.render()
            
        except Exception as e:
            print(f"Contour Error: {e}")
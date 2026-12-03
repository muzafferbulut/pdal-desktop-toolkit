"""Theme-aware elevation cross-section profile dialog."""

from __future__ import annotations

from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from core.themes.manager import ThemeManager
from ui.icon_provider import get_icon


class ProfileDialog(QDialog):

    def __init__(self, dist_2d, dist_3d, slope_deg, slope_pct, x_data, y_data, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Elevation Profile & Analysis")
        self.setWindowIcon(get_icon("profile_tool.png"))
        self.resize(900, 600)

        layout = QVBoxLayout(self)

        info_panel = QWidget()
        info_layout = QHBoxLayout(info_panel)

        lbl_dist = QLabel(f"<b>Horizontal Distance:</b><br>{dist_2d:.2f} m")
        lbl_slope_dist = QLabel(f"<b>Surface Distance:</b><br>{dist_3d:.2f} m")
        lbl_slope = QLabel(f"<b>Slope (Gradient):</b><br>{slope_deg:.2f}° / {slope_pct:.2f}%")

        dz = (float(y_data[-1]) - float(y_data[0])) if len(y_data) >= 2 else 0.0
        lbl_elev = QLabel(f"<b>Elevation Change:</b><br>{dz:+.2f} m")

        for lbl in (lbl_dist, lbl_slope_dist, lbl_slope, lbl_elev):
            lbl.setProperty("role", "info-card")
            info_layout.addWidget(lbl)

        layout.addWidget(info_panel)

        self.figure = Figure()
        self.canvas = FigureCanvas(self.figure)
        layout.addWidget(self.canvas)

        self._plot_graph(x_data, y_data)

    def _plot_graph(self, x, y):
        theme = ThemeManager.get_current_theme()
        palette = theme.resolved_palette() if theme is not None else {}
        plot_bg = palette.get("plot_bg", "#ffffff")
        plot_fg = palette.get("plot_fg", "#1f2937")
        plot_grid = palette.get("plot_grid", "#cbd5e1")
        plot_accent = palette.get("plot_accent", "#005fa3")

        self.figure.patch.set_facecolor(plot_bg)
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(plot_bg)

        if len(x) >= 2 and len(y) >= 2:
            ax.fill_between(x, y, min(y), color=plot_accent, alpha=0.25)
            ax.plot(x, y, color=plot_accent, linewidth=2)
            ax.plot(x[0], y[0], "go", label="Start")
            ax.plot(x[-1], y[-1], "ro", label="End")
            legend = ax.legend(facecolor=plot_bg, edgecolor=plot_grid)
            for txt in legend.get_texts():
                txt.set_color(plot_fg)
        else:
            ax.text(
                0.5,
                0.5,
                "Insufficient profile samples.",
                ha="center",
                va="center",
                color=plot_fg,
            )

        ax.set_title("Cross Section Profile", fontsize=12, fontweight="bold", color=plot_fg)
        ax.set_xlabel("Distance (m)", color=plot_fg)
        ax.set_ylabel("Elevation (Z)", color=plot_fg)
        ax.tick_params(colors=plot_fg)
        for spine in ax.spines.values():
            spine.set_color(plot_grid)
        ax.grid(True, linestyle="--", alpha=0.6, color=plot_grid)

        self.canvas.draw()

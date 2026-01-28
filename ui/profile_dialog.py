from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QHBoxLayout, QWidget
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PyQt5.QtGui import QIcon
import numpy as np

class ProfileDialog(QDialog):
    
    def __init__(self, dist_2d, dist_3d, slope_deg, slope_pct, x_data, y_data, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Elevation Profile & Analysis")
        self.setWindowIcon(QIcon("ui/resources/icons/chart.png"))
        self.resize(900, 600)
        
        layout = QVBoxLayout(self)
        
        info_panel = QWidget()
        info_layout = QHBoxLayout(info_panel)

        stats_style = "font-size: 14px; padding: 10px; background-color: #f0f0f0; border-radius: 5px;"
        
        lbl_dist = QLabel(f"<b>Horizontal Distance:</b><br>{dist_2d:.2f} m")
        lbl_dist.setStyleSheet(stats_style)
        
        lbl_slope_dist = QLabel(f"<b>Surface Distance:</b><br>{dist_3d:.2f} m")
        lbl_slope_dist.setStyleSheet(stats_style)
        
        lbl_slope = QLabel(f"<b>Slope (Gradient):</b><br>{slope_deg:.2f}° / {slope_pct:.2f}%")
        lbl_slope.setStyleSheet(stats_style)

        dz = y_data[-1] - y_data[0]
        lbl_elev = QLabel(f"<b>Elevation Change:</b><br>{dz:+.2f} m")
        lbl_elev.setStyleSheet(stats_style)

        info_layout.addWidget(lbl_dist)
        info_layout.addWidget(lbl_slope_dist)
        info_layout.addWidget(lbl_slope)
        info_layout.addWidget(lbl_elev)
        
        layout.addWidget(info_panel)

        self.figure = Figure()
        self.canvas = FigureCanvas(self.figure)
        layout.addWidget(self.canvas)
        
        self._plot_graph(x_data, y_data)

    def _plot_graph(self, x, y):
        ax = self.figure.add_subplot(111)
        
        ax.fill_between(x, y, min(y), color="skyblue", alpha=0.4)
        ax.plot(x, y, color="steelblue", linewidth=2)
        
        ax.plot(x[0], y[0], 'go', label='Start')
        ax.plot(x[-1], y[-1], 'ro', label='End')
        
        ax.set_title("Cross Section Profile", fontsize=12, fontweight='bold')
        ax.set_xlabel("Distance (m)")
        ax.set_ylabel("Elevation (Z)")
        ax.grid(True, linestyle='--', alpha=0.7)
        ax.legend()
        
        self.canvas.draw()
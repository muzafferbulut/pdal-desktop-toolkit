from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QDoubleSpinBox, QDialogButtonBox, QFormLayout
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon

class ContourDialog(QDialog):

    def __init__(self, min_z, max_z, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Generate Contour Lines")
        self.setWindowIcon(QIcon("ui/resources/icons/layer_shape.png"))
        self.resize(350, 200)
        
        layout = QVBoxLayout(self)
        
        info = QLabel(f"<b>Elevation Range:</b> {min_z:.2f} m - {max_z:.2f} m")
        info.setStyleSheet("background-color: #f0f0f0; padding: 8px; border-radius: 4px;")
        layout.addWidget(info)
        
        form = QFormLayout()
        
        self.spin_interval = QDoubleSpinBox()
        self.spin_interval.setRange(0.1, 1000.0)
        self.spin_interval.setValue(1.0)
        self.spin_interval.setSuffix(" m")
        
        self.spin_start = QDoubleSpinBox()
        self.spin_start.setRange(-10000, 10000)
        self.spin_start.setValue(min_z)
        self.spin_start.setSuffix(" m")

        form.addRow("Contour Interval:", self.spin_interval)
        form.addRow("Start Elevation:", self.spin_start)
        
        layout.addLayout(form)
        
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        
    def get_params(self):
        return self.spin_interval.value(), self.spin_start.value()
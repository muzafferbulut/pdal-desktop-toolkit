from PyQt5.QtWidgets import QDialog, QVBoxLayout, QLabel, QDoubleSpinBox, QDialogButtonBox, QFormLayout
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon

class VolumeDialog(QDialog):
    
    def __init__(self, min_z, max_z, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Volume & Cut/Fill Calculation")
        self.setWindowIcon(QIcon("ui/resources/icons/calculator.png"))
        self.resize(350, 180)
        
        layout = QVBoxLayout(self)
        
        info_label = QLabel(f"<b>Layer Elevation Range:</b><br>Min: {min_z:.2f} m | Max: {max_z:.2f} m")
        info_label.setStyleSheet("background-color: #f0f0f0; padding: 10px; border-radius: 5px;")
        layout.addWidget(info_label)
        
        form = QFormLayout()
        
        self.spin_z = QDoubleSpinBox()
        self.spin_z.setRange(-10000, 10000)
        self.spin_z.setValue(min_z)
        self.spin_z.setDecimals(3)
        self.spin_z.setSuffix(" m")
        
        form.addRow("Reference Base Height (Z):", self.spin_z)
        layout.addLayout(form)
        
        layout.addWidget(QLabel("<i>Calculates the volume between the surface and this base plane.</i>"))

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        
    def get_base_height(self):
        return self.spin_z.value()
"""Dialog for configuring volume and cut/fill calculation."""

from __future__ import annotations

from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QVBoxLayout,
)

from ui.icon_provider import get_icon


class VolumeDialog(QDialog):

    def __init__(self, min_z, max_z, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Volume & Cut/Fill Calculation")
        self.setWindowIcon(get_icon("volume.png"))
        self.resize(350, 180)

        layout = QVBoxLayout(self)

        info_label = QLabel(
            f"<b>Layer Elevation Range:</b><br>Min: {min_z:.2f} m | Max: {max_z:.2f} m"
        )
        info_label.setProperty("role", "info-card")
        layout.addWidget(info_label)

        form = QFormLayout()

        self.spin_z = QDoubleSpinBox()
        self.spin_z.setRange(-10000, 10000)
        self.spin_z.setValue(min_z)
        self.spin_z.setDecimals(3)
        self.spin_z.setSuffix(" m")

        form.addRow("Reference Base Height (Z):", self.spin_z)
        layout.addLayout(form)

        hint_label = QLabel(
            "Calculates the prism volume between the surface and this reference plane."
        )
        hint_label.setProperty("role", "subtitle")
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_base_height(self):
        return self.spin_z.value()

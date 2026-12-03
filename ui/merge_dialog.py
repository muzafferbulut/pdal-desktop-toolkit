from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
)


class MergeDialog(QDialog):

    def __init__(self, available_layers, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Merge Layers")
        self.resize(400, 500)
        self.available_layers = available_layers
        self.selected_files = []
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout()
        self.setLayout(layout)

        layout.addWidget(QLabel("Select layers to merge (Ctrl+Click for multiple):"))

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QListWidget.MultiSelection)

        for path, name in self.available_layers.items():
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, path)
            item.setToolTip(str(path))
            self.list_widget.addItem(item)

        layout.addWidget(self.list_widget)

        layout.addWidget(QLabel("New Layer Name:"))
        self.name_input = QLineEdit("Merged_Point_Cloud")
        layout.addWidget(self.name_input)

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        self.button_box.accepted.connect(self._on_accept)
        self.button_box.rejected.connect(self.reject)
        self.button_box.button(QDialogButtonBox.Ok).setText("Merge")
        layout.addWidget(self.button_box)

    def _on_accept(self):
        self.selected_files = [
            item.data(Qt.UserRole) for item in self.list_widget.selectedItems()
        ]

        if len(self.selected_files) < 2:
            QMessageBox.warning(
                self, "Warning", "Please select at least 2 layers to merge."
            )
            return

        if not self.name_input.text().strip():
            QMessageBox.warning(
                self, "Warning", "Please enter a name for the merged layer."
            )
            return

        self.accept()

    def get_files(self):
        return self.selected_files

    def get_output_name(self):
        return self.name_input.text().strip()

from PyQt5.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QListWidget,
    QDialogButtonBox,
    QListWidgetItem,
    QMessageBox,
    QLabel,
    QLineEdit
)
from PyQt5.QtCore import Qt

class MergeDialog(QDialog):

    def __init__(self, available_layers, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Katmanları Birleştir")
        self.resize(400, 500)
        self.available_layers = available_layers
        self.selected_files = []
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout()
        self.setLayout(layout)

        layout.addWidget(QLabel("Birleştirilecek katmanları seçin (Ctrl+Tık ile çoklu):"))

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QListWidget.MultiSelection)

        for path, name in self.available_layers.items():
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, path)
            self.list_widget.addItem(item)

        layout.addWidget(self.list_widget)
        
        layout.addWidget(QLabel("Yeni Katman Adı:"))
        self.name_input = QLineEdit("Merged_Point_Cloud")
        layout.addWidget(self.name_input)

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel
        )
        self.button_box.accepted.connect(self._on_accept)
        self.button_box.rejected.connect(self.reject)
        self.button_box.button(QDialogButtonBox.Ok).setText("Birleştir")
        layout.addWidget(self.button_box)

    def _on_accept(self):
        self.selected_files = []
        for item in self.list_widget.selectedItems():
            self.selected_files.append(item.data(Qt.UserRole))

        if len(self.selected_files) < 2:
            QMessageBox.warning(
                self, "Uyarı", "Lütfen birleştirmek için en az 2 katman seçin."
            )
            return
            
        if not self.name_input.text().strip():
             QMessageBox.warning(self, "Uyarı", "Lütfen yeni katman için bir isim girin.")
             return

        self.accept()

    def get_files(self):
        return self.selected_files
    
    def get_output_name(self):
        return self.name_input.text().strip()
"""Layer metadata summary panel with empty state and clipboard copy support."""

from __future__ import annotations

from typing import Any, Dict, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont, QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QShortcut,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class MetadataPanel(QWidget):

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(self.layout)

        self.summary_metadata_table = self._setup_table()
        self.layout.addWidget(self.summary_metadata_table)

        self._copy_shortcut = QShortcut(QKeySequence.Copy, self.summary_metadata_table)
        self._copy_shortcut.setContext(Qt.WidgetShortcut)
        self._copy_shortcut.activated.connect(self._copy_selected_value)

        self.clear_metadata()

    def _setup_table(self) -> QTableWidget:
        table = QTableWidget()
        table.setColumnCount(2)
        table.setHorizontalHeaderLabels(["Properties", "Value"])
        table.horizontalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.setAccessibleName("Layer Metadata Properties")
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(self._show_context_menu)
        return table

    def _show_context_menu(self, position):
        item = self.summary_metadata_table.itemAt(position)
        if not item:
            return
        menu = QMenu(self)
        act_copy = menu.addAction("Copy Value (Ctrl+C)")
        if menu.exec_(self.summary_metadata_table.mapToGlobal(position)) == act_copy:
            self._copy_selected_value()

    def _copy_selected_value(self):
        row = self.summary_metadata_table.currentRow()
        if row < 0:
            return
        val_item = self.summary_metadata_table.item(row, 1)
        if val_item is None:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(val_item.text())

    def update_metadata(self, file_name: str, summary_metadata: Dict[str, Any]):
        points = summary_metadata.get("points", "N/A")
        is_compressed = summary_metadata.get("is_compressed")
        crs_name = summary_metadata.get("crs_name", "N/A")
        epsg = summary_metadata.get("epsg", "N/A")
        software = summary_metadata.get("software_id", "N/A")
        x_range = summary_metadata.get("x_range")
        y_range = summary_metadata.get("y_range")
        z_range = summary_metadata.get("z_range")
        unit = summary_metadata.get("unit")

        self.summary_metadata_table.setRowCount(0)

        data_to_display = [
            ("Filename", file_name),
            ("Points", f"{points:,}" if isinstance(points, int) else points),
            ("Compressed", is_compressed),
            ("Software", software),
            ("CRS Name", crs_name),
            ("EPSG Code", epsg),
            ("Unit", unit),
            ("X Range", x_range),
            ("Y Range", y_range),
            ("Z Range", z_range),
        ]

        self.summary_metadata_table.setRowCount(len(data_to_display))
        bold_font = QFont()
        bold_font.setBold(True)

        for row, (key, value) in enumerate(data_to_display):
            key_item = QTableWidgetItem(key)
            value_item = QTableWidgetItem(str(value))
            key_item.setFont(bold_font)
            self.summary_metadata_table.setItem(row, 0, key_item)
            self.summary_metadata_table.setItem(row, 1, value_item)

    def clear_metadata(self):
        self.summary_metadata_table.clearContents()
        self.summary_metadata_table.setRowCount(1)
        self.summary_metadata_table.setItem(0, 0, QTableWidgetItem("Status"))
        self.summary_metadata_table.setItem(
            0, 1, QTableWidgetItem("No layer selected")
        )

"""Accessible, searchable PDAL processing toolbox panel."""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import core.tools.implementations  # noqa: F401
from core.tools.registry import ToolRegistry
from ui.icon_provider import get_icon


class ToolboxPanel(QWidget):

    tool_selected = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(4)
        self.setLayout(self.layout)
        self._setup_toolbox_ui()

    def _setup_toolbox_ui(self):
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search tools...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setAccessibleName("Search PDAL Tools")
        self.search_input.textChanged.connect(self._filter_tree)
        self.layout.addWidget(self.search_input)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setAccessibleName("PDAL Processing Toolbox")
        self._populate_tree_dynamic()
        self.layout.addWidget(self.tree)

        self.tree.itemClicked.connect(self._on_tree_item_clicked)
        self.tree.itemActivated.connect(self._on_tree_item_activated)

    def _populate_tree_dynamic(self):
        """Populate categorized tools registered in ToolRegistry."""
        cat_icon = get_icon("toolbox.png")
        tool_icon = get_icon("tool.png")

        registered_tools = ToolRegistry.get_all_tools()
        groups: dict[str, list] = {}

        for _name, tool_cls in registered_tools.items():
            category = getattr(tool_cls, "group", "Other")
            groups.setdefault(category, []).append(tool_cls)

        for category_name, tools_in_cat in groups.items():
            cat_item = QTreeWidgetItem([category_name])
            cat_item.setIcon(0, cat_icon)
            cat_item.setData(0, Qt.UserRole, "category")
            self.tree.addTopLevelItem(cat_item)
            cat_item.setExpanded(False)

            for tool_cls in tools_in_cat:
                tool_name = tool_cls.name
                tool_item = QTreeWidgetItem([tool_name])
                tool_item.setIcon(0, tool_icon)
                tool_item.setToolTip(0, getattr(tool_cls, "description", ""))
                tool_item.setData(0, Qt.UserRole, "tool")
                tool_item.setData(0, Qt.UserRole + 1, tool_name)
                cat_item.addChild(tool_item)

    def _filter_tree(self, query: str):
        """Filter tool categories and items live by search query."""
        needle = query.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            cat_item = self.tree.topLevelItem(i)
            any_visible = False
            for j in range(cat_item.childCount()):
                child = cat_item.child(j)
                match = (
                    not needle
                    or needle in child.text(0).lower()
                    or needle in child.toolTip(0).lower()
                    or needle in cat_item.text(0).lower()
                )
                child.setHidden(not match)
                if match:
                    any_visible = True
            cat_item.setHidden(not any_visible)
            if needle and any_visible:
                cat_item.setExpanded(True)

    def _on_tree_item_clicked(self, item: QTreeWidgetItem, column: int):
        if item.data(0, Qt.UserRole) == "category":
            item.setExpanded(not item.isExpanded())
        else:
            self.tool_selected.emit(item.text(0))

    def _on_tree_item_activated(self, item: QTreeWidgetItem, column: int):
        """Support keyboard Enter/Return activation on focused tree items."""
        if item.data(0, Qt.UserRole) == "category":
            item.setExpanded(not item.isExpanded())
        else:
            self.tool_selected.emit(item.text(0))

"""Abstract base theme generating accessible QSS with semantic design tokens."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict


class BaseTheme(ABC):

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    @abstractmethod
    def palette(self) -> Dict[str, Any]:
        pass

    @property
    @abstractmethod
    def three_d_background(self) -> Dict[str, str]:
        pass

    @property
    @abstractmethod
    def map_style(self) -> str:
        pass

    def resolved_palette(self) -> Dict[str, str]:
        """Return palette merged with safe semantic defaults for all design tokens."""
        colors = dict(self.palette)
        defaults = {
            "surface_card": colors.get("background_alt", colors["background"]),
            "text_muted": colors["text"],
            "divider": colors["border"],
            "disabled_text": colors.get("text_muted", "#888888"),
            "focus_ring": colors["primary"],
            "status_error": "#dc2626",
            "status_warning": "#d97706",
            "status_info": colors["primary"],
            "contour_color": colors["text"],
            "plot_bg": colors["background"],
            "plot_fg": colors["text"],
            "plot_grid": colors["border"],
            "plot_accent": colors["primary"],
        }
        for key, val in defaults.items():
            colors.setdefault(key, val)
        return colors

    def get_stylesheet(self) -> str:
        colors = self.resolved_palette()

        base_css = """
        QWidget {
            background-color: %(background)s;
            color: %(text)s;
            font-family: 'Segoe UI', sans-serif;
            font-size: 9pt;
            selection-background-color: %(selection_bg)s;
            selection-color: %(selection_text)s;
        }
        QLabel[role="title"] {
            font-size: 14pt;
            font-weight: 700;
            color: %(text)s;
        }
        QLabel[role="subtitle"] {
            font-size: 9pt;
            color: %(text_muted)s;
        }
        QLabel[role="info-card"] {
            background-color: %(surface_card)s;
            color: %(text)s;
            border: 1px solid %(border)s;
            border-radius: 5px;
            padding: 8px 10px;
        }
        QLabel[role="form-label"] {
            font-weight: 600;
            color: %(text)s;
        }
        QFrame[role="divider"] {
            background-color: %(divider)s;
            max-height: 1px;
        }
        QPushButton {
            background-color: %(button_bg)s;
            color: %(text)s;
            border: 1px solid %(border)s;
            border-radius: 4px;
            padding: 6px 16px;
            min-height: 20px;
            margin: 2px;
        }
        QPushButton:hover {
            background-color: %(button_hover)s;
            border: 1px solid %(primary)s;
        }
        QPushButton:focus {
            border: 1px solid %(primary)s;
        }
        QPushButton:pressed {
            background-color: %(button_pressed)s;
        }
        QPushButton:disabled {
            color: %(disabled_text)s;
            background-color: %(background_alt)s;
        }
        QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit {
            background-color: %(input_bg)s;
            color: %(text)s;
            border: 1px solid %(border)s;
            border-radius: 4px;
            padding: 5px 8px;
            min-height: 20px;
        }
        QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
        QTextEdit:focus, QPlainTextEdit:focus {
            border: 1px solid %(primary)s;
        }
        QComboBox {
            border: 1px solid %(border)s;
            border-radius: 4px;
            padding: 4px 8px;
            background-color: %(input_bg)s;
            color: %(text)s;
            min-height: 20px;
        }
        QComboBox:focus {
            border: 1px solid %(primary)s;
        }
        QComboBox::drop-down {
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 20px;
            border-left-width: 0px;
        }
        QCheckBox:focus {
            border: 1px solid %(primary)s;
            border-radius: 3px;
        }
        QDockWidget {
            border: 1px solid %(border)s;
        }
        QDockWidget::title {
            background-color: %(header_bg)s;
            color: %(header_text)s;
            padding: 8px 12px;
            border-bottom: 2px solid %(primary)s;
            font-weight: 600;
        }
        QDockWidget > QWidget {
            border: 1px solid %(border)s;
        }
        QToolBar {
            background-color: %(header_bg)s;
            border-bottom: 1px solid %(border)s;
            padding: 5px;
            spacing: 10px;
        }
        QToolButton {
            background-color: transparent;
            color: %(text)s;
            border: 1px solid transparent;
            border-radius: 4px;
            padding: 6px;
        }
        QToolButton:hover {
            background-color: %(button_hover)s;
        }
        QToolButton:focus {
            border: 1px solid %(primary)s;
        }
        QTreeWidget, QListWidget, QTableWidget {
            background-color: %(input_bg)s;
            color: %(text)s;
            border: 1px solid %(border)s;
            alternate-background-color: %(background_alt)s;
        }
        QTreeWidget::item, QListWidget::item, QTableWidget::item {
            padding: 2px 4px;
            margin: 0px;
        }
        QHeaderView::section {
            background-color: %(header_bg)s;
            color: %(header_text)s;
            border: none;
            border-right: 1px solid %(border)s;
            border-bottom: 1px solid %(border)s;
            padding: 6px 10px;
            font-weight: bold;
        }
        QGroupBox {
            border: 1px solid %(border)s;
            border-radius: 6px;
            margin-top: 24px;
            padding-top: 10px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 10px;
            padding: 0 5px;
            color: %(primary)s;
            font-weight: bold;
        }
        QTabWidget::pane {
            border: 1px solid %(border)s;
            background-color: %(background)s;
            top: -1px;
        }
        QTabBar::tab {
            background-color: %(background_alt)s;
            color: %(text)s;
            border: 1px solid %(border)s;
            padding: 8px 24px;
            min-width: 60px;
        }
        QTabBar::tab:selected {
            background-color: %(background)s;
            border-bottom: 2px solid %(primary)s;
            padding-bottom: 6px;
            color: %(primary)s;
            font-weight: bold;
        }
        QTabBar::tab:!selected:hover {
            background-color: %(button_hover)s;
        }
        QMenuBar {
            background-color: %(header_bg)s;
            color: %(header_text)s;
            padding: 4px;
            border-bottom: 1px solid %(border)s;
        }
        QMenuBar::item {
            padding: 6px 12px;
            margin-right: 4px;
            border-radius: 4px;
        }
        QMenuBar::item:selected {
            background-color: %(button_hover)s;
        }
        QMenu {
            background-color: %(background)s;
            color: %(text)s;
            border: 1px solid %(border)s;
            padding: 4px;
        }
        QMenu::item {
            padding: 6px 24px 6px 10px;
            border-radius: 4px;
        }
        QMenu::item:selected {
            background-color: %(selection_bg)s;
            color: %(selection_text)s;
        }
        QProgressBar {
            text-align: center;
            color: %(text)s;
            border: 1px solid %(border)s;
            border-radius: 4px;
            background-color: %(background_alt)s;
            height: 18px;
        }
        QProgressBar::chunk {
            background-color: %(primary)s;
            border-radius: 3px;
        }
        """

        return base_css % colors

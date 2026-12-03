"""Persistent application settings and multi-monitor safe window geometry management."""

from __future__ import annotations

from typing import Iterable, Tuple

from PyQt5.QtCore import QRect, QSettings
from PyQt5.QtGui import QGuiApplication
from PyQt5.QtWidgets import QMainWindow


def clamp_rect_to_screens(
    window_rect: QRect,
    screen_geometries: Iterable[QRect],
    primary_geometry: QRect,
) -> Tuple[QRect, bool]:
    """Ensure a restored window rect intersects an available screen; otherwise clamp onto primary."""
    screens = list(screen_geometries)
    for screen_rect in screens:
        intersection = window_rect.intersected(screen_rect)
        if intersection.width() >= 100 and intersection.height() >= 80:
            return window_rect, False

    width = min(window_rect.width(), primary_geometry.width())
    height = min(window_rect.height(), primary_geometry.height())
    x = primary_geometry.x() + max(0, (primary_geometry.width() - width) // 2)
    y = primary_geometry.y() + max(0, (primary_geometry.height() - height) // 2)
    return QRect(x, y, width, height), True


class SettingsManager:
    """Manages persistent UI state, theme preference, and last working directory."""

    ORGANIZATION_NAME = "PDALToolkit"
    APPLICATION_NAME = "DesktopApp"
    SCHEMA_VERSION = 1

    def __init__(self) -> None:
        self.settings = QSettings(self.ORGANIZATION_NAME, self.APPLICATION_NAME)
        if not self.settings.contains("schema_version"):
            self.settings.setValue("schema_version", self.SCHEMA_VERSION)

    def save_window_state(self, window: QMainWindow) -> None:
        """Persist window geometry and dock layout."""
        self.settings.beginGroup("MainWindow")
        self.settings.setValue("geometry", window.saveGeometry())
        self.settings.setValue("state", window.saveState())
        self.settings.endGroup()

    def load_window_state(self, window: QMainWindow) -> None:
        """Restore window geometry safely within currently connected monitors."""
        self.settings.beginGroup("MainWindow")
        geometry = self.settings.value("geometry")
        state = self.settings.value("state")
        self.settings.endGroup()

        if geometry:
            window.restoreGeometry(geometry)
            self._ensure_on_screen(window)
        if state:
            window.restoreState(state)

    @staticmethod
    def _ensure_on_screen(window: QMainWindow) -> None:
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        if not screens or primary is None:
            return
        available = [s.availableGeometry() for s in screens]
        safe_rect, adjusted = clamp_rect_to_screens(
            window.frameGeometry(), available, primary.availableGeometry()
        )
        if adjusted:
            window.setGeometry(safe_rect)

    def save_theme(self, theme_name: str) -> None:
        self.settings.setValue("theme", theme_name)

    def load_theme(self, default: str = "Light Theme") -> str:
        return str(self.settings.value("theme", default))

    def save_last_dir(self, path: str) -> None:
        self.settings.setValue("last_dir", path)

    def get_last_dir(self) -> str:
        return str(self.settings.value("last_dir", ""))

"""Centralized theme registry and observer notification manager."""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Type

from PyQt5.QtWidgets import QApplication

from core.logger import get_logger

from .base import BaseTheme
from .styles import (
    DarkTheme,
    ForestTheme,
    HighContrastTheme,
    LightTheme,
    MidnightTheme,
    OceanicTheme,
    SolarTheme,
)

_log = get_logger("themes.manager")


class ThemeManager:
    _themes: Dict[str, Type[BaseTheme]] = {
        LightTheme.name: LightTheme,
        DarkTheme.name: DarkTheme,
        HighContrastTheme.name: HighContrastTheme,
        OceanicTheme.name: OceanicTheme,
        ForestTheme.name: ForestTheme,
        MidnightTheme.name: MidnightTheme,
        SolarTheme.name: SolarTheme,
    }
    _observers: List[Callable[[BaseTheme], None]] = []
    _current_theme: Optional[BaseTheme] = None

    @classmethod
    def get_theme_names(cls) -> List[str]:
        return list(cls._themes.keys())

    @classmethod
    def get_theme(cls, theme_name: str) -> BaseTheme:
        theme_cls = cls._themes.get(theme_name)
        if not theme_cls:
            raise KeyError(f"Unknown theme: {theme_name!r}")
        return theme_cls()

    @classmethod
    def get_current_theme(cls) -> Optional[BaseTheme]:
        return cls._current_theme

    @classmethod
    def add_observer(cls, callback_func: Callable[[BaseTheme], None]) -> None:
        if callback_func not in cls._observers:
            cls._observers.append(callback_func)

    @classmethod
    def remove_observer(cls, callback_func: Callable[[BaseTheme], None]) -> None:
        try:
            cls._observers.remove(callback_func)
        except ValueError:
            pass

    @classmethod
    def apply_theme(cls, theme_name: str) -> None:
        theme_cls = cls._themes.get(theme_name)
        if not theme_cls:
            _log.warning("Requested unknown theme: %s", theme_name)
            return

        theme_instance = theme_cls()
        cls._current_theme = theme_instance
        stylesheet = theme_instance.get_stylesheet()

        app = QApplication.instance()
        if app:
            app.setStyleSheet(stylesheet)

        for observer in list(cls._observers):
            try:
                observer(theme_instance)
            except Exception as exc:
                _log.warning("Theme observer callback failed: %s", exc)

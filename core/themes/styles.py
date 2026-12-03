"""WCAG AA compliant theme definitions with semantic design tokens."""

from __future__ import annotations

from core.themes.base import BaseTheme


class LightTheme(BaseTheme):
    name = "Light Theme"

    @property
    def palette(self):
        return {
            "background": "#ffffff",
            "background_alt": "#f3f4f6",
            "surface_card": "#f3f4f6",
            "text": "#1f2937",
            "text_muted": "#4b5563",
            "disabled_text": "#6b7280",
            "primary": "#005fa3",
            "focus_ring": "#005fa3",
            "border": "#cbd5e1",
            "divider": "#d1d5db",
            "input_bg": "#ffffff",
            "button_bg": "#f3f4f6",
            "button_hover": "#e5e7eb",
            "button_pressed": "#d1d5db",
            "header_bg": "#eef2f6",
            "header_text": "#1f2937",
            "selection_bg": "#dbeafe",
            "selection_text": "#004b87",
            "status_error": "#b91c1c",
            "status_warning": "#b45309",
            "status_info": "#005fa3",
            "contour_color": "#111827",
            "plot_bg": "#ffffff",
            "plot_fg": "#1f2937",
            "plot_grid": "#cbd5e1",
            "plot_accent": "#005fa3",
        }

    @property
    def three_d_background(self):
        return {"top": "#BBE2F1", "bottom": "#42535C"}

    @property
    def map_style(self):
        return "osm"


class DarkTheme(BaseTheme):
    name = "Dark Modern"

    @property
    def palette(self):
        return {
            "background": "#1f2226",
            "background_alt": "#2b2f36",
            "surface_card": "#2b2f36",
            "text": "#e6edf3",
            "text_muted": "#9ca3af",
            "disabled_text": "#8b949e",
            "primary": "#58c4ff",
            "focus_ring": "#58c4ff",
            "border": "#4b5563",
            "divider": "#3d444d",
            "input_bg": "#2b2f36",
            "button_bg": "#323740",
            "button_hover": "#3f4652",
            "button_pressed": "#4d5563",
            "header_bg": "#16181c",
            "header_text": "#f0f6fc",
            "selection_bg": "#094771",
            "selection_text": "#ffffff",
            "status_error": "#f87171",
            "status_warning": "#fbbf24",
            "status_info": "#58c4ff",
            "contour_color": "#ffffff",
            "plot_bg": "#1f2226",
            "plot_fg": "#e6edf3",
            "plot_grid": "#4b5563",
            "plot_accent": "#58c4ff",
        }

    @property
    def three_d_background(self):
        return {"top": "#1e1e1e", "bottom": "#000000"}

    @property
    def map_style(self):
        return "carto_dark"


class HighContrastTheme(BaseTheme):
    name = "High Contrast"

    @property
    def palette(self):
        return {
            "background": "#000000",
            "background_alt": "#121212",
            "surface_card": "#121212",
            "text": "#ffffff",
            "text_muted": "#e5e5e5",
            "disabled_text": "#bdbdbd",
            "primary": "#ffff00",
            "focus_ring": "#00ffff",
            "border": "#ffffff",
            "divider": "#ffffff",
            "input_bg": "#000000",
            "button_bg": "#000000",
            "button_hover": "#262626",
            "button_pressed": "#404040",
            "header_bg": "#000000",
            "header_text": "#ffff00",
            "selection_bg": "#ffff00",
            "selection_text": "#000000",
            "status_error": "#ff6b6b",
            "status_warning": "#ffff00",
            "status_info": "#00ffff",
            "contour_color": "#ffff00",
            "plot_bg": "#000000",
            "plot_fg": "#ffffff",
            "plot_grid": "#808080",
            "plot_accent": "#ffff00",
        }

    @property
    def three_d_background(self):
        return {"top": "#000000", "bottom": "#000000"}

    @property
    def map_style(self):
        return "carto_dark"


class OceanicTheme(BaseTheme):
    name = "Oceanic Pro"

    @property
    def palette(self):
        return {
            "background": "#0f172a",
            "background_alt": "#1e293b",
            "surface_card": "#1e293b",
            "text": "#f1f5f9",
            "text_muted": "#94a3b8",
            "disabled_text": "#94a3b8",
            "primary": "#38bdf8",
            "focus_ring": "#7dd3fc",
            "border": "#334155",
            "divider": "#334155",
            "input_bg": "#1e293b",
            "button_bg": "#273549",
            "button_hover": "#334155",
            "button_pressed": "#475569",
            "header_bg": "#020617",
            "header_text": "#38bdf8",
            "selection_bg": "#0369a1",
            "selection_text": "#ffffff",
            "status_error": "#f87171",
            "status_warning": "#fbbf24",
            "status_info": "#38bdf8",
            "contour_color": "#e0f2fe",
            "plot_bg": "#0f172a",
            "plot_fg": "#f1f5f9",
            "plot_grid": "#334155",
            "plot_accent": "#38bdf8",
        }

    @property
    def three_d_background(self):
        return {"top": "#0f172a", "bottom": "#020617"}

    @property
    def map_style(self):
        return "carto_dark"


class ForestTheme(BaseTheme):
    name = "Forest Pro"

    @property
    def palette(self):
        return {
            "background": "#131d19",
            "background_alt": "#1d2b24",
            "surface_card": "#1d2b24",
            "text": "#e8f5e9",
            "text_muted": "#9eb5a3",
            "disabled_text": "#9eb5a3",
            "primary": "#66bb6a",
            "focus_ring": "#81c784",
            "border": "#2e4c36",
            "divider": "#2e4c36",
            "input_bg": "#1d2b24",
            "button_bg": "#243b2c",
            "button_hover": "#2f4f3a",
            "button_pressed": "#3d6648",
            "header_bg": "#0b120f",
            "header_text": "#66bb6a",
            "selection_bg": "#1b5e20",
            "selection_text": "#ffffff",
            "status_error": "#f87171",
            "status_warning": "#fbbf24",
            "status_info": "#66bb6a",
            "contour_color": "#dcfce7",
            "plot_bg": "#131d19",
            "plot_fg": "#e8f5e9",
            "plot_grid": "#2e4c36",
            "plot_accent": "#66bb6a",
        }

    @property
    def three_d_background(self):
        return {"top": "#1b2e25", "bottom": "#050a08"}

    @property
    def map_style(self):
        return "carto_dark"


class MidnightTheme(BaseTheme):
    name = "Midnight Pro"

    @property
    def palette(self):
        return {
            "background": "#0f0c29",
            "background_alt": "#1b1638",
            "surface_card": "#1b1638",
            "text": "#ede9fe",
            "text_muted": "#b8a9d9",
            "disabled_text": "#a799c9",
            "primary": "#c084fc",
            "focus_ring": "#d8b4fe",
            "border": "#4c1d95",
            "divider": "#3b1775",
            "input_bg": "#1e1942",
            "button_bg": "#2e1a5e",
            "button_hover": "#432482",
            "button_pressed": "#5b21b6",
            "header_bg": "#070518",
            "header_text": "#c084fc",
            "selection_bg": "#6d28d9",
            "selection_text": "#ffffff",
            "status_error": "#f87171",
            "status_warning": "#fbbf24",
            "status_info": "#c084fc",
            "contour_color": "#f3e8ff",
            "plot_bg": "#0f0c29",
            "plot_fg": "#ede9fe",
            "plot_grid": "#4c1d95",
            "plot_accent": "#c084fc",
        }

    @property
    def three_d_background(self):
        return {"top": "#000000", "bottom": "#240046"}

    @property
    def map_style(self):
        return "carto_dark"


class SolarTheme(BaseTheme):
    name = "Solar Pro"

    @property
    def palette(self):
        return {
            "background": "#002b36",
            "background_alt": "#073642",
            "surface_card": "#073642",
            "text": "#d5e1e1",
            "text_muted": "#93a1a1",
            "disabled_text": "#93a1a1",
            "primary": "#eab308",
            "focus_ring": "#fde047",
            "border": "#586e75",
            "divider": "#475c63",
            "input_bg": "#073642",
            "button_bg": "#13424f",
            "button_hover": "#1d5566",
            "button_pressed": "#073642",
            "header_bg": "#001e26",
            "header_text": "#fb923c",
            "selection_bg": "#0f766e",
            "selection_text": "#ffffff",
            "status_error": "#f87171",
            "status_warning": "#fbbf24",
            "status_info": "#38bdf8",
            "contour_color": "#fef3c7",
            "plot_bg": "#002b36",
            "plot_fg": "#d5e1e1",
            "plot_grid": "#586e75",
            "plot_accent": "#eab308",
        }

    @property
    def three_d_background(self):
        return {"top": "#002b36", "bottom": "#073642"}

    @property
    def map_style(self):
        return "carto_dark"

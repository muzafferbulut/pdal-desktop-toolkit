"""Unit tests for WCAG AA theme contrast, focus accessibility, modular tools, and IconProvider."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
import PyQt5.QtWebEngineWidgets  # noqa: E402, F401

import core.tools.implementations  # noqa: E402, F401
from core.paths import get_icon_path  # noqa: E402
from core.themes.contrast import contrast_ratio  # noqa: E402
from core.themes.manager import ThemeManager  # noqa: E402
from core.tools.registry import ToolRegistry  # noqa: E402
from ui.contour_dialog import ContourDialog  # noqa: E402
from ui.crop_dialog import CropDialog  # noqa: E402
from ui.icon_provider import get_icon, resolve_icon_filename  # noqa: E402
from ui.metadata_panel import MetadataPanel  # noqa: E402
from ui.model_dialog import ModelDialog  # noqa: E402
from ui.toolbox_panel import ToolboxPanel  # noqa: E402
from ui.volume_dialog import VolumeDialog  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class TestThemesWcagAndAccessibility(unittest.TestCase):
    def test_all_themes_meet_wcag_aa_contrast(self) -> None:
        theme_names = ThemeManager.get_theme_names()
        self.assertGreaterEqual(len(theme_names), 7)

        pairs = [
            ("text", "background"),
            ("text", "input_bg"),
            ("text", "button_bg"),
            ("text", "surface_card"),
            ("text_muted", "background"),
            ("header_text", "header_bg"),
            ("selection_text", "selection_bg"),
            ("primary", "background"),
        ]

        for name in theme_names:
            theme = ThemeManager.get_theme(name)
            palette = theme.resolved_palette()
            for fg_key, bg_key in pairs:
                ratio = contrast_ratio(palette[fg_key], palette[bg_key])
                self.assertGreaterEqual(
                    ratio,
                    4.5,
                    f"Theme '{name}' failed WCAG AA for {fg_key} ({palette[fg_key]}) "
                    f"on {bg_key} ({palette[bg_key]}): ratio={ratio:.2f}",
                )

    def test_stylesheets_preserve_focus_rings_and_omit_outline_none(self) -> None:
        for name in ThemeManager.get_theme_names():
            css = ThemeManager.get_theme(name).get_stylesheet()
            self.assertNotIn("outline: none", css.lower())
            self.assertIn("QPushButton:focus", css)
            self.assertIn("QLineEdit:focus", css)
            self.assertIn("QComboBox:focus", css)
            self.assertIn('QLabel[role="info-card"]', css)


class TestModularToolsAndIconProvider(unittest.TestCase):
    def test_all_27_tools_strictly_return_list_of_dicts(self) -> None:
        tools = ToolRegistry.get_all_tools()
        self.assertEqual(len(tools), 27)
        for name, tool_cls in tools.items():
            inst = tool_cls()
            defaults = inst.get_default_params()
            params = {
                k: (v[0] if isinstance(v, list) and v else v)
                for k, v in defaults.items()
            }
            stages = inst.build_config(params)
            self.assertIsInstance(stages, list, f"{name} must return list[dict]")
            self.assertTrue(all(isinstance(s, dict) for s in stages))

    def test_icon_provider_resolves_standard_and_legacy_missing_aliases(self) -> None:
        for alias in ("layer_shape.png", "chart.png", "calculator.png"):
            resolved = resolve_icon_filename(alias)
            self.assertTrue(get_icon_path(resolved).is_file(), f"Missing target for {alias}")
            self.assertFalse(get_icon(alias).isNull())

        for icon_name in (
            "app.png",
            "open.png",
            "export.png",
            "volume.png",
            "contour.png",
            "profile_tool.png",
            "database.png",
            "toolbox.png",
            "tool.png",
        ):
            self.assertFalse(get_icon(icon_name).isNull(), f"Icon {icon_name} loaded as null")


class TestUiAccessibilityPanelsAndDialogs(unittest.TestCase):
    def test_toolbox_search_filters_categories_and_tools(self) -> None:
        panel = ToolboxPanel()
        panel.search_input.setText("smrf")
        visible_tools = []
        for i in range(panel.tree.topLevelItemCount()):
            cat = panel.tree.topLevelItem(i)
            if not cat.isHidden():
                for j in range(cat.childCount()):
                    child = cat.child(j)
                    if not child.isHidden():
                        visible_tools.append(child.text(0))
        self.assertTrue(any("SMRF" in t for t in visible_tools))
        self.assertLess(len(visible_tools), 5)
        panel.close()

    def test_metadata_panel_empty_state_and_update(self) -> None:
        panel = MetadataPanel()
        self.assertEqual(panel.summary_metadata_table.item(0, 1).text(), "No layer selected")
        panel.update_metadata("sample.laz", {"points": 12345, "epsg": 32635})
        self.assertEqual(panel.summary_metadata_table.item(1, 1).text(), "12,345")
        panel.close()

    def test_themed_dialogs_instantiate_without_hardcoded_light_styles(self) -> None:
        for dlg in (
            ContourDialog(0.0, 100.0),
            VolumeDialog(0.0, 100.0),
            CropDialog(),
            ModelDialog(),
        ):
            self.assertNotIn("#f0f0f0", dlg.styleSheet().lower())
            dlg.close()


if __name__ == "__main__":
    unittest.main()

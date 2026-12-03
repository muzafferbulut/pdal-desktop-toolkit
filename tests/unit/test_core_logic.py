"""Unit tests for core domain utilities, tool contracts, atomic writes, and platform helpers."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PyQt5.QtCore import QRect

import core.tools.implementations  # noqa: F401  (registers all tools)
from core.enums import Dimensions
from core.filter_worker import FilterWorker
from core.geo_utils import GeoUtils
from core.layer_context import LayerContext, PipelineStage
from core.paths import atomic_write_json, atomic_write_text, get_resource_path
from core.pdal_utils import extract_point_cloud_dict, parse_pdal_metadata
from core.pipeline_builder import PipelineBuilder
from core.render_utils import RenderUtils
from core.settings_manager import clamp_rect_to_screens
from core.tools.registry import ToolRegistry


class TestPdalUtilsAndTools(unittest.TestCase):
    def test_parse_pdal_metadata_accepts_dict_and_json_string(self) -> None:
        sample = {"metadata": {"readers.las": {"count": 42}}}
        self.assertEqual(parse_pdal_metadata(sample), sample)
        self.assertEqual(parse_pdal_metadata(json.dumps(sample)), sample)
        self.assertEqual(parse_pdal_metadata("not-json"), {})
        self.assertEqual(parse_pdal_metadata(None), {})

    def test_extract_point_cloud_dict_requires_all_three_rgb_channels(self) -> None:
        arr_partial = np.zeros(
            3, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Red", "u2")]
        )
        extracted = extract_point_cloud_dict(arr_partial)
        self.assertEqual(extracted["count"], 3)
        self.assertNotIn(Dimensions.RED, extracted)

        arr_full = np.zeros(
            2,
            dtype=[
                ("X", "f8"),
                ("Y", "f8"),
                ("Z", "f8"),
                ("Red", "u2"),
                ("Green", "u2"),
                ("Blue", "u2"),
                ("Classification", "u1"),
            ],
        )
        extracted_full = extract_point_cloud_dict(arr_full)
        self.assertIn(Dimensions.RED, extracted_full)
        self.assertIn(Dimensions.GREEN, extracted_full)
        self.assertIn(Dimensions.BLUE, extracted_full)
        self.assertIn(Dimensions.CLASSIFICATION, extracted_full)

    def test_all_registered_tools_produce_normalized_stage_lists(self) -> None:
        tools = ToolRegistry.get_all_tools()
        self.assertGreater(len(tools), 10)
        # Mutating returned dict must not affect internal registry.
        tools.clear()
        self.assertGreater(len(ToolRegistry.get_all_tools()), 10)

        for name, tool_cls in ToolRegistry.get_all_tools().items():
            inst = tool_cls()
            defaults = inst.get_default_params()
            concrete = {
                k: (v[0] if isinstance(v, list) and v else v)
                for k, v in defaults.items()
            }
            stage = PipelineBuilder.create_stage(name, concrete)
            self.assertIsNotNone(stage, f"Failed to build stage for {name}")
            assert stage is not None
            self.assertIsInstance(stage.config, list)
            self.assertTrue(all(isinstance(s, dict) for s in stage.stages))

    def test_multi_stage_tools_and_filter_worker_tag_extraction(self) -> None:
        smrf_extract = PipelineBuilder.create_stage(
            "SMRF (Simple Morph.)", {"action": "Extract Ground"}
        )
        assert smrf_extract is not None
        stages = smrf_extract.stages
        self.assertEqual(len(stages), 2)
        stages[-1]["tag"] = "batch_stage_0"
        self.assertEqual(FilterWorker._extract_stage_tag(stages), "batch_stage_0")
        self.assertEqual(
            FilterWorker._extract_stage_tag({"type": "filters.range", "tag": "t1"}), "t1"
        )

    def test_layer_context_redacts_secrets_on_export(self) -> None:
        ctx = LayerContext(
            "DB://host/public.pts",
            {"status": True},
            reader_config={
                "type": "readers.pgpointcloud",
                "connection": "host='localhost' password='my_secret'",
            },
        )
        ctx.add_stage(PipelineStage("SMRF", {}, {"type": "filters.smrf"}))
        self.assertTrue(ctx.is_dirty)

        exported = ctx.get_full_pipeline_json(redact_secrets=True)
        self.assertNotIn("my_secret", exported[0]["connection"])


class TestGeoRenderAndPlatform(unittest.TestCase):
    def test_geo_utils_transform_bbox_handles_valid_and_missing_bounds(self) -> None:
        utm_bounds = {
            "minx": 672000.0,
            "miny": 4550750.0,
            "maxx": 674300.0,
            "maxy": 4551070.0,
        }
        res = GeoUtils.transform_bbox(utm_bounds, 32635, 4326)
        self.assertTrue(res["status"])
        self.assertTrue(28.0 < res["minx"] < res["maxx"] < 30.0)
        self.assertTrue(40.0 < res["miny"] < res["maxy"] < 42.0)

        bad = GeoUtils.transform_bbox({"minx": None, "miny": 0, "maxx": 1, "maxy": 1}, 32635)
        self.assertFalse(bad["status"])

    def test_render_utils_get_label(self) -> None:
        self.assertEqual(RenderUtils.get_label(2), "Ground")
        self.assertEqual(RenderUtils.get_label("2.0"), "Ground")
        self.assertEqual(RenderUtils.get_label(99), "Class 99")
        self.assertEqual(RenderUtils.get_label("not_a_number"), "not_a_number")

    def test_clamp_rect_to_screens_recovers_offscreen_window(self) -> None:
        primary = QRect(0, 0, 1920, 1080)
        on_screen = QRect(100, 100, 1200, 800)
        rect, adjusted = clamp_rect_to_screens(on_screen, [primary], primary)
        self.assertFalse(adjusted)
        self.assertEqual(rect, on_screen)

        # Window previously placed on a disconnected right-hand monitor.
        off_screen = QRect(2500, 200, 1200, 800)
        rect2, adjusted2 = clamp_rect_to_screens(off_screen, [primary], primary)
        self.assertTrue(adjusted2)
        self.assertTrue(primary.contains(rect2))

    def test_atomic_write_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "config.json"
            atomic_write_text(target, '{"ok": true}')
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

            atomic_write_json(target, {"schema_version": 1, "items": [1, 2]})
            self.assertEqual(
                json.loads(target.read_text(encoding="utf-8")),
                {"schema_version": 1, "items": [1, 2]},
            )
            # No leftover temp files.
            self.assertEqual(list(Path(td).iterdir()), [target])

    def test_map_template_uses_local_vendor_assets_and_csp(self) -> None:
        html_path = get_resource_path("map_template.html")
        html = html_path.read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", html)
        self.assertNotIn("unpkg.com", html)
        self.assertNotIn("cdnjs.cloudflare.com", html)
        self.assertTrue(get_resource_path("vendor", "leaflet", "leaflet.js").is_file())
        self.assertTrue(get_resource_path("vendor", "leaflet", "leaflet.css").is_file())
        self.assertTrue(get_resource_path("vendor", "leaflet-draw", "leaflet.draw.js").is_file())
        self.assertTrue(get_resource_path("vendor", "leaflet-draw", "leaflet.draw.css").is_file())


if __name__ == "__main__":
    unittest.main()

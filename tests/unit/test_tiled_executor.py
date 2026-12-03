"""Unit tests for tiled executor helpers, Chan stats merging, interactive LOD, and 3D geometry."""

from __future__ import annotations

import unittest

import numpy as np
import pyvista as pv

from core.processing.geometry_worker import (
    build_interactive_lod_mesh,
    compute_contour_mesh,
    compute_profile_metrics,
    compute_volume_metrics,
)
from core.processing.tiled_executor import (
    DimensionStatsAccumulator,
    StatsGroupAccumulator,
    is_pipeline_o1_streamable,
)


class TestTiledExecutorUnit(unittest.TestCase):
    def test_o1_streamable_detection(self) -> None:
        streamable = [
            {"type": "readers.las", "filename": "in.laz"},
            {"type": "filters.range", "limits": "Classification[2:2]"},
            {"type": "writers.las", "filename": "out.laz"},
        ]
        self.assertTrue(is_pipeline_o1_streamable(streamable))

        non_streamable = [
            {"type": "readers.las", "filename": "in.laz"},
            {"type": "filters.smrf", "slope": 0.2},
            {"type": "writers.las", "filename": "out.laz"},
        ]
        self.assertFalse(is_pipeline_o1_streamable(non_streamable))
        self.assertFalse(is_pipeline_o1_streamable([]))

    def test_chan_stats_accumulator_matches_exact_full_dataset_stats(self) -> None:
        rng = np.random.default_rng(123)
        full = rng.normal(loc=250.0, scale=17.5, size=10_000)
        # Split into 5 unbalanced partitions to stress Chan's parallel variance formula.
        chunks = [full[:7], full[7:150], full[150:2500], full[2500:7100], full[7100:]]

        acc = DimensionStatsAccumulator("Z")
        for chunk in chunks:
            acc.merge(
                {
                    "count": len(chunk),
                    "minimum": float(np.min(chunk)),
                    "maximum": float(np.max(chunk)),
                    "average": float(np.mean(chunk)),
                    "variance": float(np.var(chunk, ddof=1)),
                }
            )

        merged = acc.to_dict()
        self.assertEqual(merged["count"], len(full))
        self.assertAlmostEqual(merged["minimum"], float(np.min(full)), places=9)
        self.assertAlmostEqual(merged["maximum"], float(np.max(full)), places=9)
        self.assertAlmostEqual(merged["average"], float(np.mean(full)), places=9)
        self.assertAlmostEqual(merged["variance"], float(np.var(full, ddof=1)), places=7)
        self.assertAlmostEqual(merged["stddev"], float(np.std(full, ddof=1)), places=7)

    def test_stats_group_accumulator_merges_classification_counts_and_bbox(self) -> None:
        group = StatsGroupAccumulator()
        group.merge_metadata(
            {
                "statistic": [
                    {
                        "name": "Classification",
                        "count": 10,
                        "minimum": 1,
                        "maximum": 2,
                        "average": 1.6,
                        "variance": 0.2666667,
                        "counts": ["1.000000/4", "2.000000/6"],
                    },
                    {
                        "name": "PdalTileCoreFlag",
                        "count": 10,
                        "minimum": 1,
                        "maximum": 1,
                        "average": 1,
                        "variance": 0,
                    },
                ],
                "bbox": {"native": {"bbox": {"minx": 0, "maxx": 10, "miny": 0, "maxy": 10, "minz": 5, "maxz": 15}}},
            }
        )
        group.merge_metadata(
            {
                "statistic": [
                    {
                        "name": "Classification",
                        "count": 5,
                        "minimum": 2,
                        "maximum": 6,
                        "average": 2.8,
                        "variance": 3.2,
                        "counts": ["2/4", "6/1"],
                    }
                ],
                "bbox": {"native": {"bbox": {"minx": 10, "maxx": 20, "miny": -5, "maxy": 12, "minz": 3, "maxz": 25}}},
            }
        )

        out = group.to_dict()
        names = [s["name"] for s in out["statistic"]]
        self.assertEqual(names, ["Classification"])
        cls_stat = out["statistic"][0]
        self.assertEqual(cls_stat["count"], 15)
        self.assertEqual(cls_stat["counts"], ["1/4", "2/10", "6/1"])
        bbox = out["bbox"]["native"]["bbox"]
        self.assertEqual((bbox["minx"], bbox["maxx"], bbox["miny"], bbox["maxy"], bbox["minz"], bbox["maxz"]), (0.0, 20.0, -5.0, 12.0, 3.0, 25.0))


class TestGeometryAndLodUnit(unittest.TestCase):
    def test_build_interactive_lod_mesh_preserves_point_data(self) -> None:
        small = pv.PolyData(np.zeros((100, 3), dtype=np.float64))
        self.assertIsNone(build_interactive_lod_mesh(small, max_points=1000))

        pts = np.column_stack(
            (
                np.linspace(0, 100, 5000),
                np.linspace(0, 100, 5000),
                np.linspace(10, 20, 5000),
            )
        )
        dense = pv.PolyData(pts)
        dense.point_data["Elevation"] = pts[:, 2]
        dense.point_data["Classification"] = np.full(5000, 2, dtype=np.uint8)

        lod = build_interactive_lod_mesh(dense, max_points=1000)
        self.assertIsNotNone(lod)
        assert lod is not None
        self.assertLessEqual(lod.n_points, 1000)
        self.assertIn("Elevation", lod.point_data)
        self.assertIn("Classification", lod.point_data)

    def test_volume_contour_and_profile_pure_geometry(self) -> None:
        # 10m x 10m inclined plane: z = 10 + 0.5 * x (mean z = 12.5, area = 100, volume above z=10 is 250).
        xs, ys = np.meshgrid(np.linspace(0.0, 10.0, 11), np.linspace(0.0, 10.0, 11))
        zs = 10.0 + 0.5 * xs
        pts = np.column_stack((xs.ravel(), ys.ravel(), zs.ravel()))
        cloud = pv.PolyData(pts)
        cloud.point_data["Elevation"] = pts[:, 2]

        volume, area = compute_volume_metrics(cloud, base_z=10.0)
        self.assertAlmostEqual(area, 100.0, places=3)
        self.assertAlmostEqual(volume, 250.0, places=2)

        contours, levels = compute_contour_mesh(cloud, interval=1.0, start_z=10.5)
        self.assertIsNotNone(contours)
        self.assertEqual(levels, 5)  # 10.5, 11.5, 12.5, 13.5, 14.5

        with self.assertRaises(ValueError):
            compute_contour_mesh(cloud, interval=0.0, start_z=10.0)

        profile = compute_profile_metrics(
            cloud,
            np.array([0.0, 5.0, 10.0]),
            np.array([10.0, 5.0, 15.0]),
            steps=20,
        )
        self.assertIsNotNone(profile)
        assert profile is not None
        self.assertGreater(profile["dist_2d"], 8.0)
        self.assertGreater(profile["slope_pct"], 40.0)


if __name__ == "__main__":
    unittest.main()

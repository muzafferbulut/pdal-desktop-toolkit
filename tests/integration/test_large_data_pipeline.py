"""Integration tests for adaptive tiled PDAL execution, streaming readers/mergers, and 3D workers."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.paths import configure_geospatial_env

configure_geospatial_env()

import numpy as np  # noqa: E402
import pdal  # noqa: E402
import pyvista as pv  # noqa: E402
from PyQt5.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
import PyQt5.QtWebEngineWidgets  # noqa: E402, F401

from core.merge_worker import MergeWorker  # noqa: E402
from core.processing.geometry_worker import (  # noqa: E402
    ContourAnalysisWorker,
    ProfileAnalysisWorker,
    VolumeAnalysisWorker,
)
from core.processing.tiled_executor import (  # noqa: E402
    TiledPipelineExecutor,
    TilingConfig,
    read_las_header,
)
from core.render_utils import RenderUtils  # noqa: E402
from core.task_manager import CancellationToken, TaskManager  # noqa: E402
from data.readers import LasLazReader  # noqa: E402
from data.writers import LasWriter  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _create_large_synthetic_las(
    path: Path, count: int = 1200, x_offset: float = 500000.0, seed: int = 42
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    arr = np.zeros(
        count,
        dtype=[
            ("X", "f8"),
            ("Y", "f8"),
            ("Z", "f8"),
            ("Intensity", "u2"),
            ("Classification", "u1"),
        ],
    )
    arr["X"] = rng.uniform(x_offset, x_offset + 50.0, size=count)
    arr["Y"] = rng.uniform(4500000.0, 4500050.0, size=count)
    arr["Z"] = rng.uniform(10.0, 11.0, size=count)
    arr["Z"][:120] += 6.0  # elevated non-ground points
    arr["Intensity"] = rng.integers(100, 4000, size=count, dtype=np.uint16)
    arr["Classification"] = 1

    pipe = pdal.Pipeline(
        json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": "EPSG:32635"}]),
        arrays=[arr],
    )
    pipe.execute()
    return arr


class TestAdaptiveTiledExecution(unittest.TestCase):
    def test_read_las_header_o1_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "sample.las"
            _create_large_synthetic_las(src, count=1200)
            hdr = read_las_header(src)
            self.assertIsNotNone(hdr)
            assert hdr is not None
            self.assertEqual(hdr.point_count, 1200)
            self.assertGreaterEqual(hdr.maxx, hdr.minx + 45.0)
            self.assertGreaterEqual(hdr.maxy, hdr.miny + 45.0)

    def test_tiled_export_stats_and_gdal_with_non_streamable_smrf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "input.las"
            _create_large_synthetic_las(src, count=1200)

            # Low thresholds force initial 2x2 grid + quadtree subdivision + batched merge!
            cfg = TilingConfig(
                enabled=True,
                tile_size=25.0,
                buffer=5.0,
                max_points_per_tile=250,
                min_tile_size=5.0,
                merge_batch_size=3,
                stream_chunk_size=100,
            )
            executor = TiledPipelineExecutor(config=cfg)

            smrf_pipeline = [
                {"type": "readers.las", "filename": str(src)},
                {"type": "filters.smrf", "cell": 2.0, "slope": 0.2, "threshold": 0.5, "window": 8.0},
            ]

            # 1. Tiled Export via LasWriter (lossless exact partition — no dropped/duplicated points)
            out_laz = Path(td) / "tiled_out.laz"
            progress_vals: list[int] = []
            writer = LasWriter(tiling_config=cfg)
            export_res = writer.write(
                str(out_laz),
                smrf_pipeline,
                progress_cb=progress_vals.append,
            )
            self.assertTrue(export_res["status"], export_res.get("error"))
            self.assertEqual(export_res["mode"], "tiled")
            self.assertGreaterEqual(export_res["tiles"], 4)
            self.assertEqual(export_res["count"], 1200)
            self.assertTrue(out_laz.is_file())
            self.assertIn(100, progress_vals)

            out_hdr = read_las_header(out_laz)
            self.assertIsNotNone(out_hdr)
            assert out_hdr is not None
            self.assertEqual(out_hdr.point_count, 1200)

            # 2. Tiled Exact Statistics (Chan merge matches direct total count & exact X/Y/Z bounds)
            stats_res = executor.execute_stats(smrf_pipeline)
            self.assertTrue(stats_res.status, stats_res.error)
            self.assertEqual(stats_res.mode, "tiled")
            self.assertEqual(stats_res.count, 1200)
            self.assertIsNotNone(stats_res.stats_data)
            assert stats_res.stats_data is not None

            stats_by_name = {s["name"]: s for s in stats_res.stats_data["statistic"]}
            self.assertEqual(stats_by_name["Z"]["count"], 1200)
            self.assertEqual(stats_by_name["Classification"]["count"], 1200)
            cls_total = sum(
                int(entry.split("/")[1])
                for entry in stats_by_name["Classification"]["counts"]
            )
            self.assertEqual(cls_total, 1200)

            # 3. Tiled DEM GeoTIFF
            out_tif = Path(td) / "tiled_dem.tif"
            gdal_pipeline = smrf_pipeline + [
                {
                    "type": "writers.gdal",
                    "filename": str(out_tif),
                    "resolution": 5.0,
                    "output_type": "mean",
                    "gdaldriver": "GTiff",
                }
            ]
            gdal_res = executor.execute_to_gdal(gdal_pipeline, out_tif)
            self.assertTrue(gdal_res.status, gdal_res.error)
            self.assertEqual(gdal_res.mode, "tiled")
            self.assertTrue(out_tif.is_file())
            self.assertGreater(out_tif.stat().st_size, 0)

    def test_tiled_executor_respects_cancellation_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "input.las"
            _create_large_synthetic_las(src, count=600)

            cfg = TilingConfig(tile_size=25.0, buffer=5.0, max_points_per_tile=100)
            token = CancellationToken()
            token.cancel()
            out_las = Path(td) / "cancelled.las"

            res = TiledPipelineExecutor(config=cfg).execute_to_file(
                [
                    {"type": "readers.las", "filename": str(src)},
                    {"type": "filters.smrf", "cell": 2.0},
                ],
                out_las,
                cancel_token=token,
            )
            self.assertTrue(res.cancelled)
            self.assertFalse(res.status)
            self.assertFalse(out_las.exists())


class TestStreamingReaderMergeAnd3DWorkers(unittest.TestCase):
    def test_las_reader_streaming_decimation_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "dense.las"
            _create_large_synthetic_las(src, count=1000)

            # Force streaming decimation path by setting small threshold & visible point cap.
            with patch.object(RenderUtils, "MAX_VISIBLE_POINTS", 200):
                reader = LasLazReader(stream_threshold=500)
                res = reader.read(str(src))
                self.assertTrue(res["status"], res.get("error"))
                self.assertTrue(res.get("streamed"))
                sample = reader.get_sample_data()
                self.assertGreater(sample["count"], 0)
                self.assertLessEqual(sample["count"], 250)

    def test_merge_worker_streaming_preview_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f1 = Path(td) / "part1.las"
            f2 = Path(td) / "part2.las"
            _create_large_synthetic_las(f1, count=600, x_offset=500000.0, seed=1)
            _create_large_synthetic_las(f2, count=600, x_offset=500060.0, seed=2)

            with patch.object(RenderUtils, "MAX_VISIBLE_POINTS", 200):
                worker = MergeWorker([str(f1), str(f2)], output_name="MergedTest", stream_threshold=500)
                results: list[tuple] = []
                errors: list[str] = []
                worker.finished.connect(lambda *args: results.append(args))
                worker.error.connect(errors.append)
                worker.run()

                self.assertEqual(errors, [])
                self.assertEqual(len(results), 1)
                name, bounds, _, summary, vis_data, _ = results[0]
                self.assertEqual(name, "MergedTest")
                self.assertEqual(summary["total_original_points"], 1200)
                self.assertLessEqual(vis_data["count"], 250)
                self.assertTrue(bounds["status"])

    def test_3d_geometry_workers_run_on_task_manager(self) -> None:
        xs, ys = np.meshgrid(np.linspace(0.0, 10.0, 11), np.linspace(0.0, 10.0, 11))
        zs = 10.0 + 0.5 * xs
        pts = np.column_stack((xs.ravel(), ys.ravel(), zs.ravel()))
        cloud = pv.PolyData(pts)
        cloud.point_data["Elevation"] = pts[:, 2]

        tm = TaskManager()
        try:
            # Volume worker
            vol_out: list[tuple] = []
            loop1 = QEventLoop()
            vw = VolumeAnalysisWorker("layer.las", cloud, 10.0)
            vw.finished.connect(lambda *a: vol_out.append(a))
            tm.busy_changed.connect(lambda busy: loop1.quit() if not busy else None)
            tm.run_worker(vw)
            QTimer.singleShot(5000, loop1.quit)
            loop1.exec_()
            self.assertEqual(len(vol_out), 1)
            self.assertAlmostEqual(vol_out[0][2], 250.0, places=2)

            # Contour worker
            cnt_out: list[tuple] = []
            loop2 = QEventLoop()
            cw = ContourAnalysisWorker("layer.las", cloud, 1.0, 10.5)
            cw.finished.connect(lambda *a: cnt_out.append(a))
            tm.busy_changed.connect(lambda busy: loop2.quit() if not busy else None)
            tm.run_worker(cw)
            QTimer.singleShot(5000, loop2.quit)
            loop2.exec_()
            self.assertEqual(len(cnt_out), 1)
            self.assertEqual(cnt_out[0][2], 5)

            # Profile worker
            prof_out: list[object] = []
            loop3 = QEventLoop()
            pw = ProfileAnalysisWorker(cloud, np.array([0.0, 5.0, 10.0]), np.array([10.0, 5.0, 15.0]), steps=20)
            pw.finished.connect(prof_out.append)
            tm.busy_changed.connect(lambda busy: loop3.quit() if not busy else None)
            tm.run_worker(pw)
            QTimer.singleShot(5000, loop3.quit)
            loop3.exec_()
            self.assertEqual(len(prof_out), 1)
            self.assertIsNotNone(prof_out[0])
        finally:
            tm.shutdown()


if __name__ == "__main__":
    unittest.main()

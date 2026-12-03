"""Integration tests for SQLite migrations, Repository, PDAL readers/writers, and workers."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.paths import configure_geospatial_env

configure_geospatial_env()

import numpy as np
import pdal
from sqlalchemy import create_engine, inspect, text

import core.tools.implementations  # noqa: F401
from core.database.connection import CURRENT_SCHEMA_VERSION, DatabaseManager
from core.database.credentials import InMemoryCredentialStore
from core.database.repository import Repository
from core.filter_worker import FilterWorker
from core.pipeline_builder import PipelineBuilder
from core.task_manager import CancellationToken
from data.readers import LasLazReader
from data.writers import LasWriter, PipelineWriter


def _create_synthetic_las(path: Path, count: int = 400) -> None:
    rng = np.random.default_rng(42)
    arr = np.zeros(
        count,
        dtype=[
            ("X", "f8"),
            ("Y", "f8"),
            ("Z", "f8"),
            ("Intensity", "u2"),
            ("Classification", "u1"),
            ("Red", "u2"),
            ("Green", "u2"),
            ("Blue", "u2"),
        ],
    )
    arr["X"] = rng.uniform(500000.0, 500050.0, size=count)
    arr["Y"] = rng.uniform(4500000.0, 4500050.0, size=count)
    arr["Z"] = rng.uniform(10.0, 12.0, size=count)
    arr["Z"][:40] += 5.0  # elevated non-ground points
    arr["Intensity"] = rng.integers(100, 5000, size=count, dtype=np.uint16)
    arr["Classification"] = 1
    arr["Red"] = 30000
    arr["Green"] = 32000
    arr["Blue"] = 31000

    pipe = pdal.Pipeline(
        json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": "EPSG:32635"}]),
        arrays=[arr],
    )
    pipe.execute()


class TestRepositoryAndMigrations(unittest.TestCase):
    def test_legacy_plaintext_password_migration_and_crud(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "legacy.db"
            db_url = f"sqlite:///{db_file}"

            # Create legacy v0 database with plaintext password column.
            legacy_engine = create_engine(db_url)
            with legacy_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        CREATE TABLE db_connections (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            name VARCHAR(100) NOT NULL UNIQUE,
                            db_type VARCHAR(20),
                            host VARCHAR(100),
                            port INTEGER,
                            database_name VARCHAR(100) NOT NULL,
                            username VARCHAR(100),
                            password VARCHAR(100),
                            created_at DATETIME
                        )
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO db_connections (name, db_type, host, port, database_name, username, password)
                        VALUES ('LegacyPG', 'postgresql', 'localhost', 5432, 'gis', 'postgres', 'OldPlainPw!')
                        """
                    )
                )
            legacy_engine.dispose()

            cred_store = InMemoryCredentialStore()
            with DatabaseManager(db_url=db_url) as db_mgr:
                repo = Repository(db_manager=db_mgr, credential_store=cred_store)

                # Verify schema version updated and plaintext password column dropped.
                self.assertEqual(db_mgr.get_schema_version(), CURRENT_SCHEMA_VERSION)
                cols = {c["name"] for c in inspect(db_mgr.engine).get_columns("db_connections")}
                self.assertNotIn("password", cols)

                # Verify migrated password is in credential store and omitted from get_connections().
                conns = repo.get_connections()
                self.assertEqual(len(conns), 1)
                self.assertNotIn("password", conns[0])
                resolved = repo.resolve_connection(conns[0])
                self.assertEqual(resolved["password"], "OldPlainPw!")

                # Reject invalid port and empty fields.
                self.assertFalse(
                    repo.save_connection(
                        {"name": "BadPort", "host": "localhost", "port": 99999, "database_name": "gis"}
                    )
                )
                self.assertFalse(
                    repo.save_connection(
                        {"name": "", "host": "localhost", "port": 5432, "database_name": "gis"}
                    )
                )

                # Save new connection and verify secret isolation + delete cleanup.
                self.assertTrue(
                    repo.save_connection(
                        {
                            "name": "ProdPG",
                            "host": "10.0.0.5",
                            "port": 5432,
                            "database_name": "lidar",
                            "username": "etl",
                            "password": "StrongPassword!99",
                        }
                    )
                )
                prod_meta = next(c for c in repo.get_connections() if c["name"] == "ProdPG")
                self.assertNotIn("password", prod_meta)
                self.assertEqual(repo.resolve_connection(prod_meta)["password"], "StrongPassword!99")

                self.assertTrue(repo.delete_connection(prod_meta["id"]))
                self.assertEqual(repo.resolve_connection(prod_meta)["password"], "")

    def test_batch_presets_versioned_roundtrip(self) -> None:
        cred_store = InMemoryCredentialStore()
        with DatabaseManager(db_url="sqlite:///:memory:") as db_mgr:
            repo = Repository(db_manager=db_mgr, credential_store=cred_store)
            stages = [{"tool_name": "SMRF (Simple Morph.)", "params": {"slope": 0.2}}]
            self.assertTrue(repo.save_batch_preset("GroundOnly", stages, "Test preset"))

            loaded = repo.get_all_presets()
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["name"], "GroundOnly")
            self.assertEqual(loaded[0]["config"], stages)
            self.assertTrue(repo.delete_preset(loaded[0]["id"]))
            self.assertEqual(repo.get_all_presets(), [])


class TestPdalReaderWriterAndFilterWorker(unittest.TestCase):
    def test_las_reader_no_false_decimation_and_atomic_streaming_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            src = td_path / "synthetic.las"
            _create_synthetic_las(src, count=400)

            reader = LasLazReader()
            # Previously broken by json.loads(dict), forcing step=10 -> 40 pts.
            self.assertEqual(reader._calculate_step(str(src)), 1)

            res = reader.read(str(src))
            self.assertTrue(res["status"])
            self.assertEqual(res["count"], 400)

            sample = reader.get_sample_data()
            self.assertTrue(sample["status"])
            self.assertEqual(sample["count"], 400)

            bounds = reader.get_bounds(str(src))
            self.assertTrue(bounds["status"])
            self.assertTrue(20.0 < bounds["minx"] < bounds["maxx"] < 40.0)

            # Atomic streaming LAS export.
            out_laz = td_path / "exported.laz"
            writer = LasWriter()
            export_res = writer.write(
                str(out_laz),
                [{"type": "readers.las", "filename": str(src)}],
            )
            self.assertTrue(export_res["status"])
            self.assertEqual(export_res["count"], 400)
            self.assertTrue(out_laz.is_file())

            # PipelineWriter redacts secrets atomically.
            pipe_file = td_path / "pipe.json"
            pw_res = PipelineWriter().write(
                str(pipe_file),
                [{"type": "readers.pgpointcloud", "connection": "host='x' password='secret'"}],
            )
            self.assertTrue(pw_res["status"])
            self.assertNotIn("secret", pipe_file.read_text(encoding="utf-8"))

    def test_filter_worker_handles_multistage_tool_and_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "synthetic.las"
            _create_synthetic_las(src, count=400)

            smrf_stage = PipelineBuilder.create_stage(
                "SMRF (Simple Morph.)",
                {"slope": 0.2, "threshold": 0.15, "window": 18.0, "action": "Extract Ground"},
            )
            assert smrf_stage is not None
            sub_stages = smrf_stage.stages
            sub_stages[-1]["tag"] = "batch_stage_0"

            finished_payload = []
            errors = []
            progress_tags = []

            worker = FilterWorker(
                file_path=str(src),
                pipeline_config=[{"type": "readers.las", "filename": str(src)}, sub_stages],
                stage=[smrf_stage],
                input_count=400,
            )
            worker.finished.connect(lambda *args: finished_payload.append(args))
            worker.error.connect(lambda err: errors.append(err))
            worker.stage_progress.connect(lambda *args: progress_tags.append(args))
            worker.run()

            self.assertEqual(errors, [])
            self.assertEqual(len(finished_payload), 1)
            self.assertEqual(len(progress_tags), 1)
            self.assertEqual(progress_tags[0][1], "batch_stage_0")
            extracted = finished_payload[0][1]
            self.assertGreater(extracted["count"], 0)
            self.assertLess(extracted["count"], 400)

            # Verify cooperative cancellation emits `cancelled` instead of `finished`.
            token = CancellationToken()
            token.cancel()
            cancelled_hits = []
            finished_hits = []
            worker2 = FilterWorker(
                file_path=str(src),
                pipeline_config=[{"type": "readers.las", "filename": str(src)}],
                stage=None,
                input_count=400,
                cancel_token=token,
            )
            worker2.cancelled.connect(lambda: cancelled_hits.append(True))
            worker2.finished.connect(lambda *args: finished_hits.append(args))
            worker2.run()

            self.assertEqual(cancelled_hits, [True])
            self.assertEqual(finished_hits, [])


if __name__ == "__main__":
    unittest.main()

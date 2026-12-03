"""Background database workers with SQL safety, pool disposal, cancellation, and secret redaction."""

from __future__ import annotations

import json
import math
import os
import threading
import uuid
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pdal
from PyQt5.QtCore import QObject, QThread, pyqtSignal
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from core.database.credentials import (
    build_libpq_conninfo,
    build_sqlalchemy_pg_url,
)
from core.database.inspector import DbInspector
from core.database.query_builder import (
    quote_identifier,
    validate_identifier,
)
from core.geo_utils import GeoUtils
from core.logger import get_logger, redact_secrets
from core.render_utils import RenderUtils

_log = get_logger("database.workers")


class DbWorkerSignals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    progress = pyqtSignal(int)
    item_finished = pyqtSignal(str)


class DbImportWorker(QThread):
    """Imports one or more LAS/LAZ files into PostgreSQL pgpointcloud without leaking pools."""

    def __init__(
        self,
        files: List[str],
        conn_info: Dict[str, Any],
        schema: str,
        table: str,
        srid: Optional[int] = None,
    ) -> None:
        super().__init__()
        self.files = list(files)
        self.conn_info = dict(conn_info)
        self.schema = validate_identifier(schema, label="schema name")
        self.table = validate_identifier(table, label="table name")
        self.srid = srid
        self.signals = DbWorkerSignals()
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def run(self) -> None:
        total_files = len(self.files)
        if total_files == 0:
            self.signals.finished.emit("No files selected for import.")
            return

        success_count = 0
        q_schema = quote_identifier(self.schema, label="schema name")
        q_table = quote_identifier(self.table, label="table name")

        engine: Optional[Engine] = None
        try:
            conn_str = build_libpq_conninfo(self.conn_info)
            url = build_sqlalchemy_pg_url(self.conn_info)
            engine = create_engine(url, poolclass=NullPool)

            base_writer_config: Dict[str, Any] = {
                "type": "writers.pgpointcloud",
                "connection": conn_str,
                "table": self.table,
                "schema": self.schema,
                "column": "patch",
                "compression": "dimensional",
                "overwrite": False,
            }
            chipper = {"type": "filters.chipper", "capacity": 1000}

            for i, file_path in enumerate(self.files):
                if self._is_cancelled():
                    self.signals.cancelled.emit()
                    return

                source_name = os.path.basename(file_path)
                current_srid = self.srid

                if not current_srid:
                    try:
                        meta_pipeline = pdal.Pipeline(
                            json.dumps(
                                [{"type": "readers.las", "filename": file_path, "count": 5}]
                            )
                        )
                        meta_pipeline.execute()
                        meta = meta_pipeline.metadata
                        if isinstance(meta, str):
                            meta = json.loads(meta)
                        readers_meta = meta.get("metadata", {}).get("readers.las", {})
                        wkt = readers_meta.get("srs", {}).get("wkt") or readers_meta.get(
                            "spatialreference"
                        )
                        if wkt:
                            crs_info = GeoUtils.parse_crs_info(wkt)
                            if crs_info.get("epsg"):
                                current_srid = int(crs_info["epsg"])
                    except Exception as exc:
                        _log.warning("Could not detect SRID from %s: %s", source_name, exc)

                try:
                    prev_max_id = 0
                    with engine.connect() as conn:
                        row_val = conn.execute(
                            text(f"SELECT COALESCE(MAX(id), 0) FROM {q_schema}.{q_table}")
                        ).scalar()
                        prev_max_id = int(row_val or 0)

                    def create_pipeline(use_srid: bool = True) -> pdal.Pipeline:
                        w_conf = base_writer_config.copy()
                        if use_srid and current_srid:
                            w_conf["srid"] = str(current_srid)
                        reader_config = {"type": "readers.las", "filename": file_path}
                        return pdal.Pipeline(json.dumps([reader_config, chipper, w_conf]))

                    try:
                        pipeline = create_pipeline(use_srid=True)
                        pipeline.execute()
                    except RuntimeError as exc:
                        err_msg = str(exc).lower()
                        if "pcid" in err_msg and "consistent" in err_msg:
                            with engine.begin() as conn:
                                conn.execute(
                                    text(
                                        f"ALTER TABLE {q_schema}.{q_table} "
                                        "ALTER COLUMN patch TYPE public.pcpatch"
                                    )
                                )
                            pipeline = create_pipeline(use_srid=True)
                            pipeline.execute()
                        elif "pcid is zero" in err_msg:
                            pipeline = create_pipeline(use_srid=False)
                            pipeline.execute()
                        else:
                            raise

                    with engine.begin() as conn:
                        conn.execute(
                            text(
                                f"UPDATE {q_schema}.{q_table} "
                                "SET source = :source_name "
                                "WHERE id > :prev_max_id AND source IS NULL"
                            ),
                            {"source_name": source_name, "prev_max_id": prev_max_id},
                        )

                    success_count += 1
                    self.signals.item_finished.emit(file_path)

                except Exception as exc:
                    safe_err = redact_secrets(str(exc))
                    _log.error("Failed to import %s: %s", source_name, safe_err)
                    self.signals.error.emit(f"Error importing {source_name}: {safe_err}")

                progress = int(((i + 1) / total_files) * 100)
                self.signals.progress.emit(progress)

            if self._is_cancelled():
                self.signals.cancelled.emit()
                return

            self.signals.finished.emit(
                f"Batch import completed. {success_count}/{total_files} files imported."
            )
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("Batch import aborted: %s", safe_err)
            self.signals.error.emit(f"Database import failed: {safe_err}")
        finally:
            if engine is not None:
                engine.dispose()


class DbLoadWorker(QThread):
    """Loads decimated point clouds from PostgreSQL pgpointcloud safely."""

    def __init__(
        self,
        conn_info: Dict[str, Any],
        schema: str,
        table: str,
        where_clause: str = "",
        where_sql: Optional[str] = None,
        where_params: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__()
        self.conn_info = dict(conn_info)
        self.schema = validate_identifier(schema, label="schema name")
        self.table = validate_identifier(table, label="table name")
        self.where = where_clause
        self.where_sql = where_sql if where_sql is not None else where_clause
        self.where_params = dict(where_params or {})
        self.signals = DbWorkerSignals()
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def run(self) -> None:
        temp_view_name: Optional[str] = None
        engine: Optional[Engine] = None
        q_schema = quote_identifier(self.schema, label="schema name")
        q_table = quote_identifier(self.table, label="table name")

        try:
            self.signals.progress.emit(-1)
            url = build_sqlalchemy_pg_url(self.conn_info)
            engine = create_engine(url, poolclass=NullPool)

            total_points = 0
            detected_pcid: Optional[int] = None

            with engine.connect() as conn:
                where_fragment = f"WHERE {self.where_sql}" if self.where_sql else ""
                count_query = text(
                    f"SELECT sum(PC_NumPoints(patch)) FROM {q_schema}.{q_table} {where_fragment}"
                )
                result = conn.execute(count_query, self.where_params).scalar()
                if result:
                    total_points = int(result)

                try:
                    pcid_query = text(
                        f"SELECT pcid FROM {q_schema}.{q_table} WHERE pcid IS NOT NULL LIMIT 1"
                    )
                    res = conn.execute(pcid_query).scalar()
                    if res:
                        detected_pcid = int(res)
                except Exception as exc:
                    _log.warning("Could not read pcid from %s.%s: %s", self.schema, self.table, exc)

            if self._is_cancelled():
                self.signals.cancelled.emit()
                return

            target_points = RenderUtils.MAX_VISIBLE_POINTS
            step = max(1, math.ceil(total_points / target_points)) if total_points > target_points else 1

            read_table = self.table
            if detected_pcid:
                candidate_view = f"v_{uuid.uuid4().hex[:8]}"
                q_view = quote_identifier(candidate_view, label="view name")
                create_view_sql = text(
                    f"CREATE OR REPLACE VIEW {q_schema}.{q_view} AS "
                    f"SELECT patch::pcpatch({int(detected_pcid)}) AS patch "
                    f"FROM {q_schema}.{q_table}"
                )
                try:
                    with engine.begin() as conn:
                        conn.execute(create_view_sql)
                    temp_view_name = candidate_view
                    read_table = candidate_view
                except Exception as exc:
                    _log.warning(
                        "Could not create temporary typed view (falling back to direct table read): %s",
                        redact_secrets(str(exc)),
                    )

            if self._is_cancelled():
                self.signals.cancelled.emit()
                return

            config: Dict[str, Any] = {
                "type": "readers.pgpointcloud",
                "schema": self.schema,
                "table": read_table,
                "column": "patch",
                "where": self.where,
                "connection": build_libpq_conninfo(self.conn_info),
            }

            pipeline = pdal.Pipeline(
                json.dumps([config, {"type": "filters.decimation", "step": step}])
            )
            pipeline.execute()

            if self._is_cancelled():
                self.signals.cancelled.emit()
                return

            if not pipeline.arrays:
                raise RuntimeError("No points found for the given query.")

            arrays = pipeline.arrays[0]
            if len(arrays) == 0:
                raise RuntimeError("No points found for the given query.")

            data_dict: Dict[str, Any] = {name: arrays[name] for name in arrays.dtype.names}
            data_dict["count"] = len(arrays)

            raw_meta_root = pipeline.metadata
            if isinstance(raw_meta_root, str):
                raw_meta_root = json.loads(raw_meta_root)
            raw_meta = raw_meta_root.get("metadata", {}) if isinstance(raw_meta_root, dict) else {}
            reader_meta = raw_meta.get("readers.pgpointcloud", {})
            wkt = reader_meta.get("srs", {}).get("wkt") or reader_meta.get("spatialreference")

            source_epsg: Optional[int] = None
            if wkt:
                crs_info = GeoUtils.parse_crs_info(wkt)
                if crs_info.get("epsg"):
                    source_epsg = int(crs_info["epsg"])

            minx, maxx = float(np.min(data_dict["X"])), float(np.max(data_dict["X"]))
            miny, maxy = float(np.min(data_dict["Y"])), float(np.max(data_dict["Y"]))
            minz, maxz = (
                (float(np.min(data_dict["Z"])), float(np.max(data_dict["Z"])))
                if "Z" in data_dict
                else (0.0, 0.0)
            )

            raw_bounds = {
                "minx": minx,
                "maxx": maxx,
                "miny": miny,
                "maxy": maxy,
                "minz": minz,
                "maxz": maxz,
            }

            map_bounds = dict(raw_bounds)
            map_bounds["status"] = True

            if source_epsg and source_epsg != 4326:
                transformed = GeoUtils.transform_bbox(raw_bounds, source_epsg, 4326)
                if transformed.get("status"):
                    map_bounds.update(transformed)
                    map_bounds["minz"] = minz
                    map_bounds["maxz"] = maxz

            summary_metadata = {
                "status": True,
                "points": len(arrays),
                "total_points_db": total_points,
                "is_compressed": False,
                "crs_name": f"EPSG:{source_epsg}" if source_epsg else "Unknown",
                "epsg": source_epsg if source_epsg else "N/A",
                "unit": "N/A",
                "software_id": "PostgreSQL/PointCloud",
                "x_range": f"[{minx:.2f} to {maxx:.2f}]",
                "y_range": f"[{miny:.2f} to {maxy:.2f}]",
                "z_range": f"[{minz:.2f} to {maxz:.2f}]",
            }

            # Strip password from connection metadata stored on LayerContext.
            safe_conn_meta = {k: v for k, v in self.conn_info.items() if k != "password"}

            self.signals.progress.emit(100)
            self.signals.finished.emit(
                {
                    "data": data_dict,
                    "raw_metadata": raw_meta_root,
                    "summary_metadata": summary_metadata,
                    "conn": safe_conn_meta,
                    "bounds": map_bounds,
                    "table_info": f"{self.schema}.{self.table}",
                    "query_filter": self.where,
                }
            )
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("Database load failed: %s", safe_err)
            self.signals.progress.emit(0)
            self.signals.error.emit(safe_err)
        finally:
            if temp_view_name and engine is not None:
                try:
                    q_view = quote_identifier(temp_view_name, label="view name")
                    with engine.begin() as conn:
                        conn.execute(text(f"DROP VIEW IF EXISTS {q_schema}.{q_view}"))
                except Exception as cleanup_exc:
                    _log.warning(
                        "Failed to drop temporary view %s.%s: %s",
                        self.schema,
                        temp_view_name,
                        redact_secrets(str(cleanup_exc)),
                    )
            if engine is not None:
                engine.dispose()


class DbQueryWorker(QThread):
    """Executes a parameterized read-only SQL query using a scoped, disposed DbInspector."""

    finished_success = pyqtSignal(object)
    finished_error = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(
        self,
        conn_info: Dict[str, Any],
        sql: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__()
        self.conn_info = dict(conn_info)
        self.sql = sql
        self.params = dict(params or {})

    def run(self) -> None:
        try:
            with DbInspector(self.conn_info) as inspector:
                res = inspector.execute_query(self.sql, params=self.params)
            if res["status"]:
                self.finished_success.emit(res["data"])
            else:
                self.finished_error.emit(res["error"])
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("DbQueryWorker failed: %s", safe_err)
            self.finished_error.emit(safe_err)
        finally:
            self.finished.emit()


class DbCallableWorker(QThread):
    """Generic background thread for offloading DB/inspector calls off the UI thread."""

    finished_success = pyqtSignal(object)
    finished_error = pyqtSignal(str)
    completed = pyqtSignal()

    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
            if not self.isInterruptionRequested():
                self.finished_success.emit(result)
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            _log.error("Async DB task failed: %s", safe_err)
            if not self.isInterruptionRequested():
                self.finished_error.emit(safe_err)
        finally:
            self.completed.emit()

"""Data layer controller managing loaded point clouds, merges, and database transfers."""

from __future__ import annotations

import copy
import os
from typing import Any, Callable, Dict, List, Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.database.credentials import build_libpq_conninfo
from core.database.repository import Repository
from core.database.workers import DbImportWorker, DbLoadWorker
from core.geo_utils import GeoUtils
from core.layer_context import LayerContext
from core.logger import Logger, get_logger, redact_secrets
from core.merge_worker import MergeWorker
from core.read_worker import ReaderWorker
from core.task_manager import TaskManager
from data.data_handler import IBasicReader, IDataSampler, IMetadataExtractor

_log = get_logger("controllers.data")


class DataController(QObject):
    file_loaded = pyqtSignal(str, str)  # file_path, file_name
    file_removed = pyqtSignal(str)      # file_path
    progress_update = pyqtSignal(int)
    status_message = pyqtSignal(str, int)
    log_message = pyqtSignal(str, str)  # level, message

    def __init__(
        self,
        reader: IBasicReader,
        extractor: IMetadataExtractor,
        sampler: IDataSampler,
        logger: Logger,
        task_manager: Optional[TaskManager] = None,
        repository: Optional[Repository] = None,
        reader_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        super().__init__()
        self.basic_reader = reader
        self.metadata_extractor = extractor
        self.data_sampler = sampler
        self.logger = logger
        self.task_manager = task_manager or TaskManager(self)
        self.repository = repository
        self._reader_factory = reader_factory

        self._data_cache: Dict[str, LayerContext] = {}
        self.active_layer_path: Optional[str] = None

    def get_layer(self, file_path: str) -> Optional[LayerContext]:
        return self._data_cache.get(file_path)

    def has_unsaved_changes(self) -> bool:
        return any(ctx.is_dirty for ctx in self._data_cache.values())

    def resolve_pipeline_for_execution(self, context: LayerContext) -> List[Dict[str, Any]]:
        """Build an executable PDAL pipeline, injecting OS-stored DB secrets only transiently."""
        pipeline = context.get_full_pipeline_json(redact_secrets=False)
        if context.is_database and context.db_connection_meta and self.repository is not None:
            resolved_conn = self.repository.resolve_connection(context.db_connection_meta)
            libpq_str = build_libpq_conninfo(resolved_conn)
            for stage in pipeline:
                if isinstance(stage, dict) and stage.get("type") == "readers.pgpointcloud":
                    stage["connection"] = libpq_str
        return pipeline

    def load_file(self, file_path: str) -> None:
        if not file_path:
            return

        file_name = os.path.basename(file_path)
        self.status_message.emit(f"Loading: {file_name}...", 0)
        self.progress_update.emit(-1)

        if self._reader_factory is not None:
            scoped = self._reader_factory()
            basic_r, meta_e, sampler = scoped, scoped, scoped
        else:
            basic_r, meta_e, sampler = (
                self.basic_reader,
                self.metadata_extractor,
                self.data_sampler,
            )

        worker = ReaderWorker(
            file_path=file_path,
            basic_reader=basic_r,
            metadata_extractor=meta_e,
            data_sampler=sampler,
            logger=self.logger,
        )
        worker.finished.connect(self._on_load_finished)
        worker.error.connect(self._on_worker_error)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.progress.connect(self.progress_update.emit)

        self.task_manager.run_worker(worker)

    def _on_load_finished(
        self,
        file_path: str,
        bounds: Dict[str, Any],
        full_meta: Dict[str, Any],
        summary_meta: Dict[str, Any],
        sample_data: Dict[Any, Any],
        reader_config: Optional[List[Any]] = None,
    ) -> None:
        file_name = os.path.basename(file_path)
        context = LayerContext(
            file_path,
            summary_meta,
            full_meta,
            reader_config=reader_config,
        )
        context.current_render_data = sample_data
        context.bounds = bounds
        self._data_cache[file_path] = context
        self.active_layer_path = file_path

        self.status_message.emit(f"'{file_name}' loaded successfully.", 5000)
        self.file_loaded.emit(file_path, file_name)
        self.progress_update.emit(100)

    def _detect_srid(self, layer: Optional[LayerContext]) -> Optional[int]:
        if not layer:
            return None
        epsg = layer.metadata.get("epsg")
        if epsg and str(epsg).isdigit():
            return int(epsg)
        if layer.full_metadata:
            raw_las = (
                layer.full_metadata.get("metadata", {})
                .get("metadata", {})
                .get("readers.las", {})
            )
            wkt = raw_las.get("srs", {}).get("wkt") or raw_las.get("spatialreference")
            if wkt:
                parsed = GeoUtils.parse_crs_info(wkt)
                if parsed.get("epsg"):
                    return int(parsed["epsg"])
        return None

    def import_layer_to_db(
        self,
        source_path: str,
        conn_info: Dict[str, Any],
        schema: str,
        table: str,
    ) -> None:
        source_name = os.path.basename(source_path)
        layer = self._data_cache.get(source_path)
        detected_srid = self._detect_srid(layer)
        resolved_conn = (
            self.repository.resolve_connection(conn_info)
            if self.repository is not None
            else dict(conn_info)
        )

        self.logger.info(
            f"Importing file '{source_name}' to DB (SRID: {detected_srid or 'auto'})"
        )
        worker = DbImportWorker(
            files=[source_path],
            conn_info=resolved_conn,
            schema=schema,
            table=table,
            srid=detected_srid,
        )
        self._connect_db_signals(worker)
        self.task_manager.track_qthread(worker)

    def load_from_database(
        self,
        conn_info: Dict[str, Any],
        schema: str,
        table: str,
        where: str = "",
        where_sql: Optional[str] = None,
        where_params: Optional[Dict[str, Any]] = None,
    ) -> None:
        resolved_conn = (
            self.repository.resolve_connection(conn_info)
            if self.repository is not None
            else dict(conn_info)
        )
        self.status_message.emit(f"Loading {schema}.{table} from database...", 0)
        worker = DbLoadWorker(
            conn_info=resolved_conn,
            schema=schema,
            table=table,
            where_clause=where,
            where_sql=where_sql,
            where_params=where_params,
        )
        worker.signals.progress.connect(self.progress_update.emit)
        worker.signals.finished.connect(self._on_db_load_finished)
        worker.signals.error.connect(self._on_worker_error)
        worker.signals.cancelled.connect(self._on_worker_cancelled)
        self.task_manager.track_qthread(worker)

    def _on_db_load_finished(self, payload: Dict[str, Any]) -> None:
        safe_conn = {k: v for k, v in payload["conn"].items() if k != "password"}
        unique_id = f"DB://{safe_conn['host']}/{payload['table_info']}"
        if payload.get("query_filter"):
            unique_id += f"?{payload['query_filter']}"

        table_parts = payload["table_info"].split(".")
        schema = table_parts[0] if len(table_parts) > 1 else "public"
        table = table_parts[-1]

        # Store connection string WITHOUT plaintext password on LayerContext.
        db_reader_config: Dict[str, Any] = {
            "type": "readers.pgpointcloud",
            "connection": build_libpq_conninfo(safe_conn),
            "schema": schema,
            "table": table,
            "column": "patch",
            "where": payload.get("query_filter", ""),
        }

        context = LayerContext(
            unique_id,
            payload.get("summary_metadata", {}),
            payload.get("raw_metadata", {}),
            reader_config=db_reader_config,
        )
        context.current_render_data = payload["data"]
        context.bounds = payload["bounds"]
        context.is_database = True
        context.db_connection_meta = copy.deepcopy(safe_conn)

        self._data_cache[unique_id] = context
        self.active_layer_path = unique_id

        self.file_loaded.emit(unique_id, payload["table_info"])
        self.status_message.emit("Layer loaded from database.", 3000)
        self.progress_update.emit(100)

    def merge_layers(self, file_paths: List[str], output_name: str = "Merged") -> None:
        if not file_paths:
            return
        self.status_message.emit(f"Merging {len(file_paths)} layers...", 0)
        self.progress_update.emit(-1)

        worker = MergeWorker(file_paths, output_name=output_name)
        worker.finished.connect(self._on_load_finished)
        worker.error.connect(self._on_worker_error)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.progress.connect(self.progress_update.emit)

        self.task_manager.run_worker(worker)

    def remove_layer(self, file_path: str) -> None:
        if file_path in self._data_cache:
            del self._data_cache[file_path]
            if self.active_layer_path == file_path:
                self.active_layer_path = None
            self.file_removed.emit(file_path)

    def _connect_db_signals(self, worker: DbImportWorker) -> None:
        worker.signals.progress.connect(self.progress_update.emit)
        worker.signals.error.connect(self._on_worker_error)
        worker.signals.cancelled.connect(self._on_worker_cancelled)
        worker.signals.finished.connect(lambda msg: self.status_message.emit(str(msg), 5000))

    def _on_worker_cancelled(self) -> None:
        self.progress_update.emit(0)
        self.status_message.emit("Operation cancelled.", 3000)
        self.log_message.emit("INFO", "Data operation cancelled by user.")

    def _on_worker_error(self, error_msg: str) -> None:
        safe_msg = redact_secrets(error_msg)
        _log.error("Data operation failed: %s", safe_msg)
        self.progress_update.emit(0)
        self.log_message.emit("ERROR", f"Data operation failed: {safe_msg}")
        self.status_message.emit("Operation failed. Check logs for details.", 5000)

"""Database Manager dialog with asynchronous DB/network I/O and SQL-safe query building."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QIcon, QIntValidator
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStyle,
    QTabWidget,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.database.inspector import DbInspector
from core.database.query_builder import (
    FilterRule,
    SpatialFilter,
    build_pointcloud_where_clause,
    quote_identifier,
    validate_identifier,
)
from core.database.repository import Repository
from core.database.workers import DbCallableWorker, DbImportWorker, DbQueryWorker
from core.logger import get_logger
from core.paths import get_icon_path
from core.task_manager import TaskManager
from ui.tab_viewers import GISMapView

_log = get_logger("ui.db_manager")

_EXCLUDED_SYSTEM_TABLES = frozenset(
    {
        "spatial_ref_sys",
        "geometry_columns",
        "geography_columns",
        "topology",
        "pointcloud_formats",
        "pointcloud_columns",
    }
)


class NewConnectionDialog(QDialog):
    """Dialog for creating and asynchronously testing a PostgreSQL/PostGIS connection."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New PostGIS Connection")
        self.resize(340, 290)
        self.conn_data: Dict[str, Any] = {}
        self._task_manager = TaskManager(self)
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.le_name = QLineEdit("Local DB")
        self.le_host = QLineEdit("localhost")
        self.le_port = QLineEdit("5432")
        self.le_port.setValidator(QIntValidator(1, 65535, self))
        self.le_db = QLineEdit()
        self.le_user = QLineEdit("postgres")
        self.le_pass = QLineEdit()
        self.le_pass.setEchoMode(QLineEdit.Password)

        form.addRow("Name:", self.le_name)
        form.addRow("Host:", self.le_host)
        form.addRow("Port:", self.le_port)
        form.addRow("Database:", self.le_db)
        form.addRow("Username:", self.le_user)
        form.addRow("Password:", self.le_pass)
        layout.addLayout(form)

        self.btn_test = QPushButton("Test Connection")
        self.btn_test.clicked.connect(self._on_test)
        layout.addWidget(self.btn_test)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate_inputs(self, require_name: bool = True) -> Optional[Dict[str, Any]]:
        name = self.le_name.text().strip()
        host = self.le_host.text().strip()
        dbname = self.le_db.text().strip()
        port_text = self.le_port.text().strip()

        if require_name and not name:
            QMessageBox.warning(self, "Validation Error", "Connection name is required.")
            return None
        if not host:
            QMessageBox.warning(self, "Validation Error", "Host is required.")
            return None
        if not dbname:
            QMessageBox.warning(self, "Validation Error", "Database name is required.")
            return None
        try:
            port = int(port_text)
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            QMessageBox.warning(
                self, "Validation Error", "Port must be a number between 1 and 65535."
            )
            return None

        return {
            "name": name,
            "host": host,
            "port": port,
            "dbname": dbname,
            "database_name": dbname,
            "user": self.le_user.text().strip(),
            "username": self.le_user.text().strip(),
            "password": self.le_pass.text(),
            "db_type": "postgresql",
        }

    def _on_test(self) -> None:
        conn_cfg = self._validate_inputs(require_name=False)
        if not conn_cfg:
            return

        self.btn_test.setEnabled(False)
        self.btn_test.setText("Testing...")

        def _probe() -> int:
            with DbInspector(conn_cfg, connect_timeout=5) as insp:
                return len(insp.get_schemas())

        worker = DbCallableWorker(_probe)

        def _ok(schema_count: int) -> None:
            self.btn_test.setEnabled(True)
            self.btn_test.setText("Test Connection")
            QMessageBox.information(
                self,
                "Connection Successful",
                f"Connected successfully ({schema_count} schemas visible).",
            )

        def _err(err_msg: str) -> None:
            self.btn_test.setEnabled(True)
            self.btn_test.setText("Test Connection")
            QMessageBox.critical(self, "Connection Failed", err_msg)

        worker.finished_success.connect(_ok)
        worker.finished_error.connect(_err)
        self._task_manager.track_qthread(worker)

    def _on_save(self) -> None:
        validated = self._validate_inputs(require_name=True)
        if not validated:
            return
        self.conn_data = validated
        self.accept()

    def closeEvent(self, event) -> None:
        self._task_manager.shutdown(timeout_ms=2000)
        super().closeEvent(event)


class DbManagerDialog(QDialog):
    """Database browser, parameterized spatial/attribute query builder, and batch importer."""

    def __init__(
        self,
        data_controller: Any,
        parent: Optional[QWidget] = None,
        repository: Optional[Repository] = None,
        task_manager: Optional[TaskManager] = None,
    ) -> None:
        super().__init__(parent)
        self.data_controller = data_controller
        self._owns_repo = repository is None
        self.repository = repository or Repository()
        self.task_manager = task_manager or TaskManager(self)
        self._local_tasks = TaskManager(self)

        self.active_conn_meta: Optional[Dict[str, Any]] = None
        self.current_schema: Optional[str] = None
        self.current_table: Optional[str] = None
        self.current_columns: List[Dict[str, Any]] = []

        self.spatial_filter_data: Optional[Dict[str, Any]] = None
        self.rule_rows: List[Dict[str, Any]] = []
        self.current_draw_mode: Optional[str] = None

        self.setWindowTitle("Database Manager")
        self.resize(1100, 700)
        self._setup_ui()
        self._load_connections()

    @staticmethod
    def _icon(name: str) -> QIcon:
        return QIcon(str(get_icon_path(name)))

    def _setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        toolbar = QToolBar()
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        main_layout.addWidget(toolbar)

        toolbar.addAction(
            QAction(
                self._icon("add_connection.png"),
                "New",
                self,
                triggered=self._open_new_conn_dialog,
            )
        )
        toolbar.addAction(
            QAction(
                self._icon("refresh.png"),
                "Refresh",
                self,
                triggered=self._load_connections,
            )
        )
        toolbar.addSeparator()

        splitter = QSplitter(Qt.Horizontal)
        main_layout.addWidget(splitter)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Browser")
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        splitter.addWidget(self.tree)

        self.right_widget = QWidget()
        self.right_layout = QVBoxLayout(self.right_widget)
        splitter.addWidget(self.right_widget)

        self.tab_widget = QTabWidget()
        self.right_layout.addWidget(self.tab_widget)

        self._setup_query_tab()
        self._setup_import_tab()
        splitter.setStretchFactor(1, 3)

    def _setup_query_tab(self) -> None:
        self.tab_query = QWidget()
        layout = QVBoxLayout(self.tab_query)

        self.query_map_view = GISMapView()
        layout.addWidget(self.query_map_view, stretch=4)

        action_layout = QHBoxLayout()

        btn_rect = QPushButton("Rectangle")
        btn_rect.setIcon(self._icon("crop.png"))
        btn_rect.clicked.connect(lambda: self._trigger_draw("bbox"))

        btn_poly = QPushButton("Polygon")
        btn_poly.setIcon(self._icon("polygon.png"))
        btn_poly.clicked.connect(lambda: self._trigger_draw("polygon"))

        btn_line = QPushButton("Line")
        btn_line.setIcon(self._icon("line.png"))
        btn_line.clicked.connect(lambda: self._trigger_draw("line"))

        self.spin_buffer = QDoubleSpinBox()
        self.spin_buffer.setRange(0.1, 10000.0)
        self.spin_buffer.setValue(10.0)
        self.spin_buffer.setSuffix(" m")
        self.spin_buffer.setToolTip("Buffer distance for line selection")

        self.btn_add_rule = QPushButton("Add Rule")
        self.btn_add_rule.setIcon(self._icon("add.png"))
        self.btn_add_rule.clicked.connect(self._add_rule)
        self.btn_add_rule.setToolTip("Add attribute filter rule")

        self.btn_test_query = QPushButton("Test Query")
        self.btn_test_query.setIcon(self._icon("run.png"))
        self.btn_test_query.clicked.connect(self._test_query_count)
        self.btn_test_query.setEnabled(False)

        self.btn_load_layer = QPushButton("Load as Layer")
        self.btn_load_layer.setIcon(self._icon("load_to.png"))
        self.btn_load_layer.setEnabled(False)
        self.btn_load_layer.clicked.connect(self._on_load_to_canvas)

        action_layout.addWidget(btn_rect)
        action_layout.addWidget(btn_poly)
        action_layout.addWidget(btn_line)
        action_layout.addWidget(self.spin_buffer)
        action_layout.addWidget(self.btn_add_rule)
        action_layout.addStretch()
        action_layout.addWidget(self.btn_test_query)
        action_layout.addWidget(self.btn_load_layer)
        layout.addLayout(action_layout)

        self.rules_container = QWidget()
        self.rules_container_layout = QVBoxLayout(self.rules_container)
        self.rules_container_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.rules_container)

        self.lbl_query_status = QLabel("Ready.")
        layout.addWidget(self.lbl_query_status)

        self.tab_widget.addTab(self.tab_query, "Query")

        self.query_map_view.bridge.area_drawn.connect(self._inject_spatial_sql)
        self.query_map_view.bridge.wkt_drawn.connect(self._handle_wkt_drawn)

    def _setup_import_tab(self) -> None:
        self.tab_import = QWidget()
        layout = QVBoxLayout(self.tab_import)

        self.list_files = QListWidget()
        self.list_files.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.list_files)

        btn_bar = QHBoxLayout()
        btn_add_file = QPushButton("Add File")
        btn_add_file.setIcon(self._icon("open.png"))
        btn_add_file.clicked.connect(self._add_files_to_list)

        btn_add_layer = QPushButton("Add Active Layer")
        btn_add_layer.setIcon(self._icon("add_layer.png"))
        btn_add_layer.clicked.connect(self._add_layer_to_list)

        btn_remove = QPushButton("Remove")
        btn_remove.setIcon(self._icon("remove.png"))
        btn_remove.clicked.connect(self._remove_selected_files)

        btn_clear = QPushButton("Clear")
        btn_clear.setIcon(self._icon("clear.png"))
        btn_clear.clicked.connect(self.list_files.clear)

        self.btn_import_run = QPushButton("Import to DB")
        self.btn_import_run.setIcon(self._icon("send_to.png"))
        self.btn_import_run.clicked.connect(self._run_import)

        self.btn_import_cancel = QPushButton("Cancel")
        self.btn_import_cancel.clicked.connect(self._local_tasks.cancel_all)
        self.btn_import_cancel.hide()

        btn_bar.addWidget(btn_add_file)
        btn_bar.addWidget(btn_add_layer)
        btn_bar.addWidget(btn_remove)
        btn_bar.addWidget(btn_clear)
        btn_bar.addStretch()
        btn_bar.addWidget(self.btn_import_cancel)
        btn_bar.addWidget(self.btn_import_run)
        layout.addLayout(btn_bar)

        self.import_progress = QProgressBar()
        self.import_progress.setRange(0, 100)
        self.import_progress.setTextVisible(True)
        self.import_progress.hide()
        layout.addWidget(self.import_progress)

        layout.addStretch()
        self.tab_widget.addTab(self.tab_import, "Import")

    def _run_async(self, fn, on_success, on_error=None) -> None:
        worker = DbCallableWorker(fn)
        worker.finished_success.connect(on_success)
        if on_error is not None:
            worker.finished_error.connect(on_error)
        else:
            worker.finished_error.connect(
                lambda err: QMessageBox.critical(self, "Database Error", err)
            )
        self._local_tasks.track_qthread(worker)

    def _add_files_to_list(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Files", "", "LAS/LAZ Files (*.las *.laz)"
        )
        if files:
            self.list_files.addItems(files)

    def _add_layer_to_list(self) -> None:
        if self.data_controller.active_layer_path:
            self.list_files.addItem(self.data_controller.active_layer_path)
        else:
            QMessageBox.warning(self, "Warning", "No active layer selected.")

    def _remove_selected_files(self) -> None:
        for item in self.list_files.selectedItems():
            self.list_files.takeItem(self.list_files.row(item))

    def _run_import(self) -> None:
        if not self.active_conn_meta or not self.current_schema or not self.current_table:
            QMessageBox.warning(self, "Warning", "Please select a target table.")
            return

        count = self.list_files.count()
        if count == 0:
            QMessageBox.warning(self, "Warning", "File list is empty.")
            return

        files_to_import = []
        for idx in range(count):
            item = self.list_files.item(idx)
            if not item.data(Qt.UserRole):
                files_to_import.append(item.text())

        if not files_to_import:
            QMessageBox.information(self, "Info", "No new files to import.")
            return

        resolved_conn = self.repository.resolve_connection(self.active_conn_meta)
        self.btn_import_run.setEnabled(False)
        self.btn_import_cancel.show()
        self.lbl_query_status.setText("Importing...")
        self.import_progress.setValue(0)
        self.import_progress.show()

        worker = DbImportWorker(
            files=files_to_import,
            conn_info=resolved_conn,
            schema=self.current_schema,
            table=self.current_table,
            srid=None,
        )
        worker.signals.progress.connect(self._on_import_progress)
        worker.signals.finished.connect(self._on_import_finished)
        worker.signals.cancelled.connect(self._on_import_cancelled)
        worker.signals.error.connect(lambda err: QMessageBox.critical(self, "Import Error", err))
        worker.signals.item_finished.connect(self._on_single_file_finished)
        self._local_tasks.track_qthread(worker)

    def _on_import_progress(self, val: int) -> None:
        self.import_progress.setValue(max(0, min(100, int(val))))

    def _on_import_cancelled(self) -> None:
        self.btn_import_run.setEnabled(True)
        self.btn_import_cancel.hide()
        self.import_progress.hide()
        self.lbl_query_status.setText("Import cancelled.")

    def _on_import_finished(self, msg: Any) -> None:
        self.btn_import_run.setEnabled(True)
        self.btn_import_cancel.hide()
        self.import_progress.hide()
        self.lbl_query_status.setText("Import completed.")
        QMessageBox.information(self, "Completed", str(msg))

    def _on_single_file_finished(self, file_path: str) -> None:
        items = self.list_files.findItems(file_path, Qt.MatchExactly)
        for item in items:
            item.setData(Qt.UserRole, True)
            item.setBackground(QColor("#d4edda"))
            item.setForeground(QColor("#155724"))

    def _trigger_draw(self, mode: str) -> None:
        if not self.current_table:
            QMessageBox.warning(self, "Warning", "Please select a table first.")
            return

        self.current_draw_mode = mode
        if mode == "bbox":
            self.query_map_view.page().runJavaScript("window.startDrawingJS();")
        elif mode == "polygon":
            self.query_map_view.page().runJavaScript("window.startDrawPolygonJS();")
        elif mode == "line":
            self.query_map_view.page().runJavaScript("window.startDrawLineJS();")

    def _add_rule(self) -> None:
        if not self.active_conn_meta or not self.current_schema or not self.current_table:
            QMessageBox.warning(self, "Warning", "Please select a table first.")
            return

        if self.current_columns:
            self._append_rule_row(self.current_columns)
            return

        conn_meta = dict(self.active_conn_meta)
        schema = self.current_schema
        table = self.current_table
        self.btn_add_rule.setEnabled(False)
        self.lbl_query_status.setText("Loading columns...")

        def _fetch_cols() -> List[Dict[str, Any]]:
            resolved = self.repository.resolve_connection(conn_meta)
            with DbInspector(resolved) as insp:
                return insp.get_columns(schema, table)

        def _on_cols(cols: List[Dict[str, Any]]) -> None:
            self.btn_add_rule.setEnabled(True)
            self.lbl_query_status.setText("Ready.")
            self.current_columns = cols
            self._append_rule_row(cols)

        def _on_err(err: str) -> None:
            self.btn_add_rule.setEnabled(True)
            self.lbl_query_status.setText("Failed to load columns.")
            QMessageBox.critical(self, "Error", f"Could not fetch columns: {err}")

        self._run_async(_fetch_cols, _on_cols, _on_err)

    def _append_rule_row(self, cols: List[Dict[str, Any]]) -> None:
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)

        cb_col = QComboBox()
        for col in cols:
            cb_col.addItem(col["name"], col.get("type"))

        cb_op = QComboBox()
        cb_op.addItems(["=", "!=", ">", "<", ">=", "<=", "LIKE", "NOT LIKE"])

        le_val = QLineEdit()
        le_val.setPlaceholderText("Value")

        btn_del = QPushButton()
        btn_del.setIcon(self._icon("remove.png"))
        btn_del.setFixedSize(24, 24)
        btn_del.setAccessibleName("Remove filter rule")
        btn_del.clicked.connect(lambda: self._remove_rule_row(row_widget))

        row_layout.addWidget(cb_col, stretch=2)
        row_layout.addWidget(cb_op, stretch=1)
        row_layout.addWidget(le_val, stretch=2)
        row_layout.addWidget(btn_del, 0, Qt.AlignVCenter)

        self.rules_container_layout.addWidget(row_widget)
        self.rule_rows.append(
            {"widget": row_widget, "col": cb_col, "op": cb_op, "val": le_val}
        )

    def _remove_rule_row(self, widget: QWidget) -> None:
        self.rules_container_layout.removeWidget(widget)
        widget.deleteLater()
        self.rule_rows = [r for r in self.rule_rows if r["widget"] != widget]

    def _inject_spatial_sql(self, minx: float, miny: float, maxx: float, maxy: float) -> None:
        if not self.current_schema or not self.current_table:
            return
        self.spatial_filter_data = {"type": "bbox", "coords": (minx, miny, maxx, maxy)}
        self.lbl_query_status.setText(f"Selected: BBOX [{minx:.4f}, {miny:.4f}]")
        self.btn_load_layer.setEnabled(True)
        self.btn_test_query.setEnabled(True)

    def _handle_wkt_drawn(self, wkt: str) -> None:
        if not self.current_schema or not self.current_table:
            return
        mode = self.current_draw_mode or "polygon"
        self.spatial_filter_data = {"type": mode, "wkt": wkt}
        self.lbl_query_status.setText(f"Selected: {mode.upper()} (WKT)")
        self.btn_load_layer.setEnabled(True)
        self.btn_test_query.setEnabled(True)

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        data = item.data(0, Qt.UserRole)
        if not isinstance(data, dict):
            return
        if data.get("type") in ("table", "view"):
            self.current_schema = data["schema"]
            self.current_table = data["name"]
            self.active_conn_meta = data["conn"]
            self.current_columns = []

            self.tab_widget.setTabText(0, str(self.current_table))
            self.tab_widget.setEnabled(True)
            self.btn_load_layer.setEnabled(True)
            self.btn_test_query.setEnabled(True)

            for r in self.rule_rows:
                r["widget"].deleteLater()
            self.rule_rows.clear()
            self.spatial_filter_data = None
            self.lbl_query_status.setText("Ready.")

    def _load_connections(self) -> None:
        self.tree.clear()

        def _on_loaded(conns: List[Dict[str, Any]]) -> None:
            self.tree.clear()
            for conn in conns:
                node = QTreeWidgetItem(self.tree, [conn["name"]])
                node.setIcon(0, self.style().standardIcon(QStyle.SP_DriveNetIcon))
                node.setData(0, Qt.UserRole, {"type": "connection", "data": conn})
                QTreeWidgetItem(node)

        self._run_async(self.repository.get_connections, _on_loaded)

    def _open_new_conn_dialog(self) -> None:
        dlg = NewConnectionDialog(self)
        if dlg.exec_():
            conn_data = dict(dlg.conn_data)

            def _after_save(ok: bool) -> None:
                if ok:
                    self._load_connections()
                else:
                    QMessageBox.critical(
                        self,
                        "Save Failed",
                        "Could not save connection. Ensure the name is unique and fields are valid.",
                    )

            self._run_async(lambda: self.repository.save_connection(conn_data), _after_save)

    def _build_safe_predicates(self):
        """Return (sa_where, params, pdal_where) validated against SQL injection."""
        rules = [
            FilterRule(
                column=row["col"].currentText(),
                operator=row["op"].currentText(),
                value=row["val"].text(),
            )
            for row in self.rule_rows
        ]
        allowed_cols = (
            [c["name"] for c in self.current_columns] if self.current_columns else None
        )

        spatial: Optional[SpatialFilter] = None
        if self.spatial_filter_data:
            ftype = self.spatial_filter_data.get("type", "")
            if ftype == "bbox":
                spatial = SpatialFilter(kind="bbox", coords=self.spatial_filter_data["coords"])
            elif ftype == "polygon":
                spatial = SpatialFilter(kind="polygon", wkt=self.spatial_filter_data["wkt"])
            elif ftype == "line":
                spatial = SpatialFilter(
                    kind="line",
                    wkt=self.spatial_filter_data["wkt"],
                    buffer_m=float(self.spin_buffer.value()),
                )

        return build_pointcloud_where_clause(
            rules=rules,
            allowed_columns=allowed_cols,
            spatial_filter=spatial,
        )

    def _test_query_count(self) -> None:
        if not self.active_conn_meta or not self.current_schema or not self.current_table:
            return

        try:
            q_schema = quote_identifier(self.current_schema, label="schema name")
            q_table = quote_identifier(self.current_table, label="table name")
            sa_where, params, _ = self._build_safe_predicates()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Filter", str(exc))
            return

        sql = f"SELECT sum(PC_NumPoints(patch)) FROM {q_schema}.{q_table}"
        if sa_where:
            sql += f" WHERE {sa_where}"

        resolved_conn = self.repository.resolve_connection(self.active_conn_meta)
        self.lbl_query_status.setText("Counting points...")
        self.btn_test_query.setEnabled(False)

        worker = DbQueryWorker(resolved_conn, sql, params=params)
        worker.finished_success.connect(self._on_test_query_success)
        worker.finished_error.connect(self._on_test_query_error)
        self._local_tasks.track_qthread(worker)

    def _on_test_query_error(self, err: str) -> None:
        self.btn_test_query.setEnabled(True)
        self.lbl_query_status.setText("Query failed.")
        QMessageBox.critical(self, "Query Error", err)

    def _on_test_query_success(self, df: Any) -> None:
        self.btn_test_query.setEnabled(True)
        self.lbl_query_status.setText("Ready.")
        count = 0
        if not df.empty and df.iloc[0, 0] is not None:
            count = int(df.iloc[0, 0])
        QMessageBox.information(
            self, "Query Result", f"The query returned {count:,} points."
        )

    def _on_load_to_canvas(self) -> None:
        if not self.active_conn_meta or not self.current_schema or not self.current_table:
            return
        try:
            sa_where, params, pdal_where = self._build_safe_predicates()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Filter", str(exc))
            return

        self.data_controller.load_from_database(
            self.active_conn_meta,
            self.current_schema,
            self.current_table,
            where=pdal_where,
            where_sql=sa_where,
            where_params=params,
        )
        self.query_map_view.page().runJavaScript("window.clearDrawingsJS();")
        self.close()

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if item.childCount() == 1 and item.child(0).text(0) == "":
            item.removeChild(item.child(0))
        else:
            return

        data = item.data(0, Qt.UserRole)
        if not isinstance(data, dict):
            return

        node_type = data.get("type")
        conn_meta = data["data"] if node_type == "connection" else data["conn"]
        loading_node = QTreeWidgetItem(item, ["Loading..."])

        if node_type == "connection":
            def _load_schemas() -> List[str]:
                resolved = self.repository.resolve_connection(conn_meta)
                with DbInspector(resolved) as insp:
                    return [
                        s
                        for s in insp.get_schemas()
                        if not s.startswith("pg_") and s != "information_schema"
                    ]

            def _populate_schemas(schemas: List[str]) -> None:
                item.removeChild(loading_node)
                for s in schemas:
                    child = QTreeWidgetItem(item, [s])
                    child.setData(
                        0, Qt.UserRole, {"type": "schema", "name": s, "conn": conn_meta}
                    )
                    child.setIcon(0, self._icon("schema.png"))
                    QTreeWidgetItem(child)

            def _err(msg: str) -> None:
                item.removeChild(loading_node)
                QTreeWidgetItem(item)
                QMessageBox.critical(self, "Browser Error", msg)

            self._run_async(_load_schemas, _populate_schemas, _err)

        elif node_type == "schema":
            schema_name = data["name"]

            def _load_objects():
                resolved = self.repository.resolve_connection(conn_meta)
                with DbInspector(resolved) as insp:
                    tables = [
                        t
                        for t in insp.get_tables(schema_name)
                        if t.lower() not in _EXCLUDED_SYSTEM_TABLES
                    ]
                    views = [
                        v
                        for v in insp.get_views(schema_name)
                        if v.lower() not in _EXCLUDED_SYSTEM_TABLES
                    ]
                    return tables, views

            def _populate_objects(result) -> None:
                tables, views = result
                item.removeChild(loading_node)
                for t in tables:
                    child = QTreeWidgetItem(item, [t])
                    child.setData(
                        0,
                        Qt.UserRole,
                        {
                            "type": "table",
                            "schema": schema_name,
                            "name": t,
                            "conn": conn_meta,
                        },
                    )
                    child.setIcon(0, self._icon("table.png"))
                for v in views:
                    child = QTreeWidgetItem(item, [v])
                    child.setData(
                        0,
                        Qt.UserRole,
                        {
                            "type": "view",
                            "schema": schema_name,
                            "name": v,
                            "conn": conn_meta,
                        },
                    )
                    child.setIcon(0, self._icon("view.png"))

            def _err(msg: str) -> None:
                item.removeChild(loading_node)
                QTreeWidgetItem(item)
                QMessageBox.critical(self, "Browser Error", msg)

            self._run_async(_load_objects, _populate_objects, _err)

    def _show_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if not item:
            return
        data = item.data(0, Qt.UserRole)
        if not isinstance(data, dict):
            return

        menu = QMenu(self)
        node_type = data.get("type")

        if node_type == "connection":
            act_new = menu.addAction(self._icon("add.png"), "New Schema")
            menu.addSeparator()
            act_del = menu.addAction(self._icon("remove.png"), "Delete Connection")
            res = menu.exec_(self.tree.mapToGlobal(pos))
            if res == act_del:
                conn_id = data["data"]["id"]
                reply = QMessageBox.question(
                    self,
                    "Confirm Delete",
                    f"Delete connection '{data['data']['name']}'?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if reply == QMessageBox.Yes:
                    self._run_async(
                        lambda: self.repository.delete_connection(conn_id),
                        lambda ok: self._load_connections() if ok else None,
                    )
            elif res == act_new:
                self._create_new_schema(data["data"])

        elif node_type == "schema":
            act_table = menu.addAction(self._icon("table.png"), "Create Table")
            res = menu.exec_(self.tree.mapToGlobal(pos))
            if res == act_table:
                self._create_new_table(data["conn"], data["name"])

        elif node_type == "table":
            act_ext = menu.addAction(self._icon("map_view.png"), "Show Extent")
            act_del = menu.addAction(self._icon("remove.png"), "Delete Table")
            res = menu.exec_(self.tree.mapToGlobal(pos))
            if res == act_del:
                self._delete_table(data["conn"], data["schema"], data["name"])
            elif res == act_ext:
                self._show_table_extent(data["conn"], data["schema"], data["name"])

    def _create_new_schema(self, conn_meta: Dict[str, Any]) -> None:
        name, ok = QInputDialog.getText(self, "New Schema", "Enter schema name:")
        if not ok or not name.strip():
            return
        try:
            safe_name = validate_identifier(name.strip(), label="schema name")
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Name", str(exc))
            return

        def _op() -> Dict[str, Any]:
            resolved = self.repository.resolve_connection(conn_meta)
            with DbInspector(resolved) as insp:
                return insp.create_schema(safe_name)

        def _done(res: Dict[str, Any]) -> None:
            if res.get("status"):
                self._load_connections()
            else:
                QMessageBox.critical(
                    self, "Error", res.get("error", "Could not create schema.")
                )

        self._run_async(_op, _done)

    def _create_new_table(self, conn_meta: Dict[str, Any], schema_name: str) -> None:
        name, ok = QInputDialog.getText(
            self, "New Table", f"Create table in {schema_name}:"
        )
        if not ok or not name.strip():
            return
        try:
            safe_schema = validate_identifier(schema_name, label="schema name")
            safe_table = validate_identifier(name.strip(), label="table name")
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Name", str(exc))
            return

        def _op() -> Dict[str, Any]:
            resolved = self.repository.resolve_connection(conn_meta)
            with DbInspector(resolved) as insp:
                return insp.create_pc_table(safe_schema, safe_table)

        def _done(res: Dict[str, Any]) -> None:
            if res.get("status"):
                self._load_connections()
            else:
                QMessageBox.critical(
                    self, "Error", res.get("error", "Could not create table.")
                )

        self._run_async(_op, _done)

    def _delete_table(self, conn_meta: Dict[str, Any], schema: str, table: str) -> None:
        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Are you sure you want to delete '{schema}.{table}'?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        def _op() -> Dict[str, Any]:
            resolved = self.repository.resolve_connection(conn_meta)
            with DbInspector(resolved) as insp:
                return insp.drop_table(schema, table)

        def _done(res: Dict[str, Any]) -> None:
            if res.get("status"):
                self._load_connections()
                QMessageBox.information(self, "Success", "Table deleted.")
            else:
                QMessageBox.critical(
                    self, "Error", res.get("error", "Could not delete table.")
                )

        self._run_async(_op, _done)

    def _show_table_extent(self, conn_meta: Dict[str, Any], schema: str, table: str) -> None:
        try:
            q_schema = quote_identifier(schema, label="schema name")
            q_table = quote_identifier(table, label="table name")
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Table", str(exc))
            return

        self.lbl_query_status.setText("Calculating extent...")

        def _fetch_extent():
            resolved = self.repository.resolve_connection(conn_meta)
            with DbInspector(resolved) as insp:
                try:
                    table_srid = int(insp.get_table_srid(schema, table) or 4326)
                    if table_srid <= 0:
                        table_srid = 4326
                except Exception as exc:
                    _log.warning("Failed to fetch SRID for %s.%s (defaulting to 4326): %s", schema, table, exc)
                    table_srid = 4326

                sql = f"""
                WITH extents AS (
                    SELECT
                        source,
                        ST_Transform(
                            ST_SetSRID(ST_Extent(PC_EnvelopeGeometry(patch)::geometry)::geometry, :table_srid),
                            4326
                        ) AS geom
                    FROM {q_schema}.{q_table}
                    GROUP BY source
                )
                SELECT
                    source,
                    ST_XMin(geom) AS minx,
                    ST_YMin(geom) AS miny,
                    ST_XMax(geom) AS maxx,
                    ST_YMax(geom) AS maxy
                FROM extents
                WHERE geom IS NOT NULL
                """
                res = insp.execute_query(sql, params={"table_srid": table_srid})
                if not res["status"]:
                    raise RuntimeError(res["error"])
                return res["data"]

        self._run_async(_fetch_extent, self._on_extent_success, self._on_extent_error)

    def _on_extent_error(self, error_message: str) -> None:
        self.lbl_query_status.setText("Extent calculation failed.")
        self.data_controller.logger.error(f"Extent calculation failed: {error_message}")
        QMessageBox.critical(self, "Error", error_message)

    def _on_extent_success(self, df: Any) -> None:
        self.query_map_view.clear_bbox()

        count = 0
        total_minx = total_miny = total_maxx = total_maxy = None

        for _, row in df.iterrows():
            source = str(row.iloc[0]) if row.iloc[0] else "Unknown"
            minx, miny, maxx, maxy = (
                float(row.iloc[1]),
                float(row.iloc[2]),
                float(row.iloc[3]),
                float(row.iloc[4]),
            )

            total_minx = minx if total_minx is None else min(total_minx, minx)
            total_miny = miny if total_miny is None else min(total_miny, miny)
            total_maxx = maxx if total_maxx is None else max(total_maxx, maxx)
            total_maxy = maxy if total_maxy is None else max(total_maxy, maxy)

            bounds = {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}
            self.query_map_view.draw_bbox(source, bounds)
            count += 1

        self.lbl_query_status.setText(f"Extent shown: {count} sources.")

        if total_minx is not None:
            self.query_map_view.zoom_only(
                {
                    "minx": total_minx,
                    "miny": total_miny,
                    "maxx": total_maxx,
                    "maxy": total_maxy,
                }
            )

    def closeEvent(self, event) -> None:
        self._local_tasks.shutdown(timeout_ms=3000)
        if self._owns_repo:
            self.repository.close()
        super().closeEvent(event)

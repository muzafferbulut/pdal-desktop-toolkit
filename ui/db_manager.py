from PyQt5.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
    QLineEdit,
    QPushButton,
    QLabel,
    QFormLayout,
    QDialogButtonBox,
    QMessageBox,
    QStyle,
    QToolBar,
    QAction,
    QFileDialog,
    QInputDialog,
    QMenu,
    QTabWidget,
    QDoubleSpinBox,
    QListWidget,
    QProgressBar,
    QComboBox,
    QAbstractItemView,
)
from PyQt5.QtGui import (
    QIcon,
    QStandardItemModel,
    QStandardItem,
    QColor
)
from PyQt5.QtCore import Qt
from core.database.inspector import DbInspector
from core.database.repository import Repository
from core.database.workers import DbQueryWorker, DbImportWorker
from ui.tab_viewers import GISMapView


class NewConnectionDialog(QDialog):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New PostGIS Connection")
        self.resize(300, 280)
        self.conn_data = {}
        self._setup_ui()

    def _setup_ui(self):
        l = QVBoxLayout(self)
        f = QFormLayout()
        self.le_name, self.le_host, self.le_port = (
            QLineEdit("Local DB"),
            QLineEdit("localhost"),
            QLineEdit("5432"),
        )
        self.le_db, self.le_user, self.le_pass = (
            QLineEdit(),
            QLineEdit("postgres"),
            QLineEdit(),
        )
        self.le_pass.setEchoMode(QLineEdit.Password)
        f.addRow("Name:", self.le_name)
        f.addRow("Host:", self.le_host)
        f.addRow("Port:", self.le_port)
        f.addRow("DB:", self.le_db)
        f.addRow("User:", self.le_user)
        f.addRow("Pass:", self.le_pass)
        l.addLayout(f)
        btn_t = QPushButton("Test Connection")
        btn_t.clicked.connect(self._on_test)
        l.addWidget(btn_t)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._on_save)
        bb.rejected.connect(self.reject)
        l.addWidget(bb)

    def _on_test(self):
        c = {
            "host": self.le_host.text(),
            "port": self.le_port.text(),
            "user": self.le_user.text(),
            "password": self.le_pass.text(),
            "dbname": self.le_db.text(),
        }
        try:
            DbInspector(c).get_schemas()
            QMessageBox.information(self, "OK", "Success!")
        except Exception as e:
            QMessageBox.critical(self, "Err", str(e))

    def _on_save(self):
        self.conn_data = {
            "name": self.le_name.text(),
            "host": self.le_host.text(),
            "port": self.le_port.text(),
            "database_name": self.le_db.text(),
            "username": self.le_user.text(),
            "password": self.le_pass.text(),
            "db_type": "postgresql",
        }
        self.accept()


class DbManagerDialog(QDialog):

    def __init__(self, data_controller, parent=None):
        super().__init__(parent)
        self.data_controller, self.repository = data_controller, Repository()
        self.active_inspector, self.current_schema, self.current_table = (
            None,
            None,
            None,
        )
        self.spatial_filter_data = None
        self.import_files = []
        self.rule_rows = []
        self.current_import_files = []
        self.current_draw_mode = None

        self.setWindowTitle("Database Manager")
        self.resize(1100, 700)
        self._setup_ui()
        self._load_connections()

    def _setup_ui(self):
        ml = QVBoxLayout(self)
        tb = QToolBar()
        tb.setMovable(False)
        ml.addWidget(tb)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)

        tb.addAction(
            QAction(
                QIcon("ui/resources/icons/add_connection.png"),
                "New",
                self,
                triggered=self._open_new_conn_dialog,
            )
        )
        tb.addAction(
            QAction(
                QIcon("ui/resources/icons/refresh.png"),
                "Refresh",
                self,
                triggered=self._load_connections,
            )
        )
        tb.addSeparator()


        sp = QSplitter(Qt.Horizontal)
        ml.addWidget(sp)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Browser")
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        sp.addWidget(self.tree)

        self.right_widget = QWidget()
        self.right_layout = QVBoxLayout(self.right_widget)
        sp.addWidget(self.right_widget)

        self.tab_widget = QTabWidget()
        self.right_layout.addWidget(self.tab_widget)

        self._setup_query_tab()
        self._setup_import_tab()

        sp.setStretchFactor(1, 3)

    def _setup_query_tab(self):
        self.tab_query = QWidget()
        l = QVBoxLayout(self.tab_query)
        
        self.query_map_view = GISMapView()
        l.addWidget(self.query_map_view, stretch=4)

        action_layout = QHBoxLayout()
        
        btn_rect = QPushButton("Rectangle")
        btn_rect.setIcon(QIcon("ui/resources/icons/crop.png"))
        btn_rect.clicked.connect(lambda: self._trigger_draw("bbox"))
        
        btn_poly = QPushButton("Polygon")
        btn_poly.setIcon(QIcon("ui/resources/icons/polygon.png"))
        btn_poly.clicked.connect(lambda: self._trigger_draw("polygon"))
        
        btn_line = QPushButton("Line")
        btn_line.setIcon(QIcon("ui/resources/icons/line.png"))
        btn_line.clicked.connect(lambda: self._trigger_draw("line"))

        self.spin_buffer = QDoubleSpinBox()
        self.spin_buffer.setRange(0.1, 10000.0)
        self.spin_buffer.setValue(10.0)
        self.spin_buffer.setSuffix(" m")
        self.spin_buffer.setToolTip("Buffer distance for Line drawing")

        btn_add_rule = QPushButton("Add Rule")
        btn_add_rule.setIcon(QIcon("ui/resources/icons/add.png"))
        btn_add_rule.clicked.connect(self._add_rule)
        btn_add_rule.setToolTip("Add attribute filter rule")

        self.btn_test_query = QPushButton("Test Query")
        self.btn_test_query.setIcon(QIcon("ui/resources/icons/run.png"))
        self.btn_test_query.clicked.connect(self._test_query_count)
        self.btn_test_query.setEnabled(False)

        self.btn_load_layer = QPushButton("Load as Layer")
        self.btn_load_layer.setIcon(QIcon("ui/resources/icons/load_to.png"))
        self.btn_load_layer.setEnabled(False)
        self.btn_load_layer.clicked.connect(self._on_load_to_canvas)

        action_layout.addWidget(btn_rect)
        action_layout.addWidget(btn_poly)
        action_layout.addWidget(btn_line)
        action_layout.addWidget(self.spin_buffer)
        action_layout.addWidget(btn_add_rule)
        action_layout.addStretch()
        action_layout.addWidget(self.btn_test_query)
        action_layout.addWidget(self.btn_load_layer)
        
        l.addLayout(action_layout)

        self.rules_container = QWidget()
        self.rules_container_layout = QVBoxLayout(self.rules_container)
        self.rules_container_layout.setContentsMargins(0, 0, 0, 0)
        
        l.addWidget(self.rules_container)

        self.lbl_query_status = QLabel("Ready.")
        self.lbl_query_status.setStyleSheet("color: gray; font-style: italic;")
        l.addWidget(self.lbl_query_status)

        self.tab_widget.addTab(self.tab_query, "Query")
        
        self.query_map_view.bridge.area_drawn.connect(self._inject_spatial_sql)
        self.query_map_view.bridge.wkt_drawn.connect(self._handle_wkt_drawn)

    def _setup_import_tab(self):
        self.tab_import = QWidget()
        l = QVBoxLayout(self.tab_import)

        self.list_files = QListWidget()
        self.list_files.setSelectionMode(QAbstractItemView.ExtendedSelection)
        l.addWidget(self.list_files)
        
        btn_bar = QHBoxLayout()
        btn_add_file = QPushButton("Add File")
        btn_add_file.setIcon(QIcon("ui/resources/icons/open.png"))
        btn_add_file.clicked.connect(self._add_files_to_list)
        btn_add_layer = QPushButton("Add Active Layer")
        btn_add_layer.setIcon(QIcon("ui/resources/icons/add_layer.png"))
        btn_add_layer.clicked.connect(self._add_layer_to_list)
        btn_remove = QPushButton("Remove")
        btn_remove.setIcon(QIcon("ui/resources/icons/remove.png"))
        btn_remove.clicked.connect(self._remove_selected_files)
        btn_clear = QPushButton("Clear")
        btn_clear.setIcon(QIcon("ui/resources/icons/clear.png"))
        btn_clear.clicked.connect(self.list_files.clear)

        self.btn_import_run = QPushButton("Import to DB")
        self.btn_import_run.setIcon(QIcon("ui/resources/icons/send_to.png"))
        self.btn_import_run.setStyleSheet("background-color: #27ae60; color: white; font-weight: bold; padding: 8px;")
        self.btn_import_run.clicked.connect(self._run_import)
        
        btn_bar.addWidget(btn_add_file)
        btn_bar.addWidget(btn_add_layer)
        btn_bar.addWidget(btn_remove)
        btn_bar.addWidget(btn_clear)
        btn_bar.addStretch()
        btn_bar.addWidget(self.btn_import_run)
        l.addLayout(btn_bar)

        self.import_progress = QProgressBar()
        self.import_progress.setTextVisible(False)
        self.import_progress.hide()
        l.addWidget(self.import_progress)

        l.addStretch()
        self.tab_widget.addTab(self.tab_import, "Import")

    def _add_files_to_list(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select Files", "", "LAS/LAZ Files (*.las *.laz)")
        if files:
            self.list_files.addItems(files)

    def _add_layer_to_list(self):
        if self.data_controller.active_layer_path:
            self.list_files.addItem(self.data_controller.active_layer_path)
        else:
            QMessageBox.warning(self, "Warning", "No active layer selected.")

    def _remove_selected_files(self):
        for item in self.list_files.selectedItems():
            self.list_files.takeItem(self.list_files.row(item))

    def _run_import(self):
        if not self.current_schema or not self.current_table:
            QMessageBox.warning(self, "Warning", "Please select a target table.")
            return

        count = self.list_files.count()
        if count == 0:
            QMessageBox.warning(self, "Warning", "File list is empty.")
            return

        files_to_import = []
        for i in range(count):
            item = self.list_files.item(i)
            if not item.data(Qt.UserRole):
                files_to_import.append(item.text())

        if not files_to_import:
            QMessageBox.information(self, "Info", "No new files to import.")
            return

        self.current_import_files = files_to_import
        srid = None 

        self.btn_import_run.setEnabled(False)
        self.lbl_query_status.setText("Importing...")

        self.import_progress.setRange(0, 0)
        self.import_progress.show()
        
        self.import_worker = DbImportWorker(
            files_to_import, 
            self.active_inspector.conn_info, 
            self.current_schema, 
            self.current_table, 
            srid
        )
        self.import_worker.signals.progress.connect(self._on_import_progress)
        self.import_worker.signals.finished.connect(self._on_import_finished)
        self.import_worker.signals.error.connect(lambda e: QMessageBox.critical(self, "Error", e))
        self.import_worker.signals.item_finished.connect(self._on_single_file_finished)
        self.import_worker.start()

    def _on_import_progress(self, val):
        # Worker sends 0-100, but we keep UI indeterminate until finished
        pass

    def _on_import_finished(self, msg):
        self.btn_import_run.setEnabled(True)
        self.import_progress.hide()
        self.lbl_query_status.setText("Operation completed.")
        QMessageBox.information(self, "Completed", str(msg))
        
        self.current_import_files = []

    def _on_single_file_finished(self, file_path):
        items = self.list_files.findItems(file_path, Qt.MatchExactly)
        for item in items:
            item.setData(Qt.UserRole, True)
            item.setBackground(QColor("#d4edda"))
            item.setForeground(QColor("#155724"))

    def _trigger_draw(self, mode):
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

    def _add_rule(self):
        if not self.current_table:
            QMessageBox.warning(self, "Warning", "Please select a table first.")
            return
        
        try:
            cols = self.active_inspector.get_columns(self.current_schema, self.current_table)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not fetch columns: {e}")
            return

        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        
        cb_col = QComboBox()
        for c in cols:
            cb_col.addItem(c['name'], c['type'])
            
        cb_op = QComboBox()
        cb_op.addItems(["=", "!=", ">", "<", ">=", "<=", "LIKE", "NOT LIKE"])
        
        le_val = QLineEdit()
        le_val.setPlaceholderText("Value")
        
        btn_del = QPushButton()
        btn_del.setIcon(QIcon("ui/resources/icons/remove.png"))
        btn_del.setFixedSize(24, 24)
        btn_del.clicked.connect(lambda: self._remove_rule_row(row_widget))
        
        row_layout.addWidget(cb_col, stretch=2)
        row_layout.addWidget(cb_op, stretch=1)
        row_layout.addWidget(le_val, stretch=2)
        row_layout.addWidget(btn_del, 0, Qt.AlignVCenter)
        
        self.rules_container_layout.addWidget(row_widget)
        self.rule_rows.append({"widget": row_widget, "col": cb_col, "op": cb_op, "val": le_val})

    def _remove_rule_row(self, widget):
        self.rules_container_layout.removeWidget(widget)
        widget.deleteLater()
        self.rule_rows = [r for r in self.rule_rows if r["widget"] != widget]

    def _inject_spatial_sql(self, minx, miny, maxx, maxy):
        if not self.current_schema or not self.current_table:
            return

        self.spatial_filter_data = {"type": "bbox", "coords": (minx, miny, maxx, maxy)}
        self.lbl_query_status.setText(f"Selected: BBOX [{minx:.4f}, {miny:.4f}]")
        self.lbl_query_status.setStyleSheet("color: green; font-weight: bold;")
        self.btn_load_layer.setEnabled(True)
        self.btn_test_query.setEnabled(True)

    def _handle_wkt_drawn(self, wkt):
        if not self.current_schema or not self.current_table:
            return

        mode = self.current_draw_mode if self.current_draw_mode else "polygon"
        self.spatial_filter_data = {"type": mode, "wkt": wkt}
        
        self.lbl_query_status.setText(f"Selected: {mode.upper()} (WKT)")
        self.lbl_query_status.setStyleSheet("color: blue; font-weight: bold;")
        self.btn_load_layer.setEnabled(True)
        self.btn_test_query.setEnabled(True)

    def _on_item_clicked(self, i, c):
        d = i.data(0, Qt.UserRole)
        if d.get("type") in ["table", "view"]:
            self.current_schema, self.current_table, self.active_inspector = (
                d["schema"],
                d["name"],
                DbInspector(d["conn"]),
            )
            
            self.tab_widget.setTabText(0, f"{self.current_table}")
            self.tab_widget.setEnabled(True)
            self.btn_load_layer.setEnabled(True)
            self.btn_test_query.setEnabled(True)
            
            for r in self.rule_rows:
                r["widget"].deleteLater()
            self.rule_rows.clear()
            self.spatial_filter_data = None
            self.lbl_query_status.setText("Ready.")

    def _load_connections(self):
        self.tree.clear()
        for c in self.repository.get_connections():
            i = QTreeWidgetItem(self.tree, [c["name"]])
            i.setIcon(0, self.style().standardIcon(QStyle.SP_DriveNetIcon))
            i.setData(0, Qt.UserRole, {"type": "connection", "data": c})
            QTreeWidgetItem(i)

    def _open_new_conn_dialog(self):
        dlg = NewConnectionDialog(self)
        if dlg.exec_() and self.repository.save_connection(dlg.conn_data):
            self._load_connections()

    def _run_sql_query(self):
        if not self.active_inspector:
            return
        
        sql = self._build_query(limit=100)
        
        self.result_view.setDisabled(True)
        self.w = DbQueryWorker(self.active_inspector, sql)
        self.w.finished_success.connect(self._on_query_success)
        self.w.finished_error.connect(lambda e: QMessageBox.critical(self, "Query Error", e))
        self.w.finished.connect(lambda: self.result_view.setDisabled(False))
        self.w.start()

    def _test_query_count(self):
        if not self.active_inspector or not self.current_table:
            return

        where_clause = self._build_query(only_where=True)
        sql = f'SELECT sum(PC_NumPoints(patch)) FROM "{self.current_schema}"."{self.current_table}"'
        if where_clause:
            sql += f" WHERE {where_clause}"
        
        self.lbl_query_status.setText("Counting points...")
        self.w = DbQueryWorker(self.active_inspector, sql)
        self.w.finished_success.connect(self._on_test_query_success)
        self.w.finished_error.connect(lambda e: QMessageBox.critical(self, "Query Error", e))
        self.w.start()

    def _on_test_query_success(self, df):
        self.lbl_query_status.setText("Ready.")
        count = 0
        if not df.empty and df.iloc[0, 0] is not None:
            count = int(df.iloc[0, 0])
        
        QMessageBox.information(self, "Query Result", f"The query returned {count:,} points.")

    def _on_query_success(self, df):
        m = QStandardItemModel(df.shape[0], df.shape[1])
        m.setHorizontalHeaderLabels(list(df.columns))
        for r in range(df.shape[0]):
            for c in range(df.shape[1]):
                m.setItem(r, c, QStandardItem(str(df.iat[r, c])))
        self.result_view.setModel(m)
        self.btn_load_layer.setEnabled(True)

    def _on_load_to_canvas(self):
        where_clause = self._build_query(only_where=True)
        self.data_controller.load_from_database(
            self.active_inspector.conn_info, self.current_schema, self.current_table, where_clause
        )
        self.query_map_view.page().runJavaScript("window.clearDrawingsJS();")
        self.close()

    def _build_query(self, limit=None, only_where=False):
        """
        UI durumuna ve çizim verisine göre dinamik SQL (veya WHERE koşulu) oluşturur.
        """
        schema = self.current_schema
        table = self.current_table
        
        where_parts = []

        if self.spatial_filter_data:
            ftype = self.spatial_filter_data.get("type")
            input_geom_sql = ""
            
            if ftype == "bbox":
                minx, miny, maxx, maxy = self.spatial_filter_data["coords"]
                input_geom_sql = f"ST_MakeEnvelope({minx}, {miny}, {maxx}, {maxy}, 4326)"
            
            elif ftype == "polygon":
                wkt = self.spatial_filter_data["wkt"]
                input_geom_sql = f"ST_GeomFromText('{wkt}', 4326)"
            
            elif ftype == "line":
                wkt = self.spatial_filter_data["wkt"]
                dist = self.spin_buffer.value()
                input_geom_sql = f"ST_Buffer(ST_GeomFromText('{wkt}', 4326)::geography, {dist})::geometry"

            if input_geom_sql:
                where_parts.append(f"ST_Intersects(ST_Transform(PC_EnvelopeGeometry(patch)::geometry, 4326), {input_geom_sql})")

        for row in self.rule_rows:
            col = row["col"].currentText()
            op = row["op"].currentText()
            val = row["val"].text().strip()
            
            if val:
                if not val.replace('.', '', 1).isdigit():
                    val = f"'{val}'"
                where_parts.append(f'"{col}" {op} {val}')

        where_clause = " AND ".join(where_parts)

        if only_where:
            return where_clause

        sql = f'SELECT * FROM "{schema}"."{table}"'
        if where_clause:
            sql += f" WHERE {where_clause}"
        
        if limit:
            sql += f" LIMIT {limit}"
            
        return sql

    def _on_item_expanded(self, i):
        if i.childCount() == 1 and i.child(0).text(0) == "":
            i.removeChild(i.child(0))
        else:
            return
        d = i.data(0, Qt.UserRole)
        EXCLUDED = {
            "spatial_ref_sys",
            "geometry_columns",
            "geography_columns",
            "topology",
            "pointcloud_formats",
            "pointcloud_columns",
        }
        try:
            insp = DbInspector(d["data"] if d["type"] == "connection" else d["conn"])
            if d["type"] == "connection":
                for s in insp.get_schemas():
                    if s.startswith("pg_") or s in ["information_schema"]:
                        continue
                    c = QTreeWidgetItem(i, [s])
                    c.setData(
                        0, Qt.UserRole, {"type": "schema", "name": s, "conn": d["data"]}
                    )
                    c.setIcon(0, QIcon("ui/resources/icons/schema.png"))
                    QTreeWidgetItem(c)
            elif d["type"] == "schema":
                for t in insp.get_tables(d["name"]):
                    if t.lower() in EXCLUDED:
                        continue
                    c = QTreeWidgetItem(i, [t])
                    c.setData(
                        0,
                        Qt.UserRole,
                        {
                            "type": "table",
                            "schema": d["name"],
                            "name": t,
                            "conn": d["conn"],
                        },
                    )
                    c.setIcon(0, QIcon("ui/resources/icons/table.png"))
                for v in insp.get_views(d["name"]):
                    if v.lower() in EXCLUDED:
                        continue
                    c = QTreeWidgetItem(i, [v])
                    c.setData(
                        0,
                        Qt.UserRole,
                        {
                            "type": "view",
                            "schema": d["name"],
                            "name": v,
                            "conn": d["conn"],
                        },
                    )
                    c.setIcon(0, QIcon("ui/resources/icons/view.png"))
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Browser error: {str(e)}")

    def _show_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        if not item:
            return
        d = item.data(0, Qt.UserRole)
        menu = QMenu()
        if d["type"] == "connection":
            act_new = menu.addAction(QIcon("ui/resources/icons/add.png"), "New Schema")
            menu.addSeparator()
            act_del = menu.addAction(
                QIcon("ui/resources/icons/remove.png"), "Delete Connection"
            )
            res = menu.exec_(self.tree.mapToGlobal(pos))
            if res == act_del:
                if self.repository.delete_connection(d["data"]["id"]):
                    self._load_connections()
            elif res == act_new:
                self._create_new_schema(d["data"])
        elif d["type"] == "schema":
            act_table = menu.addAction(
                QIcon("ui/resources/icons/table.png"), "Create Table"
            )
            res = menu.exec_(self.tree.mapToGlobal(pos))
            if res == act_table:
                self._create_new_table(d["conn"], d["name"])

        elif d["type"] == "table":
            act_ext = menu.addAction(QIcon("ui/resources/icons/map_view.png"), "Show Extent")
            act_del = menu.addAction(QIcon("ui/resources/icons/remove.png"), "Delete Table")
            
            res = menu.exec_(self.tree.mapToGlobal(pos))
            
            if res == act_del:
                self._delete_table(d["conn"], d["schema"], d["name"])
            elif res == act_ext:
                self._show_table_extent(d["conn"], d["schema"], d["name"])

    def _create_new_schema(self, conn_info):
        name, ok = QInputDialog.getText(self, "New Schema", "Enter schema name:")
        if ok and name.strip():
            if DbInspector(conn_info).create_schema(name.strip())["status"]:
                self._load_connections()
            else:
                QMessageBox.critical(self, "Error", "Could not create schema.")

    def _create_new_table(self, conn_info, schema_name):
        name, ok = QInputDialog.getText(
            self, "New Table", f"Create table in {schema_name}:"
        )
        if ok and name.strip():
            res = DbInspector(conn_info).create_pc_table(schema_name, name.strip())
            if res["status"]:
                self._load_connections()
            else:
                QMessageBox.critical(self, "Error", res.get("error"))

    def _delete_table(self, conn_info, schema, table):
        res = QMessageBox.question(self, "Confirm", f"Are you sure you want to delete '{schema}.{table}'?", QMessageBox.Yes | QMessageBox.No)
        if res == QMessageBox.Yes:
            insp = DbInspector(conn_info)
            result = insp.drop_table(schema, table)
            if result["status"]:
                self._load_connections()
                QMessageBox.information(self, "Success", "Table deleted.")
            else:
                QMessageBox.critical(self, "Error", result.get("error"))

    def _show_table_extent(self, conn_info, schema, table):
        self.data_controller.logger.info(f"Starting extent calculation for table: {schema}.{table}")
        insp = DbInspector(conn_info)
        
        try:
            table_srid = insp.get_table_srid(schema, table)
            self.data_controller.logger.info(f"Retrieved SRID from DB: {table_srid}")
            if not table_srid or int(table_srid) == 0:
                self.data_controller.logger.warning("SRID is invalid (0 or None). Forcing 4326.")
                table_srid = 4326
        except:
            self.data_controller.logger.error("Exception occurred while fetching SRID. Defaulting to 4326.")
            table_srid = 4326

        sql = f"""
        WITH extents AS (
            SELECT 
                source, 
                ST_Transform(ST_SetSRID(ST_Extent(PC_EnvelopeGeometry(patch)::geometry)::geometry, {table_srid}), 4326) as geom
            FROM "{schema}"."{table}"
            GROUP BY source
        )
        SELECT 
            source, 
            ST_XMin(geom), ST_YMin(geom), ST_XMax(geom), ST_YMax(geom)
        FROM extents
        WHERE geom IS NOT NULL
        """
        
        self.data_controller.logger.info(f"Executing Extent SQL:\n{sql}")
        
        self.lbl_query_status.setText("Calculating extent...")
        self.w = DbQueryWorker(insp, sql)
        self.w.finished_success.connect(self._on_extent_success)
        self.w.finished_error.connect(self._on_extent_error)
        self.w.start()

    def _on_extent_error(self, error_message):
        self.data_controller.logger.error(f"Extent calculation failed: {error_message}")
        QMessageBox.critical(self, "Error", error_message)

    def _on_extent_success(self, df):
        self.data_controller.logger.info(f"Extent query finished. Found {len(df)} rows.")
            
        self.query_map_view.clear_bbox()
        
        count = 0
        total_minx, total_miny, total_maxx, total_maxy = None, None, None, None

        for index, row in df.iterrows():
            source = str(row[0]) if row[0] else "Unknown"
            minx, miny, maxx, maxy = row[1], row[2], row[3], row[4]
            
            self.data_controller.logger.info(f"Source: {source} -> BBox: [{minx}, {miny}, {maxx}, {maxy}]")
            
            if total_minx is None or minx < total_minx: total_minx = minx
            if total_miny is None or miny < total_miny: total_miny = miny
            if total_maxx is None or maxx > total_maxx: total_maxx = maxx
            if total_maxy is None or maxy > total_maxy: total_maxy = maxy

            bounds = {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}
            self.query_map_view.draw_bbox(source, bounds)
            count += 1
            
        self.lbl_query_status.setText(f"Extent shown: {count} sources.")
        
        if total_minx is not None:
             self.query_map_view.zoom_only({"minx": total_minx, "miny": total_miny, "maxx": total_maxx, "maxy": total_maxy})

"""Headless Qt lifecycle and dialog regression tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.paths import configure_geospatial_env

configure_geospatial_env()

from PyQt5.QtCore import QEventLoop, QObject, Qt, QTimer, pyqtSignal  # noqa: E402
from PyQt5.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
import PyQt5.QtWebEngineWidgets  # noqa: E402, F401

import core.tools.implementations  # noqa: E402, F401
from core.application_controller import ApplicationController  # noqa: E402
from core.database.connection import DatabaseManager  # noqa: E402
from core.database.credentials import InMemoryCredentialStore  # noqa: E402
from core.database.repository import Repository  # noqa: E402
from core.task_manager import CancellationToken, TaskManager  # noqa: E402
from core.tools.registry import ToolRegistry  # noqa: E402
from data.readers import LasLazReader  # noqa: E402
from ui.batch_dialog import BatchProcessDialog  # noqa: E402
from ui.db_manager import NewConnectionDialog  # noqa: E402
from ui.filter_dialog import FilterParamsDialog  # noqa: E402
from ui.merge_dialog import MergeDialog  # noqa: E402
from ui.profile_dialog import ProfileDialog  # noqa: E402
from ui.stats_result_dialog import StatsResultDialog  # noqa: E402


_APP = QApplication.instance() or QApplication([])


class _SuccessWorker(QObject):
    finished = pyqtSignal(int)
    error = pyqtSignal(str)

    def run(self) -> None:
        self.finished.emit(99)


class _FailingWorker(QObject):
    finished = pyqtSignal()
    error = pyqtSignal(str)

    def run(self) -> None:
        self.error.emit("simulated failure")


class _CancellableWorker(QObject):
    finished = pyqtSignal()
    cancelled = pyqtSignal()
    error = pyqtSignal(str)

    def __init__(self, token: CancellationToken) -> None:
        super().__init__()
        self._token = token

    def run(self) -> None:
        self._token.cancel()
        if self._token.is_cancelled:
            self.cancelled.emit()
            return
        self.finished.emit()


class TestTaskManagerLifecycle(unittest.TestCase):
    def test_worker_finish_error_cancel_and_shutdown(self) -> None:
        tm = TaskManager()
        busy_events: list[bool] = []
        tm.busy_changed.connect(busy_events.append)

        # 1. Success path
        results: list[int] = []
        loop = QEventLoop()
        worker = _SuccessWorker()
        worker.finished.connect(results.append)
        tm.busy_changed.connect(lambda busy: loop.quit() if not busy else None)
        tm.run_worker(worker)
        QTimer.singleShot(3000, loop.quit)
        loop.exec_()
        self.assertEqual(results, [99])
        self.assertFalse(tm.is_busy)

        # 2. Error path
        errors: list[str] = []
        loop2 = QEventLoop()
        failing = _FailingWorker()
        failing.error.connect(errors.append)
        tm.busy_changed.connect(lambda busy: loop2.quit() if not busy else None)
        tm.run_worker(failing)
        QTimer.singleShot(3000, loop2.quit)
        loop2.exec_()
        self.assertEqual(errors, ["simulated failure"])
        self.assertFalse(tm.is_busy)

        # 3. Cancelled path
        cancelled_flags: list[bool] = []
        loop3 = QEventLoop()
        token = CancellationToken()
        canc = _CancellableWorker(token)
        canc.cancelled.connect(lambda: cancelled_flags.append(True))
        tm.busy_changed.connect(lambda busy: loop3.quit() if not busy else None)
        tm.run_worker(canc, cancel_fn=token.cancel)
        QTimer.singleShot(3000, loop3.quit)
        loop3.exec_()
        self.assertEqual(cancelled_flags, [True])
        self.assertFalse(tm.is_busy)

        self.assertGreaterEqual(len(busy_events), 6)
        tm.shutdown()


class TestDialogsAndControllerLifecycle(unittest.TestCase):
    def test_filter_dialog_guards_unknown_tool_and_builds_known_tool(self) -> None:
        with patch.object(QMessageBox, "critical") as mock_crit:
            bad = FilterParamsDialog("nonexistent_tool_xyz")
            self.assertFalse(bad.is_valid)
            self.assertEqual(bad.exec_(), QDialog.Rejected)
            self.assertTrue(mock_crit.called)
            bad.close()

        first_tool = next(iter(ToolRegistry.get_all_tools().keys()))
        good = FilterParamsDialog(first_tool)
        self.assertTrue(good.is_valid)
        good.close()

    def test_dialogs_handle_edge_cases_safely(self) -> None:
        merge = MergeDialog({"a.las": "Layer A", "b.las": "Layer B"})
        merge.close()

        stats = StatsResultDialog(
            "empty.las",
            {
                "summary": {
                    "X": {"min": 0, "max": 1, "average": 0.5, "count": 0},
                },
                "classifications": {2: 0},
            },
        )
        stats.close()

        prof_empty = ProfileDialog(0.0, 0.0, 0.0, 0.0, [], [])
        prof_empty.close()
        prof_single = ProfileDialog(0.0, 0.0, 0.0, 0.0, [0.0], [5.0])
        prof_single.close()
        prof_multi = ProfileDialog(3.0, 3.2, 5.0, 8.7, [0.0, 1.5, 3.0], [10.0, 12.5, 11.0])
        prof_multi.close()

        conn_dialog = NewConnectionDialog()
        conn_dialog.close()

    def test_controller_di_and_shutdown(self) -> None:
        from core.logger import Logger

        with tempfile.TemporaryDirectory() as td:
            creds = InMemoryCredentialStore()
            db_mgr = DatabaseManager(db_url=f"sqlite:///{td}/app.db")
            db_mgr.init_db(credential_store=creds)
            repo = Repository(db_manager=db_mgr, credential_store=creds)
            reader = LasLazReader()
            app_logger = Logger()
            try:
                ctrl = ApplicationController(
                    basic_reader=reader,
                    metadata_extractor=reader,
                    data_sampler=reader,
                    logger=app_logger,
                    reader_factory=LasLazReader,
                    repository=repo,
                )
                self.assertIs(ctrl.repository, repo)

                batch = BatchProcessDialog(controller=ctrl)
                with patch.object(QMessageBox, "warning") as mock_warn:
                    batch.accept()
                    self.assertTrue(mock_warn.called)
                batch.close()

                ctrl.shutdown()
            finally:
                app_logger.close()
                db_mgr.close()


if __name__ == "__main__":
    unittest.main()

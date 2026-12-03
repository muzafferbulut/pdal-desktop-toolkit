"""Centralized background task lifecycle manager with cooperative cancellation."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Optional, Set

from PyQt5.QtCore import QObject, QThread, pyqtSignal

from core.logger import get_logger

_log = get_logger("task_manager")


class CancellationToken:
    """Thread-safe cooperative cancellation token shared between UI and workers."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(eq=False)
class _ManagedTask:
    thread: QThread
    worker: Optional[QObject]
    cancel_fn: Optional[Callable[[], None]]


class TaskManager(QObject):
    """Owns all QThread/worker lifetimes, preventing leaks, overwrites, and unclean exits."""

    busy_changed = pyqtSignal(bool)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._active: Set[_ManagedTask] = set()
        self._was_busy = False

    @property
    def active_count(self) -> int:
        return len(self._active)

    @property
    def is_busy(self) -> bool:
        return len(self._active) > 0

    def _emit_busy_if_changed(self) -> None:
        now_busy = self.is_busy
        if now_busy != self._was_busy:
            self._was_busy = now_busy
            self.busy_changed.emit(now_busy)

    def run_worker(
        self,
        worker: QObject,
        cancel_fn: Optional[Callable[[], None]] = None,
    ) -> QThread:
        """Move a QObject worker onto a managed QThread and ensure cleanup on any outcome."""
        thread = QThread()
        worker.moveToThread(thread)

        effective_cancel = cancel_fn or getattr(worker, "cancel", None)
        task = _ManagedTask(thread=thread, worker=worker, cancel_fn=effective_cancel)
        self._active.add(task)
        self._emit_busy_if_changed()

        thread.started.connect(worker.run)  # type: ignore[attr-defined]

        # Quit thread cleanly on finished, error, OR cancelled signals.
        for sig_name in ("finished", "error", "cancelled"):
            sig = getattr(worker, sig_name, None)
            if sig is not None:
                sig.connect(thread.quit)

        def _cleanup() -> None:
            self._active.discard(task)
            try:
                worker.deleteLater()
            except RuntimeError:
                pass
            try:
                thread.deleteLater()
            except RuntimeError:
                pass
            self._emit_busy_if_changed()

        thread.finished.connect(_cleanup)
        thread.start()
        return thread

    def track_qthread(
        self,
        thread: QThread,
        cancel_fn: Optional[Callable[[], None]] = None,
    ) -> QThread:
        """Track a QThread subclass (e.g. DbLoadWorker) until completion and clean up safely."""
        effective_cancel = cancel_fn or getattr(thread, "cancel", None)
        task = _ManagedTask(thread=thread, worker=None, cancel_fn=effective_cancel)
        self._active.add(task)
        self._emit_busy_if_changed()

        def _cleanup() -> None:
            self._active.discard(task)
            try:
                thread.deleteLater()
            except RuntimeError:
                pass
            self._emit_busy_if_changed()

        thread.finished.connect(_cleanup)
        if not thread.isRunning():
            thread.start()
        return thread

    def cancel_all(self) -> None:
        """Request cooperative cancellation of every active background task."""
        for task in list(self._active):
            if task.cancel_fn is not None:
                try:
                    task.cancel_fn()
                except Exception as exc:
                    _log.warning("Error invoking task cancel handler: %s", exc)
            try:
                if task.thread.isRunning():
                    task.thread.requestInterruption()
            except RuntimeError:
                pass

    def shutdown(self, timeout_ms: int = 5000) -> None:
        """Cancel and wait for all active threads to exit cleanly before app termination."""
        self.cancel_all()
        for task in list(self._active):
            try:
                if task.thread.isRunning():
                    task.thread.quit()
                    if not task.thread.wait(timeout_ms):
                        _log.warning(
                            "Background thread did not stop within %d ms during shutdown.",
                            timeout_ms,
                        )
            except RuntimeError:
                pass
        self._active.clear()
        self._emit_busy_if_changed()

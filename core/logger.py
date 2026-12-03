"""Application logging with rotating log files, secret redaction, and Qt signal bridge."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from PyQt5.QtCore import QObject, pyqtSignal

from core.paths import get_app_log_dir

LOGGER_ROOT_NAME = "pdal_toolkit"
DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_LOG_BACKUP_COUNT = 5

_SECRET_PATTERNS = (
    # Connection URI credentials: postgresql://user:secret@host
    (re.compile(r"(://[^:/\s@]+:)([^@\s]+)(@)"), r"\1***\3"),
    # Key-value secrets: password=..., pwd=..., token=..., api_key=...
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)\s*([=:])\s*('([^'\\]|\\.)*'|\"([^\"\\]|\\.)*\"|[^\s,;]+)"
        ),
        r"\1\2***",
    ),
)


def redact_secrets(text: str) -> str:
    """Mask database passwords, tokens, and URI credentials in log/error text."""
    sanitized = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class SecretRedactionFilter(logging.Filter):
    """Logging filter that redacts secrets before records reach any handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            record.msg = redact_secrets(rendered)
            record.args = None
        except Exception:
            record.msg = redact_secrets(str(record.msg))
            record.args = None
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        return True


def configure_file_logging(
    log_file: Optional[Path] = None,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure the root toolkit logger with bounded rotating file output."""
    root_logger = logging.getLogger(LOGGER_ROOT_NAME)
    root_logger.setLevel(level)

    if not any(isinstance(f, SecretRedactionFilter) for f in root_logger.filters):
        root_logger.addFilter(SecretRedactionFilter())

    has_file_handler = any(
        isinstance(h, RotatingFileHandler) for h in root_logger.handlers
    )
    if not has_file_handler:
        target = log_file or (get_app_log_dir() / "pdal_toolkit.log")
        target.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            filename=str(target),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s")
        )
        handler.addFilter(SecretRedactionFilter())
        root_logger.addHandler(handler)

    return root_logger


def get_logger(name: str = LOGGER_ROOT_NAME) -> logging.Logger:
    """Return a standard Python logger scoped under the toolkit namespace."""
    configure_file_logging()
    full_name = (
        name
        if name == LOGGER_ROOT_NAME or name.startswith(f"{LOGGER_ROOT_NAME}.")
        else f"{LOGGER_ROOT_NAME}.{name}"
    )
    return logging.getLogger(full_name)


class Logger(QObject):
    """Qt-facing application logger forwarding sanitized messages to UI and rotating file log."""

    log_signal = pyqtSignal(str, str)

    def __init__(self, parent: Optional[QObject] = None, log_file: Optional[Path] = None) -> None:
        super().__init__(parent)
        self._py_logger = configure_file_logging(log_file=log_file)

    def _emit_log(self, level: str, message: str) -> None:
        clean_message = redact_secrets(message)
        timestamp = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
        formatted_message = f"{timestamp} [{level}] > {clean_message}"

        level_num = getattr(logging, level.upper(), logging.INFO)
        self._py_logger.log(level_num, clean_message)
        self.log_signal.emit(level.upper(), formatted_message)

    def debug(self, message: str) -> None:
        self._emit_log("DEBUG", message)

    def info(self, message: str) -> None:
        self._emit_log("INFO", message)

    def warning(self, message: str) -> None:
        self._emit_log("WARNING", message)

    def error(self, message: str) -> None:
        self._emit_log("ERROR", message)

    def close(self) -> None:
        """Flush and close rotating file handlers cleanly on shutdown."""
        for handler in list(self._py_logger.handlers):
            try:
                handler.flush()
                handler.close()
            except OSError:
                pass
            self._py_logger.removeHandler(handler)

"""Entry point for PDAL Desktop Toolkit."""

from __future__ import annotations

import sys
from pathlib import Path

from core.paths import configure_geospatial_env

configure_geospatial_env()

from PyQt5.QtCore import Qt, QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from core.application_controller import ApplicationController  # noqa: E402
from core.logger import Logger  # noqa: E402
from data.readers import LasLazReader  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402


def main() -> None:
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app_logger = Logger()
    reader_instance = LasLazReader()
    app_controller = ApplicationController(
        basic_reader=reader_instance,
        metadata_extractor=reader_instance,
        data_sampler=reader_instance,
        logger=app_logger,
        reader_factory=LasLazReader,
    )
    app.aboutToQuit.connect(app_controller.shutdown)

    main_window = MainWindow(app_logger=app_logger, controller=app_controller)
    main_window.show()

    # Open valid LAS/LAZ file paths passed via CLI or OS file association.
    cli_files = [
        str(Path(arg).resolve())
        for arg in sys.argv[1:]
        if Path(arg).is_file() and Path(arg).suffix.lower() in {".las", ".laz"}
    ]
    if cli_files:
        QTimer.singleShot(
            0, lambda: [app_controller.start_file_loading(p) for p in cli_files]
        )

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

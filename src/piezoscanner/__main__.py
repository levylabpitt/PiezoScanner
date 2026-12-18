"""Entry point: ``python -m piezoscanner``, ``piezoscanner`` (console) or
``piezoscanner-gui`` (no console; what PiezoScanner.bat starts).

Without a console, output goes to ``piezoscanner.log`` next to config.yaml,
and an unhandled error is shown in a dialog instead of vanishing.
"""

from __future__ import annotations

import os
import sys
import traceback

os.environ.setdefault("PYQTGRAPH_QT_LIB", "PyQt6")


def _log_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "Levylab", "PiezoScanner")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "piezoscanner.log")


def _redirect_output() -> str | None:
    """Windowless start: stdout/stderr are None. Send them to a log file."""
    if sys.stderr is not None and sys.stdout is not None:
        return None
    path = _log_path()
    try:
        if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
            os.replace(path, path + ".1")
        log = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log
    import time
    print(f"\n=== PiezoScanner start {time.strftime('%Y-%m-%d %H:%M:%S')} ===", file=sys.stderr)
    return path


def main() -> int:
    log = _redirect_output()

    from PyQt6.QtWidgets import QApplication, QMessageBox

    app = QApplication(sys.argv)
    app.setApplicationName("PiezoScanner")
    app.setOrganizationName("LevyLab")

    def excepthook(kind, value, tb):
        text = "".join(traceback.format_exception(kind, value, tb))
        print(text, file=sys.stderr, flush=True)
        where = f"\n\nDetails were written to:\n{log}" if log else ""
        QMessageBox.critical(None, "PiezoScanner error", f"{kind.__name__}: {value}{where}")

    sys.excepthook = excepthook

    from .gui.main_window import MainWindow

    try:
        window = MainWindow()
    except Exception as exc:  # noqa: BLE001 - startup failure: tell the user, don't vanish
        excepthook(type(exc), exc, exc.__traceback__)
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

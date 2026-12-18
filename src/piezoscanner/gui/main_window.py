"""Main window: wires the engine to the sidebar, image area, scope and focus."""

from __future__ import annotations

import json
import os
import time

import numpy as np
from PyQt6.QtCore import QRectF, QSettings, Qt
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QDockWidget, QFileDialog, QLabel, QMainWindow, QMessageBox, QWidget,
)

from .. import __version__
from ..core import open_rig
from ..core.config import config_path, load_config, save_config
from ..core.engine import Engine, ScanOutcome
from ..core.plans import PLANES, ScanSpec, SweepSpec, raster_seconds
from ..core.storage import ScanFile, export_tsv, load_scan
from . import theme
from .bridge import EngineBridge
from .config_dialog import HardwareDialog
from .focus_view import FocusView
from .image_view import ImageArea
from .scope_view import ScopeView
from .sidebar import Sidebar

STATE_TEXT = {"idle": "Idle", "moving": "Moving", "scanning": "Scanning", "line": "Live line",
              "sweeping": "Z sweep", "fault": "Fault"}
_windows: list = []   # keeps replacement windows alive across a hardware restart


def _fmt_duration(s: float) -> str:
    if not np.isfinite(s):
        return "—"
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {(s % 3600) // 60:02d} min"


class _Profile:
    """Adapter so scan lines can feed the scope's Profile mode."""

    def __init__(self, pixels, axis, axis_values):
        self.pixels, self.axis, self.axis_values = pixels, axis, axis_values


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings()
        self.dark = self.settings.value("dark", True, type=bool)
        self.data_dir = self.settings.value(
            "data_dir", os.path.join(os.path.expanduser("~"), "Documents", "PiezoScanner"))
        self.config, cfg_error = load_config()
        self._session: dict | None = None
        self._shut = False

        # -- hardware -----------------------------------------------------------------
        self.rig, fallback = open_rig(self.config)
        last = self.settings.value("position", "{}")
        try:
            last = json.loads(last) if isinstance(last, str) else {}
        except ValueError:
            last = {}
        self.engine = Engine(self.rig, self.config, last)
        self.cal = {a: self.config.profile(a).calibration_um_per_v for a in self.engine.axes}
        self.limits = self.engine.limits
        self.position = dict(self.engine.position)

        # -- ui ---------------------------------------------------------------------------
        self.setWindowTitle(f"PiezoScanner {__version__}")
        QApplication.instance().setStyleSheet(theme.DARK_QSS if self.dark else theme.LIGHT_QSS)
        travel = {a: (lo * self.cal[a], hi * self.cal[a]) for a, (lo, hi) in self.limits.items()}
        self.sidebar = Sidebar(self.engine.axes, travel)
        self.images = ImageArea(self.dark)
        self.images.set_channels([i.name for i in self.engine.inputs])
        self.setCentralWidget(self.images)
        # Sidebar spans the full height; bottom docks sit under the image only.
        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.side_dock = QDockWidget("Controls", self)
        self.side_dock.setObjectName("dock_controls")
        self.side_dock.setWidget(self.sidebar)
        self.side_dock.setTitleBarWidget(QWidget())
        self.side_dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.side_dock)

        self.scope = ScopeView(self.engine.ring, self.engine.channel_names, self.engine.n_inputs,
                               self.engine.fs, self.cal, self.dark)
        self.scope_dock = self._dock("Scope", self.scope)
        z_um = travel.get("z", (0.0, 1.0))
        self.focus = FocusView([i.name for i in self.engine.inputs], z_um, self.dark)
        self.focus_dock = self._dock("Focus", self.focus)
        self.tabifyDockWidget(self.scope_dock, self.focus_dock)
        self.scope_dock.raise_()
        self.resizeDocks([self.scope_dock], [300], Qt.Orientation.Vertical)
        if "z" not in self.engine.axes:
            self.focus_dock.hide()

        self._build_menu()
        self._build_status()
        self._wire()
        self._restore()

        self.bridge = EngineBridge(self.engine, self)
        self._wire_bridge()
        self.engine.start()

        self._plane_changed(self.sidebar.plane)
        if fallback:
            self.statusBar().showMessage(f"Hardware unavailable → simulator: {fallback}", 15000)
        if cfg_error:
            QMessageBox.warning(self, "Configuration", cfg_error)
        uncal = [a.upper() for a in self.engine.axes if not self.config.profile(a).calibrated]
        if uncal:
            self.lbl_warn.setText(f"⚠ uncalibrated: {', '.join(uncal)}")

    # ==================================================================================
    # construction
    # ==================================================================================
    def _dock(self, title: str, widget: QWidget) -> QDockWidget:
        d = QDockWidget(title, self)
        d.setObjectName(f"dock_{title}")
        d.setWidget(widget)
        d.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                      | QDockWidget.DockWidgetFeature.DockWidgetFloatable
                      | QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, d)
        return d

    def _build_menu(self) -> None:
        mb = self.menuBar()
        m = mb.addMenu("&File")
        for text, slot, key in (("Open scan…", self.open_scan, "Ctrl+O"),
                                ("Export images (TSV)…", self.export_images, "Ctrl+E"),
                                ("Data folder…", self.choose_data_dir, None)):
            a = QAction(text, self)
            if key:
                a.setShortcut(QKeySequence(key))
            a.triggered.connect(slot)
            m.addAction(a)
        m.addSeparator()
        q = QAction("Quit", self)
        q.setShortcut(QKeySequence("Ctrl+Q"))
        q.triggered.connect(self.close)
        m.addAction(q)

        s = mb.addMenu("&Settings")
        hw = QAction("Hardware…", self)
        hw.triggered.connect(self.open_hardware)
        s.addAction(hw)
        dark = QAction("Dark theme", self, checkable=True)
        dark.setChecked(self.dark)
        dark.toggled.connect(self.set_dark)
        s.addAction(dark)
        cfg = QAction("Open config folder", self)
        cfg.triggered.connect(lambda: os.startfile(os.path.dirname(config_path())))
        s.addAction(cfg)

        v = mb.addMenu("&View")
        v.addAction(self.scope_dock.toggleViewAction())
        v.addAction(self.focus_dock.toggleViewAction())

        h = mb.addMenu("&Help")
        about = QAction("About", self)
        about.triggered.connect(self.about)
        h.addAction(about)

    def _build_status(self) -> None:
        sb = self.statusBar()
        self.lbl_hw = QLabel()
        self.lbl_state = QLabel("Idle")
        self.lbl_cursor = QLabel()
        self.lbl_cursor.setProperty("muted", True)
        self.lbl_warn = QLabel()
        self.lbl_warn.setStyleSheet("color: #f5a524;")
        sb.addWidget(self.lbl_hw)
        sb.addWidget(self.lbl_state)
        sb.addWidget(self.lbl_warn)
        sb.addPermanentWidget(self.lbl_cursor)
        rate = f"{self.engine.fs / 1000:g} kS/s"
        if self.rig.simulated:
            self.lbl_hw.setText(f"●  SIMULATOR · {rate}")
            self.lbl_hw.setStyleSheet("color: #f5a524; font-weight: 600;")
        else:
            self.lbl_hw.setText(f"●  {' · '.join(self.rig.info[1:])} · {rate}")
            self.lbl_hw.setStyleSheet("color: #30a46c; font-weight: 600;")
        self.lbl_hw.setToolTip("\n".join(self.rig.info))

    def _wire(self) -> None:
        sb = self.sidebar
        sb.goto_requested.connect(lambda a, um: self.move({a: um}))
        sb.jog_requested.connect(self.jog)
        sb.center_requested.connect(self.center)
        sb.full_requested.connect(self.full_range)
        sb.params_changed.connect(self._params_changed)
        sb.plane_changed.connect(self._plane_changed)
        sb.start_requested.connect(self.start_scan)
        sb.stop_requested.connect(self.engine.stop)
        sb.line_toggled.connect(self.toggle_line)
        self.images.region_edited.connect(self._region_from_image)
        self.images.move_requested.connect(self._move_plane)
        self.images.hovered.connect(self.lbl_cursor.setText)
        self.focus.sweep_requested.connect(self.focus_sweep)
        self.focus.goto_requested.connect(lambda z: self.move({"z": z}))

        QShortcut(QKeySequence("F5"), self, self.start_scan)
        QShortcut(QKeySequence("Esc"), self, self.engine.stop)
        for key, axis, sign in (("Ctrl+Left", "x", -1), ("Ctrl+Right", "x", 1),
                                ("Ctrl+Down", "y", -1), ("Ctrl+Up", "y", 1),
                                ("Ctrl+PgDown", "z", -1), ("Ctrl+PgUp", "z", 1)):
            QShortcut(QKeySequence(key), self, lambda a=axis, s=sign: self.jog(a, s))

    def _wire_bridge(self) -> None:
        b = self.bridge
        b.state_changed.connect(self._state_changed)
        b.position_changed.connect(self._position_changed)
        b.lines_ready.connect(self._lines_ready)
        b.slice_event.connect(self._slice_event)
        b.progress.connect(self._progress)
        b.profile.connect(self.scope.set_profile)
        b.error.connect(self._error)

    # ==================================================================================
    # units & geometry
    # ==================================================================================
    def _axes(self) -> tuple[str, str]:
        return PLANES[self.sidebar.plane]

    def _region_um(self) -> QRectF:
        s = self.sidebar
        return QRectF(s.center_fast.value() - s.size_fast.value() / 2,
                      s.center_slow.value() - s.size_slow.value() / 2,
                      s.size_fast.value(), s.size_slow.value())

    def _travel_um(self, axis: str) -> tuple[float, float]:
        lo, hi = self.limits[axis]
        return lo * self.cal[axis], hi * self.cal[axis]

    def _clamped_region(self) -> QRectF:
        """Region in µm, shrunk/shifted to fit inside the travel of both axes."""
        fast, slow = self._axes()
        r = self._region_um()
        out = []
        for ax, c, w in ((fast, r.center().x(), r.width()), (slow, r.center().y(), r.height())):
            lo, hi = self._travel_um(ax)
            w = min(w, hi - lo)
            c = min(max(c, lo + w / 2), hi - w / 2)
            out.append((c - w / 2, w))
        return QRectF(out[0][0], out[1][0], out[0][1], out[1][1])

    def _spec(self) -> ScanSpec:
        fast, slow = self._axes()
        s = self.sidebar
        r = self._clamped_region()
        stack = s.stack_on.isChecked() and s.plane == "XY" and "z" in self.engine.axes
        z_values: tuple[float, ...] = ()
        if stack:
            z_values = tuple(np.linspace(s.z_from.value(), s.z_to.value(), s.z_steps.value())
                             / self.cal["z"])
        return ScanSpec(
            fast=fast, slow=slow,
            fast_range=(r.left() / self.cal[fast], r.right() / self.cal[fast]),
            slow_range=(r.top() / self.cal[slow], r.bottom() / self.cal[slow]),
            n_fast=s.px_fast.value(), n_slow=s.px_slow.value(),
            line_time=s.line_time.value() / 1e3, settle=s.settle.value() / 1e3,
            overscan=s.overscan.value() / 100, slow_down=s.direction.currentIndex() == 1,
            lag=s.lag.value() / 1e6,
            stack_axis="z" if stack else None, stack_values=z_values,
        )

    # ==================================================================================
    # reactions
    # ==================================================================================
    def _plane_changed(self, plane: str) -> None:
        fast, slow = PLANES[plane]
        lo_f, hi_f = self._travel_um(fast)
        lo_s, hi_s = self._travel_um(slow)
        self.images.set_axes(fast, slow, QRectF(lo_f, lo_s, hi_f - lo_f, hi_s - lo_s))
        self._params_changed()
        self._position_changed(self.position)

    def _params_changed(self) -> None:
        r = self._clamped_region()
        if r != self._region_um():
            self.sidebar.set_region(r.center().x(), r.center().y(), r.width(), r.height())
            return
        self.images.set_region(r)
        spec = self._spec()
        fs = self.engine.fs
        samples = spec.line_time * fs / spec.n_fast
        est = raster_seconds(spec, self.position, fs=fs, max_slew=self.config.motion.max_slew,
                             limits=self.limits, z_settle=self.config.motion.z_settle)
        px = (r.width() / spec.n_fast, r.height() / spec.n_slow)
        if samples < 1:
            self.sidebar.set_info(
                f"Line too short: {spec.n_fast} px need ≥ {spec.n_fast / fs * 1e3:.2f} ms "
                f"at {fs / 1000:g} kS/s.", ok=False)
            return
        slices = f" · {spec.n_slices} slices" if spec.is_stack else ""
        self.sidebar.set_info(
            f"{px[0]:.3g} × {px[1]:.3g} µm/px · {int(samples)} samples/px{slices}\n"
            f"≈ {_fmt_duration(est)}", ok=bool(np.isfinite(est)))

    def _region_from_image(self, rect: QRectF) -> None:
        self.sidebar.set_region(rect.center().x(), rect.center().y(), rect.width(), rect.height())

    def _position_changed(self, pos: dict) -> None:
        self.position = dict(pos)
        um = {a: v * self.cal[a] for a, v in pos.items()}
        self.sidebar.set_position(um, pos)
        fast, slow = self._axes()
        self.images.set_marker(um.get(fast), um.get(slow))

    def _state_changed(self, state: str) -> None:
        self.lbl_state.setText(STATE_TEXT.get(state, state))
        self.sidebar.set_mode(state)
        self.focus.set_busy(state != "idle")
        self.images.set_region_editable(state != "scanning")
        self.lbl_state.setStyleSheet("color: #e5484d;" if state == "fault" else "")

    def _error(self, message: str) -> None:
        self.statusBar().showMessage(message, 15000)

    # ==================================================================================
    # stage
    # ==================================================================================
    def move(self, targets_um: dict[str, float]) -> None:
        if self.engine.state in ("scanning", "sweeping"):
            return
        volts = {a: um / self.cal[a] for a, um in targets_um.items() if a in self.cal}
        self.bridge.watch(self.engine.move(**volts), err=self._error)

    def jog(self, axis: str, sign: int) -> None:
        if axis not in self.cal or self.engine.state == "scanning":
            return
        step = self.sidebar.jog_step.value() * sign
        self.move({axis: self.position[axis] * self.cal[axis] + step})

    def center(self) -> None:
        self.move({a: sum(self._travel_um(a)) / 2 for a in ("x", "y") if a in self.cal})

    def _move_plane(self, fast_um: float, slow_um: float) -> None:
        if self.engine.state == "scanning":
            return
        fast, slow = self._axes()
        self.move({fast: fast_um, slow: slow_um})

    def full_range(self) -> None:
        fast, slow = self._axes()
        lo_f, hi_f = self._travel_um(fast)
        lo_s, hi_s = self._travel_um(slow)
        self.sidebar.set_region((lo_f + hi_f) / 2, (lo_s + hi_s) / 2, hi_f - lo_f, hi_s - lo_s)

    # ==================================================================================
    # scanning
    # ==================================================================================
    def start_scan(self) -> None:
        if self.engine.state == "scanning":
            return
        spec = self._spec()
        names = [i.name for i in self.engine.inputs]
        if [v.name for v in self.images.views] != names:
            self.images.set_channels(names)
            self._plane_changed(self.sidebar.plane)
        stack = np.full((len(names), spec.n_slices, spec.n_slow, spec.n_fast), np.nan, dtype=np.float32)
        path = os.path.join(self.data_dir, time.strftime("Scan_%Y%m%d_%H%M%S.h5"))
        try:
            sfile = ScanFile(path, spec, names, calibration=self.cal, sample_rate=self.engine.fs,
                             extra={"position_before_v": self.position,
                                    "converter_delay_samples": self.engine.delay,
                                    "daq": self.rig.info, "sync_report": self.engine.report,
                                    "inputs": [vars(i) for i in self.engine.inputs],
                                    "profiles": {a: vars(self.config.profile(a)) for a in self.cal}})
        except Exception as exc:  # noqa: BLE001 - never lose a scan over the file
            sfile = None
            self.statusBar().showMessage(f"Not saving: {exc}", 15000)
        if spec.is_stack:
            labels = [f"Z = {z * self.cal['z']:.3f} µm" for z in spec.stack_values]
        else:
            labels = [""]
        self.images.begin(stack, self._clamped_region(), labels)
        fast = spec.fast
        lo, hi = spec.fast_range
        self._session = {"spec": spec, "stack": stack, "file": sfile, "t0": time.monotonic(),
                         "last_slice": 0, "saved": set(),
                         "xs": lo + (hi - lo) * (np.arange(spec.n_fast) + 0.5) / spec.n_fast}
        self.sidebar.progress.setValue(0)
        self.bridge.watch(self.engine.scan(spec), ok=self._scan_done, err=self._scan_failed)

    def _lines_ready(self, lines: list) -> None:
        s = self._session
        if s is None:
            return
        for e in lines:
            s["stack"][:, e.slice, e.row, :] = e.pixels
            s["last_slice"] = e.slice
        self.images.mark_dirty(lines[-1].slice)
        self.scope.set_profile(_Profile(lines[-1].pixels, s["spec"].fast, s["xs"]))

    def _slice_event(self, e) -> None:
        s = self._session
        if s is None or not e.done:
            return
        if s["file"] is not None:
            s["file"].write_slice(e.slice, s["stack"][:, e.slice])
        s["saved"].add(e.slice)

    def _progress(self, frac: float) -> None:
        s = self._session
        if s is None:
            return
        self.sidebar.progress.setValue(int(frac * 1000))
        if s and frac > 0:
            el = time.monotonic() - s["t0"]
            self.sidebar.eta.setText(f"{frac * 100:.0f} % · {_fmt_duration(el * (1 - frac) / frac)} left")

    def _finish_session(self, completed: bool) -> str:
        s, self._session = self._session, None
        if s is None:
            return ""
        f = s["file"]
        if f is not None:
            if s["last_slice"] not in s["saved"]:
                f.write_slice(s["last_slice"], s["stack"][:, s["last_slice"]])
            f.close(completed)
        self.sidebar.eta.setText("")
        self.sidebar.progress.setValue(0)
        return f.path if f is not None else ""

    def _scan_done(self, outcome: ScanOutcome) -> None:
        path = self._finish_session(outcome.completed)
        state = "Scan complete" if outcome.completed else f"Scan stopped ({outcome.lines} lines)"
        self.statusBar().showMessage(f"{state} — {path}" if path else state, 20000)

    def _scan_failed(self, message: str) -> None:
        self._finish_session(False)
        QMessageBox.warning(self, "Scan", message)

    def toggle_line(self, on: bool) -> None:
        if not on:
            self.engine.stop()
            return
        spec = self._spec()
        self.scope_dock.show()
        self.scope_dock.raise_()
        self.scope.mode.setCurrentText("Profile")
        self.bridge.watch(self.engine.line(spec), err=self._error)

    def focus_sweep(self, z_from: float, z_to: float, seconds: float) -> None:
        if "z" not in self.cal:
            return
        n = int(min(1000, max(16, seconds * self.engine.fs // 8)))
        spec = SweepSpec("z", z_from / self.cal["z"], z_to / self.cal["z"], n, seconds)
        self.bridge.watch(
            self.engine.sweep(spec),
            ok=lambda r: self.focus.show_result(r[0] * self.cal["z"], r[1]),
            err=self._error)

    # ==================================================================================
    # files
    # ==================================================================================
    def open_scan(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open scan", self.data_dir, "Scans (*.h5)")
        if not path:
            return
        try:
            d = load_scan(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Open scan", str(exc))
            return
        spec: ScanSpec = d["spec"]
        cal = d["calibration"]
        self.images.set_channels(d["names"])
        plane = next((p for p, ax in PLANES.items() if ax == (spec.fast, spec.slow)), "XY")
        self.sidebar.set_plane(plane)
        self._plane_changed(plane)
        cf, cs = cal.get(spec.fast, 1.0), cal.get(spec.slow, 1.0)
        rect = QRectF(spec.fast_range[0] * cf, spec.slow_range[0] * cs,
                      (spec.fast_range[1] - spec.fast_range[0]) * cf,
                      (spec.slow_range[1] - spec.slow_range[0]) * cs)
        labels = ([f"Z = {z * cal.get('z', 1.0):.3f} µm" for z in d["stack_values"]]
                  if d["stack_values"] is not None else [""])
        self.images.begin(d["images"], rect, labels)
        self.statusBar().showMessage(f"Opened {os.path.basename(path)} ({d['created']})"
                                     + ("" if d["completed"] else " — incomplete"), 10000)

    def export_images(self) -> None:
        st = self.images.stack
        if st is None:
            return
        base, _ = QFileDialog.getSaveFileName(self, "Export base name",
                                              os.path.join(self.data_dir, "image"), "TSV (*.tsv)")
        if not base:
            return
        base = base[:-4] if base.lower().endswith(".tsv") else base
        k = self.images.slice
        for i, v in enumerate(self.images.views):
            export_tsv(f"{base}_{v.name}.tsv", st[i, k],
                       header=f"{v.name} — rows: slow axis low→high, columns: fast axis, volts")
        self.statusBar().showMessage(f"Exported {len(self.images.views)} image(s)", 8000)

    def choose_data_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Data folder", self.data_dir)
        if d:
            self.data_dir = d
            self.settings.setValue("data_dir", d)

    # ==================================================================================
    # settings
    # ==================================================================================
    def open_hardware(self) -> None:
        if self.engine.busy:
            QMessageBox.information(self, "Hardware", "Stop the running operation first.")
            return
        dlg = HardwareDialog(self.config, self)
        if dlg.exec():
            save_config(dlg.result_config())
            self._shutdown()
            new = MainWindow()
            _windows.append(new)
            new.show()
            self.close()

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        QApplication.instance().setStyleSheet(theme.DARK_QSS if dark else theme.LIGHT_QSS)
        self.images.set_theme(dark)
        self.scope.set_theme(dark)
        self.focus.set_theme(dark)

    def about(self) -> None:
        QMessageBox.about(self, "PiezoScanner",
                          f"<b>PiezoScanner {__version__}</b><br>Piezo stage raster scanning on "
                          f"NI DSA cards via NI-DAQmx.<br><br>" + "<br>".join(self.rig.info + self.engine.report))

    def _restore(self) -> None:
        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1500, 950)
        st = self.settings.value("window_state")
        if st is not None:
            self.restoreState(st)
        for key, target in (("sidebar", self.sidebar), ("scope", self.scope)):
            raw = self.settings.value(key)
            if raw:
                try:
                    target.restore(json.loads(raw))
                except ValueError:
                    pass
        self.images.set_cmap_name(self.settings.value("cmap", "gray"))

    def _save(self) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("window_state", self.saveState())
        self.settings.setValue("sidebar", json.dumps(self.sidebar.state()))
        self.settings.setValue("scope", json.dumps(self.scope.state()))
        self.settings.setValue("cmap", self.images.cmap.currentText())
        self.settings.setValue("dark", self.dark)
        self.settings.setValue("position", json.dumps(self.engine.position))

    def _shutdown(self) -> None:
        if self._shut:
            return
        self._shut = True
        self._save()
        self.engine.stop()
        self.bridge.stop()
        self.engine.shutdown()
        self._finish_session(False)

    def closeEvent(self, event) -> None:
        if self.engine.state == "scanning" and not self._shut:
            r = QMessageBox.question(self, "Quit", "A scan is running. Stop it and quit?")
            if r != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._shutdown()
        super().closeEvent(event)

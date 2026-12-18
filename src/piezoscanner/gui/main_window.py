"""Main window: wires the engine to the sidebar, image area, scope and locate panel.

Scan settings live as a :class:`ScanSettings` in volts; the sidebar shows them
in display units (:class:`Units`) and every conversion happens here, in
:meth:`read_settings` / :meth:`apply_settings`, so switching units, loading a
preset or restoring a session can never drift.
"""

from __future__ import annotations

import json
import math
import os
import time

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, QSettings, Qt
from PyQt6.QtGui import QAction, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QDockWidget, QFileDialog, QInputDialog, QLabel, QMainWindow,
    QMessageBox, QToolButton, QWidget,
)

from .. import __version__
from ..core import open_rig
from ..core.analysis import fit_plane
from ..core.config import config_path, load_config, save_config
from ..core.engine import Engine, ScanOutcome
from ..core.plans import PLANES, ScanSpec, SweepSpec, check_scan, raster_seconds, scan_map
from ..core.settings import PresetStore, ScanSettings
from ..core.storage import ScanFile, export_tsv, load_scan
from . import theme
from .bridge import EngineBridge
from .config_dialog import HardwareDialog
from .image_view import Frame, ImageArea
from .locate_view import LocateView
from .scope_view import ScopeView
from .sidebar import Sidebar
from .units import Units

STATE_TEXT = {"idle": "Idle", "moving": "Moving", "scanning": "Scanning", "line": "Live line",
              "sweeping": "Sweeping", "optimizing": "Optimizing", "generating": "Generator",
              "fault": "Fault"}
BUSY = ("scanning", "sweeping", "optimizing", "generating")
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


def _json(settings: QSettings, key: str, default):
    raw = settings.value(key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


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
        self.presets = PresetStore()
        self._session: dict | None = None
        self._shown_spec: ScanSpec | None = None     # geometry of the image on screen
        self._view_angle: float | None = None        # display angle the image view is turned to
        self._shut = False

        # -- hardware -----------------------------------------------------------------
        self.rig, fallback = open_rig(self.config)
        self.engine = Engine(self.rig, self.config, _json(self.settings, "position", {}))
        self.limits = self.engine.limits
        self.position = dict(self.engine.position)
        self.units = Units(self.config, self.settings.value("calibrated", True, type=bool))
        tilt = _json(self.settings, "tilt", None)
        self.tilt: tuple[float, float] | None = tuple(tilt) if tilt else None
        self.plane_points: list[list[float]] = _json(self.settings, "plane_points", [])

        # -- ui ---------------------------------------------------------------------------
        self.setWindowTitle(f"PiezoScanner {__version__}")
        QApplication.instance().setStyleSheet(theme.DARK_QSS if self.dark else theme.LIGHT_QSS)
        self.sidebar = Sidebar(self.engine.axes)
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
                               self.engine.fs, self.units, self.engine.axes, self.limits, self.dark)
        self.scope_dock = self._dock("Scope", self.scope)
        self.locate = LocateView([i.name for i in self.engine.inputs], self.engine.axes, self.units,
                                 self.limits, self.dark)
        self.locate_dock = self._dock("Locate", self.locate)
        self.tabifyDockWidget(self.scope_dock, self.locate_dock)
        self.scope_dock.raise_()
        self.resizeDocks([self.scope_dock], [300], Qt.Orientation.Vertical)

        self._build_menu()
        self._build_status()
        self._wire()
        self._restore()

        self.bridge = EngineBridge(self.engine, self)
        self._wire_bridge()
        self.engine.start()

        self._update_plane_text()
        self._refresh_units()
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
                                ("Load settings from scan…", self.settings_from_scan, None),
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
        v.addAction(self.locate_dock.toggleViewAction())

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
        self.unit_group = QButtonGroup(self)
        for text, cal in (("Calibrated", True), ("Volts", False)):
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(cal == self.units.calibrated)
            b.setToolTip("Display and enter positions in each axis' calibrated unit, or in raw "
                         "output volts (Ctrl+U)")
            self.unit_group.addButton(b)
            sb.addPermanentWidget(b)
            b.clicked.connect(lambda _=False, cal=cal: self.set_calibrated(cal))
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
        sb.goto_requested.connect(lambda a, d: self.move({a: self.units.volts(a, d)}))
        sb.jog_requested.connect(self.jog)
        sb.center_requested.connect(self.center)
        sb.full_requested.connect(self.full_range)
        sb.params_changed.connect(self._params_changed)
        sb.plane_changed.connect(self._plane_changed)
        sb.start_requested.connect(self.start_scan)
        sb.stop_requested.connect(self.engine.stop)
        sb.line_toggled.connect(self.toggle_line)
        sb.preset_selected.connect(self.load_preset)
        sb.preset_save.connect(self.save_preset)
        sb.preset_delete.connect(self.delete_preset)
        self.images.region_edited.connect(self._region_from_image)
        self.images.align_requested.connect(self._align_from_image)
        self.images.move_requested.connect(self._move_plane)
        self.images.hovered.connect(self.lbl_cursor.setText)
        lv = self.locate
        lv.locate_requested.connect(self.run_locate)
        lv.goto_requested.connect(lambda a, v: self.bridge.watch(self.engine.approach(**{a: v}),
                                                                 err=self._error))
        lv.optimize_requested.connect(self.run_optimize)
        lv.stop_requested.connect(self.engine.stop)
        lv.add_point.connect(self.add_plane_point)
        lv.fit_plane.connect(self.fit_surface_plane)
        lv.clear_plane.connect(self.clear_plane)
        self.scope.move_requested.connect(lambda a, v: self.move({a: v}))
        self.scope.generate_requested.connect(
            lambda spec: self.bridge.watch(self.engine.generate(spec), err=self._error))
        self.scope.stop_requested.connect(self.engine.stop)

        QShortcut(QKeySequence("F5"), self, lambda: self.start_scan(self.sidebar.last_down))
        QShortcut(QKeySequence("Esc"), self, self.engine.stop)
        QShortcut(QKeySequence("Ctrl+U"), self, lambda: self.set_calibrated(not self.units.calibrated))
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
        b.sweep.connect(self.locate.show_sweep)
        b.error.connect(self._error)
        b.info.connect(lambda m: self.statusBar().showMessage(m, 6000))

    # ==================================================================================
    # units & settings  (sidebar display units  <->  ScanSettings volts)
    # ==================================================================================
    def _axes(self) -> tuple[str, str]:
        return PLANES[self.sidebar.plane]

    def _scales(self, fast: str, slow: str) -> tuple[float, float]:
        return (self.config.profile(fast).scale, self.config.profile(slow).scale)

    def read_settings(self) -> ScanSettings:
        v = self.sidebar.values()
        u = self.units
        plane = self.sidebar.plane
        fast, slow = PLANES[plane]
        z = [u.volts("z", d) for d in v["z"]] if "z" in self.limits else [0.0, 0.0]
        return ScanSettings(
            plane=plane,
            center=(u.volts(fast, v["center"][0]), u.volts(slow, v["center"][1])),
            size=(u.span_volts(fast, v["size"][0]), u.span_volts(slow, v["size"][1])),
            angle=v["angle"] if plane == "XY" else 0.0, pixels=v["pixels"],
            line_time=v["line_ms"] / 1e3, settle=v["settle_ms"] / 1e3,
            overscan=v["overscan_pct"] / 100, lag=v["lag_us"] / 1e6, slow_down=v["down"],
            flyback_slew=v["flyback"], mode=v["mode"], follow_tilt=v["follow"], stack=v["stack"],
            z_range=(z[0], z[1]), z_steps=v["z_steps"])

    def apply_settings(self, ss: ScanSettings) -> None:
        if ss.plane in PLANES and all(a in self.limits for a in PLANES[ss.plane]):
            self.sidebar.set_plane(ss.plane)
        fast, slow = self._axes()
        self._format_controls()
        u = self.units
        z = [u.disp("z", x) for x in ss.z_range] if "z" in self.limits else [0.0, 0.0]
        self.sidebar.set_values({
            "center": (u.disp(fast, ss.center[0]), u.disp(slow, ss.center[1])),
            "size": (ss.size[0] * u.per_volt(fast), ss.size[1] * u.per_volt(slow)),
            "angle": ss.angle, "pixels": ss.pixels, "line_ms": ss.line_time * 1e3,
            "settle_ms": ss.settle * 1e3, "overscan_pct": ss.overscan * 100, "lag_us": ss.lag * 1e6,
            "down": ss.slow_down, "mode": ss.mode, "flyback": ss.flyback_slew, "follow": ss.follow_tilt,
            "stack": ss.stack, "z": z, "z_steps": ss.z_steps})
        self._plane_changed(self.sidebar.plane, refit=False)

    def _format_controls(self) -> None:
        u = self.units
        fmt = {a: (u.unit(a), u.decimals(a), *u.travel(a, self.limits)) for a in self.limits}
        units_ = {u.unit(a) for a in self.limits if a in ("x", "y", "z")}
        self.sidebar.set_formats(fmt, self._axes(), units_.pop() if len(units_) == 1 else "")

    def _spec(self, ss: ScanSettings | None = None) -> ScanSpec:
        ss = ss or self.read_settings()
        fast, slow = PLANES[ss.plane]
        return ss.to_spec(scales=self._scales(fast, slow), tilt=self.tilt,
                          has_z="z" in self.limits)

    def _clamp(self, ss: ScanSettings) -> ScanSettings:
        """Shrink/shift an unrotated region to fit the travel."""
        if abs(ss.angle) > 1e-9:
            return ss
        fast, slow = PLANES[ss.plane]
        c, w = list(ss.center), list(ss.size)
        for i, ax in enumerate((fast, slow)):
            lo, hi = self.limits[ax]
            w[i] = min(w[i], hi - lo)
            c[i] = min(max(c[i], lo + w[i] / 2), hi - w[i] / 2)
        ss.center, ss.size = (c[0], c[1]), (w[0], w[1])
        return ss

    def _frame(self, spec: ScanSpec) -> Frame:
        """Display-coordinate corners of a scan's image."""
        fast, slow = spec.fast, spec.slow
        (lf, hf), (ls, hs) = spec.fast_range, spec.slow_range
        mapping = scan_map(spec.with_(tilt=None), [fast, slow])
        u = self.units

        def disp(vf, vs):
            if mapping is not None:
                m, t = mapping
                vf, vs = m @ np.array([vf, vs]) + t
            return (u.disp(fast, float(vf)), u.disp(slow, float(vs)))

        return Frame(disp(lf, ls), disp(hf, ls), disp(lf, hs))

    def _travel_rect(self, fast: str, slow: str) -> QRectF:
        lf, hf = self.units.travel(fast, self.limits)
        ls, hs = self.units.travel(slow, self.limits)
        return QRectF(lf, ls, hf - lf, hs - ls)

    def _stack_labels(self, spec: ScanSpec) -> list[str]:
        if not spec.is_stack:
            return [""]
        a = spec.stack_axis
        return [f"{a.upper()} = {self.units.fmt(a, z)}" for z in spec.stack_values]

    def set_calibrated(self, on: bool) -> None:
        ss = self.read_settings()
        self.units.set_calibrated(on)
        for b in self.unit_group.buttons():
            b.setChecked((b.text() == "Calibrated") == on)
        self._refresh_units(ss)

    def _refresh_units(self, ss: ScanSettings | None = None) -> None:
        ss = ss or self.read_settings()
        self.apply_settings(ss)
        self._plane_changed(self.sidebar.plane, refit=True)   # new coordinates: refit the view
        self.scope.refresh_units()
        self.locate.refresh_units()
        self._update_plane_text()
        if self._shown_spec is not None:
            self.images.set_frame(self._frame(self._shown_spec), self._stack_labels(self._shown_spec))

    # ==================================================================================
    # reactions
    # ==================================================================================
    def _plane_changed(self, plane: str, refit: bool = True) -> None:
        fast, slow = PLANES[plane]
        u = self.units
        self._format_controls()
        self._view_angle = None   # force the view to be re-placed
        self.images.set_axes(u.label(fast), u.label(slow), self._travel_rect(fast, slow),
                             (u.unit(fast), u.unit(slow)), u.unit(fast) == u.unit(slow), refit)
        self.sidebar.set_follow_available(self.tilt is not None and plane == "XY"
                                          and "z" in self.limits)
        self._params_changed()
        self._position_changed(self.position)

    def _params_changed(self) -> None:
        ss = self.read_settings()
        clamped = self._clamp(ScanSettings.from_dict(ss.to_dict()))
        fast, slow = PLANES[ss.plane]
        lsb = [10 ** -self.units.decimals(a) / self.units.per_volt(a) for a in (fast, slow)]
        moved = any(abs(p - q) > lsb[i] for pair in (zip(ss.center, clamped.center),
                                                     zip(ss.size, clamped.size))
                    for i, (p, q) in enumerate(pair))
        if moved:
            self.apply_settings(clamped)
            return
        ss = clamped   # within a display step of the edge: use the exact fit silently
        spec = self._spec(ss)
        self._update_view(spec)
        self.images.set_region(self._frame(spec))
        fs = self.engine.fs
        samples = spec.line_time * fs / spec.n_fast
        if samples < 1:
            self.sidebar.set_info(
                f"Line too short: {spec.n_fast} px need ≥ {spec.n_fast / fs * 1e3:.2f} ms "
                f"at {fs / 1000:g} kS/s.", ok=False)
            return
        kw = dict(fs=fs, max_slew=self.config.motion.max_slew, limits=self.limits,
                  z_settle=self.config.motion.z_settle)
        problem = check_scan(spec, self.position, **kw)
        if problem:
            self.sidebar.set_info(problem, ok=False)
            return
        est = raster_seconds(spec, self.position, **kw)
        u = self.units
        fast, slow = spec.fast, spec.slow
        px = (ss.size[0] * u.per_volt(fast) / spec.n_fast, ss.size[1] * u.per_volt(slow) / spec.n_slow)
        unit = u.unit(fast) if u.unit(fast) == u.unit(slow) else f"{u.unit(fast)}·{u.unit(slow)}"
        extra = f" · {spec.n_slices} slices" if spec.is_stack else ""
        if spec.tilt is not None:
            extra += " · Z follows plane"
        self.sidebar.set_info(
            f"{px[0]:.3g} × {px[1]:.3g} {unit}/px · {int(samples)} samples/px{extra}\n"
            f"≈ {_fmt_duration(est)}", ok=bool(np.isfinite(est)))

    def _update_view(self, spec: ScanSpec) -> None:
        """Turn the image view into the scan frame, so rotated scans (and their
        region) show as upright rectangles; the travel outline turns instead."""
        angle = self._frame(spec).angle if spec.rotated else 0.0
        if self._view_angle is not None and abs(angle - self._view_angle) < 1e-9:
            return
        self._view_angle = angle
        fast, slow = spec.fast, spec.slow
        travel = self._travel_rect(fast, slow)
        self.images.set_view(angle, travel.center())
        u = self.units
        prime = "′" if angle else ""
        self.images.set_axes(f"{fast.upper()}{prime} ({u.unit(fast)})",
                             f"{slow.upper()}{prime} ({u.unit(slow)})", travel,
                             (u.unit(fast), u.unit(slow)), u.unit(fast) == u.unit(slow),
                             refit=False)

    def _align_from_image(self, a_disp: float) -> None:
        """Alt-drag along a feature: make that the fast-axis direction."""
        fast, slow = self._axes()
        if self.sidebar.plane != "XY":
            return
        u = self.units
        kf, ks = self._scales(fast, slow)
        th = math.radians(a_disp)
        px = math.cos(th) / u.per_volt(fast) * kf
        py = math.sin(th) / u.per_volt(slow) * ks
        ang = (math.degrees(math.atan2(py, px)) + 90) % 180 - 90
        ss = self.read_settings()
        ss.angle = round(ang, 2)
        self.apply_settings(ss)
        self.statusBar().showMessage(f"Scan angle {ss.angle:+.2f}° (fast axis along the line)", 6000)

    def _region_from_image(self, cx: float, cy: float, w: float, h: float, a_disp: float) -> None:
        """Region box edited on the image (display units) → settings (volts)."""
        fast, slow = self._axes()
        u = self.units
        kf, ks = self._scales(fast, slow)
        th = math.radians(a_disp)

        def physical(dx: float, dy: float) -> tuple[float, float]:
            # display vector → volts → physical units
            return dx / u.per_volt(fast) * kf, dy / u.per_volt(slow) * ks

        ef = physical(w * math.cos(th), w * math.sin(th))
        es = physical(-h * math.sin(th), h * math.cos(th))
        ss = self.read_settings()
        ss.center = (u.volts(fast, cx), u.volts(slow, cy))
        ss.size = (math.hypot(*ef) / abs(kf), math.hypot(*es) / abs(ks))
        if self.sidebar.plane == "XY":
            ang = math.degrees(math.atan2(ef[1], ef[0]))
            ss.angle = 0.0 if abs(ang) < 0.05 else ang
        self.apply_settings(self._clamp(ss))

    def _position_changed(self, pos: dict) -> None:
        self.position = dict(pos)
        u = self.units
        shown = {a: u.disp(a, v) for a, v in pos.items()}
        self.sidebar.set_position(shown, {a: u.other(a, v) for a, v in pos.items()})
        self.scope.set_position(pos)
        fast, slow = self._axes()
        self.images.set_marker(shown.get(fast), shown.get(slow))

    def _state_changed(self, state: str) -> None:
        self.lbl_state.setText(STATE_TEXT.get(state, state))
        self.sidebar.set_mode(state)
        self.locate.set_busy(state)
        self.scope.set_busy(state)
        self.images.set_region_editable(state != "scanning")
        self.lbl_state.setStyleSheet("color: #e5484d;" if state == "fault" else "")
        if state in ("sweeping", "optimizing") and not self.locate_dock.isHidden():
            self.locate_dock.raise_()

    def _error(self, message: str) -> None:
        self.statusBar().showMessage(message, 15000)

    # ==================================================================================
    # stage
    # ==================================================================================
    def move(self, targets: dict[str, float]) -> None:
        """Move to ``targets`` (volts)."""
        if self.engine.state in BUSY:
            return
        volts = {a: v for a, v in targets.items() if a in self.limits}
        self.bridge.watch(self.engine.move(**volts), err=self._error)

    def jog(self, axis: str, sign: int) -> None:
        if axis not in self.limits or self.engine.state in BUSY:
            return
        u = self.units
        step = self.sidebar.jog_step.value() * sign
        self.move({axis: u.volts(axis, u.disp(axis, self.position[axis]) + step)})

    def center(self) -> None:
        self.move({a: sum(self.limits[a]) / 2 for a in ("x", "y") if a in self.limits})

    def _move_plane(self, fast_d: float, slow_d: float) -> None:
        fast, slow = self._axes()
        self.move({fast: self.units.volts(fast, fast_d), slow: self.units.volts(slow, slow_d)})

    def full_range(self) -> None:
        fast, slow = self._axes()
        ss = self.read_settings()
        (lf, hf), (ls, hs) = self.limits[fast], self.limits[slow]
        ss.center, ss.size, ss.angle = ((lf + hf) / 2, (ls + hs) / 2), (hf - lf, hs - ls), 0.0
        self.apply_settings(ss)

    # ==================================================================================
    # scanning
    # ==================================================================================
    def start_scan(self, down: bool | None = None) -> None:
        if self.engine.state in BUSY or self.engine.state == "line":
            return
        ss = self.read_settings()
        if down is not None:
            ss.slow_down = down
        spec = self._spec(ss)
        names = [i.name for i in self.engine.inputs]
        if [v.name for v in self.images.views] != names:
            self.images.set_channels(names)
            self._plane_changed(self.sidebar.plane)
        stack = np.full((len(names), spec.n_slices, spec.n_slow, spec.n_fast), np.nan, dtype=np.float32)
        path = os.path.join(self.data_dir, time.strftime("Scan_%Y%m%d_%H%M%S.h5"))
        axes = self.engine.axes
        try:
            sfile = ScanFile(path, spec, names,
                             calibration={a: vars(self.config.profile(a)) for a in axes},
                             sample_rate=self.engine.fs,
                             extra={"position_before_v": self.position,
                                    "converter_delay_samples": self.engine.delay,
                                    "daq": self.rig.info, "sync_report": self.engine.report,
                                    "inputs": [vars(i) for i in self.engine.inputs],
                                    "ao_ranges": {a: self.config.axes[a].range for a in axes},
                                    "surface_plane_points_v": self.plane_points})
        except Exception as exc:  # noqa: BLE001 - never lose a scan over the file
            sfile = None
            self.statusBar().showMessage(f"Not saving: {exc}", 15000)
        self._shown_spec = spec
        self.images.begin(stack, self._frame(spec), self._stack_labels(spec))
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
        if frac > 0:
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
        self.scope_dock.show()
        self.scope_dock.raise_()
        self.scope.mode.setCurrentText("Line profile")
        self.bridge.watch(self.engine.line(self._spec()), err=self._error)

    # ==================================================================================
    # locate / optimize / plane
    # ==================================================================================
    def run_locate(self, axis, v_from, v_to, seconds, channel, mode, level, refine) -> None:
        n = int(min(1000, max(16, seconds * self.engine.fs // 8)))
        self.bridge.watch(self.engine.locate(SweepSpec(axis, v_from, v_to, n, seconds),
                                             channel, mode, level, refine), err=self._error)

    def run_optimize(self, channel, ranges, mode, iterations, level) -> None:
        dur = self.locate.duration.value()

        def done(r):
            u = self.units
            where = ", ".join(f"{a.upper()} {u.fmt(a, r['position'][a])}" for a in ranges)
            self.statusBar().showMessage(f"Optimized: {r['value']:.5g} V at {where}", 20000)

        self.bridge.watch(self.engine.optimize(channel, ranges, mode, iterations, dur, level),
                          ok=done, err=self._error)

    def add_plane_point(self) -> None:
        if not {"x", "y", "z"} <= set(self.position):
            return
        self.plane_points.append([self.position["x"], self.position["y"], self.position["z"]])
        self._update_plane_text()

    def fit_surface_plane(self) -> None:
        try:
            a, b, _ = fit_plane(np.array(self.plane_points))
        except ValueError as exc:
            QMessageBox.information(self, "Surface plane", str(exc))
            return
        self.tilt = (a, b)
        self._update_plane_text()
        self._plane_changed(self.sidebar.plane, refit=False)
        self.statusBar().showMessage("Surface plane fitted: enable “Z follows surface plane” "
                                     "under Scan → Advanced", 10000)

    def clear_plane(self) -> None:
        self.plane_points = []
        self.tilt = None
        self._update_plane_text()
        self._plane_changed(self.sidebar.plane, refit=False)

    def _update_plane_text(self) -> None:
        n = len(self.plane_points)
        text = f"{n} pt" + ("" if n == 1 else "s")
        tip = "Surface points (X, Y, Z volts):\n" + "\n".join(
            f"  {x:.4f}, {y:.4f}, {z:.4f}" for x, y, z in self.plane_points)
        if self.tilt is not None and {"x", "y", "z"} <= set(self.limits):
            p = self.config.profile
            sx = self.tilt[0] * p("z").scale / p("x").scale
            sy = self.tilt[1] * p("z").scale / p("y").scale
            text += f" · tilt {math.degrees(math.atan(sx)):+.2f}°, {math.degrees(math.atan(sy)):+.2f}°"
            tip += f"\nSlope dZ/dX {sx:+.5f}, dZ/dY {sy:+.5f} (physical units)"
        self.locate.set_plane_text(text, tip)

    # ==================================================================================
    # presets & files
    # ==================================================================================
    def load_preset(self, name: str) -> None:
        try:
            self.apply_settings(self.presets.get(name))
        except KeyError:
            return
        self.statusBar().showMessage(f"Preset “{name}” loaded", 5000)

    def save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Save preset", "Name:",
                                        text=self.sidebar.presets.currentText())
        name = name.strip()
        if not ok or not name:
            return
        if name in self.presets.names():
            r = QMessageBox.question(self, "Save preset", f"Replace preset “{name}”?")
            if r != QMessageBox.StandardButton.Yes:
                return
        self.presets.save(name, self.read_settings())
        self.sidebar.set_presets(self.presets.names(), name)

    def delete_preset(self, name: str) -> None:
        r = QMessageBox.question(self, "Delete preset", f"Delete preset “{name}”?")
        if r == QMessageBox.StandardButton.Yes:
            self.presets.delete(name)
            self.sidebar.set_presets(self.presets.names())

    def _pick_scan(self, title: str) -> dict | None:
        path, _ = QFileDialog.getOpenFileName(self, title, self.data_dir, "Scans (*.h5)")
        if not path:
            return None
        try:
            d = load_scan(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, title, str(exc))
            return None
        d["path"] = path
        return d

    def open_scan(self) -> None:
        d = self._pick_scan("Open scan")
        if d is None:
            return
        spec: ScanSpec = d["spec"]
        self.images.set_channels(d["names"])
        plane = next((p for p, ax in PLANES.items() if ax == (spec.fast, spec.slow)), "XY")
        self.sidebar.set_plane(plane)
        self._plane_changed(plane)
        self._shown_spec = spec
        self.images.begin(d["images"], self._frame(spec), self._stack_labels(spec))
        self.statusBar().showMessage(f"Opened {os.path.basename(d['path'])} ({d['created']})"
                                     + ("" if d["completed"] else " — incomplete"), 10000)

    def settings_from_scan(self) -> None:
        d = self._pick_scan("Load settings from scan")
        if d is not None:
            self.apply_settings(ScanSettings.from_spec(d["spec"]))
            self.statusBar().showMessage(f"Settings of {os.path.basename(d['path'])} loaded", 8000)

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
        self.locate.set_theme(dark)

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
        self.sidebar.restore_ui(_json(self.settings, "sidebar_ui", {}))
        self.scope.restore(_json(self.settings, "scope", {}))
        self.locate.restore(_json(self.settings, "locate", {}))
        self.images.set_cmap_name(self.settings.value("cmap", "gray"))
        self.sidebar.set_presets(self.presets.names())
        ss = ScanSettings.from_dict(_json(self.settings, "scan_settings", {}))
        if not _json(self.settings, "scan_settings", {}):
            fast, slow = PLANES["XY"] if "y" in self.limits else ("x", "x")
            if fast in self.limits and slow in self.limits:
                ss.center = (sum(self.limits[fast]) / 2, sum(self.limits[slow]) / 2)
                ss.size = ((self.limits[fast][1] - self.limits[fast][0]) / 4,
                           (self.limits[slow][1] - self.limits[slow][0]) / 4)
        if "z" in self.limits:
            lo, hi = self.limits["z"]
            ss.z_range = tuple(min(max(z, lo), hi) for z in ss.z_range)
        self.apply_settings(ss)

    def _save(self) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("window_state", self.saveState())
        self.settings.setValue("scan_settings", json.dumps(self.read_settings().to_dict()))
        self.settings.setValue("sidebar_ui", json.dumps(self.sidebar.ui_state()))
        self.settings.setValue("scope", json.dumps(self.scope.state()))
        self.settings.setValue("locate", json.dumps(self.locate.state()))
        self.settings.setValue("cmap", self.images.cmap.currentText())
        self.settings.setValue("dark", self.dark)
        self.settings.setValue("calibrated", self.units.calibrated)
        self.settings.setValue("tilt", json.dumps(list(self.tilt) if self.tilt else None))
        self.settings.setValue("plane_points", json.dumps(self.plane_points))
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

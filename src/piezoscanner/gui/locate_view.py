"""Locate panel: find a feature along any axis, optimise the position on a
signal, and collect surface points for the tilt-following plane.

* **Locate**: one sweep of an axis (optionally a second, finer sweep around
  the first hit), every input plotted against position, the feature of the
  chosen signal marked: peak, dip, steepest rise/fall or a level crossing.
* **Optimize**: iterated short sweeps over the chosen axes with a shrinking
  range, ending on the optimum (hysteresis-compensated approach).
* **Plane**: add the stage position as a surface point after locating the
  surface at several XY spots; three or more fit the plane Z follows.

Positions in the controls are display units; signals carry volts.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QGridLayout, QLabel, QPushButton, QSpinBox, QToolButton,
    QVBoxLayout, QWidget,
)

from ..core.analysis import MODES, locate
from . import theme
from .sidebar import fmt_spin
from .units import Units


def _spin(lo=-1e9, hi=1e9, val=0.0, dec=3, suffix="") -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setValue(val)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    s.setAlignment(Qt.AlignmentFlag.AlignRight)
    return s


class LocateView(QWidget):
    locate_requested = pyqtSignal(str, float, float, float, int, str, object, bool)
    goto_requested = pyqtSignal(str, float)                       # axis, volts
    optimize_requested = pyqtSignal(int, dict, str, int, object)  # ch, ranges V, mode, iters, level
    stop_requested = pyqtSignal()
    add_point = pyqtSignal()
    fit_plane = pyqtSignal()
    clear_plane = pyqtSignal()

    def __init__(self, input_names: list[str], axes: list[str], units: Units,
                 limits: dict[str, tuple[float, float]], dark: bool, parent=None):
        super().__init__(parent)
        self.setObjectName("pane")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.names = input_names
        self.units = units
        self.limits = limits
        self.axes = [a for a in ("x", "y", "z") if a in axes]
        self._event = None          # last SweepEvent (volts)
        self._target: float | None = None
        self._busy = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)
        g = QGridLayout()
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(4)

        # -- row 0: locate ------------------------------------------------------------
        self.axis = QComboBox()
        self.axis.addItems([a.upper() for a in self.axes])
        if "z" in self.axes:
            self.axis.setCurrentText("Z")
        self.axis.currentTextChanged.connect(self._axis_changed)
        self.v_from, self.v_to = _spin(), _spin()
        for sp in (self.v_from, self.v_to):
            sp.valueChanged.connect(lambda _v: self._range_from_spins())
        self.duration = _spin(0.05, 60, 1.0, dec=2, suffix=" s")
        self.duration.setToolTip("Sweep duration (slower = less lag, more averaging)")
        self.channel = QComboBox()
        self.channel.addItems(input_names)
        self.channel.setToolTip("Signal to analyse")
        self.mode = QComboBox()
        for key, label in MODES.items():
            self.mode.addItem(label, key)
        self.mode.setToolTip("Feature to find: reflection peak, absorption dip, surface edge "
                             "(steepest slope) or where the signal crosses a level")
        self.level = _spin(-50, 50, 0.5, dec=4, suffix=" V")
        self.level.setToolTip("Level crossing threshold (first crossing in sweep direction)")
        self.refine = QCheckBox("Refine")
        self.refine.setChecked(True)
        self.refine.setToolTip("Second sweep over ±10 % of the range around the first hit")
        self.btn_locate = QPushButton("Locate")
        self.btn_locate.setObjectName("primaryAction")
        self.btn_locate.clicked.connect(self._locate)
        self.btn_goto = QPushButton("Go to")
        self.btn_goto.setEnabled(False)
        self.btn_goto.setToolTip("Move there, approaching from below (cancels piezo hysteresis)")
        self.btn_goto.clicked.connect(self._goto)
        self.result = QLabel("")
        self.result.setProperty("readout", True)
        for c, w in enumerate((self.axis, self.v_from, QLabel("→"), self.v_to, self.duration,
                               self.channel, self.mode, self.level, self.refine, self.btn_locate,
                               self.btn_goto, self.result)):
            g.addWidget(w, 0, c)

        # -- row 1: optimize ------------------------------------------------------------
        lab = QLabel("Optimize")
        lab.setProperty("muted", True)
        g.addWidget(lab, 1, 0)
        self.opt_axes: dict[str, QToolButton] = {}
        axes_box = QWidget()
        ab = pg.QtWidgets.QHBoxLayout(axes_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(2)
        for a in self.axes:
            b = QToolButton()
            b.setText(a.upper())
            b.setCheckable(True)
            b.setChecked(True)
            ab.addWidget(b)
            self.opt_axes[a] = b
        g.addWidget(axes_box, 1, 1)
        self.r_xy = _spin(1e-9, 1e9, 1.0)
        self.r_xy.setPrefix("±XY ")
        self.r_xy.setToolTip("Initial half-range for X and Y (halves every iteration)")
        self.r_z = _spin(1e-9, 1e9, 2.0)
        self.r_z.setPrefix("±Z ")
        self.r_z.setToolTip("Initial half-range for Z (halves every iteration)")
        self.r_xy._volts, self.r_z._volts = 0.25, 1.0
        self.iters = QSpinBox()
        self.iters.setRange(1, 20)
        self.iters.setValue(3)
        self.iters.setSuffix(" ×")
        self.iters.setToolTip("Iterations over all chosen axes")
        self.btn_opt = QPushButton("Optimize")
        self.btn_opt.setToolTip("Maximise (Peak), minimise (Dip) or centre on the feature of the "
                                "signal, axis by axis, with the Signal and Mode above")
        self.btn_opt.clicked.connect(self._optimize)
        g.addWidget(self.r_xy, 1, 2, 1, 2)
        g.addWidget(self.r_z, 1, 4)
        g.addWidget(self.iters, 1, 5)
        g.addWidget(self.btn_opt, 1, 6)

        # -- row 1 (right): surface plane ----------------------------------------------------
        lab2 = QLabel("Plane")
        lab2.setProperty("muted", True)
        lab2.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.btn_add = QToolButton()
        self.btn_add.setText("Add point")
        self.btn_add.setToolTip("Add the current X, Y, Z as a surface point (locate the surface "
                                "first). 3+ points spread over the area fit the plane.")
        self.btn_add.clicked.connect(self.add_point)
        self.btn_fit = QToolButton()
        self.btn_fit.setText("Fit")
        self.btn_fit.clicked.connect(self.fit_plane)
        self.btn_clear = QToolButton()
        self.btn_clear.setText("Clear")
        self.btn_clear.clicked.connect(self.clear_plane)
        self.plane_label = QLabel("")
        self.plane_label.setProperty("muted", True)
        g.addWidget(lab2, 1, 7)
        g.addWidget(self.btn_add, 1, 8)
        g.addWidget(self.btn_fit, 1, 9)
        g.addWidget(self.btn_clear, 1, 10)
        g.addWidget(self.plane_label, 1, 11)
        g.setColumnStretch(12, 1)
        lay.addLayout(g)
        for w in (self.channel, self.mode):
            w.currentIndexChanged.connect(self._reanalyse)
        self.level.valueChanged.connect(self._reanalyse)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        for sp, k in self._range_spins():
            sp.valueChanged.connect(lambda _v, sp=sp, k=k: self._half_range_edited(sp, k))
        has_xy = any(a in self.axes for a in ("x", "y"))
        self.r_xy.setVisible(has_xy)
        self.r_z.setVisible("z" in self.axes)
        plane_ok = {"x", "y", "z"} <= set(self.axes)
        for w in (lab2, self.btn_add, self.btn_fit, self.btn_clear, self.plane_label):
            w.setVisible(plane_ok)

        self.plot = pg.PlotWidget()
        pi = self.plot.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("left", "Signal", units="V")
        self.curves = [pi.plot(pen=pg.mkPen(theme.INPUT_COLORS[i % 4], width=1.5))
                       for i in range(len(input_names))]
        self.target_line = pg.InfiniteLine(angle=90, pen=pg.mkPen(theme.ACCENT, width=1.5,
                                                                   style=Qt.PenStyle.DashLine))
        self.target_line.setVisible(False)
        self.level_line = pg.InfiniteLine(angle=0, pen=pg.mkPen(theme.ACCENT, width=1,
                                                                 style=Qt.PenStyle.DotLine))
        pi.addItem(self.target_line)
        pi.addItem(self.level_line)
        lay.addWidget(self.plot, 1)
        self.set_theme(dark)
        self._mode_changed()
        self.refresh_units(reset_range=True)

    # -- units / appearance -----------------------------------------------------------
    @property
    def axis_key(self) -> str:
        return self.axis.currentText().lower()

    def set_theme(self, dark: bool) -> None:
        theme.style_plot(self.plot, self.plot.getPlotItem(), dark)

    def _range_spins(self):
        out = []
        if any(a in self.axes for a in ("x", "y")):
            out.append((self.r_xy, "x" if "x" in self.axes else "y"))
        if "z" in self.axes:
            out.append((self.r_z, "z"))
        return out

    def _half_range_edited(self, sp: QDoubleSpinBox, axis: str) -> None:
        sp._volts = sp.value() / self.units.per_volt(axis)

    def refresh_units(self, reset_range: bool = False) -> None:
        u = self.units
        ax = self.axis_key
        old = None if reset_range else getattr(self, "_range_v", None)
        lo, hi = u.travel(ax, self.limits)
        for sp in (self.v_from, self.v_to):
            fmt_spin(sp, u.unit(ax), u.decimals(ax), lo, hi)
        self._set_range_v(*(old or self.limits[ax]))
        for sp, k in self._range_spins():
            half = u.per_volt(k) * (self.limits[k][1] - self.limits[k][0]) / 2
            fmt_spin(sp, u.unit(k), u.decimals(k), 10 ** -u.decimals(k), half)
            sp.blockSignals(True)
            sp.setValue(sp._volts * u.per_volt(k))
            sp.blockSignals(False)
        self.plot.getPlotItem().setLabel("bottom", u.label(ax))
        self._redraw()

    def _set_range_v(self, a: float, b: float) -> None:
        ax = self.axis_key
        for sp, v in ((self.v_from, a), (self.v_to, b)):
            sp.blockSignals(True)
            sp.setValue(self.units.disp(ax, v))
            sp.blockSignals(False)
        self._range_v = (a, b)

    def _range_from_spins(self) -> tuple[float, float]:
        ax = self.axis_key
        a, b = (self.units.volts(ax, sp.value()) for sp in (self.v_from, self.v_to))
        self._range_v = (a, b)
        return a, b

    def _axis_changed(self, _text: str) -> None:
        self.refresh_units(reset_range=True)

    def _mode_changed(self, *_) -> None:
        level = self.mode.currentData() == "level"
        self.level.setVisible(level)
        self.level_line.setVisible(level)
        self.level_line.setPos(self.level.value())

    # -- actions ---------------------------------------------------------------------------
    def _level(self):
        return self.level.value() if self.mode.currentData() == "level" else None

    def _locate(self) -> None:
        if self._busy:
            self.stop_requested.emit()
            return
        a, b = self._range_from_spins()
        if abs(b - a) < 1e-6:
            return
        self.locate_requested.emit(self.axis_key, a, b, self.duration.value(),
                                   self.channel.currentIndex(), self.mode.currentData(),
                                   self._level(), self.refine.isChecked())

    def _goto(self) -> None:
        if self._target is not None and self._event is not None:
            self.goto_requested.emit(self._event.axis, self._target)

    def _optimize(self) -> None:
        if self._busy:
            self.stop_requested.emit()
            return
        ranges = {}
        for a, b in self.opt_axes.items():
            if b.isChecked():
                sp = self.r_z if a == "z" else self.r_xy
                ranges[a] = sp.value() / self.units.per_volt(a)
        if ranges:
            self.optimize_requested.emit(self.channel.currentIndex(), ranges,
                                         self.mode.currentData(), self.iters.value(), self._level())

    def set_busy(self, state: str) -> None:
        self._busy = state in ("sweeping", "optimizing")
        others = state not in ("idle", "sweeping", "optimizing")
        sweeping = state == "sweeping"
        optimizing = state == "optimizing"
        self.btn_locate.setText("Stop" if sweeping else "Locate")
        self.btn_opt.setText("Stop" if optimizing else "Optimize")
        self.btn_locate.setEnabled(not (others or optimizing))
        self.btn_opt.setEnabled(not (others or sweeping))
        self.btn_goto.setEnabled(state == "idle" and self._target is not None)
        self.btn_add.setEnabled(state == "idle")

    def set_plane_text(self, text: str, tooltip: str = "") -> None:
        self.plane_label.setText(text)
        self.plane_label.setToolTip(tooltip)

    # -- results ---------------------------------------------------------------------------
    def show_sweep(self, event) -> None:
        self._event = event
        self._target = event.target
        if event.tag.startswith("Optimize"):
            self._target = None
        self._reanalyse(use_event_target=True)

    def _reanalyse(self, *_, use_event_target: bool = False) -> None:
        e = self._event
        if e is None:
            return
        self.level_line.setPos(self.level.value())
        if not use_event_target and not e.tag.startswith("Optimize"):
            self._target = locate(e.axis_values, e.data[self.channel.currentIndex()],
                                  self.mode.currentData(), self._level())
        self._redraw()

    def _redraw(self) -> None:
        e = self._event
        if e is None:
            return
        u = self.units
        x = u.disp(e.axis, np.asarray(e.axis_values))
        for i, c in enumerate(self.curves):
            if i < e.data.shape[0]:
                c.setData(x, e.data[i])
        self.plot.getPlotItem().setLabel("bottom", u.label(e.axis))
        t = e.target if e.tag.startswith("Optimize") else self._target
        if t is not None:
            self.target_line.setPos(u.disp(e.axis, t))
            self.target_line.setVisible(True)
            text = f"{e.axis.upper()} = {u.fmt(e.axis, t)}"
        else:
            self.target_line.setVisible(False)
            text = "not found"
        self.result.setText(text if e.tag in ("Sweep", "Fine") else f"{e.tag} · {text}")
        self.btn_goto.setEnabled(not self._busy and self._target is not None)

    # -- state ----------------------------------------------------------------------------------
    def state(self) -> dict:
        return {"axis": self.axis.currentText(), "range_v": list(self._range_v),
                "duration": self.duration.value(), "channel": self.channel.currentIndex(),
                "mode": self.mode.currentData(), "level": self.level.value(),
                "refine": self.refine.isChecked(), "iters": self.iters.value(),
                "r_xy_v": self.r_xy._volts, "r_z_v": self.r_z._volts,
                "opt_axes": {a: b.isChecked() for a, b in self.opt_axes.items()}}

    def restore(self, s: dict) -> None:
        try:
            if s.get("axis", "").lower() in self.axes:
                self.axis.setCurrentText(s["axis"])
            self.duration.setValue(float(s.get("duration", 1.0)))
            if 0 <= int(s.get("channel", 0)) < self.channel.count():
                self.channel.setCurrentIndex(int(s.get("channel", 0)))
            i = self.mode.findData(s.get("mode", "peak"))
            if i >= 0:
                self.mode.setCurrentIndex(i)
            self.level.setValue(float(s.get("level", 0.5)))
            self.refine.setChecked(bool(s.get("refine", True)))
            self.iters.setValue(int(s.get("iters", 3)))
            self.r_xy._volts = float(s.get("r_xy_v", 0.25))
            self.r_z._volts = float(s.get("r_z_v", 1.0))
            for a, on in s.get("opt_axes", {}).items():
                if a in self.opt_axes:
                    self.opt_axes[a].setChecked(bool(on))
            rng = s.get("range_v") or []
            self.refresh_units(reset_range=True)
            if len(rng) == 2:
                lo, hi = self.limits[self.axis_key]
                self._set_range_v(min(max(rng[0], lo), hi), min(max(rng[1], lo), hi))
        except Exception:  # noqa: BLE001 - stale settings never block startup
            pass

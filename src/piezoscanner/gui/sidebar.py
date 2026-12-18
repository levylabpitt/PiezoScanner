"""Left control column: stage, scan (presets, geometry, advanced), stack, run.

Every field shows *display* units (calibrated or volts, see :class:`Units`);
the main window converts to and from volts. The sidebar owns no state beyond
its widgets.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QProgressBar, QPushButton, QScrollArea, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)


def _section(text: str) -> QLabel:
    lab = QLabel(text.upper())
    lab.setProperty("section", True)
    return lab


def _dspin(lo: float = -1e9, hi: float = 1e9, val: float = 0.0, dec: int = 3, suffix: str = "",
           step: float = 1.0) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setValue(val)
    s.setKeyboardTracking(False)
    s.setAlignment(Qt.AlignmentFlag.AlignRight)
    return s


def fmt_spin(spin: QDoubleSpinBox, unit: str, decimals: int, lo: float, hi: float) -> None:
    """Reconfigure a spin box for a unit without emitting valueChanged."""
    spin.blockSignals(True)
    spin.setDecimals(decimals)
    spin.setRange(lo, hi)
    spin.setSuffix(f" {unit}")
    spin.setSingleStep(max((hi - lo) / 200, 10 ** -decimals))
    spin.blockSignals(False)


class Sidebar(QFrame):
    goto_requested = pyqtSignal(str, float)       # axis, display value
    jog_requested = pyqtSignal(str, int)          # axis, ±1
    center_requested = pyqtSignal()
    params_changed = pyqtSignal()
    plane_changed = pyqtSignal(str)
    start_requested = pyqtSignal(bool)            # slow axis down?
    stop_requested = pyqtSignal()
    line_toggled = pyqtSignal(bool)
    full_requested = pyqtSignal()
    preset_selected = pyqtSignal(str)
    preset_save = pyqtSignal()
    preset_delete = pyqtSignal(str)

    def __init__(self, axes: list[str], parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.axes = [a for a in axes if a in ("x", "y", "z")]
        self._busy = False
        self._down = False
        self._ok = True

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 4, 12, 12)
        lay.setSpacing(6)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # -- stage ---------------------------------------------------------------------
        lay.addWidget(_section("Stage"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        self.pos_spin: dict[str, QDoubleSpinBox] = {}
        self.pos_other: dict[str, QLabel] = {}
        for r, a in enumerate(self.axes):
            name = QLabel(a.upper())
            name.setProperty("readout", True)
            sp = _dspin()
            sp.setToolTip(f"Type a position and press Enter to move {a.upper()}")
            sp.editingFinished.connect(lambda a=a, sp=sp: self.goto_requested.emit(a, sp.value()))
            other = QLabel()
            other.setProperty("muted", True)
            other.setMinimumWidth(74)
            minus, plus = QToolButton(), QToolButton()
            minus.setText("−")
            plus.setText("+")
            for b, sgn in ((minus, -1), (plus, 1)):
                b.setAutoRepeat(True)
                b.clicked.connect(lambda _=False, a=a, s=sgn: self.jog_requested.emit(a, s))
            for c, w in enumerate((name, sp, other, minus, plus)):
                grid.addWidget(w, r, c)
            self.pos_spin[a] = sp
            self.pos_other[a] = other
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        jog = QHBoxLayout()
        self.jog_step = _dspin(1e-6, 1e6, 1.0, dec=3, step=0.1)
        self.jog_step.setToolTip("Jog step, in each axis' display unit "
                                 "(± buttons, Ctrl+arrows, Ctrl+PgUp/PgDn)")
        btn_center = QPushButton("Center")
        btn_center.setToolTip("Move X and Y to the middle of their travel")
        btn_center.clicked.connect(self.center_requested)
        jog.addWidget(QLabel("Step"))
        jog.addWidget(self.jog_step, 1)
        jog.addWidget(btn_center)
        lay.addLayout(jog)

        # -- scan ----------------------------------------------------------------------------
        lay.addWidget(_section("Scan"))
        pr = QHBoxLayout()
        self.presets = QComboBox()
        self.presets.setPlaceholderText("Presets")
        self.presets.setToolTip("Saved scan settings (presets.yaml beside config.yaml)")
        self.presets.textActivated.connect(self.preset_selected)
        b_save, b_del = QToolButton(), QToolButton()
        b_save.setText("Save")
        b_save.setToolTip("Save the current scan settings as a preset")
        b_del.setText("Delete")
        b_save.clicked.connect(self.preset_save)
        b_del.clicked.connect(lambda: self.presets.currentText() and
                              self.preset_delete.emit(self.presets.currentText()))
        pr.addWidget(self.presets, 1)
        pr.addWidget(b_save)
        pr.addWidget(b_del)
        lay.addLayout(pr)

        plane_row = QHBoxLayout()
        self.plane_group = QButtonGroup(self)
        self.plane_buttons: dict[str, QToolButton] = {}
        for p in ("XY", "XZ", "YZ"):
            b = QToolButton()
            b.setText(p)
            b.setCheckable(True)
            b.setMinimumWidth(44)
            b.setEnabled(all(c.lower() in self.axes for c in p))
            self.plane_group.addButton(b)
            self.plane_buttons[p] = b
            plane_row.addWidget(b)
        self.plane_buttons["XY"].setChecked(True)
        self.plane_group.buttonClicked.connect(lambda b: self._plane_clicked(b.text()))
        plane_row.addStretch(1)
        btn_full = QToolButton()
        btn_full.setText("Full range")
        btn_full.clicked.connect(self.full_requested)
        plane_row.addWidget(btn_full)
        lay.addLayout(plane_row)

        mode_row = QHBoxLayout()
        self.mode_group = QButtonGroup(self)
        self.mode_buttons: dict[str, QToolButton] = {}
        for key, text, tip in (
                ("raster", "Raster", "Acquire on the forward sweep only, smooth flyback between "
                                     "lines. Robust: the lag only shifts the whole image."),
                ("meander", "Meander", "Acquire forward and back (serpentine), about 2× faster. "
                                       "Tune Advanced → Lag until alternate lines line up."),
                ("step", "Step", "Step and scan: move to each pixel, settle, integrate for the "
                                 "dwell time. Slow, but no motion blur and no lag.")):
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setProperty("mode", key)
            self.mode_group.addButton(b)
            self.mode_buttons[key] = b
            mode_row.addWidget(b)
        self.mode_buttons["raster"].setChecked(True)
        self._mode = "raster"
        self.mode_group.buttonClicked.connect(lambda b: self._mode_clicked(b.property("mode")))
        mode_row.addStretch(1)
        lay.addLayout(mode_row)

        g = QGridLayout()
        g.setHorizontalSpacing(8)
        self.lbl_fast, self.lbl_slow = QLabel("X"), QLabel("Y")
        for lab in (self.lbl_fast, self.lbl_slow):
            lab.setProperty("muted", True)
        g.addWidget(self.lbl_fast, 0, 1, Qt.AlignmentFlag.AlignCenter)
        g.addWidget(self.lbl_slow, 0, 2, Qt.AlignmentFlag.AlignCenter)
        self.center_fast, self.center_slow = _dspin(), _dspin()
        self.size_fast, self.size_slow = _dspin(1e-9), _dspin(1e-9)
        self.px_fast, self.px_slow = QSpinBox(), QSpinBox()
        for s in (self.px_fast, self.px_slow):
            s.setRange(2, 4096)
            s.setValue(128)
            s.setKeyboardTracking(False)
            s.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.angle = _dspin(-180, 180, 0.0, dec=2, suffix=" °", step=1)
        self.angle.setToolTip("Rotation of the scan box (XY only), counter-clockwise, in the "
                              "physical frame. Drag the round handle on the image too.")
        self.line_time = _dspin(0.1, 600_000, 50, dec=1, suffix=" ms", step=5)
        self.line_time.setToolTip("Duration of the acquired part of each line")
        rows = (("Center", self.center_fast, self.center_slow), ("Size", self.size_fast, self.size_slow),
                ("Pixels", self.px_fast, self.px_slow))
        for r, (lab, a, b) in enumerate(rows, start=1):
            g.addWidget(QLabel(lab), r, 0)
            g.addWidget(a, r, 1)
            g.addWidget(b, r, 2)
        self.lbl_angle = QLabel("Angle")
        g.addWidget(self.lbl_angle, 4, 0)
        g.addWidget(self.angle, 4, 1)
        self.lbl_line = QLabel("Line")
        g.addWidget(self.lbl_line, 5, 0)
        g.addWidget(self.line_time, 5, 1, 1, 2)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(2, 1)
        lay.addLayout(g)

        self.btn_adv = QToolButton()
        self.btn_adv.setCheckable(True)
        self.btn_adv.setStyleSheet("QToolButton, QToolButton:checked { border: none; "
                                   "background: transparent; }")
        self.btn_adv.toggled.connect(self._toggle_adv)
        lay.addWidget(self.btn_adv)
        self.adv = QWidget()
        ga = QGridLayout(self.adv)
        ga.setContentsMargins(0, 0, 0, 0)
        self.settle = _dspin(0, 10_000, 2, dec=1, suffix=" ms")
        self.settle.setToolTip("Hold at the start of every line after the flyback")
        self.overscan = _dspin(0, 50, 5, dec=0, suffix=" %")
        self.overscan.setToolTip("Ramp lead-in before the image edge so the stage reaches constant "
                                 "speed (clipped to the axis travel)")
        self.lag = _dspin(-5000, 5000, 0, dec=0, suffix=" µs", step=10)
        self.lag.setToolTip("Residual mechanical lag of the stage behind the command. Converter "
                            "delays are already removed; tune until features line up.")
        self.flyback = _dspin(0, 100_000, 0, dec=0, suffix=" V/s", step=10)
        self.flyback.setSpecialValueText("auto")
        self.flyback.setToolTip("Peak slew of the flyback. auto = the configured max slew. "
                                "Lower is gentler (less ringing), higher is faster.")
        self.follow = QCheckBox("Z follows surface plane")
        self.follow.setToolTip("XY scans: Z tracks the fitted surface plane (Locate panel) so a "
                               "tilted sample stays in focus. Z at the scan centre = current Z.")
        self.follow.setEnabled(False)
        self.lbl_settle = QLabel("Settle")
        for r, (lab, w) in enumerate(((self.lbl_settle, self.settle), ("Overscan", self.overscan),
                                      ("Lag", self.lag), ("Flyback", self.flyback))):
            ga.addWidget(lab if isinstance(lab, QLabel) else QLabel(lab), r, 0)
            ga.addWidget(w, r, 1)
        ga.addWidget(self.follow, 4, 0, 1, 2)
        self._toggle_adv(False)
        lay.addWidget(self.adv)

        # -- stack ----------------------------------------------------------------------------
        self.stack_box = QWidget()
        gs = QGridLayout(self.stack_box)
        gs.setContentsMargins(0, 0, 0, 0)
        self.stack_on = QCheckBox("Z stack")
        self.z_from, self.z_to = _dspin(), _dspin()
        self.z_steps = QSpinBox()
        self.z_steps.setRange(2, 1000)
        self.z_steps.setValue(11)
        self.z_steps.setSuffix(" slices")
        self.z_steps.setKeyboardTracking(False)
        gs.addWidget(self.stack_on, 0, 0, 1, 3)
        gs.addWidget(self.z_from, 1, 0)
        gs.addWidget(QLabel("→"), 1, 1)
        gs.addWidget(self.z_to, 1, 2)
        gs.addWidget(self.z_steps, 2, 0, 1, 3)
        gs.setColumnStretch(0, 1)
        gs.setColumnStretch(2, 1)
        self.stack_on.toggled.connect(self._stack_toggled)
        self._stack_toggled(False)
        lay.addWidget(self.stack_box)

        self.info = QLabel()
        self.info.setProperty("muted", True)
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        lay.addStretch(1)

        # -- run (pinned) --------------------------------------------------------------------------
        run = QWidget()
        rl = QVBoxLayout(run)
        rl.setContentsMargins(12, 8, 12, 12)
        row = QHBoxLayout()
        self.btn_start = QPushButton("▲  Scan up")
        self.btn_start.setObjectName("primaryAction")
        self.btn_start.setToolTip("Scan from the bottom of the region up (F5 repeats the last "
                                  "direction) · Stop (Esc)")
        self.btn_start.clicked.connect(lambda: self._start_clicked(False))
        self.btn_down = QPushButton("▼  Scan down")
        self.btn_down.setObjectName("primaryAction")
        self.btn_down.setToolTip("Scan from the top of the region down. The image orientation is "
                                 "the same either way.")
        self.btn_down.clicked.connect(lambda: self._start_clicked(True))
        self.btn_line = QToolButton()
        self.btn_line.setText("Live line")
        self.btn_line.setCheckable(True)
        self.btn_line.setToolTip("Repeat the fast-axis line through the stage's current position; "
                                 "watch it in Scope → Profile")
        self.btn_line.toggled.connect(self.line_toggled)
        row.addWidget(self.btn_start, 1)
        row.addWidget(self.btn_down, 1)
        row.addWidget(self.btn_line)
        rl.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(6)
        self.progress.setRange(0, 1000)
        self.eta = QLabel("")
        self.eta.setProperty("muted", True)
        rl.addWidget(self.progress)
        rl.addWidget(self.eta)
        outer.addWidget(run)

        for w in (self.center_fast, self.center_slow, self.size_fast, self.size_slow, self.angle,
                  self.line_time, self.settle, self.overscan, self.lag, self.flyback,
                  self.z_from, self.z_to):
            w.valueChanged.connect(self._changed)
        for w in (self.px_fast, self.px_slow, self.z_steps):
            w.valueChanged.connect(self._changed)
        self.stack_on.toggled.connect(self._changed)
        self.follow.toggled.connect(self._changed)
        self._update_plane_widgets()
        self.setMinimumWidth(322)
        self.setMaximumWidth(390)

    # -- plane / sections ------------------------------------------------------------------------
    @property
    def plane(self) -> str:
        return self.plane_group.checkedButton().text()

    def _plane_clicked(self, plane: str) -> None:
        self._update_plane_widgets()
        self.plane_changed.emit(plane)

    def _update_plane_widgets(self) -> None:
        p = self.plane
        self.lbl_fast.setText(p[0])
        self.lbl_slow.setText(p[1])
        xy = p == "XY"
        self.angle.setVisible(xy)
        self.lbl_angle.setVisible(xy)
        self.stack_box.setVisible(xy and "z" in self.axes)

    def set_plane(self, plane: str) -> None:
        if plane in self.plane_buttons and self.plane_buttons[plane].isEnabled():
            self.plane_buttons[plane].setChecked(True)
            self._update_plane_widgets()

    def _toggle_adv(self, on: bool) -> None:
        self.adv.setVisible(on)
        self.btn_adv.setText(("▾" if on else "▸") + " Advanced")

    def _stack_toggled(self, on: bool) -> None:
        for w in self.stack_box.findChildren(QWidget):
            if w is not self.stack_on:
                w.setVisible(on)

    def _changed(self, *_) -> None:
        self.params_changed.emit()

    def _start_clicked(self, down: bool) -> None:
        if self._busy:
            self.stop_requested.emit()
        else:
            self._down = down
            self.start_requested.emit(down)

    @property
    def last_down(self) -> bool:
        return self._down

    def _mode_clicked(self, mode: str) -> None:
        if mode == self._mode:
            return
        line_ms = self._line_ms()
        self._mode = mode
        self._show_line_ms(line_ms)
        self.params_changed.emit()

    def _line_ms(self) -> float:
        v = self.line_time.value()
        return v * self.px_fast.value() if self._mode == "step" else v

    def _show_line_ms(self, line_ms: float) -> None:
        step = self._mode == "step"
        self.lbl_line.setText("Dwell" if step else "Line")
        self.lbl_settle.setText("Settle / px" if step else "Settle")
        self.line_time.setToolTip("Integration time at each pixel" if step
                                  else "Duration of the acquired part of each line")
        self.line_time.blockSignals(True)
        self.line_time.setDecimals(3 if step else 1)
        self.line_time.setMinimum(0.001 if step else 0.1)
        self.line_time.setValue(line_ms / self.px_fast.value() if step else line_ms)
        self.line_time.blockSignals(False)

    # -- units ---------------------------------------------------------------------------------------
    def set_formats(self, fmt: dict[str, tuple[str, int, float, float]], plane_axes: tuple[str, str],
                    jog_unit: str) -> None:
        """``fmt[axis] = (unit, decimals, lo, hi)`` over the travel, in display units."""
        for a, sp in self.pos_spin.items():
            if a in fmt:
                fmt_spin(sp, *fmt[a])
        fast, slow = plane_axes
        for spin, ax, is_size in ((self.center_fast, fast, False), (self.center_slow, slow, False),
                                  (self.size_fast, fast, True), (self.size_slow, slow, True)):
            unit, dec, lo, hi = fmt[ax]
            if is_size:
                fmt_spin(spin, unit, dec, 10 ** -dec, hi - lo)
            else:
                fmt_spin(spin, unit, dec, lo, hi)
        if "z" in fmt:
            for sp in (self.z_from, self.z_to):
                fmt_spin(sp, *fmt["z"])
        self.jog_step.blockSignals(True)
        self.jog_step.setSuffix(f" {jog_unit}" if jog_unit else "")
        self.jog_step.blockSignals(False)

    # -- values (display units) -------------------------------------------------------------------------
    def values(self) -> dict:
        return {
            "center": (self.center_fast.value(), self.center_slow.value()),
            "size": (self.size_fast.value(), self.size_slow.value()),
            "angle": self.angle.value(), "pixels": (self.px_fast.value(), self.px_slow.value()),
            "line_ms": self._line_ms(), "settle_ms": self.settle.value(),
            "overscan_pct": self.overscan.value(), "lag_us": self.lag.value(),
            "down": self._down, "mode": self._mode, "flyback": self.flyback.value(),
            "follow": self.follow.isChecked(), "stack": self.stack_on.isChecked(),
            "z": (self.z_from.value(), self.z_to.value()), "z_steps": self.z_steps.value(),
        }

    def set_values(self, v: dict) -> None:
        pairs = ((self.center_fast, v["center"][0]), (self.center_slow, v["center"][1]),
                 (self.size_fast, v["size"][0]), (self.size_slow, v["size"][1]),
                 (self.angle, v["angle"]),
                 (self.settle, v["settle_ms"]), (self.overscan, v["overscan_pct"]),
                 (self.lag, v["lag_us"]), (self.flyback, v["flyback"]),
                 (self.z_from, v["z"][0]), (self.z_to, v["z"][1]),
                 (self.px_fast, int(v["pixels"][0])), (self.px_slow, int(v["pixels"][1])),
                 (self.z_steps, int(v["z_steps"])))
        for w, val in pairs:
            w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(False)
        self._down = bool(v["down"])
        mode = v.get("mode", "raster")
        self._mode = mode if mode in self.mode_buttons else "raster"
        self.mode_buttons[self._mode].setChecked(True)
        self._show_line_ms(v["line_ms"])
        for w in (self.follow, self.stack_on):
            w.blockSignals(True)
        self.follow.setChecked(bool(v["follow"]) and self.follow.isEnabled())
        self.stack_on.setChecked(bool(v["stack"]))
        for w in (self.follow, self.stack_on):
            w.blockSignals(False)
        self._stack_toggled(self.stack_on.isChecked())
        self.params_changed.emit()

    def set_region(self, center_fast, center_slow, size_fast, size_slow, angle=None) -> None:
        pairs = [(self.center_fast, center_fast), (self.center_slow, center_slow),
                 (self.size_fast, size_fast), (self.size_slow, size_slow)]
        if angle is not None:
            pairs.append((self.angle, angle))
        for w, val in pairs:
            w.blockSignals(True)
            w.setValue(val)
            w.blockSignals(False)
        self.params_changed.emit()

    def set_position(self, disp: dict[str, float], other: dict[str, str]) -> None:
        for a, sp in self.pos_spin.items():
            if a in disp and not sp.hasFocus():
                sp.blockSignals(True)
                sp.setValue(disp[a])
                sp.blockSignals(False)
            if a in other:
                self.pos_other[a].setText(other[a])

    def set_presets(self, names: list[str], current: str = "") -> None:
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItems(names)
        self.presets.setCurrentIndex(names.index(current) if current in names else -1)
        self.presets.blockSignals(False)

    def set_follow_available(self, available: bool) -> None:
        self.follow.setEnabled(available)
        if not available:
            self.follow.setChecked(False)

    # -- state ---------------------------------------------------------------------------------------------
    def set_mode(self, state: str) -> None:
        scanning = state == "scanning"
        line = state == "line"
        other = state in ("sweeping", "optimizing", "generating")
        self._busy = scanning
        self.btn_start.setText("■  Stop" if scanning else "▲  Scan up")
        self.btn_start.setObjectName("dangerAction" if scanning else "primaryAction")
        self.btn_start.style().unpolish(self.btn_start)
        self.btn_start.style().polish(self.btn_start)
        self.btn_start.setEnabled(not (line or other))
        self.btn_down.setVisible(not scanning)
        self.btn_down.setEnabled(not (line or other) and self._ok)
        for b in self.mode_buttons.values():
            b.setDisabled(scanning)
        self.btn_line.blockSignals(True)
        self.btn_line.setChecked(line)
        self.btn_line.blockSignals(False)
        self.btn_line.setEnabled(not (scanning or other))
        for b in self.plane_buttons.values():
            b.setDisabled(scanning or not all(c.lower() in self.axes for c in b.text()))
        if not scanning:
            self.progress.setValue(0)

    def set_info(self, text: str, ok: bool = True) -> None:
        self.info.setText(text)
        self.info.setStyleSheet("" if ok else "color: #e5484d;")
        self._ok = ok
        self.btn_start.setEnabled(ok or self._busy)
        self.btn_down.setEnabled(ok and not self._busy)

    def ui_state(self) -> dict:
        return {"jog": self.jog_step.value(), "adv": self.btn_adv.isChecked()}

    def restore_ui(self, s: dict) -> None:
        try:
            self.jog_step.setValue(float(s.get("jog", 1.0)))
            self.btn_adv.setChecked(bool(s.get("adv", False)))
        except (TypeError, ValueError):
            pass

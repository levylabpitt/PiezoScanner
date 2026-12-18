"""Left control column: stage, scan, stack, run. Everything in µm; the main
window converts to volts with each axis' calibration."""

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


def _dspin(lo: float, hi: float, val: float, dec: int = 2, suffix: str = " µm",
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


class Sidebar(QFrame):
    goto_requested = pyqtSignal(str, float)       # axis, µm
    jog_requested = pyqtSignal(str, int)          # axis, ±1
    center_requested = pyqtSignal()
    params_changed = pyqtSignal()
    plane_changed = pyqtSignal(str)
    start_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    line_toggled = pyqtSignal(bool)
    full_requested = pyqtSignal()

    def __init__(self, axes: list[str], travel_um: dict[str, tuple[float, float]], parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.axes = axes
        self.travel = travel_um
        self._busy = False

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

        # -- stage -------------------------------------------------------------------
        lay.addWidget(_section("Stage"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        self.pos_spin: dict[str, QDoubleSpinBox] = {}
        self.pos_volts: dict[str, QLabel] = {}
        for r, a in enumerate(axes):
            lo, hi = travel_um[a]
            name = QLabel(a.upper())
            name.setProperty("readout", True)
            sp = _dspin(lo, hi, lo, dec=3, step=0.5)
            sp.setToolTip(f"Type a position and press Enter to move {a.upper()}")
            sp.editingFinished.connect(lambda a=a, sp=sp: self.goto_requested.emit(a, sp.value()))
            v = QLabel("0.000 V")
            v.setProperty("muted", True)
            v.setMinimumWidth(60)
            minus, plus = QToolButton(), QToolButton()
            minus.setText("−")
            plus.setText("+")
            minus.setAutoRepeat(True)
            plus.setAutoRepeat(True)
            minus.clicked.connect(lambda _=False, a=a: self.jog_requested.emit(a, -1))
            plus.clicked.connect(lambda _=False, a=a: self.jog_requested.emit(a, +1))
            for c, w in enumerate((name, sp, v, minus, plus)):
                grid.addWidget(w, r, c)
            self.pos_spin[a] = sp
            self.pos_volts[a] = v
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        jog = QHBoxLayout()
        self.jog_step = _dspin(0.001, 100, 1.0, dec=3, step=0.1)
        self.jog_step.setToolTip("Jog step (± buttons, Ctrl+arrows, Ctrl+PgUp/PgDn)")
        btn_center = QPushButton("Center")
        btn_center.setToolTip("Move X and Y to the middle of their travel")
        btn_center.clicked.connect(self.center_requested)
        jog.addWidget(QLabel("Step"))
        jog.addWidget(self.jog_step, 1)
        jog.addWidget(btn_center)
        lay.addLayout(jog)

        # -- scan ----------------------------------------------------------------------
        lay.addWidget(_section("Scan"))
        plane_row = QHBoxLayout()
        self.plane_group = QButtonGroup(self)
        self.plane_buttons: dict[str, QToolButton] = {}
        for p in ("XY", "XZ", "YZ"):
            b = QToolButton()
            b.setText(p)
            b.setCheckable(True)
            b.setMinimumWidth(44)
            b.setEnabled(all(c.lower() in axes for c in p))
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

        g = QGridLayout()
        g.setHorizontalSpacing(8)
        self.lbl_fast, self.lbl_slow = QLabel("X"), QLabel("Y")
        for lab in (self.lbl_fast, self.lbl_slow):
            lab.setProperty("muted", True)
        g.addWidget(QLabel(""), 0, 0)
        g.addWidget(self.lbl_fast, 0, 1, Qt.AlignmentFlag.AlignCenter)
        g.addWidget(self.lbl_slow, 0, 2, Qt.AlignmentFlag.AlignCenter)
        self.center_fast = _dspin(-1e4, 1e4, 40)
        self.center_slow = _dspin(-1e4, 1e4, 40)
        self.size_fast = _dspin(0.01, 1e4, 20)
        self.size_slow = _dspin(0.01, 1e4, 20)
        self.px_fast = QSpinBox()
        self.px_slow = QSpinBox()
        for s in (self.px_fast, self.px_slow):
            s.setRange(2, 4096)
            s.setValue(128)
            s.setKeyboardTracking(False)
            s.setAlignment(Qt.AlignmentFlag.AlignRight)
        g.addWidget(QLabel("Center"), 1, 0)
        g.addWidget(self.center_fast, 1, 1)
        g.addWidget(self.center_slow, 1, 2)
        g.addWidget(QLabel("Size"), 2, 0)
        g.addWidget(self.size_fast, 2, 1)
        g.addWidget(self.size_slow, 2, 2)
        g.addWidget(QLabel("Pixels"), 3, 0)
        g.addWidget(self.px_fast, 3, 1)
        g.addWidget(self.px_slow, 3, 2)
        self.line_time = _dspin(0.1, 60_000, 50, dec=1, suffix=" ms", step=5)
        self.line_time.setToolTip("Duration of the acquired part of each line")
        g.addWidget(QLabel("Line"), 4, 0)
        g.addWidget(self.line_time, 4, 1, 1, 2)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(2, 1)
        lay.addLayout(g)

        self.btn_adv = QToolButton()
        self.btn_adv.setText("▸ Timing")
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
        self.direction = QComboBox()
        self.direction.addItems(["Up", "Down"])
        self.direction.setToolTip("Slow-axis direction. The image orientation is the same either way.")
        for r, (lab, w) in enumerate((("Settle", self.settle), ("Overscan", self.overscan),
                                      ("Lag", self.lag), ("Slow axis", self.direction))):
            ga.addWidget(QLabel(lab), r, 0)
            ga.addWidget(w, r, 1)
        self.adv.setVisible(False)
        lay.addWidget(self.adv)

        # -- stack ------------------------------------------------------------------------
        self.stack_box = QWidget()
        gs = QGridLayout(self.stack_box)
        gs.setContentsMargins(0, 0, 0, 0)
        self.stack_on = QCheckBox("Z stack")
        zlo, zhi = travel_um.get("z", (0.0, 1.0))
        self.z_from = _dspin(zlo, zhi, zlo + 0.4 * (zhi - zlo))
        self.z_to = _dspin(zlo, zhi, zlo + 0.6 * (zhi - zlo))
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
        self.stack_box.setVisible("z" in axes)

        self.info = QLabel()
        self.info.setProperty("muted", True)
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        lay.addStretch(1)

        # -- run (pinned at the bottom) ------------------------------------------------------
        run = QWidget()
        rl = QVBoxLayout(run)
        rl.setContentsMargins(12, 8, 12, 12)
        row = QHBoxLayout()
        self.btn_start = QPushButton("Start scan")
        self.btn_start.setObjectName("primaryAction")
        self.btn_start.setToolTip("Start (F5) · Stop (Esc)")
        self.btn_start.clicked.connect(self._start_clicked)
        self.btn_line = QToolButton()
        self.btn_line.setText("Live line")
        self.btn_line.setCheckable(True)
        self.btn_line.setToolTip("Repeat the fast-axis line at the stage's current slow position; "
                                 "watch it in Scope → Profile")
        self.btn_line.toggled.connect(self.line_toggled)
        row.addWidget(self.btn_start, 1)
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

        for w in (self.center_fast, self.center_slow, self.size_fast, self.size_slow,
                  self.line_time, self.settle, self.overscan, self.lag, self.z_from, self.z_to):
            w.valueChanged.connect(self._changed)
        for w in (self.px_fast, self.px_slow, self.z_steps):
            w.valueChanged.connect(self._changed)
        self.direction.currentIndexChanged.connect(self._changed)
        self.stack_on.toggled.connect(self._changed)
        self.setMinimumWidth(300)
        self.setMaximumWidth(380)

    # -- helpers ---------------------------------------------------------------------------
    @property
    def plane(self) -> str:
        return self.plane_group.checkedButton().text()

    def _plane_clicked(self, plane: str) -> None:
        self._update_plane_labels()
        self.stack_box.setVisible(plane == "XY" and "z" in self.axes)
        self.plane_changed.emit(plane)

    def _update_plane_labels(self) -> None:
        p = self.plane
        self.lbl_fast.setText(p[0])
        self.lbl_slow.setText(p[1])

    def set_plane(self, plane: str) -> None:
        if plane in self.plane_buttons and self.plane_buttons[plane].isEnabled():
            self.plane_buttons[plane].setChecked(True)
            self._update_plane_labels()
            self.stack_box.setVisible(plane == "XY" and "z" in self.axes)

    def _toggle_adv(self, on: bool) -> None:
        self.adv.setVisible(on)
        self.btn_adv.setText(("▾" if on else "▸") + " Timing")

    def _stack_toggled(self, on: bool) -> None:
        for w in self.stack_box.findChildren(QWidget):
            if w is not self.stack_on:
                w.setVisible(on)

    def _changed(self, *_) -> None:
        self.params_changed.emit()

    def _start_clicked(self) -> None:
        if self._busy:
            self.stop_requested.emit()
        else:
            self.start_requested.emit()

    def set_region(self, center_fast, center_slow, size_fast, size_slow) -> None:
        for w, v in ((self.center_fast, center_fast), (self.center_slow, center_slow),
                     (self.size_fast, size_fast), (self.size_slow, size_slow)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.params_changed.emit()

    def set_position(self, pos_um: dict[str, float], pos_v: dict[str, float]) -> None:
        for a, sp in self.pos_spin.items():
            if a in pos_um and not sp.hasFocus():
                sp.blockSignals(True)
                sp.setValue(pos_um[a])
                sp.blockSignals(False)
            if a in pos_v:
                self.pos_volts[a].setText(f"{pos_v[a]:.4f} V")

    def set_mode(self, state: str) -> None:
        """Reflect the engine state: lock what must not change mid-operation."""
        scanning = state == "scanning"
        line = state == "line"
        self._busy = scanning
        self.btn_start.setText("Stop" if scanning else "Start scan")
        self.btn_start.setObjectName("dangerAction" if scanning else "primaryAction")
        self.btn_start.style().unpolish(self.btn_start)
        self.btn_start.style().polish(self.btn_start)
        self.btn_start.setEnabled(not line)
        self.btn_line.blockSignals(True)
        self.btn_line.setChecked(line)
        self.btn_line.blockSignals(False)
        self.btn_line.setEnabled(not scanning)
        for b in self.plane_buttons.values():
            b.setDisabled(scanning or not all(c.lower() in self.axes for c in b.text()))
        if not scanning:
            self.progress.setValue(0)

    def set_info(self, text: str, ok: bool = True) -> None:
        self.info.setText(text)
        self.info.setStyleSheet("" if ok else "color: #e5484d;")
        self.btn_start.setEnabled(ok or self._busy)

    # -- persistence -----------------------------------------------------------------------------
    def state(self) -> dict:
        return {
            "plane": self.plane, "center_fast": self.center_fast.value(),
            "center_slow": self.center_slow.value(), "size_fast": self.size_fast.value(),
            "size_slow": self.size_slow.value(), "px_fast": self.px_fast.value(),
            "px_slow": self.px_slow.value(), "line_ms": self.line_time.value(),
            "settle_ms": self.settle.value(), "overscan": self.overscan.value(),
            "lag_us": self.lag.value(), "down": self.direction.currentIndex(),
            "stack": self.stack_on.isChecked(), "z_from": self.z_from.value(),
            "z_to": self.z_to.value(), "z_steps": self.z_steps.value(),
            "jog": self.jog_step.value(), "adv": self.btn_adv.isChecked(),
        }

    def restore(self, s: dict) -> None:
        def f(key, w, cast=float):
            if key in s:
                try:
                    w.blockSignals(True)
                    w.setValue(cast(s[key]))
                finally:
                    w.blockSignals(False)
        try:
            self.set_plane(str(s.get("plane", "XY")))
            for k, w in (("center_fast", self.center_fast), ("center_slow", self.center_slow),
                         ("size_fast", self.size_fast), ("size_slow", self.size_slow),
                         ("line_ms", self.line_time), ("settle_ms", self.settle),
                         ("overscan", self.overscan), ("lag_us", self.lag), ("z_from", self.z_from),
                         ("z_to", self.z_to), ("jog", self.jog_step)):
                f(k, w)
            for k, w in (("px_fast", self.px_fast), ("px_slow", self.px_slow), ("z_steps", self.z_steps)):
                f(k, w, int)
            self.direction.setCurrentIndex(int(s.get("down", 0)))
            self.stack_on.setChecked(str(s.get("stack", False)).lower() in ("true", "1"))
            self.btn_adv.setChecked(str(s.get("adv", False)).lower() in ("true", "1"))
        except Exception:  # noqa: BLE001 - stale settings never block startup
            pass

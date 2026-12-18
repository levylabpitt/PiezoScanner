"""AO/AI oscilloscope reading the engine's ring buffer.

* **Roll** -- the latest window, scrolling.
* **Trigger** -- edge trigger on any channel (e.g. ``X cmd`` rising through the
  scan centre gives a stable per-line view), with N-sweep averaging.
* **Profile** -- the latest pixel-binned line (live-line mode, or every line of
  a running scan) against stage position.

Inputs plot on the left axis, commanded outputs (delay-aligned to the inputs)
on the right. The readout shows mean and σ of the first visible input over the
window -- the number to maximise when aligning a reflection signal.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)

from ..core.ringbuffer import RingBuffer
from . import theme

TIMEBASES = (("1 ms", 1e-3), ("5 ms", 5e-3), ("10 ms", 0.01), ("20 ms", 0.02), ("50 ms", 0.05),
             ("100 ms", 0.1), ("200 ms", 0.2), ("500 ms", 0.5), ("1 s", 1.0), ("2 s", 2.0),
             ("5 s", 5.0), ("10 s", 10.0))


def _fmt_v(v: float) -> str:
    a = abs(v)
    if a >= 1:
        return f"{v:.4f} V"
    if a >= 1e-3:
        return f"{v * 1e3:.3f} mV"
    return f"{v * 1e6:.1f} µV"


class ScopeView(QWidget):
    def __init__(self, ring: RingBuffer, names: list[str], n_inputs: int, fs: float,
                 calibration: dict[str, float], dark: bool, parent=None):
        super().__init__(parent)
        self.setObjectName("pane")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.ring = ring
        self.names = names
        self.n_inputs = n_inputs
        self.fs = fs
        self.calibration = calibration
        self._avg: np.ndarray | None = None
        self._avg_n = 0
        self._profile = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)

        top = QHBoxLayout()
        self.chips: list[QToolButton] = []
        for i, n in enumerate(names):
            b = QToolButton()
            b.setText(n)
            b.setCheckable(True)
            b.setChecked(i < n_inputs or n.startswith("X"))
            color = (theme.INPUT_COLORS[i % 4] if i < n_inputs
                     else theme.OUTPUT_COLORS[(i - n_inputs) % 3])
            b.setStyleSheet(f"QToolButton {{ color: {color}; }} QToolButton:checked "
                            f"{{ background: {color}; color: #111; border-color: {color}; }}")
            b.toggled.connect(self._channels_changed)
            top.addWidget(b)
            self.chips.append(b)
        top.addStretch(1)
        self.readout_name = QLabel()
        self.readout_name.setProperty("muted", True)
        self.readout = QLabel("—")
        self.readout.setProperty("big", True)
        self.readout_sigma = QLabel()
        self.readout_sigma.setProperty("readout", True)
        top.addWidget(self.readout_name)
        top.addWidget(self.readout)
        top.addWidget(self.readout_sigma)
        lay.addLayout(top)

        ctl = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["Roll", "Trigger", "Profile"])
        self.mode.currentTextChanged.connect(self._mode_changed)
        self.timebase = QComboBox()
        for label, _ in TIMEBASES:
            self.timebase.addItem(label)
        self.timebase.setCurrentText("200 ms")
        self.timebase.currentIndexChanged.connect(self._reset_avg)
        self.trig_src = QComboBox()
        self.trig_src.addItems(names)
        self.trig_src.setCurrentIndex(n_inputs if len(names) > n_inputs else 0)
        self.trig_level = QDoubleSpinBox()
        self.trig_level.setRange(-50, 50)
        self.trig_level.setDecimals(4)
        self.trig_level.setSingleStep(0.1)
        self.trig_level.setValue(5.0)
        self.trig_level.setSuffix(" V")
        self.trig_edge = QComboBox()
        self.trig_edge.addItems(["Rising", "Falling"])
        self.avg = QSpinBox()
        self.avg.setRange(1, 256)
        self.avg.setPrefix("Avg ")
        for w in (self.trig_src, self.trig_level, self.trig_edge, self.avg):
            if hasattr(w, "currentIndexChanged"):
                w.currentIndexChanged.connect(self._reset_avg)
            else:
                w.valueChanged.connect(self._reset_avg)
        self._trig_widgets = [QLabel("Trigger"), self.trig_src, self.trig_level, self.trig_edge,
                              self.avg]
        ctl.addWidget(self.mode)
        ctl.addWidget(self.timebase)
        for w in self._trig_widgets:
            ctl.addWidget(w)
        ctl.addStretch(1)
        lay.addLayout(ctl)

        self.plot = pg.PlotWidget()
        pi = self.plot.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("left", "Input", units="V")
        pi.showAxis("right")
        pi.setLabel("right", "Output", units="V")
        self.vb2 = pg.ViewBox()
        pi.scene().addItem(self.vb2)
        pi.getAxis("right").linkToView(self.vb2)
        self.vb2.setXLink(pi)
        pi.vb.sigResized.connect(lambda: self.vb2.setGeometry(pi.vb.sceneBoundingRect()))
        lay.addWidget(self.plot, 1)

        self.curves: list[pg.PlotDataItem] = []
        for i, n in enumerate(names):
            color = (theme.INPUT_COLORS[i % 4] if i < n_inputs
                     else theme.OUTPUT_COLORS[(i - n_inputs) % 3])
            c = pg.PlotDataItem(pen=pg.mkPen(color, width=1.2))
            c.setDownsampling(auto=True, method="peak")
            c.setClipToView(True)
            (pi if i < n_inputs else self.vb2).addItem(c)
            self.curves.append(c)
        self.set_theme(dark)
        self._mode_changed(self.mode.currentText())

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

    # -- settings ------------------------------------------------------------------
    def set_theme(self, dark: bool) -> None:
        theme.style_plot(self.plot, self.plot.getPlotItem(), dark)

    def state(self) -> dict:
        return {"mode": self.mode.currentText(), "timebase": self.timebase.currentText(),
                "trig_src": self.trig_src.currentText(), "trig_level": self.trig_level.value(),
                "trig_edge": self.trig_edge.currentText(), "avg": self.avg.value(),
                "channels": [b.isChecked() for b in self.chips]}

    def restore(self, s: dict) -> None:
        try:
            self.mode.setCurrentText(s.get("mode", "Roll"))
            self.timebase.setCurrentText(s.get("timebase", "200 ms"))
            if s.get("trig_src") in self.names:
                self.trig_src.setCurrentText(s["trig_src"])
            self.trig_level.setValue(float(s.get("trig_level", 5.0)))
            self.trig_edge.setCurrentText(s.get("trig_edge", "Rising"))
            self.avg.setValue(int(s.get("avg", 1)))
            for b, on in zip(self.chips, s.get("channels", [])):
                b.setChecked(bool(on))
        except Exception:  # noqa: BLE001 - stale settings never block startup
            pass

    def _mode_changed(self, mode: str) -> None:
        for w in self._trig_widgets:
            w.setVisible(mode == "Trigger")
        self.timebase.setVisible(mode != "Profile")
        pi = self.plot.getPlotItem()
        if mode == "Profile":
            pi.setLabel("bottom", "Position", units="µm")
        else:
            pi.setLabel("bottom", "Time", units="s")
        for i, c in enumerate(self.curves):
            if i >= self.n_inputs:
                c.setVisible(mode != "Profile" and self.chips[i].isChecked())
        self._reset_avg()
        pi.enableAutoRange()
        self.vb2.enableAutoRange()

    def _channels_changed(self) -> None:
        mode = self.mode.currentText()
        for i, (b, c) in enumerate(zip(self.chips, self.curves)):
            c.setVisible(b.isChecked() and not (mode == "Profile" and i >= self.n_inputs))

    def _reset_avg(self, *_) -> None:
        self._avg = None
        self._avg_n = 0

    def set_profile(self, event) -> None:
        self._profile = event

    # -- drawing -------------------------------------------------------------------------
    def refresh(self) -> None:
        if not self.isVisible():
            return
        mode = self.mode.currentText()
        if mode == "Profile":
            self._draw_profile()
            return
        window = TIMEBASES[self.timebase.currentIndex()][1]
        n = max(int(window * self.fs), 16)
        if mode == "Roll":
            data, _ = self.ring.latest(n)
            if data.shape[1] < 2:
                return
            t = (np.arange(data.shape[1]) - data.shape[1]) / self.fs
            self._draw(t, data)
        else:
            self._draw_triggered(n)

    def _draw(self, t: np.ndarray, data: np.ndarray) -> None:
        for i, c in enumerate(self.curves):
            if self.chips[i].isChecked():
                c.setData(t, data[i])
        self._stats(data)

    def _draw_triggered(self, n: int) -> None:
        pre = n // 10
        data, _ = self.ring.latest(3 * n + pre)
        if data.shape[1] < n + pre + 2:
            return
        src = data[self.trig_src.currentIndex()]
        lvl = self.trig_level.value()
        above = src >= lvl
        if self.trig_edge.currentText() == "Rising":
            edges = np.flatnonzero(~above[:-1] & above[1:]) + 1
        else:
            edges = np.flatnonzero(above[:-1] & ~above[1:]) + 1
        edges = edges[(edges >= pre) & (edges + n - pre <= data.shape[1])]
        if edges.size == 0:
            return
        e = edges[-1]
        seg = data[:, e - pre:e - pre + n].astype(np.float64)
        k = self.avg.value()
        if self._avg is None or self._avg.shape != seg.shape or k == 1:
            self._avg, self._avg_n = seg, 1
        else:
            self._avg_n = min(self._avg_n + 1, k)
            self._avg += (seg - self._avg) / self._avg_n
        t = (np.arange(n) - pre) / self.fs
        self._draw(t, self._avg)

    def _draw_profile(self) -> None:
        ev = self._profile
        if ev is None:
            return
        x = ev.axis_values * self.calibration.get(ev.axis, 1.0)
        for i in range(self.n_inputs):
            if self.chips[i].isChecked() and i < ev.pixels.shape[0]:
                self.curves[i].setData(x, ev.pixels[i])
        self._stats(ev.pixels)

    def _stats(self, data: np.ndarray) -> None:
        for i in range(self.n_inputs):
            if self.chips[i].isChecked() and i < data.shape[0]:
                row = data[i]
                self.readout_name.setText(self.names[i])
                self.readout.setText(_fmt_v(float(np.mean(row))))
                self.readout_sigma.setText("σ " + _fmt_v(float(np.std(row))))
                return
        self.readout_name.setText("")
        self.readout.setText("—")
        self.readout_sigma.setText("")

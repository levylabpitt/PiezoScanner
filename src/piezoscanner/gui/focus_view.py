"""Find surface: sweep Z through a range, plot every input against Z, mark the
peak of the chosen input (sub-sample, smoothed) and park there on request."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ..core.engine import peak_of
from . import theme


class FocusView(QWidget):
    sweep_requested = pyqtSignal(float, float, float)   # z_from_um, z_to_um, seconds
    goto_requested = pyqtSignal(float)                  # z_um

    def __init__(self, input_names: list[str], z_range_um: tuple[float, float], dark: bool, parent=None):
        super().__init__(parent)
        self.setObjectName("pane")
        self.setAttribute(pg.QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.names = input_names
        self._axis_um: np.ndarray | None = None
        self._data: np.ndarray | None = None
        self._peak: float | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        row = QHBoxLayout()
        lo, hi = z_range_um
        self.z_from = self._spin(lo, lo, hi)
        self.z_to = self._spin(hi, lo, hi)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(0.1, 60)
        self.duration.setValue(2.0)
        self.duration.setSuffix(" s")
        self.channel = QComboBox()
        self.channel.addItems(input_names)
        self.channel.currentIndexChanged.connect(self._update_peak)
        self.btn_sweep = QPushButton("Sweep Z")
        self.btn_sweep.setObjectName("primaryAction")
        self.btn_sweep.clicked.connect(
            lambda: self.sweep_requested.emit(self.z_from.value(), self.z_to.value(), self.duration.value()))
        self.btn_goto = QPushButton("Go to peak")
        self.btn_goto.setEnabled(False)
        self.btn_goto.clicked.connect(lambda: self._peak is not None and self.goto_requested.emit(self._peak))
        self.peak_label = QLabel("")
        self.peak_label.setProperty("readout", True)
        for w in (QLabel("Z"), self.z_from, QLabel("→"), self.z_to, self.duration,
                  QLabel("Signal"), self.channel, self.btn_sweep, self.btn_goto, self.peak_label):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)

        self.plot = pg.PlotWidget()
        pi = self.plot.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("bottom", "Z", units="µm")
        pi.setLabel("left", "Signal", units="V")
        self.curves = [pi.plot(pen=pg.mkPen(theme.INPUT_COLORS[i % 4], width=1.5))
                       for i in range(len(input_names))]
        self.peak_line = pg.InfiniteLine(angle=90, pen=pg.mkPen(theme.ACCENT, width=1.5,
                                                                 style=pg.QtCore.Qt.PenStyle.DashLine))
        self.peak_line.setVisible(False)
        pi.addItem(self.peak_line)
        lay.addWidget(self.plot, 1)
        self.set_theme(dark)

    @staticmethod
    def _spin(v: float, lo: float, hi: float) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(2)
        s.setSuffix(" µm")
        s.setValue(v)
        return s

    def set_theme(self, dark: bool) -> None:
        theme.style_plot(self.plot, self.plot.getPlotItem(), dark)

    def set_busy(self, busy: bool) -> None:
        self.btn_sweep.setEnabled(not busy)
        self.btn_goto.setEnabled(not busy and self._peak is not None)

    def show_result(self, axis_um: np.ndarray, data: np.ndarray) -> None:
        self._axis_um, self._data = axis_um, data
        for i, c in enumerate(self.curves):
            c.setData(axis_um, data[i])
        self._update_peak()

    def _update_peak(self) -> None:
        if self._data is None:
            return
        self._peak = peak_of(self._axis_um, self._data[self.channel.currentIndex()])
        self.peak_line.setPos(self._peak)
        self.peak_line.setVisible(True)
        self.peak_label.setText(f"peak {self._peak:.3f} µm")
        self.btn_goto.setEnabled(True)

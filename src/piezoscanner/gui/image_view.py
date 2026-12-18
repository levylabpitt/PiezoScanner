"""Live image area: one pane per enabled input, physical units (µm).

Each pane overlays the stage's full travel (outline), the scan region (a
draggable/resizable rectangle -- the scan settings follow it) and the current
stage position (crosshair). Double-click moves the stage there. Contrast and
colour map live in the histogram strip beside each image.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QLabel, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from . import theme

pg.setConfigOptions(imageAxisOrder="row-major", antialias=False)

COLORMAPS = ("gray", "viridis", "inferno", "magma", "cividis", "turbo")


def colormap(name: str) -> pg.ColorMap:
    if name == "gray":
        return pg.ColorMap([0.0, 1.0], [(0, 0, 0), (255, 255, 255)])
    try:
        return pg.colormap.get(name)
    except Exception:  # noqa: BLE001
        return pg.colormap.get(name, source="matplotlib")


def robust_levels(data: np.ndarray) -> tuple[float, float] | None:
    finite = data[np.isfinite(data)]
    if finite.size < 2:
        return None
    if finite.size > 200_000:
        finite = finite[:: finite.size // 200_000 + 1]
    lo, hi = np.percentile(finite, (0.5, 99.5))
    if hi <= lo:
        hi = lo + 1e-9
    return float(lo), float(hi)


class ChannelImage(QWidget):
    region_edited = pyqtSignal(QRectF)       # µm (fast, slow)
    move_requested = pyqtSignal(float, float)
    hovered = pyqtSignal(str)

    def __init__(self, name: str, dark: bool, parent=None):
        super().__init__(parent)
        self.name = name
        self.auto = True
        self._data: np.ndarray | None = None
        self._rect = QRectF(0, 0, 1, 1)
        self._quiet = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.glw = pg.GraphicsLayoutWidget()
        lay.addWidget(self.glw)
        self.plot = self.glw.addPlot()
        self.plot.setAspectLocked(True)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.showGrid(False, False)
        self.img = pg.ImageItem()
        self.plot.addItem(self.img)

        self.hist = pg.HistogramLUTItem()
        self.hist.setImageItem(self.img)
        self.hist.sigLevelChangeFinished.connect(self._user_levels)
        self.glw.addItem(self.hist)

        self.travel = pg.QtWidgets.QGraphicsRectItem(0, 0, 1, 1)
        self.travel.setZValue(-10)
        self.plot.addItem(self.travel)

        pen = pg.mkPen(theme.ACCENT, width=1.5, style=Qt.PenStyle.DashLine)
        self.roi = pg.ROI([0, 0], [1, 1], pen=pen, hoverPen=pg.mkPen(theme.ACCENT_HOVER, width=2),
                          handlePen=pg.mkPen(theme.ACCENT), movable=True, rotatable=False)
        for corner, anchor in (((0, 0), (1, 1)), ((1, 1), (0, 0)), ((0, 1), (1, 0)), ((1, 0), (0, 1))):
            self.roi.addScaleHandle(corner, anchor)
        self.roi.setZValue(20)
        self.roi.sigRegionChangeFinished.connect(self._roi_done)
        self.plot.addItem(self.roi)

        self.marker = pg.ScatterPlotItem(size=18, symbol="+", pen=pg.mkPen("#ffffff", width=2),
                                         brush=None)
        self.marker.setZValue(30)
        self.plot.addItem(self.marker)

        self.plot.scene().sigMouseMoved.connect(self._mouse_moved)
        self.plot.scene().sigMouseClicked.connect(self._mouse_clicked)
        self.set_theme(dark)

    # -- appearance ------------------------------------------------------------
    def set_theme(self, dark: bool) -> None:
        theme.style_plot(self.glw, self.plot, dark)
        c = theme.plot_colors(dark)
        self.travel.setPen(pg.mkPen(c["grid"], width=1, style=Qt.PenStyle.DotLine))
        self.marker.setPen(pg.mkPen("#ffffff" if dark else "#111111", width=2))
        self.plot.setTitle(self.name, color=c["text"], size="10pt")

    def set_cmap(self, name: str) -> None:
        self.hist.gradient.setColorMap(colormap(name))

    def set_axes(self, fast: str, slow: str, travel: QRectF) -> None:
        self.plot.setLabel("bottom", f"{fast.upper()}", units="µm")
        self.plot.setLabel("left", f"{slow.upper()}", units="µm")
        self.travel.setRect(travel)
        span = max(travel.width(), travel.height())
        self.plot.setLimits(maxXRange=4 * span, maxYRange=4 * span,
                            minXRange=span * 1e-4, minYRange=span * 1e-4)
        self.plot.setRange(travel, padding=0.02)

    # -- data --------------------------------------------------------------------
    def set_image(self, data: np.ndarray, rect: QRectF) -> None:
        self._data = data
        self._rect = rect
        if not np.isfinite(data).any():
            self.img.clear()
            return
        levels = robust_levels(data) if self.auto else None
        self._quiet = True
        if levels is not None:
            self.img.setImage(data, autoLevels=False, levels=levels)
            self.hist.setLevels(*levels)
        else:
            self.img.setImage(data, autoLevels=False)
        self.img.setRect(rect)
        self._quiet = False

    def clear(self) -> None:
        self._data = None
        self.img.clear()

    def _user_levels(self) -> None:
        if not self._quiet:
            self.auto = False

    def autoscale(self) -> None:
        self.auto = True
        if self._data is not None:
            self.set_image(self._data, self._rect)

    # -- overlays ----------------------------------------------------------------
    def set_region(self, rect: QRectF) -> None:
        self._quiet = True
        self.roi.setPos((rect.left(), rect.top()), finish=False)
        self.roi.setSize((rect.width(), rect.height()), finish=False)
        self._quiet = False

    def set_region_editable(self, editable: bool) -> None:
        self.roi.translatable = editable
        for h in self.roi.getHandles():
            h.setVisible(editable)

    def set_marker(self, fast_um: float | None, slow_um: float | None) -> None:
        if fast_um is None or slow_um is None:
            self.marker.setData([], [])
        else:
            self.marker.setData([fast_um], [slow_um])

    def _roi_done(self) -> None:
        if self._quiet:
            return
        p, s = self.roi.pos(), self.roi.size()
        self.region_edited.emit(QRectF(p.x(), p.y(), s.x(), s.y()))

    def _mouse_moved(self, pos) -> None:
        if not self.plot.sceneBoundingRect().contains(pos):
            return
        pt = self.plot.vb.mapSceneToView(pos)
        text = f"{pt.x():8.3f}, {pt.y():8.3f} µm"
        d, r = self._data, self._rect
        if d is not None and r.width() > 0 and r.height() > 0:
            col = int((pt.x() - r.left()) / r.width() * d.shape[1])
            row = int((pt.y() - r.top()) / r.height() * d.shape[0])
            if 0 <= row < d.shape[0] and 0 <= col < d.shape[1] and np.isfinite(d[row, col]):
                text += f"   {self.name}: {d[row, col]:.5g} V"
        self.hovered.emit(text)

    def _mouse_clicked(self, ev) -> None:
        if ev.double() and ev.button() == Qt.MouseButton.LeftButton:
            pt = self.plot.vb.mapSceneToView(ev.scenePos())
            self.move_requested.emit(pt.x(), pt.y())
            ev.accept()


class ImageArea(QWidget):
    region_edited = pyqtSignal(QRectF)
    move_requested = pyqtSignal(float, float)
    hovered = pyqtSignal(str)

    def __init__(self, dark: bool, parent=None):
        super().__init__(parent)
        self.setObjectName("pane")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._dark = dark
        self.views: list[ChannelImage] = []
        self.stack: np.ndarray | None = None        # (n_ch, n_slices, ny, nx)
        self.stack_labels: list[str] = []
        self.rect = QRectF(0, 0, 1, 1)
        self.slice = 0
        self._follow = True
        self._dirty = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        bar = QHBoxLayout()
        self.cmap = QComboBox()
        self.cmap.addItems(COLORMAPS)
        self.cmap.setToolTip("Colour map")
        self.cmap.currentTextChanged.connect(self._set_cmap)
        self.btn_auto = QToolButton()
        self.btn_auto.setText("Auto contrast")
        self.btn_auto.setToolTip("Rescale contrast to the 0.5–99.5 % range of every image")
        self.btn_auto.clicked.connect(self.autoscale)
        self.btn_fit = QToolButton()
        self.btn_fit.setText("Fit")
        self.btn_fit.setToolTip("Zoom to the image / the full stage travel (toggles)")
        self._fit_image_next = True
        self.btn_fit.clicked.connect(self._fit)
        self.slice_label = QLabel()
        self.slice_label.setProperty("muted", True)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setMaximumWidth(260)
        self.slider.valueChanged.connect(self._slider_moved)
        bar.addWidget(self.cmap)
        bar.addWidget(self.btn_auto)
        bar.addWidget(self.btn_fit)
        bar.addStretch(1)
        bar.addWidget(self.slice_label)
        bar.addWidget(self.slider)
        lay.addLayout(bar)
        self.grid = QGridLayout()
        self.grid.setSpacing(6)
        lay.addLayout(self.grid, 1)
        self._set_stack_controls(1)

        self._timer = pg.QtCore.QTimer(self)
        self._timer.setInterval(66)   # ≤15 fps redraw, independent of line rate
        self._timer.timeout.connect(self._redraw_if_dirty)
        self._timer.start()

    # -- structure -----------------------------------------------------------------
    def set_channels(self, names: list[str]) -> None:
        for v in self.views:
            v.setParent(None)
            v.deleteLater()
        self.views = []
        cols = 1 if len(names) <= 1 else 2
        for i, n in enumerate(names):
            v = ChannelImage(n, self._dark)
            v.set_cmap(self.cmap.currentText())
            v.region_edited.connect(self._region_from_view)
            v.move_requested.connect(self.move_requested)
            v.hovered.connect(self.hovered)
            self.grid.addWidget(v, i // cols, i % cols)
            self.views.append(v)
        for v in self.views[1:]:
            v.plot.setXLink(self.views[0].plot)
            v.plot.setYLink(self.views[0].plot)

    def set_axes(self, fast: str, slow: str, travel: QRectF) -> None:
        for v in self.views:
            v.set_axes(fast, slow, travel)

    def set_theme(self, dark: bool) -> None:
        self._dark = dark
        for v in self.views:
            v.set_theme(dark)

    def set_cmap_name(self, name: str) -> None:
        if name in COLORMAPS:
            self.cmap.setCurrentText(name)

    # -- data ------------------------------------------------------------------------
    def begin(self, stack: np.ndarray, rect: QRectF, labels: list[str]) -> None:
        """Show a (possibly still empty) stack; rows fill in via :meth:`mark_dirty`."""
        self.stack = stack
        self.rect = rect
        self.stack_labels = labels
        self.slice = 0
        self._follow = True
        for v in self.views:
            v.auto = True
        self._set_stack_controls(stack.shape[1])
        self._dirty = True

    def mark_dirty(self, live_slice: int | None = None) -> None:
        if live_slice is not None and self._follow and live_slice != self.slice:
            self.slice = live_slice
            self.slider.blockSignals(True)
            self.slider.setValue(live_slice)
            self.slider.blockSignals(False)
            self._update_slice_label()
        self._dirty = True

    def _redraw_if_dirty(self) -> None:
        if not self._dirty or self.stack is None:
            return
        self._dirty = False
        for i, v in enumerate(self.views):
            if i < self.stack.shape[0]:
                v.set_image(self.stack[i, self.slice], self.rect)

    def autoscale(self) -> None:
        for v in self.views:
            v.autoscale()

    # -- overlays ------------------------------------------------------------------------
    def set_region(self, rect: QRectF) -> None:
        for v in self.views:
            v.set_region(rect)

    def set_region_editable(self, editable: bool) -> None:
        for v in self.views:
            v.set_region_editable(editable)

    def set_marker(self, fast_um, slow_um) -> None:
        for v in self.views:
            v.set_marker(fast_um, slow_um)

    def _region_from_view(self, rect: QRectF) -> None:
        self.set_region(rect)
        self.region_edited.emit(rect)

    # -- stack navigation ------------------------------------------------------------------
    def _set_stack_controls(self, n: int) -> None:
        many = n > 1
        self.slider.setVisible(many)
        self.slice_label.setVisible(many)
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(n - 1, 0))
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self._update_slice_label()

    def _update_slice_label(self) -> None:
        if self.stack_labels and self.slice < len(self.stack_labels):
            self.slice_label.setText(f"Slice {self.slice + 1}/{len(self.stack_labels)}  "
                                     f"{self.stack_labels[self.slice]}")

    def _slider_moved(self, value: int) -> None:
        self.slice = value
        self._follow = False
        self._update_slice_label()
        self._dirty = True

    def _set_cmap(self, name: str) -> None:
        for v in self.views:
            v.set_cmap(name)

    def _fit(self) -> None:
        if not self.views:
            return
        to_image = self._fit_image_next and self.stack is not None
        rect = self.rect if to_image else self.views[0].travel.rect()
        self.views[0].plot.setRange(rect, padding=0.02)
        self._fit_image_next = not to_image

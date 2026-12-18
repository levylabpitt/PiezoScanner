"""Live image area: one pane per enabled input, in display units.

Each pane overlays the stage's full travel (outline), the scan region (a
draggable, resizable box: the scan settings follow it) and the current stage
position (crosshair). Double-click moves the stage there.

Mouse: drag on empty space draws a new region (Shift or Ctrl: square), Alt-drag
along a feature sets the scan angle to it, middle-drag pans, wheel zooms.

With a scan angle the *view* turns with the scan (the scan frame, X′/Y′), so
the region and the image are always upright rectangles and the travel outline
is what appears rotated -- the way scanning-probe software presents rotated
scans.

Geometry is a :class:`Frame`: the display coordinates of the image's origin
corner and of the ends of its fast and slow edges. That one description
covers plain, rotated and (volts display of unequal axes) sheared scans, for
the image transform, the region box and hover read-out alike.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QPolygonF, QTransform
from PyQt6.QtWidgets import (
    QComboBox, QGridLayout, QHBoxLayout, QLabel, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from ..core.analysis import level_image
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


@dataclass(frozen=True)
class Frame:
    """Display coordinates of the image corner ``o`` and its edges' ends."""

    o: tuple[float, float]
    ex: tuple[float, float]   # end of the fast edge (o + fast extent)
    ey: tuple[float, float]   # end of the slow edge (o + slow extent)

    @classmethod
    def rect(cls, r: QRectF) -> "Frame":
        return cls((r.left(), r.top()), (r.right(), r.top()), (r.left(), r.bottom()))

    def transform(self, nx: int, ny: int) -> QTransform:
        """Image pixel coordinates (col, row) → display."""
        (ox, oy), (ax, ay), (bx, by) = self.o, self.ex, self.ey
        return QTransform((ax - ox) / nx, (ay - oy) / nx, (bx - ox) / ny, (by - oy) / ny, ox, oy)

    @property
    def width(self) -> float:
        return math.hypot(self.ex[0] - self.o[0], self.ex[1] - self.o[1])

    @property
    def height(self) -> float:
        return math.hypot(self.ey[0] - self.o[0], self.ey[1] - self.o[1])

    @property
    def angle(self) -> float:
        """Direction of the fast edge in display, degrees."""
        return math.degrees(math.atan2(self.ex[1] - self.o[1], self.ex[0] - self.o[0]))

    def bounds(self) -> QRectF:
        xs = [self.o[0], self.ex[0], self.ey[0], self.ex[0] + self.ey[0] - self.o[0]]
        ys = [self.o[1], self.ex[1], self.ey[1], self.ex[1] + self.ey[1] - self.o[1]]
        return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


_SQUARE = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier


class _RegionROI(pg.ROI):
    """Scan region box: Shift or Ctrl while resizing keeps it square (instead
    of pyqtgraph's Ctrl = snap to whole units)."""

    def movePoint(self, handle, pos, modifiers=None, finish=True, coords="parent"):
        mods = modifiers if modifiers is not None else Qt.KeyboardModifier.NoModifier
        square = bool(mods & _SQUARE)
        if square:
            mods = Qt.KeyboardModifier.NoModifier
        super().movePoint(handle, pos, mods, finish=finish and not square, coords=coords)
        h = self.handles[self.indexOfHandle(handle)]
        if square and h["type"] == "s":
            c = h["center"]
            size, p = self.size(), self.pos()
            ax, ay = p.x() + c[0] * size.x(), p.y() + c[1] * size.y()   # fixed corner
            m = max(abs(size.x()), abs(size.y()))
            w, hh = math.copysign(m, size.x()), math.copysign(m, size.y())
            self.setSize((w, hh), update=False, finish=False)
            self.setPos((ax - c[0] * w, ay - c[1] * hh), update=True, finish=finish)


class _DrawViewBox(pg.ViewBox):
    """Left-drag on empty space draws (handled by the owner); other buttons
    keep pyqtgraph's pan (middle) and zoom (right)."""

    def __init__(self, owner: "ChannelImage"):
        super().__init__()
        self.owner = owner

    def mouseDragEvent(self, ev, axis=None):
        if ev.button() == Qt.MouseButton.LeftButton and axis is None and self.owner.drawing:
            ev.accept()
            self.owner.drag(self.mapSceneToView(ev.buttonDownScenePos()),
                            self.mapSceneToView(ev.scenePos()), ev.modifiers(),
                            ev.isFinish())
        else:
            super().mouseDragEvent(ev, axis)


class ChannelImage(QWidget):
    region_edited = pyqtSignal(float, float, float, float, float)   # cx, cy, w, h, angle (display)
    align_requested = pyqtSignal(float)                             # fast-axis angle (display, deg)
    move_requested = pyqtSignal(float, float)
    hovered = pyqtSignal(str)

    def __init__(self, name: str, dark: bool, parent=None):
        super().__init__(parent)
        self.name = name
        self.auto = True
        self._data: np.ndarray | None = None
        self._frame = Frame.rect(QRectF(0, 0, 1, 1))
        self._inv: QTransform | None = None
        self._units = ("", "")
        self._quiet = False
        self.drawing = True
        self._view = QTransform()          # display -> view (scan frame)
        self._view_inv = QTransform()
        self._view_angle = 0.0
        self._travel_rect = QRectF(0, 0, 1, 1)
        self._region: Frame | None = None
        self._marker: tuple[float, float] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.glw = pg.GraphicsLayoutWidget()
        lay.addWidget(self.glw)
        self.plot = self.glw.addPlot(viewBox=_DrawViewBox(self))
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

        self.travel = pg.QtWidgets.QGraphicsPolygonItem()
        self.travel.setZValue(-10)
        self.plot.addItem(self.travel)

        pen = pg.mkPen(theme.ACCENT, width=1.5, style=Qt.PenStyle.DashLine)
        self.roi = _RegionROI([0, 0], [1, 1], pen=pen,
                              hoverPen=pg.mkPen(theme.ACCENT_HOVER, width=2),
                              handlePen=pg.mkPen(theme.ACCENT), movable=True, rotatable=False)
        for corner, anchor in (((0, 0), (1, 1)), ((1, 1), (0, 0)), ((0, 1), (1, 0)), ((1, 0), (0, 1))):
            self.roi.addScaleHandle(corner, anchor)
        self.roi.setZValue(20)
        self._rubber = pg.QtWidgets.QGraphicsRectItem()
        self._rubber.setPen(pg.mkPen(theme.ACCENT_HOVER, width=1.5, style=Qt.PenStyle.DashLine))
        self._rubber.setZValue(25)
        self._rubber.setVisible(False)
        self.plot.addItem(self._rubber)
        self._align = pg.PlotDataItem(pen=pg.mkPen("#f5a524", width=2))
        self._align.setZValue(25)
        self.plot.addItem(self._align)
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

    def set_axes(self, fast_label: str, slow_label: str, travel: QRectF, units: tuple[str, str],
                 lock_aspect: bool, refit: bool = True) -> None:
        # Plain text labels: pyqtgraph's SI prefixing would turn "µm" into "kµm".
        self.plot.setLabel("bottom", fast_label)
        self.plot.setLabel("left", slow_label)
        self._units = units
        self.plot.setAspectLocked(lock_aspect)
        self._travel_rect = travel
        self._place_travel()
        span = max(travel.width(), travel.height())
        self.plot.setLimits(maxXRange=4 * span, maxYRange=4 * span,
                            minXRange=span * 1e-4, minYRange=span * 1e-4)
        if refit:
            self.fit_travel()

    def fit_travel(self) -> None:
        self.plot.setRange(self.travel.polygon().boundingRect(), padding=0.02)

    # -- scan frame view ----------------------------------------------------------
    def set_view(self, angle: float, pivot: QPointF) -> None:
        """Turn the view by ``-angle`` about ``pivot`` (display units), so a scan
        at ``angle`` shows upright."""
        self._view_angle = angle
        self._view = QTransform().translate(pivot.x(), pivot.y()).rotate(-angle) \
            .translate(-pivot.x(), -pivot.y())
        self._view_inv = self._view.inverted()[0]
        self._place_travel()
        if self._data is not None:
            self._place_image()
        if self._region is not None:
            self.set_region(self._region)
        if self._marker is not None:
            self.set_marker(*self._marker)

    def to_view(self, x: float, y: float) -> QPointF:
        return self._view.map(QPointF(x, y))

    def to_display(self, p: QPointF) -> QPointF:
        return self._view_inv.map(p)

    def view_frame(self, f: Frame) -> Frame:
        def m(pt):
            q = self._view.map(QPointF(*pt))
            return (q.x(), q.y())
        return Frame(m(f.o), m(f.ex), m(f.ey))

    def _place_travel(self) -> None:
        self.travel.setPolygon(self._view.map(QPolygonF(self._travel_rect)))

    def _place_image(self) -> None:
        d = self._data
        tr = self._frame.transform(d.shape[1], d.shape[0]) * self._view
        self.img.setTransform(tr)
        inv, ok = tr.inverted()
        self._inv = inv if ok else None

    # -- drawing --------------------------------------------------------------------
    def drag(self, p0: QPointF, p1: QPointF, mods, finish: bool) -> None:
        uf, us = self._units
        if mods & Qt.KeyboardModifier.AltModifier:
            self._rubber.setVisible(False)
            self._align.setData([p0.x(), p1.x()], [p0.y(), p1.y()])
            ang = math.degrees(math.atan2(p1.y() - p0.y(), p1.x() - p0.x()))
            ang = (ang + 90) % 180 - 90          # a feature has no direction
            self.hovered.emit(f"align fast axis to {ang + self._view_angle:+.2f}°")
            if finish:
                self._align.setData([], [])
                if math.hypot(p1.x() - p0.x(), p1.y() - p0.y()) > 1e-3 * self._span():
                    self.align_requested.emit(ang + self._view_angle)
            return
        self._align.setData([], [])
        dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
        if mods & _SQUARE:
            m = max(abs(dx), abs(dy))
            dx, dy = math.copysign(m, dx), math.copysign(m, dy)
        r = QRectF(p0, QPointF(p0.x() + dx, p0.y() + dy)).normalized()
        self._rubber.setRect(r)
        self._rubber.setVisible(not finish)
        self.hovered.emit(f"{r.width():.4g} {uf} × {r.height():.4g} {us}")
        if finish and min(r.width(), r.height()) > 2e-3 * self._span():
            c = self.to_display(r.center())
            self.region_edited.emit(c.x(), c.y(), r.width(), r.height(), self._view_angle)

    def _span(self) -> float:
        return max(self._travel_rect.width(), self._travel_rect.height(), 1e-12)

    # -- data --------------------------------------------------------------------
    def set_image(self, data: np.ndarray, frame: Frame) -> None:
        self._data = data
        self._frame = frame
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
        self._place_image()
        self._quiet = False

    def clear(self) -> None:
        self._data = None
        self._inv = None
        self.img.clear()

    def _user_levels(self) -> None:
        if not self._quiet:
            self.auto = False

    def autoscale(self) -> None:
        self.auto = True
        if self._data is not None:
            self.set_image(self._data, self._frame)

    # -- overlays ----------------------------------------------------------------
    def set_region(self, frame: Frame) -> None:
        self._region = frame
        f = self.view_frame(frame)
        self._quiet = True
        self.roi.setPos(f.o, finish=False)
        self.roi.setSize((f.width, f.height), finish=False)
        self.roi.setAngle(f.angle, finish=False)
        self._quiet = False

    def set_region_editable(self, editable: bool) -> None:
        self.roi.translatable = editable
        self.drawing = editable
        for h in self.roi.getHandles():
            h.setVisible(editable)

    def set_marker(self, fast: float | None, slow: float | None) -> None:
        if fast is None or slow is None:
            self._marker = None
            self.marker.setData([], [])
        else:
            self._marker = (fast, slow)
            q = self.to_view(fast, slow)
            self.marker.setData([q.x()], [q.y()])

    def _roi_done(self) -> None:
        if self._quiet:
            return
        p, s, a = self.roi.pos(), self.roi.size(), self.roi.angle()
        th = math.radians(a)
        c, sn = math.cos(th), math.sin(th)
        centre = self.to_display(QPointF(p.x() + c * s.x() / 2 - sn * s.y() / 2,
                                         p.y() + sn * s.x() / 2 + c * s.y() / 2))
        self.region_edited.emit(centre.x(), centre.y(), s.x(), s.y(), a + self._view_angle)

    def _mouse_moved(self, pos) -> None:
        if not self.plot.sceneBoundingRect().contains(pos):
            return
        vpt = self.plot.vb.mapSceneToView(pos)
        pt = self.to_display(vpt)
        uf, us = self._units
        text = f"{pt.x():9.4g} {uf}, {pt.y():9.4g} {us}"
        d = self._data
        if d is not None and self._inv is not None:
            q = self._inv.map(vpt)
            col, row = int(math.floor(q.x())), int(math.floor(q.y()))
            if 0 <= row < d.shape[0] and 0 <= col < d.shape[1] and np.isfinite(d[row, col]):
                text += f"   {self.name}: {d[row, col]:.5g}"
        self.hovered.emit(text)

    def _mouse_clicked(self, ev) -> None:
        if ev.double() and ev.button() == Qt.MouseButton.LeftButton:
            pt = self.to_display(self.plot.vb.mapSceneToView(ev.scenePos()))
            self.move_requested.emit(pt.x(), pt.y())
            ev.accept()


class ImageArea(QWidget):
    region_edited = pyqtSignal(float, float, float, float, float)
    align_requested = pyqtSignal(float)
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
        self.frame = Frame.rect(QRectF(0, 0, 1, 1))
        self._view_args = None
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
        self.btn_level = QToolButton()
        self.btn_level.setText("Level")
        self.btn_level.setCheckable(True)
        self.btn_level.setToolTip("Subtract the best-fit plane from the displayed image "
                                  "(display only; files keep raw data)")
        self.btn_level.toggled.connect(self._level_toggled)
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
        for w in (self.cmap, self.btn_auto, self.btn_level, self.btn_fit):
            bar.addWidget(w)
        bar.addStretch(1)
        hint = QLabel("drag: region · Shift/Ctrl: square · Alt-drag: align angle · "
                      "middle: pan · wheel: zoom")
        hint.setProperty("muted", True)
        bar.addWidget(hint)
        bar.addSpacing(12)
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
            v.region_edited.connect(self.region_edited)
            v.align_requested.connect(self.align_requested)
            v.move_requested.connect(self.move_requested)
            v.hovered.connect(self.hovered)
            self.grid.addWidget(v, i // cols, i % cols)
            self.views.append(v)
        if self._view_args is not None:
            for v in self.views:
                v.set_view(*self._view_args)
        for v in self.views[1:]:
            v.plot.setXLink(self.views[0].plot)
            v.plot.setYLink(self.views[0].plot)

    def set_axes(self, fast_label: str, slow_label: str, travel: QRectF, units: tuple[str, str],
                 lock_aspect: bool, refit: bool = True) -> None:
        for v in self.views:
            v.set_axes(fast_label, slow_label, travel, units, lock_aspect, refit)

    def set_view(self, angle: float, pivot: QPointF) -> None:
        self._view_args = (angle, pivot)
        for v in self.views:
            v.set_view(angle, pivot)

    def set_theme(self, dark: bool) -> None:
        self._dark = dark
        for v in self.views:
            v.set_theme(dark)

    def set_cmap_name(self, name: str) -> None:
        if name in COLORMAPS:
            self.cmap.setCurrentText(name)

    # -- data ------------------------------------------------------------------------
    def begin(self, stack: np.ndarray, frame: Frame, labels: list[str]) -> None:
        """Show a (possibly still empty) stack; rows fill in via :meth:`mark_dirty`."""
        self.stack = stack
        self.frame = frame
        self.stack_labels = labels
        self.slice = 0
        self._follow = True
        for v in self.views:
            v.auto = True
        self._set_stack_controls(stack.shape[1])
        self._dirty = True

    def set_frame(self, frame: Frame, labels: list[str] | None = None) -> None:
        """Re-place the current image (e.g. after a units change)."""
        self.frame = frame
        if labels is not None:
            self.stack_labels = labels
            self._update_slice_label()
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
        level = self.btn_level.isChecked()
        for i, v in enumerate(self.views):
            if i < self.stack.shape[0]:
                img = self.stack[i, self.slice]
                v.set_image(level_image(img) if level else img, self.frame)

    def _level_toggled(self, _on: bool) -> None:
        for v in self.views:
            v.auto = True
        self._dirty = True

    def autoscale(self) -> None:
        for v in self.views:
            v.autoscale()

    # -- overlays ------------------------------------------------------------------------
    def set_region(self, frame: Frame) -> None:
        for v in self.views:
            v.set_region(frame)

    def set_region_editable(self, editable: bool) -> None:
        for v in self.views:
            v.set_region_editable(editable)

    def set_marker(self, fast, slow) -> None:
        for v in self.views:
            v.set_marker(fast, slow)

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
        v = self.views[0]
        if to_image:
            v.plot.setRange(v.view_frame(self.frame).bounds(), padding=0.02)
        else:
            v.fit_travel()
        self._fit_image_next = not to_image

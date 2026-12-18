"""Engine → Qt. The engine thread never touches Qt; this drains its event queue
on the GUI thread at a fixed frame rate and re-emits typed signals, coalescing
bursts so a fast scan can't flood the event loop."""

from __future__ import annotations

import queue
from concurrent.futures import Future
from typing import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..core.engine import (
    Engine, ErrorEvent, InfoEvent, LineEvent, PositionEvent, ProfileEvent, ProgressEvent,
    SliceEvent, StateEvent, SweepEvent,
)

FRAME_MS = 30


class EngineBridge(QObject):
    state_changed = pyqtSignal(str)
    position_changed = pyqtSignal(dict)
    lines_ready = pyqtSignal(list)          # [LineEvent], batched per frame
    slice_event = pyqtSignal(object)        # SliceEvent
    progress = pyqtSignal(float)
    profile = pyqtSignal(object)            # latest ProfileEvent of the frame
    sweep = pyqtSignal(object)              # SweepEvent
    error = pyqtSignal(str)
    info = pyqtSignal(str)

    def __init__(self, engine: Engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._done: "queue.Queue[tuple[Future, Callable | None, Callable | None]]" = queue.Queue()
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._drain)
        self._timer.start()

    def watch(self, future: Future, ok: Callable | None = None, err: Callable | None = None) -> None:
        """Call ``ok(result)`` / ``err(message)`` on the GUI thread when done."""
        future.add_done_callback(lambda f: self._done.put((f, ok, err)))

    def stop(self) -> None:
        self._timer.stop()

    def _drain(self) -> None:
        lines: list[LineEvent] = []
        position = profile = progress = None
        q = self.engine.events
        for _ in range(5000):
            try:
                e = q.get_nowait()
            except queue.Empty:
                break
            if isinstance(e, LineEvent):
                lines.append(e)
            elif isinstance(e, PositionEvent):
                position = e
            elif isinstance(e, ProfileEvent):
                profile = e
            elif isinstance(e, ProgressEvent):
                progress = e
            else:
                # Order-sensitive events flush what was batched before them.
                if lines:
                    self.lines_ready.emit(lines)
                    lines = []
                if isinstance(e, StateEvent):
                    self.state_changed.emit(e.state)
                elif isinstance(e, SliceEvent):
                    self.slice_event.emit(e)
                elif isinstance(e, SweepEvent):
                    self.sweep.emit(e)
                elif isinstance(e, ErrorEvent):
                    self.error.emit(e.message)
                elif isinstance(e, InfoEvent):
                    self.info.emit(e.message)
        if lines:
            self.lines_ready.emit(lines)
        if position is not None:
            self.position_changed.emit(position.position)
        if profile is not None:
            self.profile.emit(profile)
        if progress is not None:
            self.progress.emit(progress.fraction)
        while True:
            try:
                fut, ok, err = self._done.get_nowait()
            except queue.Empty:
                break
            exc = fut.exception()
            if exc is None:
                if ok:
                    ok(fut.result())
            elif err:
                err(str(exc))

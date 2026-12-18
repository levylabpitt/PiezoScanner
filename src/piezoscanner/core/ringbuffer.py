"""Single-writer, many-reader ring buffer of multichannel samples.

The engine writes every acquired block (AI plus the delay-aligned commanded
AO) here; viewers read the latest window at their own frame rate. Readers
never block the writer for longer than one ``memcpy`` of their window.
"""

from __future__ import annotations

import threading

import numpy as np


class RingBuffer:
    def __init__(self, n_channels: int, capacity: int, dtype=np.float32):
        self.n_channels = n_channels
        self.capacity = int(capacity)
        self._buf = np.zeros((n_channels, self.capacity), dtype=dtype)
        self._lock = threading.Lock()
        self.written = 0  # total samples ever written (monotonic)

    def write(self, block: np.ndarray) -> None:
        n = block.shape[1]
        if n == 0:
            return
        with self._lock:
            if n >= self.capacity:
                self._buf[:] = block[:, -self.capacity:]
            else:
                start = self.written % self.capacity
                first = min(n, self.capacity - start)
                self._buf[:, start:start + first] = block[:, :first]
                if first < n:
                    self._buf[:, :n - first] = block[:, first:]
            self.written += n

    def latest(self, n: int) -> tuple[np.ndarray, int]:
        """Copy of the most recent ``n`` samples (fewer if not yet written),
        plus the absolute index one past the last sample."""
        with self._lock:
            end = self.written
            n = int(min(n, end, self.capacity))
            out = np.empty((self.n_channels, n), dtype=self._buf.dtype)
            if n:
                start = (end - n) % self.capacity
                first = min(n, self.capacity - start)
                out[:, :first] = self._buf[:, start:start + first]
                if first < n:
                    out[:, first:] = self._buf[:, :n - first]
            return out, end

    def since(self, index: int, max_n: int | None = None) -> tuple[np.ndarray, int]:
        """Samples written after absolute ``index`` (oldest dropped if overrun)."""
        with self._lock:
            end = self.written
        n = end - index
        if max_n is not None:
            n = min(n, max_n)
        return self.latest(max(n, 0)) if n > 0 else (np.empty((self.n_channels, 0)), end)

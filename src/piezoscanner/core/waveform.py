"""Sample-exact multi-axis output programs.

Every hardware operation (move, sweep, raster, repeated line, idle hold) is a
:class:`Program`: a list of segments on a shared sample clock, one value per
axis per sample. Segments are evaluated lazily, so a 3 GB raster costs a few
kilobytes until a chunk is requested -- the DAQ layer streams it out, and the
engine re-evaluates the same indices to log the exact commanded AO next to the
acquired AI.

Two segment shapes are enough for everything:

- ``AFFINE``: ``v = a + b*i`` (holds, scan ramps)
- ``SMOOTH``: quintic rest-to-rest move from ``v0`` to ``v1``. Monotonic, so it
  never overshoots the endpoints (bounds stay provable), with zero velocity and
  acceleration at both ends -- no step to ring the piezo.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

AFFINE = 0
SMOOTH = 1

# Peak velocity of the quintic smoothstep relative to the average velocity.
SMOOTH_PEAK = 1.875


@dataclass(frozen=True)
class Segment:
    n: int
    kinds: tuple[int, ...]           # per axis
    a: tuple[float, ...]             # AFFINE offset | SMOOTH start
    b: tuple[float, ...]             # AFFINE slope  | SMOOTH end


class Program:
    """Immutable, lazily evaluated program. ``periodic`` programs wrap (used for
    regenerated continuous output); finite ones clamp to their end values."""

    def __init__(self, axes: list[str], segments: list[Segment], periodic: bool = False):
        if not segments:
            raise ValueError("A program needs at least one segment")
        self.axes = list(axes)
        self.segments = segments
        self.periodic = periodic
        lengths = np.array([s.n for s in segments], dtype=np.int64)
        self.starts = np.concatenate([[0], np.cumsum(lengths)[:-1]])
        self.total = int(lengths.sum())
        self._kinds = np.array([s.kinds for s in segments], dtype=np.int8)
        self._a = np.array([s.a for s in segments], dtype=np.float64)
        self._b = np.array([s.b for s in segments], dtype=np.float64)

    @property
    def duration_samples(self) -> int:
        return self.total

    def chunk(self, start: int, n: int) -> np.ndarray:
        """Samples ``[start, start+n)``, shape ``(len(axes), n)``, float64."""
        idx = np.arange(start, start + n, dtype=np.int64)
        if self.periodic:
            idx %= self.total
        else:
            np.clip(idx, 0, self.total - 1, out=idx)
        out = np.empty((len(self.axes), n), dtype=np.float64)
        seg = np.searchsorted(self.starts, idx, side="right") - 1
        # Contiguous runs of one segment: the common case is 1-3 per chunk.
        breaks = np.flatnonzero(np.diff(seg)) + 1
        bounds = np.concatenate([[0], breaks, [n]])
        for lo, hi in zip(bounds[:-1], bounds[1:]):
            s = seg[lo]
            i = (idx[lo:hi] - self.starts[s]).astype(np.float64)
            ns = self.segments[s].n
            for ax in range(len(self.axes)):
                a, b = self._a[s, ax], self._b[s, ax]
                if self._kinds[s, ax] == AFFINE:
                    out[ax, lo:hi] = a + b * i
                else:
                    u = (i + 1.0) / ns
                    out[ax, lo:hi] = a + (b - a) * (u * u * u * (10.0 + u * (-15.0 + 6.0 * u)))
        return out

    def value_at(self, index: int) -> dict[str, float]:
        v = self.chunk(index, 1)[:, 0]
        return {a: float(x) for a, x in zip(self.axes, v)}

    def end_values(self) -> dict[str, float]:
        return self.value_at(self.total - 1)

    def bounds(self) -> dict[str, tuple[float, float]]:
        """Exact per-axis min/max over the whole program (no evaluation)."""
        n = np.array([s.n for s in self.segments], dtype=np.float64)[:, None]
        affine = self._kinds == AFFINE
        first = np.where(affine, self._a, self._a)
        last = np.where(affine, self._a + self._b * (n - 1), self._b)
        lo = np.minimum(first, last).min(axis=0)
        hi = np.maximum(first, last).max(axis=0)
        return {a: (float(lo[i]), float(hi[i])) for i, a in enumerate(self.axes)}


class ProgramBuilder:
    """Appends segments while tracking where every axis currently is, so each
    new segment starts exactly where the last one ended."""

    def __init__(self, axes: list[str], start: dict[str, float]):
        self.axes = list(axes)
        self.pos = {a: float(start.get(a, 0.0)) for a in self.axes}
        self.segments: list[Segment] = []
        self.length = 0

    def _append(self, n: int, spec: dict[str, tuple[int, float, float]]) -> int:
        start = self.length
        if n <= 0:
            return start
        kinds, a, b = [], [], []
        for ax in self.axes:
            k, va, vb = spec.get(ax, (AFFINE, self.pos[ax], 0.0))
            kinds.append(k)
            a.append(va)
            b.append(vb)
            self.pos[ax] = vb if k == SMOOTH else va + vb * (n - 1)
        self.segments.append(Segment(n, tuple(kinds), tuple(a), tuple(b)))
        self.length += n
        return start

    def hold(self, n: int) -> int:
        return self._append(n, {})

    def smooth_to(self, n: int, **targets: float) -> int:
        spec = {ax: (SMOOTH, self.pos[ax], float(v)) for ax, v in targets.items()
                if ax in self.pos}
        if not spec:
            return self.hold(n)
        return self._append(n, spec)

    def affine(self, n: int, axis: str, a: float, b: float) -> int:
        return self._append(n, {axis: (AFFINE, float(a), float(b))})

    def build(self, periodic: bool = False) -> Program:
        if not self.segments:
            self.hold(2)
        return Program(self.axes, self.segments, periodic=periodic)


def move_samples(distances: dict[str, float], max_slew: float, fs: float,
                 min_time: float = 0.005) -> int:
    """Length of a smooth move whose peak slew stays under ``max_slew``."""
    worst = max((abs(d) for d in distances.values()), default=0.0)
    t = max(SMOOTH_PEAK * worst / max_slew, min_time)
    return max(int(np.ceil(t * fs)), 2)

"""Scan geometry -> output programs. Pure numpy, no hardware.

Raster line layout (fast axis shown; the slow axis steps during the flyback)::

      flyback (quintic)   settle   overscan    active ramp (acquired)
    ┌───────────────────┬────────┬──────────┬─────────────────────────┐
    end ──╲___________ pre ──────  ╱───────────╱──────────────────── end

* The active ramp places sample ``i`` at ``lo + span*(i+0.5)/N``, so binning
  ``N`` samples into ``P`` equal pixels puts every pixel exactly on its centre
  and the image extent is exactly ``[lo, hi]``.
* Overscan continues the same slope before ``lo`` so the stage reaches steady
  state (constant lag) before data starts; it is clipped to the axis limits.
* Every move is a quintic rest-to-rest segment, slew-limited by ``max_slew``,
  so the whole trajectory provably stays inside each axis' safe window.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .waveform import Program, ProgramBuilder, move_samples

PLANES: dict[str, tuple[str, str]] = {"XY": ("x", "y"), "XZ": ("x", "z"), "YZ": ("y", "z")}


@dataclass(frozen=True)
class ScanSpec:
    fast: str = "x"
    slow: str = "y"
    fast_range: tuple[float, float] = (0.0, 10.0)   # V
    slow_range: tuple[float, float] = (0.0, 10.0)   # V
    n_fast: int = 128
    n_slow: int = 128
    line_time: float = 0.05        # s, active ramp only
    settle: float = 0.002          # s, hold at line start after the flyback
    overscan: float = 0.05         # fraction of the active ramp
    slow_down: bool = False        # slow axis hi -> lo
    lag: float = 0.0               # s, residual mechanical lag (stage behind command)
    stack_axis: str | None = None  # 3D: axis stepped between slices
    stack_values: tuple[float, ...] = field(default_factory=tuple)

    @property
    def is_stack(self) -> bool:
        return self.stack_axis is not None and len(self.stack_values) > 0

    @property
    def n_slices(self) -> int:
        return len(self.stack_values) if self.is_stack else 1

    def slow_values(self) -> np.ndarray:
        """Slow-axis value of each line, in acquisition order (pixel centres)."""
        lo, hi = self.slow_range
        v = lo + (hi - lo) * (np.arange(self.n_slow) + 0.5) / self.n_slow
        return v[::-1] if self.slow_down else v

    def row_of(self, line: int) -> int:
        return self.n_slow - 1 - line if self.slow_down else line

    def with_(self, **kw) -> "ScanSpec":
        return replace(self, **kw)


@dataclass
class Plan:
    """A program plus where its data lives: ``windows[k]`` is the AO sample index
    at which acquisition window ``k`` (``ramp_n`` samples) begins."""

    program: Program
    windows: np.ndarray
    ramp_n: int


def ramp_samples(duration: float, n_pixels: int, fs: float) -> int:
    """Active-ramp length: ``duration`` rounded up to a whole number of samples
    per pixel, so every pixel integrates exactly the same number of samples."""
    per = max(int(np.ceil(duration * fs / n_pixels - 1e-9)), 1)
    return per * n_pixels


def _check_bounds(program: Program, limits: dict[str, tuple[float, float]]) -> None:
    for ax, (lo, hi) in program.bounds().items():
        vmin, vmax = limits.get(ax, (-np.inf, np.inf))
        if lo < vmin - 1e-9 or hi > vmax + 1e-9:
            raise ValueError(
                f"{ax.upper()} trajectory spans {lo:.4f}…{hi:.4f} V, outside the safe "
                f"window {vmin:g}…{vmax:g} V")


def _ramp(lo: float, hi: float, ramp_n: int, overscan: float, vmin: float, vmax: float):
    """Slope, overscan samples and pre-start value for an active ramp lo→hi."""
    b = (hi - lo) / ramp_n
    m = int(round(max(overscan, 0.0) * ramp_n))
    if b > 0:
        m = min(m, int(np.floor((lo - vmin) / b + 0.5)))
    elif b < 0:
        m = min(m, int(np.floor((lo - vmax) / b + 0.5)))
    m = max(m, 0)
    pre = lo + b * (0.5 - m)
    end = lo + b * (ramp_n - 0.5)
    return b, m, pre, end


def validate_scan(spec: ScanSpec, fs: float, limits: dict[str, tuple[float, float]]) -> None:
    axes = {spec.fast, spec.slow} | ({spec.stack_axis} if spec.is_stack else set())
    if spec.fast == spec.slow:
        raise ValueError("Fast and slow axes must differ")
    for ax in axes:
        if ax not in limits:
            raise ValueError(f"Axis {ax.upper()} is not configured")
    if spec.n_fast < 2 or spec.n_slow < 1:
        raise ValueError("Need at least 2 pixels per line and 1 line")
    if spec.line_time * fs < spec.n_fast * (1 - 1e-9):
        raise ValueError(
            f"Line time {spec.line_time * 1e3:.2f} ms gives {int(spec.line_time * fs)} samples at "
            f"{fs:g} S/s, fewer than {spec.n_fast} pixels. Lengthen the line "
            f"(≥ {spec.n_fast / fs * 1e3:.2f} ms) or raise the sample rate.")
    for ax, rng in ((spec.fast, spec.fast_range), (spec.slow, spec.slow_range)):
        lo, hi = limits[ax]
        if not (lo - 1e-9 <= min(rng) and max(rng) <= hi + 1e-9):
            raise ValueError(f"{ax.upper()} range {rng[0]:g}…{rng[1]:g} V is outside {lo:g}…{hi:g} V")
        if rng[1] <= rng[0]:
            raise ValueError(f"{ax.upper()} range must be increasing")
    if spec.is_stack:
        lo, hi = limits[spec.stack_axis]
        if min(spec.stack_values) < lo - 1e-9 or max(spec.stack_values) > hi + 1e-9:
            raise ValueError(f"{spec.stack_axis.upper()} stack is outside {lo:g}…{hi:g} V")


def build_raster(
    spec: ScanSpec,
    start: dict[str, float],
    *,
    fs: float,
    max_slew: float,
    limits: dict[str, tuple[float, float]],
    post_samples: int,
    stack_value: float | None = None,
    z_settle: float = 0.0,
) -> Plan:
    """One 2D raster (one slice of a stack) as a single program, starting from
    the current held position ``start``."""
    validate_scan(spec, fs, limits)
    fast, slow = spec.fast, spec.slow
    lo, hi = spec.fast_range
    ramp_n = ramp_samples(spec.line_time, spec.n_fast, fs)
    b, m, pre, end = _ramp(lo, hi, ramp_n, spec.overscan, *limits[fast])
    ys = spec.slow_values()
    slow_step = abs(ys[1] - ys[0]) if len(ys) > 1 else 0.0

    builder = ProgramBuilder(list(start), start)
    first = {fast: pre, slow: float(ys[0])}
    if stack_value is not None and spec.stack_axis:
        first[spec.stack_axis] = float(stack_value)
    lead_n = move_samples({a: v - builder.pos[a] for a, v in first.items()}, max_slew, fs)
    builder.smooth_to(lead_n, **first)
    if stack_value is not None:
        builder.hold(int(round(z_settle * fs)))
    settle_n = int(round(max(spec.settle, 0.0) * fs))
    fly_n = move_samples({fast: end - pre, slow: slow_step}, max_slew, fs, min_time=0.002)

    windows = np.empty(len(ys), dtype=np.int64)
    for k, y in enumerate(ys):
        if k:
            builder.smooth_to(fly_n, **{fast: pre, slow: float(y)})
        builder.hold(settle_n)
        windows[k] = builder.affine(m + ramp_n, fast, pre, b) + m
    builder.smooth_to(fly_n, **{fast: pre})
    builder.hold(max(post_samples - fly_n, 0) + 2)
    program = builder.build()
    _check_bounds(program, limits)
    return Plan(program, windows, ramp_n)


@dataclass(frozen=True)
class SweepSpec:
    axis: str = "z"
    v_from: float = 0.0
    v_to: float = 10.0
    n_points: int = 400
    duration: float = 2.0
    settle: float = 0.02

    def axis_values(self) -> np.ndarray:
        return self.v_from + (self.v_to - self.v_from) * (np.arange(self.n_points) + 0.5) / self.n_points


def build_sweep(
    spec: SweepSpec,
    start: dict[str, float],
    *,
    fs: float,
    max_slew: float,
    limits: dict[str, tuple[float, float]],
    post_samples: int,
) -> Plan:
    if spec.axis not in limits:
        raise ValueError(f"Axis {spec.axis.upper()} is not configured")
    lo, hi = limits[spec.axis]
    for v in (spec.v_from, spec.v_to):
        if not lo - 1e-9 <= v <= hi + 1e-9:
            raise ValueError(f"Sweep {v:g} V is outside {lo:g}…{hi:g} V")
    ramp_n = ramp_samples(spec.duration, max(spec.n_points, 1), fs)
    if spec.duration * fs < spec.n_points or spec.n_points < 2:
        raise ValueError("Sweep too short for the requested number of points")
    b = (spec.v_to - spec.v_from) / ramp_n
    pre = spec.v_from + 0.5 * b
    builder = ProgramBuilder(list(start), start)
    builder.smooth_to(move_samples({spec.axis: pre - builder.pos[spec.axis]}, max_slew, fs),
                      **{spec.axis: pre})
    builder.hold(int(round(spec.settle * fs)))
    w = builder.affine(ramp_n, spec.axis, pre, b)
    builder.hold(post_samples + 2)
    program = builder.build()
    _check_bounds(program, limits)
    return Plan(program, np.array([w]), ramp_n)


def build_line(
    spec: ScanSpec,
    start: dict[str, float],
    *,
    fs: float,
    max_slew: float,
    limits: dict[str, tuple[float, float]],
) -> tuple[Program, Plan]:
    """Endlessly repeated fast-axis line at the current slow position.

    Returns ``(lead_in, periodic)``: a finite move to the line's pre-start,
    then a periodic program (regenerated by the hardware, so it can run
    forever with no software in the loop) whose window repeats every period.
    """
    fast = spec.fast
    if fast not in limits:
        raise ValueError(f"Axis {fast.upper()} is not configured")
    lo, hi = spec.fast_range
    vmin, vmax = limits[fast]
    if not (vmin - 1e-9 <= lo < hi <= vmax + 1e-9):
        raise ValueError(f"{fast.upper()} range is outside {vmin:g}…{vmax:g} V")
    if spec.line_time * fs < spec.n_fast * (1 - 1e-9):
        raise ValueError("Line time too short for the requested pixels")
    ramp_n = ramp_samples(spec.line_time, spec.n_fast, fs)
    b, m, pre, end = _ramp(lo, hi, ramp_n, spec.overscan, vmin, vmax)

    lead = ProgramBuilder(list(start), start)
    lead.smooth_to(move_samples({fast: pre - lead.pos[fast]}, max_slew, fs), **{fast: pre})
    lead.hold(int(round(max(spec.settle, 0.002) * fs)))
    lead_prog = lead.build()

    body = ProgramBuilder(list(start), {**start, fast: pre})
    body.affine(m + ramp_n, fast, pre, b)
    body.smooth_to(move_samples({fast: end - pre}, max_slew, fs, min_time=0.002), **{fast: pre})
    body.hold(int(round(max(spec.settle, 0.0) * fs)))
    periodic = body.build(periodic=True)
    _check_bounds(lead_prog, limits)
    _check_bounds(periodic, limits)
    return lead_prog, Plan(periodic, np.array([m]), ramp_n)


def build_move(
    targets: dict[str, float],
    start: dict[str, float],
    *,
    fs: float,
    max_slew: float,
    limits: dict[str, tuple[float, float]],
) -> Program:
    builder = ProgramBuilder(list(start), start)
    clipped = {}
    for ax, v in targets.items():
        if ax in limits:
            lo, hi = limits[ax]
            clipped[ax] = min(max(float(v), lo), hi)
    builder.smooth_to(move_samples({a: v - builder.pos[a] for a, v in clipped.items()},
                                   max_slew, fs), **clipped)
    builder.hold(int(0.005 * fs))
    program = builder.build()
    _check_bounds(program, limits)
    return program


def build_hold(position: dict[str, float], n: int) -> Program:
    builder = ProgramBuilder(list(position), position)
    builder.hold(n)
    return builder.build(periodic=True)


def raster_seconds(spec: ScanSpec, start: dict[str, float], *, fs: float, max_slew: float,
                   limits: dict[str, tuple[float, float]], z_settle: float,
                   run_overhead: float = 0.15) -> float:
    """Estimated wall time for the whole scan (all slices)."""
    try:
        if spec.is_stack:
            total = 0.0
            pos = dict(start)
            for z in spec.stack_values:
                plan = build_raster(spec, pos, fs=fs, max_slew=max_slew, limits=limits,
                                    post_samples=int(0.01 * fs), stack_value=z, z_settle=z_settle)
                total += plan.program.total / fs + run_overhead
                pos = plan.program.end_values()
            return total
        plan = build_raster(spec, start, fs=fs, max_slew=max_slew, limits=limits,
                            post_samples=int(0.01 * fs))
        return plan.program.total / fs + run_overhead
    except ValueError:
        return float("nan")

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

Rotation and tilt following are an affine map applied to the finished program
(:func:`~piezoscanner.core.waveform.map_program`): the raster is laid out in a
*virtual* frame (``u`` fast, ``v`` slow, unrotated, flat) and mapped to the
real axes. The map's inverse is applied to the start position so the mapped
program begins exactly where the stage is.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace

import numpy as np

from .waveform import Program, ProgramBuilder, map_program, move_samples

PLANES: dict[str, tuple[str, str]] = {"XY": ("x", "y"), "XZ": ("x", "z"), "YZ": ("y", "z")}
# raster: acquire on the trace only, quintic flyback (robust; lag only shifts the image)
# meander: acquire on trace and retrace (about 2x faster; needs the lag tuned or
#          alternate lines shear apart)
# step: move, settle, dwell at every pixel (slow; no motion blur, no lag)
SCAN_MODES: tuple[str, ...] = ("raster", "meander", "step")
WAVE_SHAPES: tuple[str, ...] = ("Sine", "Triangle", "Square")


@dataclass(frozen=True)
class ScanSpec:
    fast: str = "x"
    slow: str = "y"
    fast_range: tuple[float, float] = (0.0, 10.0)   # V, unrotated box along the fast axis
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
    angle: float = 0.0             # deg, CCW rotation of the scan box (physical frame)
    scales: tuple[float, float] = (1.0, 1.0)   # unit/V of fast & slow (for physical rotation)
    tilt: tuple[float, float] | None = None    # dZ/dX, dZ/dY (V/V): Z follows a plane
    flyback_slew: float = 0.0      # V/s; 0 = use the configured max slew
    mode: str = "raster"           # see SCAN_MODES; step: line_time = n_fast x dwell,
                                   # settle = per-pixel settle

    @property
    def is_stack(self) -> bool:
        return self.stack_axis is not None and len(self.stack_values) > 0

    @property
    def n_slices(self) -> int:
        return len(self.stack_values) if self.is_stack else 1

    @property
    def center(self) -> tuple[float, float]:
        return (sum(self.fast_range) / 2, sum(self.slow_range) / 2)

    @property
    def rotated(self) -> bool:
        return abs(self.angle) > 1e-9

    def slow_values(self) -> np.ndarray:
        """Slow-axis value of each line, in acquisition order (pixel centres)."""
        lo, hi = self.slow_range
        v = lo + (hi - lo) * (np.arange(self.n_slow) + 0.5) / self.n_slow
        return v[::-1] if self.slow_down else v

    def row_of(self, line: int) -> int:
        return self.n_slow - 1 - line if self.slow_down else line

    def with_(self, **kw) -> "ScanSpec":
        return replace(self, **kw)

    @classmethod
    def from_dict(cls, d: dict) -> "ScanSpec":
        """Tolerant of fields added or removed between versions."""
        names = {f.name for f in fields(cls)}
        kw = {}
        for k, v in d.items():
            if k in names:
                kw[k] = tuple(v) if isinstance(v, list) else v
        return cls(**kw)


@dataclass
class Plan:
    """A program plus where its data lives: ``windows[k]`` is the AO sample index
    at which acquisition window ``k`` (``ramp_n`` samples) begins.

    ``stride``/``dwell`` (step mode): pixel ``i`` is samples ``[i*stride,
    i*stride + dwell)`` of the window instead of an equal share of it.
    ``flip[k]``: window ``k`` runs high→low (meander retrace)."""

    program: Program
    windows: np.ndarray
    ramp_n: int
    stride: int = 0
    dwell: int = 0
    flip: np.ndarray | None = None


# -- geometry helpers ----------------------------------------------------------------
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
    if b > 0 and np.isfinite(vmin):
        m = min(m, int(np.floor((lo - vmin) / b + 0.5)))
    elif b < 0 and np.isfinite(vmax):
        m = min(m, int(np.floor((lo - vmax) / b + 0.5)))
    m = max(m, 0)
    pre = lo + b * (0.5 - m)
    end = lo + b * (ramp_n - 0.5)
    return b, m, pre, end


def scan_map(spec: ScanSpec, axes: list[str]) -> tuple[np.ndarray, np.ndarray] | None:
    """Affine map virtual → real over ``axes``, or None for the identity."""
    idx = {a: i for i, a in enumerate(axes)}
    tilt = spec.tilt is not None and {"x", "y", "z"} <= set(idx) and \
        {spec.fast, spec.slow} == {"x", "y"}
    if not spec.rotated and not tilt:
        return None
    n = len(axes)
    m = np.eye(n)
    t = np.zeros(n)
    cf, cs = spec.center
    if spec.rotated:
        th = np.deg2rad(spec.angle)
        c, s = np.cos(th), np.sin(th)
        kf, ks = spec.scales
        i, j = idx[spec.fast], idx[spec.slow]
        r = np.array([[c, -s * ks / kf], [s * kf / ks, c]])
        m[np.ix_([i, j], [i, j])] = r
        t[[i, j]] = np.array([cf, cs]) - r @ np.array([cf, cs])
    if tilt:
        a, b = spec.tilt
        xi, yi, zi = idx["x"], idx["y"], idx["z"]
        cx, cy = (cf, cs) if spec.fast == "x" else (cs, cf)
        row = m[zi] + a * m[xi] + b * m[yi]
        tz = t[zi] + a * (t[xi] - cx) + b * (t[yi] - cy)
        m[zi], t[zi] = row, tz
    return m, t


def _to_virtual(mapping, axes: list[str], start: dict[str, float]) -> dict[str, float]:
    if mapping is None:
        return dict(start)
    m, t = mapping
    vec = np.array([start[a] for a in axes]) - t
    return {a: float(v) for a, v in zip(axes, np.linalg.solve(m, vec))}


def _real_moves(mapping, axes: list[str], delta: dict[str, float]) -> dict[str, float]:
    """Real per-axis displacement caused by a virtual displacement ``delta``."""
    if mapping is None:
        return dict(delta)
    m, _ = mapping
    vec = np.array([delta.get(a, 0.0) for a in axes])
    return {a: float(v) for a, v in zip(axes, m @ vec)}


def _finish(program: Program, mapping) -> Program:
    return program if mapping is None else map_program(program, *mapping)


def validate_scan(spec: ScanSpec, fs: float, limits: dict[str, tuple[float, float]]) -> None:
    axes = {spec.fast, spec.slow} | ({spec.stack_axis} if spec.is_stack else set())
    if spec.fast == spec.slow:
        raise ValueError("Fast and slow axes must differ")
    for ax in axes:
        if ax not in limits:
            raise ValueError(f"Axis {ax.upper()} is not configured")
    if spec.n_fast < 2 or spec.n_slow < 1:
        raise ValueError("Need at least 2 pixels per line and 1 line")
    if spec.mode not in SCAN_MODES:
        raise ValueError(f"Unknown scan mode {spec.mode!r}")
    if spec.line_time * fs < spec.n_fast * (1 - 1e-9):
        raise ValueError(
            f"Line time {spec.line_time * 1e3:.2f} ms gives {int(spec.line_time * fs)} samples at "
            f"{fs:g} S/s, fewer than {spec.n_fast} pixels. Lengthen the line "
            f"(≥ {spec.n_fast / fs * 1e3:.2f} ms) or raise the sample rate.")
    for ax, rng in ((spec.fast, spec.fast_range), (spec.slow, spec.slow_range)):
        if rng[1] <= rng[0]:
            raise ValueError(f"{ax.upper()} range must be increasing")
        if spec.rotated:
            continue   # corners are checked on the mapped program
        lo, hi = limits[ax]
        if not (lo - 1e-9 <= min(rng) and max(rng) <= hi + 1e-9):
            raise ValueError(f"{ax.upper()} range {rng[0]:g}…{rng[1]:g} V is outside {lo:g}…{hi:g} V")
    if spec.is_stack:
        lo, hi = limits[spec.stack_axis]
        if min(spec.stack_values) < lo - 1e-9 or max(spec.stack_values) > hi + 1e-9:
            raise ValueError(f"{spec.stack_axis.upper()} stack is outside {lo:g}…{hi:g} V")


# -- raster ------------------------------------------------------------------------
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
    try:
        return _raster(spec, start, fs, max_slew, limits, post_samples, stack_value, z_settle)
    except ValueError:
        if spec.rotated and spec.overscan > 0:
            # Overscan of a rotated box can poke out of the travel: drop it.
            return _raster(spec.with_(overscan=0.0), start, fs, max_slew, limits, post_samples,
                           stack_value, z_settle)
        raise


def _raster(spec, start, fs, max_slew, limits, post_samples, stack_value, z_settle) -> Plan:
    fast, slow = spec.fast, spec.slow
    axes = list(start)
    mapping = scan_map(spec, axes)
    vstart = _to_virtual(mapping, axes, start)
    lo, hi = spec.fast_range
    ys = spec.slow_values()
    slow_step = abs(ys[1] - ys[0]) if len(ys) > 1 else 0.0
    fly_slew = spec.flyback_slew if spec.flyback_slew > 0 else max_slew
    settle_n = int(round(max(spec.settle, 0.0) * fs))
    clip = (-np.inf, np.inf) if spec.rotated else limits[fast]
    ctx = dict(fast=fast, slow=slow, axes=axes, mapping=mapping, lo=lo, hi=hi, ys=ys,
               slow_step=slow_step, fly_slew=fly_slew, settle_n=settle_n, clip=clip, fs=fs,
               max_slew=max_slew)

    builder = ProgramBuilder(axes, vstart)
    if spec.mode == "step":
        x0 = lo + (hi - lo) * 0.5 / spec.n_fast
    elif spec.mode == "meander":
        x0 = _meander_geometry(spec, ctx)["pre_f"]
    else:
        x0 = _ramp(lo, hi, ramp_samples(spec.line_time, spec.n_fast, fs), spec.overscan, *clip)[2]
    first = {fast: x0, slow: float(ys[0])}
    if stack_value is not None and spec.stack_axis:
        first[spec.stack_axis] = float(stack_value)
    elif mapping is not None and spec.tilt is not None and "z" in start:
        first["z"] = float(start["z"])   # Z at the scan centre = where Z is now
    lead_n = move_samples(_real_moves(mapping, axes, {a: v - builder.pos[a] for a, v in first.items()}),
                          max_slew, fs)
    builder.smooth_to(lead_n, **first)
    if stack_value is not None:
        builder.hold(int(round(z_settle * fs)))

    body = {"raster": _lines_raster, "meander": _lines_meander, "step": _lines_step}[spec.mode]
    plan_kw = body(spec, builder, ctx)
    builder.hold(post_samples + 2)
    program = _finish(builder.build(), mapping)
    _check_bounds(program, limits)
    return Plan(program, **plan_kw)


def _lines_raster(spec, builder, c) -> dict:
    fast, slow = c["fast"], c["slow"]
    ramp_n = ramp_samples(spec.line_time, spec.n_fast, c["fs"])
    b, m, pre, end = _ramp(c["lo"], c["hi"], ramp_n, spec.overscan, *c["clip"])
    fly_n = move_samples(_real_moves(c["mapping"], c["axes"], {fast: end - pre, slow: c["slow_step"]}),
                         c["fly_slew"], c["fs"], min_time=0.002)
    windows = np.empty(len(c["ys"]), dtype=np.int64)
    for k, y in enumerate(c["ys"]):
        if k:
            builder.smooth_to(fly_n, **{fast: pre, slow: float(y)})
        builder.hold(c["settle_n"])
        windows[k] = builder.affine(m + ramp_n, fast, pre, b) + m
    builder.smooth_to(fly_n, **{fast: pre})
    return dict(windows=windows, ramp_n=ramp_n)


def _meander_geometry(spec, c) -> dict:
    ramp_n = ramp_samples(spec.line_time, spec.n_fast, c["fs"])
    lo, hi = c["lo"], c["hi"]
    b, m1, _, _ = _ramp(lo, hi, ramp_n, spec.overscan, *c["clip"])
    _, m2, _, _ = _ramp(hi, lo, ramp_n, spec.overscan, *c["clip"])
    m = min(m1, m2)
    return dict(ramp_n=ramp_n, b=b, m=m, pre_f=lo + b * (0.5 - m), pre_r=hi - b * (0.5 - m))


def _lines_meander(spec, builder, c) -> dict:
    """Trace lo→hi, step the slow axis, retrace hi→lo, ... Each ramp carries
    the overscan at both ends, so it finishes exactly where the next starts."""
    fast, slow = c["fast"], c["slow"]
    g = _meander_geometry(spec, c)
    ramp_n, b, m = g["ramp_n"], g["b"], g["m"]
    turn_n = move_samples(_real_moves(c["mapping"], c["axes"], {slow: c["slow_step"]}),
                          c["fly_slew"], c["fs"], min_time=0.001)
    n = len(c["ys"])
    windows = np.empty(n, dtype=np.int64)
    flip = np.zeros(n, dtype=bool)
    for k, y in enumerate(c["ys"]):
        rev = bool(k % 2)
        if k:
            builder.smooth_to(turn_n, **{slow: float(y)})
        builder.hold(c["settle_n"])
        start = g["pre_r"] if rev else g["pre_f"]
        windows[k] = builder.affine(2 * m + ramp_n, fast, start, -b if rev else b) + m
        flip[k] = rev
    return dict(windows=windows, ramp_n=ramp_n, flip=flip)


def _lines_step(spec, builder, c) -> dict:
    """Point by point: every pixel is approached from below (same direction,
    so piezo hysteresis can't shear the image), settled, then integrated."""
    fast, slow, fs = c["fast"], c["slow"], c["fs"]
    n = spec.n_fast
    lo, hi = c["lo"], c["hi"]
    xs = lo + (hi - lo) * (np.arange(n) + 0.5) / n
    dwell = max(int(round(spec.line_time * fs / n)), 1)
    step_n = move_samples(_real_moves(c["mapping"], c["axes"], {fast: (hi - lo) / n}),
                          c["max_slew"], fs, min_time=0.0003)
    fly_n = move_samples(_real_moves(c["mapping"], c["axes"], {fast: hi - lo, slow: c["slow_step"]}),
                         c["fly_slew"], fs, min_time=0.002)
    settle = c["settle_n"]
    windows = np.empty(len(c["ys"]), dtype=np.int64)
    for k, y in enumerate(c["ys"]):
        if k:
            builder.smooth_to(fly_n, **{fast: float(xs[0]), slow: float(y)})
        windows[k] = builder.hold(settle + dwell) + settle
        for x in xs[1:]:
            builder.smooth_to(step_n, **{fast: float(x)})
            builder.hold(settle + dwell)
    stride = step_n + settle + dwell
    return dict(windows=windows, ramp_n=(n - 1) * stride + dwell, stride=stride, dwell=dwell)


# -- 1D sweep ------------------------------------------------------------------------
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
    if spec.duration * fs < spec.n_points or spec.n_points < 2:
        raise ValueError("Sweep too short for the requested number of points")
    ramp_n = ramp_samples(spec.duration, spec.n_points, fs)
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


# -- repeated line -------------------------------------------------------------------------
def build_line(
    spec: ScanSpec,
    start: dict[str, float],
    *,
    fs: float,
    max_slew: float,
    limits: dict[str, tuple[float, float]],
) -> tuple[Program, Plan]:
    """Endlessly repeated fast-axis line through the current position.

    Returns ``(lead_in, periodic)``: a finite move to the line's pre-start,
    then a periodic program (regenerated by the hardware, so it can run
    forever with no software in the loop) whose window repeats every period.
    Honors the scan's rotation and tilt.
    """
    fast = spec.fast
    if fast not in limits:
        raise ValueError(f"Axis {fast.upper()} is not configured")
    lo, hi = spec.fast_range
    if not lo < hi:
        raise ValueError("Line range must be increasing")
    if spec.line_time * fs < spec.n_fast * (1 - 1e-9):
        raise ValueError("Line time too short for the requested pixels")
    axes = list(start)
    mapping = scan_map(spec, axes)
    vstart = _to_virtual(mapping, axes, start)
    ramp_n = ramp_samples(spec.line_time, spec.n_fast, fs)
    clip = (-np.inf, np.inf) if spec.rotated else limits[fast]
    b, m, pre, end = _ramp(lo, hi, ramp_n, spec.overscan, *clip)
    fly_slew = spec.flyback_slew if spec.flyback_slew > 0 else max_slew

    lead = ProgramBuilder(axes, vstart)
    target = {fast: pre}
    if mapping is not None and spec.tilt is not None and "z" in start:
        target["z"] = float(start["z"])
    lead.smooth_to(move_samples(_real_moves(mapping, axes, {a: v - lead.pos[a] for a, v in target.items()}),
                                max_slew, fs), **target)
    lead.hold(int(round(max(spec.settle, 0.002) * fs)))
    lead_prog = _finish(lead.build(), mapping)

    body = ProgramBuilder(axes, dict(lead.pos))
    body.affine(m + ramp_n, fast, pre, b)
    body.smooth_to(move_samples(_real_moves(mapping, axes, {fast: end - pre}), fly_slew, fs,
                                min_time=0.002), **{fast: pre})
    body.hold(int(round(max(spec.settle, 0.0) * fs)))
    periodic = _finish(body.build(periodic=True), mapping)
    _check_bounds(lead_prog, limits)
    _check_bounds(periodic, limits)
    return lead_prog, Plan(periodic, np.array([m]), ramp_n)


# -- moves -------------------------------------------------------------------------------
def _clip_targets(targets: dict[str, float], limits) -> dict[str, float]:
    out = {}
    for ax, v in targets.items():
        if ax in limits:
            lo, hi = limits[ax]
            out[ax] = min(max(float(v), lo), hi)
    return out


def build_move(
    targets: dict[str, float],
    start: dict[str, float],
    *,
    fs: float,
    max_slew: float,
    limits: dict[str, tuple[float, float]],
    approach: dict[str, float] | None = None,
) -> Program:
    """Smooth move to ``targets``. ``approach`` (axis → signed backlash in V)
    first overshoots to ``target - backlash`` so the final motion always comes
    from the same side, cancelling piezo hysteresis."""
    builder = ProgramBuilder(list(start), start)
    clipped = _clip_targets(targets, limits)
    if approach:
        pre = _clip_targets({a: clipped[a] - d for a, d in approach.items() if a in clipped}, limits)
        if pre:
            builder.smooth_to(move_samples({a: v - builder.pos[a] for a, v in pre.items()},
                                           max_slew, fs), **pre)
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


# -- signal generator ------------------------------------------------------------------------
@dataclass(frozen=True)
class WaveSpec:
    axis: str = "x"
    shape: str = "Sine"
    amplitude: float = 0.5   # V, peak
    frequency: float = 10.0  # Hz


def build_wave(spec: WaveSpec, start: dict[str, float], *, fs: float, max_slew: float,
               limits: dict[str, tuple[float, float]]) -> tuple[Program, Program]:
    """``(lead_in, periodic)`` for a waveform centred on the axis' current value."""
    ax, amp, f = spec.axis, abs(spec.amplitude), spec.frequency
    if ax not in limits:
        raise ValueError(f"Axis {ax.upper()} is not configured")
    if f <= 0 or amp <= 0:
        raise ValueError("Amplitude and frequency must be positive")
    c = start[ax]
    lo, hi = limits[ax]
    if c - amp < lo - 1e-9 or c + amp > hi + 1e-9:
        raise ValueError(f"{c:.3f} ± {amp:.3f} V leaves the safe window {lo:g}…{hi:g} V; "
                         "move the axis or lower the amplitude")
    n = int(round(fs / f))
    if n < 16:
        raise ValueError(f"{f:g} Hz is too fast for {fs:g} S/s")
    peak = {"Sine": 2 * np.pi * f * amp, "Triangle": 4 * amp * f, "Square": 0.0}[spec.shape]
    if peak > max_slew * 1.0001:
        raise ValueError(f"Peak slew {peak:.0f} V/s exceeds the {max_slew:g} V/s limit; "
                         "lower amplitude or frequency")
    lead = ProgramBuilder(list(start), start)
    body = ProgramBuilder(list(start), start)
    if spec.shape == "Sine":
        lead.hold(2)
        body.sine(n, ax, amp)
    elif spec.shape == "Triangle":
        half = n // 2
        lead.smooth_to(move_samples({ax: amp}, max_slew, fs), **{ax: c - amp})
        body = ProgramBuilder(list(start), {**start, ax: c - amp})
        body.affine(half, ax, c - amp, 2 * amp / half)
        body.affine(n - half, ax, c + amp, -2 * amp / (n - half))
    else:
        tr = move_samples({ax: 2 * amp}, max_slew, fs, min_time=0.0005)
        if 2 * tr >= n:
            raise ValueError("Square edges (slew-limited) don't fit in the period; "
                             "lower amplitude or frequency")
        lead.smooth_to(move_samples({ax: amp}, max_slew, fs), **{ax: c - amp})
        body = ProgramBuilder(list(start), {**start, ax: c - amp})
        body.smooth_to(tr, **{ax: c + amp})
        body.hold(n // 2 - tr)
        body.smooth_to(tr, **{ax: c - amp})
        body.hold(n - n // 2 - tr)
    lead_p, body_p = lead.build(), body.build(periodic=True)
    _check_bounds(lead_p, limits)
    _check_bounds(body_p, limits)
    return lead_p, body_p


def raster_seconds(spec: ScanSpec, start: dict[str, float], *, fs: float, max_slew: float,
                   limits: dict[str, tuple[float, float]], z_settle: float,
                   run_overhead: float = 0.15) -> float:
    """Estimated wall time for the whole scan (all slices); NaN if invalid."""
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
    except (ValueError, np.linalg.LinAlgError):
        return float("nan")


def check_scan(spec: ScanSpec, start: dict[str, float], *, fs: float, max_slew: float,
               limits: dict[str, tuple[float, float]], z_settle: float) -> str | None:
    """None if the scan can run, else the reason it can't."""
    try:
        values = spec.stack_values if spec.is_stack else (None,)
        build_raster(spec, start, fs=fs, max_slew=max_slew, limits=limits,
                     post_samples=int(0.01 * fs), stack_value=values[0], z_settle=z_settle)
        if spec.is_stack and len(values) > 1:
            build_raster(spec, start, fs=fs, max_slew=max_slew, limits=limits,
                         post_samples=int(0.01 * fs), stack_value=values[-1], z_settle=z_settle)
        return None
    except (ValueError, np.linalg.LinAlgError) as exc:
        return str(exc)

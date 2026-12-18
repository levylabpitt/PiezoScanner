"""Signal analysis: feature location along a sweep, plane fits, leveling."""

from __future__ import annotations

import numpy as np

# Feature modes for Find surface / Optimize.
MODES: dict[str, str] = {
    "peak": "Peak",
    "dip": "Dip",
    "rise": "Max slope ↑",
    "fall": "Max slope ↓",
    "level": "Level crossing",
}


def smooth(signal: np.ndarray, width: int = 5) -> np.ndarray:
    s = np.asarray(signal, dtype=float)
    if s.size < 2 * width + 1:
        return s
    k = np.ones(width) / width
    return np.convolve(np.pad(s, width // 2, mode="edge"), k, mode="valid")


def _parabolic(x: np.ndarray, s: np.ndarray, i: int) -> float:
    if 0 < i < s.size - 1:
        a, b, c = s[i - 1], s[i], s[i + 1]
        denom = a - 2 * b + c
        frac = 0.5 * (a - c) / denom if denom != 0 else 0.0
        return float(x[i] + np.clip(frac, -1, 1) * (x[1] - x[0]))
    return float(x[i])


def locate(x: np.ndarray, signal: np.ndarray, mode: str = "peak",
           level: float | None = None) -> float | None:
    """Position of a feature in ``signal(x)``; ``x`` uniformly spaced.

    peak / dip: extremum (smoothed, sub-sample parabola).
    rise / fall: steepest positive / negative slope (edge of a surface).
    level: first crossing of ``level`` in the sweep direction (linear interp).
    Returns None if the feature isn't there (e.g. no crossing).
    """
    x = np.asarray(x, dtype=float)
    s = smooth(signal)
    if s.size < 3:
        return None
    if mode == "peak":
        return _parabolic(x, s, int(np.argmax(s)))
    if mode == "dip":
        return _parabolic(x, -s, int(np.argmin(s)))
    if mode in ("rise", "fall"):
        d = np.gradient(s, x)
        d = d if mode == "rise" else -d
        return _parabolic(x, d, int(np.argmax(d)))
    if mode == "level":
        if level is None:
            return None
        above = s >= level
        idx = np.flatnonzero(above[1:] != above[:-1])
        if idx.size == 0:
            return None
        i = int(idx[0])
        s0, s1 = s[i], s[i + 1]
        frac = (level - s0) / (s1 - s0) if s1 != s0 else 0.5
        return float(x[i] + frac * (x[i + 1] - x[i]))
    raise ValueError(f"Unknown mode {mode!r}")


def peak_of(axis_values: np.ndarray, signal: np.ndarray) -> float:
    return locate(axis_values, signal, "peak")


def value_at(x: np.ndarray, signal: np.ndarray, pos: float) -> float:
    return float(np.interp(pos, x, smooth(signal)))


def fit_plane(points: np.ndarray) -> tuple[float, float, float]:
    """Least-squares ``z = a*x + b*y + c`` through ``points`` (N×3, N ≥ 3)."""
    p = np.asarray(points, dtype=float)
    if p.shape[0] < 3:
        raise ValueError("Need at least 3 points")
    A = np.column_stack([p[:, 0], p[:, 1], np.ones(len(p))])
    if np.linalg.matrix_rank(A) < 3:
        raise ValueError("Points are collinear; pick points that span an area")
    (a, b, c), *_ = np.linalg.lstsq(A, p[:, 2], rcond=None)
    return float(a), float(b), float(c)


def level_image(img: np.ndarray) -> np.ndarray:
    """Subtract the best-fit plane over finite pixels (tilt removal)."""
    ny, nx = img.shape
    yy, xx = np.mgrid[0:ny, 0:nx]
    ok = np.isfinite(img)
    if ok.sum() < 3:
        return img
    A = np.column_stack([xx[ok], yy[ok], np.ones(ok.sum())])
    coef, *_ = np.linalg.lstsq(A, img[ok], rcond=None)
    return img - (coef[0] * xx + coef[1] * yy + coef[2])

"""Sample -> pixel reduction.

Each pixel is the mean of *every* sample acquired while the beam crossed it
(boxcar integration), not an interpolated pick. With N samples per pixel this
lowers white noise by sqrt(N) at zero cost in scan time -- e.g. 100 samples per
pixel is a 10x cleaner image than point sampling the same line.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np


@lru_cache(maxsize=64)
def _edges(n_samples: int, n_pixels: int) -> tuple[np.ndarray, np.ndarray]:
    edges = (np.arange(n_pixels + 1, dtype=np.int64) * n_samples) // n_pixels
    counts = np.diff(edges).astype(np.float64)
    return edges[:-1], counts


def bin_mean(samples: np.ndarray, n_pixels: int) -> np.ndarray:
    """Mean over equal-width bins along the last axis.

    ``samples``: ``(..., n_samples)`` with ``n_samples >= n_pixels``.
    Returns ``(..., n_pixels)``.
    """
    n = samples.shape[-1]
    if n < n_pixels:
        raise ValueError(f"{n} samples cannot fill {n_pixels} pixels")
    starts, counts = _edges(n, n_pixels)
    return np.add.reduceat(samples, starts, axis=-1) / counts

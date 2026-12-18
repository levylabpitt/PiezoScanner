"""HDF5 scan files: one self-describing file per scan or stack.

Layout::

    /images/<channel name>   float32 (n_slices, n_slow, n_fast), NaN = not acquired
    /stack_values            float64 (n_slices,)  -- V on the stack axis (3D only)
    attrs                    scan geometry, units, calibration, DAQ timing, config

Slices are flushed as they complete, so an aborted or crashed scan keeps every
finished slice. Rows are image rows (row 0 = low end of the slow axis).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
from dataclasses import asdict

import numpy as np

from .. import __version__
from .plans import ScanSpec


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip() or "channel"


class ScanFile:
    def __init__(self, path: str, spec: ScanSpec, channel_names: list[str], *,
                 calibration: dict[str, float], sample_rate: float, extra: dict | None = None):
        import h5py

        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path = path
        self._f = h5py.File(path, "w")
        self.names = [_safe(n) for n in channel_names]
        shape = (spec.n_slices, spec.n_slow, spec.n_fast)
        g = self._f.create_group("images")
        self._ds = [
            g.create_dataset(n, shape=shape, dtype="f4", fillvalue=np.nan,
                             chunks=(1, spec.n_slow, spec.n_fast), compression="gzip",
                             compression_opts=1)
            for n in self.names
        ]
        if spec.is_stack:
            self._f.create_dataset("stack_values", data=np.asarray(spec.stack_values, dtype=float))
        a = self._f.attrs
        a["format"] = "piezoscanner-v2"
        a["software_version"] = __version__
        a["created"] = _dt.datetime.now().isoformat(timespec="seconds")
        a["spec"] = json.dumps(asdict(spec))
        a["fast_axis"], a["slow_axis"] = spec.fast, spec.slow
        a["fast_range_v"], a["slow_range_v"] = spec.fast_range, spec.slow_range
        a["calibration_um_per_v"] = json.dumps(calibration)
        a["sample_rate"] = sample_rate
        a["channels"] = json.dumps(list(channel_names))
        a["completed"] = False
        for k, v in (extra or {}).items():
            a[k] = v if isinstance(v, (int, float, str)) else json.dumps(v)
        self._f.flush()

    def write_slice(self, index: int, images: np.ndarray) -> None:
        """``images``: (n_channels, n_slow, n_fast)."""
        for ds, img in zip(self._ds, images):
            ds[index] = img
        self._f.flush()

    def close(self, completed: bool) -> None:
        if self._f:
            self._f.attrs["completed"] = bool(completed)
            self._f.close()
            self._f = None


def load_scan(path: str) -> dict:
    import h5py

    with h5py.File(path, "r") as f:
        a = f.attrs
        names = json.loads(a["channels"])
        images = np.stack([f["images"][_safe(n)][...] for n in names])
        spec = ScanSpec(**{k: tuple(v) if isinstance(v, list) else v
                           for k, v in json.loads(a["spec"]).items()})
        return {
            "spec": spec,
            "names": names,
            "images": images,  # (n_channels, n_slices, n_slow, n_fast)
            "stack_values": f["stack_values"][...] if "stack_values" in f else None,
            "calibration": json.loads(a["calibration_um_per_v"]),
            "completed": bool(a["completed"]),
            "created": str(a["created"]),
        }


def export_tsv(path: str, image: np.ndarray, header: str = "") -> None:
    np.savetxt(path, image, delimiter="\t", fmt="%.7g", header=header)

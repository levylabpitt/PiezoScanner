"""Scan settings in volts (independent of display units and calibration), and
named presets stored next to the hardware config."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields

import numpy as np
import yaml

from .config import config_path
from .plans import PLANES, ScanSpec


@dataclass
class ScanSettings:
    plane: str = "XY"
    center: tuple[float, float] = (5.0, 5.0)    # V (fast, slow)
    size: tuple[float, float] = (2.5, 2.5)      # V along the (unrotated) fast / slow axes
    angle: float = 0.0                          # deg
    pixels: tuple[int, int] = (128, 128)
    line_time: float = 0.05                     # s
    settle: float = 0.002                       # s
    overscan: float = 0.05
    lag: float = 0.0                            # s
    slow_down: bool = False
    flyback_slew: float = 0.0                   # V/s, 0 = config max
    mode: str = "raster"                        # raster | meander | step
    follow_tilt: bool = False
    stack: bool = False
    z_range: tuple[float, float] = (4.0, 6.0)   # V
    z_steps: int = 11

    def to_dict(self) -> dict:
        d = asdict(self)
        return {k: list(v) if isinstance(v, tuple) else v for k, v in d.items()}

    @classmethod
    def from_dict(cls, d: dict) -> "ScanSettings":
        names = {f.name: f for f in fields(cls)}
        kw = {}
        for k, v in (d or {}).items():
            if k in names:
                kw[k] = tuple(v) if isinstance(v, list) else v
        s = cls(**kw)
        if s.plane not in PLANES:
            s.plane = "XY"
        s.pixels = (int(s.pixels[0]), int(s.pixels[1]))
        if s.mode not in ("raster", "meander", "step"):
            s.mode = "raster"
        return s

    @classmethod
    def from_spec(cls, spec: ScanSpec) -> "ScanSettings":
        plane = next((p for p, ax in PLANES.items() if ax == (spec.fast, spec.slow)), "XY")
        z = spec.stack_values
        return cls(
            plane=plane, center=spec.center,
            size=(spec.fast_range[1] - spec.fast_range[0], spec.slow_range[1] - spec.slow_range[0]),
            angle=spec.angle, pixels=(spec.n_fast, spec.n_slow), line_time=spec.line_time,
            settle=spec.settle, overscan=spec.overscan, lag=spec.lag, slow_down=spec.slow_down,
            flyback_slew=spec.flyback_slew, mode=spec.mode, follow_tilt=spec.tilt is not None,
            stack=spec.is_stack,
            z_range=(float(min(z)), float(max(z))) if z else (4.0, 6.0),
            z_steps=len(z) if z else 11,
        )

    def to_spec(self, *, scales: tuple[float, float], tilt: tuple[float, float] | None,
                has_z: bool) -> ScanSpec:
        fast, slow = PLANES[self.plane]
        (cf, cs), (wf, ws) = self.center, self.size
        stack = self.stack and self.plane == "XY" and has_z
        return ScanSpec(
            fast=fast, slow=slow,
            fast_range=(cf - wf / 2, cf + wf / 2), slow_range=(cs - ws / 2, cs + ws / 2),
            n_fast=self.pixels[0], n_slow=self.pixels[1], line_time=self.line_time,
            settle=self.settle, overscan=self.overscan, slow_down=self.slow_down, lag=self.lag,
            stack_axis="z" if stack else None,
            stack_values=tuple(np.linspace(*self.z_range, self.z_steps)) if stack else (),
            angle=self.angle if self.plane == "XY" else 0.0, scales=scales,
            tilt=tilt if (self.follow_tilt and self.plane == "XY" and has_z) else None,
            flyback_slew=self.flyback_slew, mode=self.mode,
        )


def presets_path() -> str:
    return os.path.join(os.path.dirname(config_path()), "presets.yaml")


class PresetStore:
    """Named :class:`ScanSettings` in ``presets.yaml``."""

    def __init__(self, path: str | None = None):
        self.path = path or presets_path()
        self._data: dict[str, dict] = {}
        self.reload()

    def reload(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = yaml.safe_load(fh) or {}
            self._data = {str(k): v for k, v in (raw.get("presets") or {}).items()}
        except FileNotFoundError:
            self._data = {}
        except Exception:  # noqa: BLE001 - a broken presets file must not block startup
            self._data = {}

    def names(self) -> list[str]:
        return sorted(self._data, key=str.lower)

    def get(self, name: str) -> ScanSettings:
        return ScanSettings.from_dict(self._data[name])

    def save(self, name: str, settings: ScanSettings) -> None:
        self._data[name] = settings.to_dict()
        self._write()

    def delete(self, name: str) -> None:
        self._data.pop(name, None)
        self._write()

    def _write(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("# PiezoScanner scan presets (all positions in volts).\n")
            yaml.safe_dump({"presets": self._data}, fh, sort_keys=True, allow_unicode=True)

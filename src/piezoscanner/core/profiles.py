"""Stage profiles: safe output window and the linear calibration of one axis.

``position = offset + scale * volts`` in ``unit`` (µm, nm, mm, ...). The
profile is the only place volts become physical units; everything below the
GUI works in volts.
"""

from __future__ import annotations

from dataclasses import dataclass

UNITS: tuple[str, ...] = ("nm", "µm", "mm", "deg", "mrad")


@dataclass(frozen=True)
class ScannerProfile:
    name: str
    vmin: float
    vmax: float
    scale: float = 1.0          # unit per volt
    unit: str = "µm"
    offset: float = 0.0         # position at 0 V
    calibrated: bool = True
    notes: str = ""

    @property
    def span_v(self) -> float:
        return self.vmax - self.vmin

    def clip_voltage(self, value: float) -> float:
        return min(max(value, self.vmin), self.vmax)

    def to_unit(self, volts: float) -> float:
        return self.offset + self.scale * volts

    def to_volts(self, position: float) -> float:
        return (position - self.offset) / self.scale


DEFAULT_PROFILES: dict[str, ScannerProfile] = {
    "PSJ": ScannerProfile(
        name="PSJ", vmin=0.0, vmax=10.0, scale=8.0, unit="µm", calibrated=True,
        notes="80 µm travel over 10 V (8 µm/V), calibrated.",
    ),
    "PI": ScannerProfile(
        name="PI", vmin=-2.0, vmax=12.0, scale=1.0, unit="µm", calibrated=False,
        notes="Placeholder calibration (1 µm/V), not yet measured.",
    ),
}

DEFAULT_PROFILE = "PSJ"

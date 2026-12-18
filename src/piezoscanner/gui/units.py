"""Display units: calibrated (each axis' profile unit) or raw volts, switched
globally so controls, overlays and plots can never disagree."""

from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal

from ..core.config import AXIS_LABELS, AppConfig
from ..core.profiles import ScannerProfile

_DECIMALS = {"nm": 1, "µm": 3, "mm": 5, "deg": 4, "mrad": 3, "V": 4}


class Units(QObject):
    changed = pyqtSignal()

    def __init__(self, config: AppConfig, calibrated: bool = True, parent=None):
        super().__init__(parent)
        self.config = config
        self.calibrated = calibrated

    def set_calibrated(self, on: bool) -> None:
        if on != self.calibrated:
            self.calibrated = on
            self.changed.emit()

    def profile(self, axis: str) -> ScannerProfile:
        return self.config.profile(axis)

    def unit(self, axis: str) -> str:
        return self.profile(axis).unit if self.calibrated else "V"

    def per_volt(self, axis: str) -> float:
        """Display units per volt (for spans and sizes)."""
        return self.profile(axis).scale if self.calibrated else 1.0

    def disp(self, axis: str, volts: float) -> float:
        return self.profile(axis).to_unit(volts) if self.calibrated else volts

    def volts(self, axis: str, value: float) -> float:
        return self.profile(axis).to_volts(value) if self.calibrated else value

    def span_volts(self, axis: str, value: float) -> float:
        return value / self.per_volt(axis)

    def decimals(self, axis: str) -> int:
        return _DECIMALS.get(self.unit(axis), 4)

    def label(self, axis: str) -> str:
        return f"{AXIS_LABELS.get(axis, axis.upper())} ({self.unit(axis)})"

    def fmt(self, axis: str, volts: float) -> str:
        return f"{self.disp(axis, volts):.{self.decimals(axis)}f} {self.unit(axis)}"

    def other(self, axis: str, volts: float) -> str:
        """The value in the *other* system (shown muted beside each control)."""
        if self.calibrated:
            return f"{volts:.4f} V"
        p = self.profile(axis)
        return f"{p.to_unit(volts):.{_DECIMALS.get(p.unit, 3)}f} {p.unit}"

    def travel(self, axis: str, limits: dict[str, tuple[float, float]]) -> tuple[float, float]:
        lo, hi = (self.disp(axis, v) for v in limits[axis])
        return (min(lo, hi), max(lo, hi))

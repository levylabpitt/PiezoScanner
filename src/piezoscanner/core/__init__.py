"""Hardware-facing core. GUI-free; importable and testable without Qt or a DAQ."""

from __future__ import annotations

from .config import AppConfig, load_config, save_config
from .engine import Engine
from .plans import PLANES, ScanSpec, SweepSpec
from .rig import Rig


def open_rig(config: AppConfig) -> tuple[Rig, str | None]:
    """Real hardware if possible, otherwise the simulator.

    Returns ``(rig, reason)``; ``reason`` explains a fallback to simulation.
    """
    from .simrig import SimRig

    if config.daq.simulate:
        return SimRig(config), None
    try:
        from .rig import DaqRig

        return DaqRig(config), None
    except Exception as exc:  # noqa: BLE001 - any failure → simulator, loudly
        return SimRig(config), str(exc)


__all__ = ["AppConfig", "Engine", "PLANES", "Rig", "ScanSpec", "SweepSpec",
           "load_config", "open_rig", "save_config"]

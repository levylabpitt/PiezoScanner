"""Hardware configuration, stored as a user-editable YAML file.

One target: NI DSA cards (two PXIe-4461 by default, 2 AO + 2 AI each) driven
directly through NI-DAQmx. Channels are referred to by their DAQmx physical
names (``PXI1Slot2/ao0``) so the file reads the same way NI MAX does.

Lives at ``%LOCALAPPDATA%/Levylab/PiezoScanner/config.yaml``; seeded with
defaults on first run.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import yaml

from .profiles import DEFAULT_PROFILES, ScannerProfile

AXES: tuple[str, ...] = ("x", "y", "z", "aux")
SCAN_AXES: tuple[str, ...] = ("x", "y", "z")
AXIS_LABELS = {"x": "X", "y": "Y", "z": "Z", "aux": "AUX"}

# Native DSA rates for the 4461 timebase; anything else gets coerced.
SAMPLE_RATES: tuple[float, ...] = (10_240.0, 25_600.0, 51_200.0, 102_400.0, 204_800.0)
# PXIe-4461 AI input ranges (±V). The driver picks the smallest range that
# covers the requested one, so these are the meaningful choices.
AI_RANGES: tuple[float, ...] = (0.316, 1.0, 3.16, 10.0, 31.6, 42.4)
# PXIe-4461 AO ranges (±V); DAQmx coerces to the nearest supported range.
AO_RANGES: tuple[float, ...] = (1.0, 10.0)

CONFIG_VERSION = 2


@dataclass
class AxisConfig:
    channel: str = ""        # DAQmx physical AO channel; "" = axis disabled
    profile: str = "PSJ"     # stage profile: safe range + calibration
    range: float = 10.0      # AO range ±V for this channel

    @property
    def enabled(self) -> bool:
        return bool(self.channel)


@dataclass
class InputConfig:
    channel: str             # DAQmx physical AI channel
    name: str
    enabled: bool = True
    range: float = 10.0      # ±V
    coupling: str = "DC"     # "DC" | "AC"


@dataclass
class DaqConfig:
    devices: list[str] = field(default_factory=lambda: ["PXI1Slot2", "PXI1Slot3"])
    sample_rate: float = 51_200.0
    sync: bool = True
    simulate: bool = False   # force the built-in simulator even if DAQmx is present


@dataclass
class MotionConfig:
    max_slew: float = 200.0  # V/s at the amplifier input, for every non-scan move
    z_settle: float = 0.05   # s, hold after each Z step of a stack


def _default_axes() -> dict[str, AxisConfig]:
    return {
        "x": AxisConfig("PXI1Slot2/ao0", "PSJ"),
        "y": AxisConfig("PXI1Slot2/ao1", "PSJ"),
        "z": AxisConfig("PXI1Slot3/ao0", "PSJ"),
        "aux": AxisConfig("", "PSJ"),
    }


def _default_inputs() -> list[InputConfig]:
    return [
        InputConfig("PXI1Slot2/ai0", "Reflection", True),
        InputConfig("PXI1Slot2/ai1", "AI 2", False),
        InputConfig("PXI1Slot3/ai0", "AI 3", False),
        InputConfig("PXI1Slot3/ai1", "AI 4", False),
    ]


@dataclass
class AppConfig:
    daq: DaqConfig = field(default_factory=DaqConfig)
    axes: dict[str, AxisConfig] = field(default_factory=_default_axes)
    inputs: list[InputConfig] = field(default_factory=_default_inputs)
    motion: MotionConfig = field(default_factory=MotionConfig)
    profiles: dict[str, ScannerProfile] = field(default_factory=lambda: dict(DEFAULT_PROFILES))

    # -- derived ----------------------------------------------------------
    @property
    def enabled_axes(self) -> list[str]:
        return [a for a in AXES if self.axes[a].enabled]

    @property
    def enabled_inputs(self) -> list[InputConfig]:
        return [i for i in self.inputs if i.enabled]

    def profile(self, axis: str) -> ScannerProfile:
        name = self.axes[axis].profile
        if name in self.profiles:
            return self.profiles[name]
        return next(iter(self.profiles.values()))

    def limits(self) -> dict[str, tuple[float, float]]:
        out = {}
        for a in self.enabled_axes:
            p = self.profile(a)
            r = self.axes[a].range
            out[a] = (max(p.vmin, -r), min(p.vmax, r))
        return out

    def validate(self) -> list[str]:
        """Human-readable problems; empty when the config is usable."""
        problems = []
        if not self.daq.devices:
            problems.append("No DAQ devices configured.")
        for a in ("x", "y"):
            if not self.axes[a].enabled:
                problems.append(f"Axis {a.upper()} has no output channel.")
        used = [self.axes[a].channel for a in self.enabled_axes]
        if len(used) != len(set(used)):
            problems.append("Two axes share one output channel.")
        if not self.enabled_inputs:
            problems.append("Enable at least one input channel.")
        chans = [i.channel for i in self.inputs]
        if len(chans) != len(set(chans)):
            problems.append("Two inputs share one physical channel.")
        for a in self.enabled_axes:
            if self.axes[a].profile not in self.profiles:
                problems.append(f"Axis {a.upper()} uses unknown profile '{self.axes[a].profile}'.")
        for a in self.enabled_axes:
            lo, hi = self.limits()[a] if self.axes[a].profile in self.profiles else (0, 1)
            if hi <= lo:
                problems.append(f"Axis {a.upper()}: profile window and AO range don't overlap.")
        if self.motion.max_slew <= 0:
            problems.append("Max slew must be positive.")
        return problems


def config_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "Levylab", "PiezoScanner", "config.yaml")


_HEADER = """\
# PiezoScanner v2 hardware configuration.
#
# daq:      DAQmx device names as NI MAX shows them, the shared sample rate
#           (a native DSA rate: 10240, 25600, 51200, 102400, 204800),
#           multi-card sync, and `simulate` to force the simulator.
# axes:     physical AO channel per axis ("" disables it), stage profile and
#           AO range (±V). x/y/z are scan axes; aux is a spare output.
# inputs:   physical AI channels, display name, enabled, range (±V), DC/AC.
# motion:   max_slew (V/s) limits every non-scan move and every flyback;
#           z_settle (s) is the hold after each Z step of a stack.
# profiles: safe voltage window and calibration: position = offset + scale*V
#           in `unit`.
"""


def _profile_from_dict(name: str, raw: dict) -> ScannerProfile:
    return ScannerProfile(
        name=name,
        vmin=float(raw["vmin"]),
        vmax=float(raw["vmax"]),
        scale=float(raw.get("scale", raw.get("calibration_um_per_v", 1.0))),
        unit=str(raw.get("unit", "µm")),
        offset=float(raw.get("offset", 0.0)),
        calibrated=bool(raw.get("calibrated", True)),
        notes=str(raw.get("notes", "")),
    )


def to_dict(config: AppConfig) -> dict:
    return {
        "version": CONFIG_VERSION,
        "daq": {
            "devices": list(config.daq.devices),
            "sample_rate": config.daq.sample_rate,
            "sync": config.daq.sync,
            "simulate": config.daq.simulate,
        },
        "axes": {a: {"channel": c.channel, "profile": c.profile, "range": c.range}
                 for a, c in config.axes.items()},
        "inputs": [
            {"channel": i.channel, "name": i.name, "enabled": i.enabled,
             "range": i.range, "coupling": i.coupling}
            for i in config.inputs
        ],
        "motion": {"max_slew": config.motion.max_slew, "z_settle": config.motion.z_settle},
        "profiles": {
            name: {
                "vmin": p.vmin, "vmax": p.vmax, "scale": p.scale, "unit": p.unit,
                "offset": p.offset, "calibrated": p.calibrated, "notes": p.notes,
            }
            for name, p in config.profiles.items()
        },
    }


def from_dict(raw: dict) -> AppConfig:
    cfg = AppConfig()
    d = raw.get("daq") or {}
    devices = d.get("devices", cfg.daq.devices)
    if isinstance(devices, str):
        devices = devices.split(",")
    cfg.daq = DaqConfig(
        devices=[str(x).strip() for x in devices if str(x).strip()],
        sample_rate=float(d.get("sample_rate", cfg.daq.sample_rate)),
        sync=bool(d.get("sync", True)),
        simulate=bool(d.get("simulate", False)),
    )
    axes_raw = raw.get("axes") or {}
    default_range = float(d.get("ao_range", 10.0))   # v2.0 had one shared AO range
    for a in AXES:
        r = axes_raw.get(a)
        if isinstance(r, dict):
            cfg.axes[a] = AxisConfig(str(r.get("channel", "") or ""), str(r.get("profile", "PSJ")),
                                     float(r.get("range", default_range)))
    if raw.get("inputs"):
        cfg.inputs = [
            InputConfig(
                channel=str(r["channel"]),
                name=str(r.get("name", r["channel"])),
                enabled=bool(r.get("enabled", True)),
                range=float(r.get("range", 10.0)),
                coupling="AC" if str(r.get("coupling", "DC")).upper() == "AC" else "DC",
            )
            for r in raw["inputs"]
        ]
    m = raw.get("motion") or {}
    cfg.motion = MotionConfig(
        max_slew=float(m.get("max_slew", cfg.motion.max_slew)),
        z_settle=float(m.get("z_settle", cfg.motion.z_settle)),
    )
    profiles_raw = raw.get("profiles") or {}
    profiles = {str(n): _profile_from_dict(str(n), p or {}) for n, p in profiles_raw.items()}
    if profiles:
        cfg.profiles = profiles
    return cfg


def load_config(path: str | None = None) -> tuple[AppConfig, str | None]:
    """Load the config, creating it with defaults if missing.

    Returns ``(config, error)``. A v1 file (or a broken one) yields defaults
    plus a message, so the app always starts.
    """
    path = path or config_path()
    if not os.path.exists(path):
        cfg = AppConfig()
        try:
            save_config(cfg, path)
        except OSError:
            pass
        return cfg, None
    try:
        with open(path, encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        if int(raw.get("version", 1)) < CONFIG_VERSION:
            cfg = AppConfig()
            old = raw.get("profiles")
            if old:
                cfg.profiles = {str(n): _profile_from_dict(str(n), p or {}) for n, p in old.items()}
            return cfg, (f"{path} is a v1 configuration; started from v2 defaults (profiles kept). "
                         "Review Settings → Hardware and save.")
        return from_dict(raw), None
    except Exception as exc:  # noqa: BLE001 - never fail to start over a config file
        return AppConfig(), f"Could not read {path} ({exc}). Using defaults."


def save_config(config: AppConfig, path: str | None = None) -> None:
    path = path or config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(_HEADER)
        yaml.safe_dump(to_dict(config), fh, sort_keys=False, allow_unicode=True)

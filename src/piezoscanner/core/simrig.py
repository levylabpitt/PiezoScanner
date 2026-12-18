"""A physically plausible stand-in for the two 4461s.

Same :class:`Rig` contract as the DAQmx layer, same programs, same timing:
the stage follows the commanded AO through the converters' group delay plus a
small mechanical lag, and each input reads a synthetic sample (a reflective
pattern with a focal plane along Z) at the stage's true position. Runs paced
to real time by default so the GUI behaves exactly as on hardware.
"""

from __future__ import annotations

import time
from typing import Sequence

import numpy as np

from .config import AppConfig, InputConfig
from .rig import Rig, Run
from .waveform import Program

AO_DELAY = 290e-6      # s, roughly the 4461's AO group delay
AI_DELAY = 370e-6      # s, roughly its AI group delay at 51.2 kS/s
MECH_LAG = 150e-6      # s, unreported stage lag (what the Lag setting fixes)
FOCUS_Z_UM = 40.0      # focal plane position
FOCUS_WIDTH_UM = 6.0
STAGE_UM_PER_V = 8.0   # the simulated stage's true calibration, whatever the profile says


def _smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def sample_reflectivity(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Pattern in µm: a lattice of disks of varying size, a diagonal trench and
    a large square pad -- enough structure to judge resolution and lag."""
    px, py = 10.0, 10.0
    cx = (np.floor(x / px) + 0.5) * px
    cy = (np.floor(y / py) + 0.5) * py
    radius = 1.2 + 2.0 * (0.5 + 0.5 * np.sin(0.37 * cx + 0.23 * cy))
    r = np.hypot(x - cx, y - cy)
    disks = 1.0 - _smoothstep(radius - 0.4, radius + 0.4, r)
    trench = 1.0 - _smoothstep(0.6, 1.4, np.abs((x - y) / np.sqrt(2) - 5.0))
    pad = (_smoothstep(52, 53, x) * (1 - _smoothstep(70, 71, x))
           * _smoothstep(12, 13, y) * (1 - _smoothstep(30, 31, y)))
    return np.clip(0.25 + 0.55 * disks + 0.6 * pad - 0.2 * trench, 0.0, 1.2)


class SimRun(Run):
    def __init__(self, rig: "SimRig", program: Program, ao_map: dict[str, str],
                 inputs: Sequence[InputConfig], continuous: bool):
        self.rig = rig
        self.program = program
        self.inputs = list(inputs)
        self.total = None if continuous else program.total
        fs = rig.sample_rate
        self.delay = int(round((AO_DELAY + AI_DELAY) * fs))
        self._true_delay = self.delay + int(round(MECH_LAG * fs))
        self.report = [f"Simulated filter delay {(AO_DELAY + AI_DELAY) * 1e6:.0f} µs"]
        self._pos = 0
        self._t0 = 0.0
        self._rows = {a: i for i, a in enumerate(program.axes)}
        self._rng = np.random.default_rng()

    def start(self) -> None:
        self._t0 = time.perf_counter() + 0.002

    def read(self, n: int) -> np.ndarray:
        if self.total is not None:
            n = min(n, self.total - self._pos)
        fs = self.rig.sample_rate
        if self.rig.realtime:
            wait = self._t0 + (self._pos + n) / fs - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
        cmd = self.program.chunk(self._pos - self._true_delay, n)
        self._pos += n
        cal = self.rig.calibration
        def axis(a: str, default: float) -> np.ndarray:
            if a in self._rows:
                return cmd[self._rows[a]] * cal.get(a, 1.0)
            return np.full(n, default)
        x, y, z = axis("x", 0.0), axis("y", 0.0), axis("z", FOCUS_Z_UM)
        refl = sample_reflectivity(x, y)
        focus = np.exp(-((z - FOCUS_Z_UM) / FOCUS_WIDTH_UM) ** 2)
        out = np.empty((len(self.inputs), n))
        for i, inp in enumerate(self.inputs):
            k = self.rig.ai_channels.index(inp.channel) if inp.channel in self.rig.ai_channels else i
            if k == 0:
                sig = 0.05 + 0.9 * refl * focus
            elif k == 1:
                sig = 0.6 * (1.0 - refl) * focus
            elif k == 2:
                sig = 0.2 * focus + 0.01 * np.sin(2 * np.pi * 50 * (self._pos + np.arange(n)) / fs)
            else:
                sig = np.zeros(n)
            sig = sig + self._rng.normal(0.0, 0.004, n)
            if inp.coupling == "AC":
                sig = sig - sig.mean()
            out[i] = np.clip(sig, -inp.range, inp.range)
        return out

    def generated(self) -> int:
        return self._pos

    def close(self) -> None:
        pass


class SimRig(Rig):
    simulated = True

    def __init__(self, config: AppConfig, realtime: bool = True):
        self.sample_rate = float(config.daq.sample_rate)
        self.realtime = realtime
        self.ao_channels = [f"{d}/ao{i}" for d in config.daq.devices for i in range(2)]
        self.ai_channels = [f"{d}/ai{i}" for d in config.daq.devices for i in range(2)]
        # Make sure configured names resolve even if devices were renamed.
        for i in config.inputs:
            if i.channel not in self.ai_channels:
                self.ai_channels.append(i.channel)
        self.calibration = {a: STAGE_UM_PER_V for a in ("x", "y", "z")}
        self.info = ["Simulator: " + ", ".join(config.daq.devices) + " (PXIe-4461 model)"]

    def open_run(self, program: Program, ao_map: dict[str, str],
                 inputs: Sequence[InputConfig], continuous: bool) -> Run:
        return SimRun(self, program, ao_map, inputs, continuous)

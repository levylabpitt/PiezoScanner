"""Exercise the DAQmx run code against a minimal fake driver: task layout per
device, multi-card sync wiring, filter-delay handling, streaming top-up and
read row ordering. Attribute names mirror nidaqmx 1.x."""

import sys
import types

import numpy as np
import pytest

from piezoscanner.core.config import AppConfig
from piezoscanner.core.plans import build_raster, ScanSpec
from piezoscanner.core import rig as rigmod


class _Chan:
    def __init__(self, name):
        self.name = name


class _Chans(list):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind

    def add_ao_voltage_chan(self, name, min_val, max_val):
        c = _Chan(name)
        c.ao_filter_delay = 290e-6
        self.append(c)
        return c

    def add_ai_voltage_chan(self, name, min_val, max_val):
        c = _Chan(name)
        c.ai_filter_delay = 370e-6
        self.append(c)
        return c


class _Timing:
    def __init__(self):
        self.ref_clk_src = None
        self.sync_pulse_src = None
        self.sync_pulse_sync_time = 1e-3
        self.sync_pulse_min_delay_to_start = 0

    def cfg_samp_clk_timing(self, rate, sample_mode, samps_per_chan):
        self.samp_clk_rate = rate
        self.samps = samps_per_chan
        self.mode = sample_mode


class _Trig:
    src = None

    def cfg_dig_edge_start_trig(self, src):
        self.src = src


class _Out:
    def __init__(self, task):
        self.task = task
        self.output_buf_size = None
        self.regen_mode = None

    @property
    def space_avail(self):
        return (self.output_buf_size or 10**9) - (self.task.written - self.task.generated)

    @property
    def total_samp_per_chan_generated(self):
        return self.task.generated


class _In:
    input_buf_size = None


class FakeTask:
    log: list = []

    def __init__(self):
        self.ao_channels = _Chans("ao")
        self.ai_channels = _Chans("ai")
        self.timing = _Timing()
        self.triggers = types.SimpleNamespace(start_trigger=_Trig())
        self.out_stream = _Out(self)
        self.in_stream = _In()
        self.in_stream.task = self
        self.written = 0
        self.generated = 0
        self.data = []
        self.started = False
        FakeTask.log.append(self)

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        pass


class FakeWriter:
    def __init__(self, stream, auto_start=False):
        self.task = stream.task

    def write_many_sample(self, data, timeout=10.0):
        assert data.flags["C_CONTIGUOUS"] and data.dtype == np.float64
        self.task.data.append(data.copy())
        self.task.written += data.shape[1]


class FakeReader:
    def __init__(self, stream):
        self.task = stream.task

    def read_many_sample(self, buf, number_of_samples_per_channel, timeout):
        for i in range(buf.shape[0]):
            buf[i] = i + 10 * FakeTask.log.index(self.task)
        for t in FakeTask.log:          # outputs advance with the shared clock
            if t.ao_channels:
                t.generated += number_of_samples_per_channel


@pytest.fixture
def fake(monkeypatch):
    FakeTask.log = []
    monkeypatch.setitem(sys.modules, "nidaqmx.stream_writers",
                        types.SimpleNamespace(AnalogMultiChannelWriter=FakeWriter))
    monkeypatch.setitem(sys.modules, "nidaqmx.stream_readers",
                        types.SimpleNamespace(AnalogMultiChannelReader=FakeReader))
    return types.SimpleNamespace(Task=FakeTask)


def _plan(cfg, n_slow=4):
    spec = ScanSpec(fast_range=(1, 9), slow_range=(1, 9), n_fast=64, n_slow=n_slow, line_time=0.01)
    return build_raster(spec, {"x": 0.0, "y": 0.0, "z": 5.0}, fs=51200, max_slew=200,
                        limits=cfg.limits(), post_samples=200)


def test_two_card_run_layout_and_sync(fake):
    cfg = AppConfig()
    cfg.inputs[2].enabled = True     # PXI1Slot3/ai0 -> AI on both cards
    plan = _plan(cfg)
    run = rigmod.DaqRun(fake, plan.program, {a: cfg.axes[a].channel for a in cfg.enabled_axes},
                        cfg.enabled_inputs, fs=51200, ao_ranges={}, sync=True, continuous=False)
    ao = [t for t in FakeTask.log if t.ao_channels]
    ai = [t for t in FakeTask.log if t.ai_channels]
    assert len(ao) == 2 and len(ai) == 2                     # one task per device per direction
    assert [c.name for c in ao[0].ao_channels] == ["PXI1Slot2/ao0", "PXI1Slot2/ao1"]
    master = ao[0]
    for t in FakeTask.log:
        assert t.timing.ref_clk_src == "PXIe_Clk100"
        if t is not master:
            assert t.timing.sync_pulse_src == "/PXI1Slot2/SyncPulse"
            assert t.triggers.start_trigger.src == "/PXI1Slot2/ao/StartTrigger"
    assert run.delay == round(660e-6 * 51200)
    # whole short program committed before start; X/Y rows to card 1, Z to card 2
    assert master.written == plan.program.total
    full = plan.program.chunk(0, plan.program.total)
    np.testing.assert_allclose(master.data[0], full[:2])
    np.testing.assert_allclose(ao[1].data[0], full[2:3])
    run.start()
    assert all(t.started for t in FakeTask.log)
    block = run.read(100)
    assert block.shape == (2, 100)
    np.testing.assert_allclose(block[0], 0 + 10 * FakeTask.log.index(ai[0]))
    np.testing.assert_allclose(block[1], 0 + 10 * FakeTask.log.index(ai[1]))
    run.close()


def test_long_program_streams(fake, monkeypatch):
    monkeypatch.setattr(rigmod, "STREAM_LIMIT", 10_000)
    monkeypatch.setattr(rigmod, "STREAM_BUFFER_SECONDS", 0.1)
    cfg = AppConfig()
    plan = _plan(cfg, n_slow=30)
    run = rigmod.DaqRun(fake, plan.program, {a: cfg.axes[a].channel for a in cfg.enabled_axes},
                        cfg.enabled_inputs, fs=51200, ao_ranges={}, sync=True, continuous=False)
    master = [t for t in FakeTask.log if t.ao_channels][0]
    assert master.written == int(0.1 * 51200)
    assert master.out_stream.output_buf_size == int(0.1 * 51200)
    run.start()
    pos = 0
    while pos < run.total:
        n = min(2560, run.total - pos)
        run.read(n)
        pos += n
    assert master.written == plan.program.total
    np.testing.assert_allclose(np.concatenate(master.data, axis=1),
                               plan.program.chunk(0, plan.program.total)[:2])

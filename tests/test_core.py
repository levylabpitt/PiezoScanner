import numpy as np
import pytest

from piezoscanner.core.binning import bin_mean
from piezoscanner.core.config import AppConfig, from_dict, to_dict
from piezoscanner.core.engine import Engine, LineEvent, ProfileEvent, peak_of
from piezoscanner.core.plans import (
    ScanSpec, SweepSpec, build_line, build_move, build_raster, build_sweep, validate_scan,
)
from piezoscanner.core.ringbuffer import RingBuffer
from piezoscanner.core.simrig import SimRig
from piezoscanner.core.waveform import ProgramBuilder

FS = 51_200.0
LIMITS = {"x": (0.0, 10.0), "y": (0.0, 10.0), "z": (0.0, 10.0)}
START = {"x": 0.0, "y": 0.0, "z": 5.0}


# -- waveform ------------------------------------------------------------------
def test_program_continuity_and_bounds():
    b = ProgramBuilder(["x", "y"], {"x": 1.0, "y": 2.0})
    b.smooth_to(100, x=5.0)
    b.affine(50, "x", 5.0, 0.01)
    b.hold(10)
    p = b.build()
    v = p.chunk(0, p.total)
    assert v.shape == (2, 160)
    assert np.all(np.abs(np.diff(v[0])) < 0.1)              # no jumps
    assert v[0, 99] == pytest.approx(5.0)
    assert v[0, -1] == pytest.approx(5.0 + 0.49)
    lo, hi = p.bounds()["x"]
    assert lo <= v[0].min() and hi >= v[0].max()          # conservative, never narrower
    assert hi - v[0].max() < 1e-3
    assert np.all(v[1] == 2.0)
    # chunked evaluation matches whole evaluation
    parts = np.concatenate([p.chunk(s, 37) for s in range(0, 160, 37)], axis=1)[:, :160]
    np.testing.assert_allclose(parts, v)


def test_periodic_wraps():
    b = ProgramBuilder(["x"], {"x": 0.0})
    b.affine(10, "x", 0.0, 1.0)
    p = b.build(periodic=True)
    np.testing.assert_allclose(p.chunk(8, 4)[0], [8, 9, 0, 1])


# -- plans ---------------------------------------------------------------------
def spec(**kw):
    base = dict(fast_range=(2.0, 6.0), slow_range=(3.0, 7.0), n_fast=64, n_slow=16,
                line_time=0.01, settle=0.001, overscan=0.1)
    base.update(kw)
    return ScanSpec(**base)


def test_raster_windows_hit_pixel_centres():
    s = spec()
    plan = build_raster(s, START, fs=FS, max_slew=500, limits=LIMITS, post_samples=100)
    x = plan.program.chunk(0, plan.program.total)[0]
    y = plan.program.chunk(0, plan.program.total)[1]
    for k in (0, 7, 15):
        w = plan.windows[k]
        seg = x[w:w + plan.ramp_n]
        px = bin_mean(seg[None], s.n_fast)[0]
        centres = 2.0 + 4.0 * (np.arange(64) + 0.5) / 64
        np.testing.assert_allclose(px, centres, atol=1e-9)
        assert np.all(y[w:w + plan.ramp_n] == pytest.approx(s.slow_values()[k]))


def test_raster_stays_in_limits_with_full_range_and_overscan():
    s = spec(fast_range=(0.0, 10.0), slow_range=(0.0, 10.0), overscan=0.2)
    plan = build_raster(s, START, fs=FS, max_slew=500, limits=LIMITS, post_samples=100)
    for ax, (lo, hi) in plan.program.bounds().items():
        assert lo >= LIMITS[ax][0] - 1e-9 and hi <= LIMITS[ax][1] + 1e-9


def test_raster_slew_limited():
    s = spec(fast_range=(0.0, 10.0))
    plan = build_raster(s, START, fs=FS, max_slew=200, limits=LIMITS, post_samples=100)
    x = plan.program.chunk(0, plan.program.total)[0]
    ramp_slope = 10.0 / s.line_time
    assert np.max(np.abs(np.diff(x))) * FS <= max(200, ramp_slope) * 1.01


def test_scan_down_rows():
    s = spec(slow_down=True)
    assert s.slow_values()[0] > s.slow_values()[-1]
    assert s.row_of(0) == s.n_slow - 1


def test_validation_rejects_too_few_samples():
    with pytest.raises(ValueError, match="fewer than"):
        validate_scan(spec(line_time=0.0005, n_fast=512), FS, LIMITS)
    with pytest.raises(ValueError, match="outside"):
        validate_scan(spec(fast_range=(-1.0, 4.0)), FS, LIMITS)


def test_move_clips_to_limits():
    p = build_move({"x": 50.0}, START, fs=FS, max_slew=200, limits=LIMITS)
    assert p.end_values()["x"] == pytest.approx(10.0)


def test_line_program_is_periodic_and_continuous():
    lead, plan = build_line(spec(), START, fs=FS, max_slew=500, limits=LIMITS)
    v = plan.program.chunk(0, 2 * plan.program.total)[0]
    assert np.max(np.abs(np.diff(v))) < 0.05
    assert lead.end_values()["x"] == pytest.approx(plan.program.value_at(0)["x"])


def test_sweep_window():
    sp = SweepSpec("z", 2.0, 8.0, 100, 0.05)
    plan = build_sweep(sp, START, fs=FS, max_slew=200, limits=LIMITS, post_samples=50)
    z = plan.program.chunk(int(plan.windows[0]), plan.ramp_n)[2]
    np.testing.assert_allclose(bin_mean(z[None], 100)[0], sp.axis_values(), atol=1e-9)


# -- binning / ring --------------------------------------------------------------
def test_bin_mean_uneven():
    out = bin_mean(np.arange(10.0)[None], 3)
    np.testing.assert_allclose(out[0], [1.0, 4.0, 7.5])


def test_ring_wraps():
    r = RingBuffer(2, 10)
    for i in range(7):
        r.write(np.full((2, 3), i, dtype=np.float32))
    data, end = r.latest(5)
    assert end == 21
    np.testing.assert_allclose(data[0], [5, 5, 6, 6, 6])


# -- config --------------------------------------------------------------------
def test_config_roundtrip():
    cfg = AppConfig()
    cfg.inputs[1].enabled = True
    again = from_dict(to_dict(cfg))
    assert to_dict(again) == to_dict(cfg)
    assert cfg.validate() == []


# -- engine (simulator, not paced) ----------------------------------------------
@pytest.fixture
def engine():
    cfg = AppConfig()
    cfg.inputs[1].enabled = True
    eng = Engine(SimRig(cfg, realtime=False), cfg, {"x": 0.0, "y": 0.0, "z": 5.0})
    eng.start()
    yield eng
    eng.shutdown()


def drain(eng, kind):
    out = []
    while not eng.events.empty():
        e = eng.events.get()
        if isinstance(e, kind):
            out.append(e)
    return out


def test_engine_move(engine):
    pos = engine.move(x=3.0, y=4.0).result(10)
    assert pos["x"] == pytest.approx(3.0) and pos["y"] == pytest.approx(4.0)


def test_engine_scan_produces_every_line(engine):
    s = spec(n_slow=12)
    outcome = engine.scan(s).result(30)
    assert outcome.completed and outcome.lines == 12
    lines = drain(engine, LineEvent)
    assert sorted(e.row for e in lines) == list(range(12))
    assert lines[0].pixels.shape == (2, 64)
    # image has structure (the simulated sample), not just noise
    img = np.stack([e.pixels[0] for e in sorted(lines, key=lambda e: e.row)])
    assert img.std() > 0.05


def test_engine_scan_up_down_agree(engine):
    up = spec(n_slow=8)
    engine.scan(up).result(30)
    a = {e.row: e.pixels[0] for e in drain(engine, LineEvent)}
    engine.scan(up.with_(slow_down=True)).result(30)
    b = {e.row: e.pixels[0] for e in drain(engine, LineEvent)}
    for r in range(8):
        np.testing.assert_allclose(a[r], b[r], atol=0.03)


def test_engine_stack(engine):
    s = spec(n_slow=4, stack_axis="z", stack_values=(4.0, 5.0, 6.0))
    outcome = engine.scan(s).result(30)
    assert outcome.completed and outcome.slices == 3 and outcome.lines == 12
    assert engine.position["z"] == pytest.approx(6.0)


def test_engine_sweep_finds_focus(engine):
    axis, data = engine.sweep(SweepSpec("z", 2.0, 8.0, 200, 0.2)).result(30)
    # simulator focal plane: 40 µm at 8 µm/V = 5 V
    assert peak_of(axis, data[0]) == pytest.approx(5.0, abs=0.1)


def test_engine_line_mode_and_stop(engine):
    import time

    fut = engine.line(spec())
    time.sleep(0.3)
    engine.stop()
    assert fut.result(10) > 0
    assert drain(engine, ProfileEvent)
    assert engine.position["x"] == pytest.approx(2.0)


def test_engine_abort_scan(engine):
    import time

    fut = engine.scan(spec(n_slow=2000))
    time.sleep(0.2)
    engine.stop()
    outcome = fut.result(10)
    assert not outcome.completed
    assert 0.0 <= engine.position["x"] <= 10.0


def test_ring_has_aligned_ao(engine):
    engine.move(x=7.0).result(10)
    data, _ = engine.ring.latest(1000)
    x_row = engine.channel_names.index("X cmd")
    assert data[x_row, -1] == pytest.approx(7.0, abs=1e-4)


# -- storage -------------------------------------------------------------------
def test_storage_roundtrip(tmp_path):
    from piezoscanner.core.storage import ScanFile, load_scan

    s = spec(n_slow=4, stack_axis="z", stack_values=(1.0, 2.0))
    f = ScanFile(str(tmp_path / "a.h5"), s, ["Refl", "T/x"], calibration={"x": 8.0},
                 sample_rate=FS)
    img = np.random.rand(2, 4, 64)
    f.write_slice(1, img)
    f.close(completed=False)
    d = load_scan(str(tmp_path / "a.h5"))
    assert d["images"].shape == (2, 2, 4, 64)
    assert np.isnan(d["images"][0, 0]).all()
    np.testing.assert_allclose(d["images"][:, 1], img, rtol=1e-6)
    assert d["spec"] == s and not d["completed"]

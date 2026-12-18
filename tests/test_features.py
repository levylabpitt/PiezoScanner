import time

import numpy as np
import pytest

from piezoscanner.core.analysis import fit_plane, level_image, locate
from piezoscanner.core.config import AppConfig, from_dict, to_dict
from piezoscanner.core.engine import Engine, LineEvent, SweepEvent
from piezoscanner.core.plans import (
    ScanSpec, SweepSpec, WaveSpec, build_line, build_raster, build_wave, check_scan,
)
from piezoscanner.core.settings import PresetStore, ScanSettings
from piezoscanner.core.simrig import MECH_LAG, SimRig

FS = 51_200.0
LIMITS = {"x": (0.0, 10.0), "y": (0.0, 10.0), "z": (0.0, 10.0)}
START = {"x": 1.0, "y": 2.0, "z": 5.0}


def spec(**kw):
    base = dict(fast_range=(3.0, 7.0), slow_range=(3.0, 7.0), n_fast=64, n_slow=16,
                line_time=0.01, settle=0.001, overscan=0.0)
    base.update(kw)
    return ScanSpec(**base)


# -- rotation / tilt -------------------------------------------------------------------
def test_rotated_raster_starts_at_start_and_is_continuous():
    plan = build_raster(spec(angle=30.0), START, fs=FS, max_slew=300, limits=LIMITS, post_samples=100)
    v = plan.program.chunk(0, plan.program.total)
    for i, a in enumerate(plan.program.axes):
        assert v[i, 0] == pytest.approx(START[a], abs=0.02)
    assert np.max(np.abs(np.diff(v, axis=1))) < 0.05


def test_rotated_ramp_direction():
    s = spec(angle=90.0, n_slow=1)
    plan = build_raster(s, START, fs=FS, max_slew=300, limits=LIMITS, post_samples=100)
    w = plan.windows[0]
    seg = plan.program.chunk(int(w), plan.ramp_n)
    x, y = seg[0], seg[1]
    assert np.ptp(x) < 1e-9                      # 90°: fast direction is +Y
    assert y[-1] - y[0] == pytest.approx(4.0, rel=0.02)


def test_rotation_out_of_travel_rejected():
    s = spec(fast_range=(0.0, 10.0), slow_range=(0.0, 10.0), angle=45.0)
    assert check_scan(s, START, fs=FS, max_slew=300, limits=LIMITS, z_settle=0) is not None


def test_tilt_z_follows_plane():
    s = spec(tilt=(0.1, -0.05))
    plan = build_raster(s, START, fs=FS, max_slew=300, limits=LIMITS, post_samples=100)
    v = plan.program.chunk(0, plan.program.total)
    assert v[2, 0] == pytest.approx(START["z"], abs=1e-6)        # starts where Z is
    w = int(plan.windows[3])
    seg = plan.program.chunk(w, plan.ramp_n)
    cx, cy = 5.0, 5.0
    np.testing.assert_allclose(seg[2], START["z"] + 0.1 * (seg[0] - cx) - 0.05 * (seg[1] - cy),
                               atol=1e-9)


def test_line_with_angle_is_periodic_and_continuous():
    lead, plan = build_line(spec(angle=20.0), START, fs=FS, max_slew=300, limits=LIMITS)
    v = plan.program.chunk(0, 2 * plan.program.total)
    assert np.max(np.abs(np.diff(v, axis=1))) < 0.05
    np.testing.assert_allclose(lead.chunk(lead.total - 1, 1)[:, 0], plan.program.chunk(0, 1)[:, 0],
                               atol=1e-3)


# -- generator ---------------------------------------------------------------------------
@pytest.mark.parametrize("shape", ["Sine", "Triangle", "Square"])
def test_wave_shapes_bounded(shape):
    lead, body = build_wave(WaveSpec("x", shape, 0.5, 20.0), {"x": 5.0, "y": 0.0},
                            fs=FS, max_slew=200, limits=LIMITS)
    lo, hi = body.bounds()["x"]
    assert lo >= 4.5 - 1e-6 and hi <= 5.5 + 1e-6
    v = body.chunk(0, 2 * body.total)[0]
    assert np.max(np.abs(np.diff(v))) * FS <= 200 * 1.05


def test_wave_rejects_slew_and_range():
    with pytest.raises(ValueError, match="slew"):
        build_wave(WaveSpec("x", "Sine", 2.0, 100.0), {"x": 5.0}, fs=FS, max_slew=200, limits=LIMITS)
    with pytest.raises(ValueError, match="safe window"):
        build_wave(WaveSpec("x", "Sine", 1.0, 1.0), {"x": 0.5}, fs=FS, max_slew=200, limits=LIMITS)


# -- analysis ---------------------------------------------------------------------------
def test_locate_modes():
    x = np.linspace(0, 10, 501)
    g = np.exp(-((x - 4.2) / 0.8) ** 2)
    assert locate(x, g, "peak") == pytest.approx(4.2, abs=0.02)
    assert locate(x, -g, "dip") == pytest.approx(4.2, abs=0.02)
    edge = 1 / (1 + np.exp(-(x - 6.0) / 0.2))
    assert locate(x, edge, "rise") == pytest.approx(6.0, abs=0.03)
    assert locate(x, 1 - edge, "fall") == pytest.approx(6.0, abs=0.03)
    assert locate(x, edge, "level", 0.5) == pytest.approx(6.0, abs=0.03)
    assert locate(x, edge, "level", 2.0) is None


def test_fit_plane_and_level():
    pts = np.array([[0, 0, 1.0], [1, 0, 1.2], [0, 1, 0.9], [1, 1, 1.1]])
    a, b, c = fit_plane(pts)
    assert (a, b, c) == pytest.approx((0.2, -0.1, 1.0))
    with pytest.raises(ValueError):
        fit_plane(np.array([[0, 0, 0], [1, 1, 1], [2, 2, 2.0]]))
    yy, xx = np.mgrid[0:20, 0:30]
    img = 0.3 * xx - 0.2 * yy + 5
    img[3, 4] = np.nan
    assert np.nanmax(np.abs(level_image(img))) < 1e-9


# -- settings / presets / config ---------------------------------------------------------------
def test_settings_spec_roundtrip(tmp_path):
    s = ScanSettings(center=(4.0, 6.0), size=(2.0, 1.0), angle=15.0, pixels=(64, 32),
                     stack=True, z_range=(4.0, 5.0), z_steps=3, follow_tilt=True)
    sp = s.to_spec(scales=(8.0, 8.0), tilt=(0.01, 0.02), has_z=True)
    assert sp.fast_range == (3.0, 5.0) and sp.is_stack and sp.tilt == (0.01, 0.02)
    back = ScanSettings.from_spec(sp)
    assert back.center == pytest.approx(s.center) and back.z_steps == 3 and back.angle == 15.0
    store = PresetStore(str(tmp_path / "p.yaml"))
    store.save("fine", s)
    assert PresetStore(str(tmp_path / "p.yaml")).get("fine") == s
    store.delete("fine")
    assert PresetStore(str(tmp_path / "p.yaml")).names() == []


def test_config_units_and_ranges_roundtrip():
    cfg = AppConfig()
    cfg.axes["z"].range = 1.0
    cfg.axes["aux"].channel = "PXI1Slot3/ao1"
    again = from_dict(to_dict(cfg))
    assert to_dict(again) == to_dict(cfg)
    assert again.limits()["z"] == (0.0, 1.0)
    assert "aux" in again.enabled_axes
    # v2.0 files: shared ao_range and calibration_um_per_v still load
    old = to_dict(AppConfig())
    old["daq"]["ao_range"] = 5.0
    for a in old["axes"].values():
        a.pop("range")
    p = old["profiles"]["PSJ"]
    p["calibration_um_per_v"] = p.pop("scale")
    cfg2 = from_dict(old)
    assert cfg2.axes["x"].range == 5.0 and cfg2.profiles["PSJ"].scale == 8.0


# -- engine ------------------------------------------------------------------------------------
@pytest.fixture
def engine():
    cfg = AppConfig()
    eng = Engine(SimRig(cfg, realtime=False), cfg, {"x": 2.0, "y": 2.0, "z": 4.0})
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


def test_engine_locate_refines_focus(engine):
    target = engine.locate(SweepSpec("z", 2.0, 8.0, 200, 0.2), 0, "peak", refine=True).result(30)
    assert target == pytest.approx(5.0, abs=0.03)
    tags = [e.tag for e in drain(engine, SweepEvent)]
    assert tags == ["Coarse", "Fine"]


def test_engine_approach_from_below(engine):
    engine.move(z=6.0).result(10)
    engine.approach(z=5.0).result(10)
    assert engine.position["z"] == pytest.approx(5.0)


def test_engine_optimize_z(engine):
    out = engine.optimize(0, {"z": 1.5}, "peak", iterations=3, duration=0.1).result(60)
    assert out["position"]["z"] == pytest.approx(5.0, abs=0.05)
    assert len(drain(engine, SweepEvent)) == 3


def test_engine_generate_and_return(engine):
    engine.move(x=5.0).result(10)
    fut = engine.generate(WaveSpec("x", "Sine", 0.5, 20.0))
    time.sleep(0.3)
    engine.stop()
    fut.result(10)
    assert engine.position["x"] == pytest.approx(5.0)
    data, _ = engine.ring.latest(int(0.25 * FS))
    xrow = engine.channel_names.index("X cmd")
    assert np.ptp(data[xrow]) == pytest.approx(1.0, abs=0.05)


def test_engine_rotated_scan_matches_rotated_image(engine):
    engine.move(z=5.0).result(10)
    base = spec(fast_range=(1.0, 4.0), slow_range=(1.0, 4.0), n_fast=48, n_slow=48,
                line_time=0.005, scales=(8.0, 8.0), lag=MECH_LAG)   # lag aligns both exactly

    def image(s):
        engine.scan(s).result(60)
        rows = {e.row: e.pixels[0] for e in drain(engine, LineEvent)}
        return np.stack([rows[r] for r in range(s.n_slow)])

    a = image(base)
    b = image(base.with_(angle=90.0))
    # 90° CCW: the rotated frame's (row, col) = original (col, n-1-row)
    expected = np.rot90(a, k=1)
    assert np.corrcoef(expected.ravel(), b.ravel())[0, 1] > 0.98


# -- scan modes ------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["meander", "step"])
def test_mode_pixel_centres(mode):
    s = spec(mode=mode, n_fast=16, n_slow=4, overscan=0.1)
    plan = build_raster(s, START, fs=FS, max_slew=300, limits=LIMITS, post_samples=100)
    xs = 3.0 + 4.0 * (np.arange(16) + 0.5) / 16
    for k in range(4):
        seg = plan.program.chunk(int(plan.windows[k]), plan.ramp_n)[0]
        if plan.stride:
            px = np.array([plan.program.chunk(int(plan.windows[k]) + i * plan.stride, plan.dwell)[0].mean()
                           for i in range(16)])
        else:
            px = seg.reshape(16, -1).mean(axis=1)
            if plan.flip is not None and plan.flip[k]:
                px = px[::-1]
        np.testing.assert_allclose(px, xs, atol=1e-9)
        y = plan.program.chunk(int(plan.windows[k]), plan.ramp_n)[1]
        assert np.ptp(y) < 1e-12
    v = plan.program.chunk(0, plan.program.total)
    assert np.max(np.abs(np.diff(v, axis=1))) < 0.05


def test_meander_faster_than_raster():
    r = build_raster(spec(n_slow=32), START, fs=FS, max_slew=100, limits=LIMITS, post_samples=100)
    m = build_raster(spec(n_slow=32, mode="meander"), START, fs=FS, max_slew=100, limits=LIMITS,
                     post_samples=100)
    assert m.program.total < r.program.total


@pytest.mark.parametrize("mode", ["raster", "meander", "step"])
def test_engine_modes_match(engine, mode):
    from piezoscanner.core.simrig import MECH_LAG
    engine.move(z=5.0).result(10)
    s = spec(fast_range=(1.0, 4.0), slow_range=(1.0, 4.0), n_fast=40, n_slow=30,
             line_time=0.005 if mode != "step" else 0.004, settle=0.0005 if mode == "step" else 0.001,
             lag=MECH_LAG, mode=mode)
    engine.scan(s).result(120)
    rows = {e.row: e.pixels[0] for e in drain(engine, LineEvent)}
    img = np.stack([rows[r] for r in range(30)])
    ref_s = s.with_(mode="raster")
    engine.scan(ref_s).result(60)
    rows = {e.row: e.pixels[0] for e in drain(engine, LineEvent)}
    ref = np.stack([rows[r] for r in range(30)])
    assert np.corrcoef(img.ravel(), ref.ravel())[0, 1] > 0.97

# PiezoScanner v2

Raster-scanning controller for a piezo XYZ stage driven by **NI DSA cards
(2 × PXIe-4461 = 4 AO + 4 AI) directly through NI-DAQmx**. 2D scans in any
plane (XY, XZ, YZ), Z stacks, find-surface, a live AO/AI oscilloscope and a
repeated-line mode for alignment. Single hardware target: the Lockin and
nidaqstudio backends from v1 are gone.

## Install

```bash
git clone https://github.com/levylabpitt/PiezoScanner.git
cd PiezoScanner
git checkout v2
uv venv && uv pip install -e ".[dev]"      # or: python -m venv .venv; pip install -e ".[dev]"
```

NI's own **NI-DAQmx driver** must be installed on the PXI PC. Without it (or
with *Use the simulator* ticked) the app runs against a built-in simulator
that models the same cards, delays and a sample with a focal plane. The
status bar says **SIMULATOR** in orange whenever that's the case.

Run: `piezoscanner` or `python -m piezoscanner`. Tests: `pytest`.

## Hardware setup

**Settings → Hardware…** (written to `%LOCALAPPDATA%\Levylab\PiezoScanner\config.yaml`):

| Tab | What |
|---|---|
| DAQ | Device names as NI MAX shows them (**Detect** lists them), sample rate (a native DSA rate), AO range, multi-card sync |
| Axes | Physical AO channel for X / Y / Z + stage profile; max slew (V/s) for every move and flyback; Z settle for stacks |
| Inputs | Every AI channel of the listed cards: on/off, name, range, DC/AC coupling |
| Profiles | Safe voltage window and µm/V per stage |

Defaults: X = `PXI1Slot2/ao0`, Y = `PXI1Slot2/ao1`, Z = `PXI1Slot3/ao0`,
inputs on `PXI1Slot2/ai0…` — change to match your wiring. A v1 config file
is detected and replaced by v2 defaults (profiles are kept).

## Using it

- **Stage**: type a position into X/Y/Z and press Enter, use ±, or
  **Ctrl+arrows** / **Ctrl+PgUp/PgDn** to jog. Double-click an image to move there.
- **Scan region**: drag or resize the dashed rectangle on the image, or edit
  Center / Size. *Full range* = whole travel. The sidebar shows pixel size,
  samples per pixel and the estimated time.
- **Start / Stop**: F5 / Esc. Every scan is saved automatically
  (`Documents\PiezoScanner\Scan_<date>_<time>.h5`; *File → Data folder…*).
- **Z stack** (XY plane): Z range + slices. The slider above the image
  browses slices; each slice is flushed to disk as it completes.
- **Live line**: repeats the fast-axis line at the current slow position;
  the Scope switches to *Profile* — the tool for maximising a reflection
  signal while adjusting optics.
- **Scope** (bottom dock): *Roll*, *Trigger* (edge on any channel, with
  averaging — e.g. trigger on `X cmd` rising through the scan centre) and
  *Profile*. Inputs on the left axis, commanded outputs on the right. The big
  readout is mean and σ of the first visible input.
- **Focus** (bottom dock): sweeps Z, plots every input, marks the peak
  (smoothed, sub-sample) and *Go to peak* parks Z there.
- **File → Open scan…** reloads any `.h5`; **Export images (TSV)** writes the
  displayed slice per channel.

## How it works (and why it's fast)

```
                 ┌──────────── engine thread (owns both cards) ────────────┐
 GUI ──commands──▶ idle: hold position + stream all inputs (continuous)     │
                 │ move / scan / sweep / line: one synchronized run of a    │
                 │ precomputed program on every AO + AI, shared clock       │
                 └──────┬──────────────────────────┬───────────────────────┘
                 events (lines, position)      ring buffer (AI + delay-aligned AO)
                        ▼                          ▼
                 image / files               scope (any time, even idle)
```

- **The card plays the scan, not Python.** Each 2D raster (or stack slice)
  is one finite hardware-timed run. Short programs are committed whole before
  the start trigger; long ones stream through a 4 s buffer with
  regeneration disabled. The trajectory is precomputed, so the writer only
  has to stay seconds ahead: no per-line requests, no live updates.
  Live line and idle run *regenerated* by the card with no software in the loop.
- **Both cards on one clock**: PXIe_Clk100 reference, the master's
  SyncPulse for the delta-sigma filters, and every task start-triggered from
  the master AO task. The run report is under *Help → About*.
- **Converter delays removed exactly.** The 4461's AI + AO group delay is
  read from the driver and every window is shifted by it, so *Lag* (under
  Timing) is only the stage's own mechanical lag.
- **Every sample counts.** Each pixel is the mean of all samples acquired
  across it (boxcar integration), not an interpolated pick: N samples per
  pixel gives √N less noise for free. Ramps are rounded to a whole number of
  samples per pixel so every pixel integrates the same count.
- **Gentle trajectories, provably in range.** Every move and flyback is a
  quintic rest-to-rest segment limited by *max slew*: no steps to ring the
  piezo, and because it can't overshoot, the whole program is checked against
  each axis' safe window before anything is played. Optional overscan lets
  the stage reach constant speed before the image edge.
- **One owner.** A DSA device allows one AO and one AI task at a time; the
  engine serializes everything, so centering mid-scan, scope and scan can
  never fight over the hardware.
- **Live image** uses pyqtgraph: lines arrive at any rate, the image is
  redrawn at ≤ 15 fps.

Files are HDF5: `/images/<channel>` (slices × rows × columns, NaN = not
acquired; row 0 = low end of the slow axis), `/stack_values`, and attributes
with the full scan spec, calibration, sample rate, converter delay, DAQ and
sync report, input settings and profiles.

## Layout

```
src/piezoscanner/
  core/                  GUI-free, unit-tested
    config.py            YAML hardware config (v2 schema)
    waveform.py          lazily evaluated multi-axis output programs
    plans.py             scan / sweep / line / move geometry → programs
    binning.py           sample → pixel boxcar integration
    rig.py               NI-DAQmx runs: task layout, sync, streaming, delays
    simrig.py            simulator with the same contract
    engine.py            the DAQ thread: commands, ring buffer, events
    ringbuffer.py        multichannel ring for the scope
    storage.py           HDF5 scan files
  gui/                   PyQt6 + pyqtgraph
    main_window.py, sidebar.py, image_view.py, scope_view.py,
    focus_view.py, config_dialog.py, bridge.py, theme.py
tests/                   core + engine (simulator) + DAQmx layer (fake driver)
```

## Notes

- **Stopping a scan** stops the hardware right away; the stage's exact
  position at that moment is read back from the driver.
- The PI profile's calibration (1 µm/V) is a placeholder; PSJ is 8 µm/V. An
  uncalibrated axis shows a warning in the status bar.
- **Not yet verified on the real chassis** (developed against the simulator
  and a fake driver): check the run report under *Help → About* on first use,
  and confirm the 4461 outputs hold their value between runs.

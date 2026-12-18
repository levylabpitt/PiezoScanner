"""Settings → Hardware: devices, timing, axis wiring, inputs, motion, profiles."""

from __future__ import annotations

import copy

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTabWidget,
    QVBoxLayout, QWidget,
)

from ..core.config import AI_RANGES, AO_RANGES, AXES, AXIS_LABELS, SAMPLE_RATES, AppConfig, InputConfig
from ..core.profiles import UNITS, ScannerProfile
from ..core.rig import list_devices


def _channels(devices: list[str], kind: str, detected: list[dict]) -> list[str]:
    known = {d["name"]: d for d in detected}
    out = []
    for dev in devices:
        if dev in known:
            out += known[dev][kind]
        else:  # assume a PXIe-4461: 2 AO + 2 AI
            out += [f"{dev}/{kind}{i}" for i in range(2)]
    return out


class HardwareDialog(QDialog):
    def __init__(self, config: AppConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Hardware")
        self.setMinimumSize(720, 520)
        self.cfg = copy.deepcopy(config)
        self.detected = list_devices()

        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # -- DAQ -------------------------------------------------------------------
        daq = QWidget()
        f = QFormLayout(daq)
        row = QHBoxLayout()
        self.devices = QLineEdit(", ".join(self.cfg.daq.devices))
        self.devices.setToolTip("DAQmx device names as NI MAX shows them, in order")
        self.devices.editingFinished.connect(self._devices_changed)
        btn = QPushButton("Detect")
        btn.clicked.connect(self._detect)
        row.addWidget(self.devices, 1)
        row.addWidget(btn)
        f.addRow("Devices", row)
        self.detect_label = QLabel(self._detected_text())
        self.detect_label.setProperty("muted", True)
        self.detect_label.setWordWrap(True)
        f.addRow("", self.detect_label)
        self.rate = QComboBox()
        for r in SAMPLE_RATES:
            self.rate.addItem(f"{r / 1000:g} kS/s", r)
        idx = self.rate.findData(self.cfg.daq.sample_rate)
        self.rate.setCurrentIndex(idx if idx >= 0 else 2)
        f.addRow("Sample rate", self.rate)
        self.sync = QCheckBox("Synchronize cards (reference clock, sync pulse, shared trigger)")
        self.sync.setChecked(self.cfg.daq.sync)
        f.addRow("", self.sync)
        self.simulate = QCheckBox("Use the simulator even if hardware is present")
        self.simulate.setChecked(self.cfg.daq.simulate)
        f.addRow("", self.simulate)
        tabs.addTab(daq, "DAQ")

        # -- axes & motion ----------------------------------------------------------
        ax = QWidget()
        al = QVBoxLayout(ax)
        self.axes_table = QTableWidget(len(AXES), 3)
        self.axes_table.setHorizontalHeaderLabels(["Output channel", "Stage profile", "Range ±V"])
        self.axes_table.setVerticalHeaderLabels([AXIS_LABELS[a] for a in AXES])
        self.axes_table.setToolTip("AUX is a spare output: set it from Scope → Outputs, drive it "
                                   "with the generator. Range ±1 V gives 10× finer AO resolution "
                                   "for small-travel or low-voltage stages.")
        self.axes_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        al.addWidget(self.axes_table)
        fm = QFormLayout()
        self.slew = QDoubleSpinBox()
        self.slew.setRange(1, 100_000)
        self.slew.setValue(self.cfg.motion.max_slew)
        self.slew.setSuffix(" V/s")
        self.slew.setToolTip("Peak slew of every move and flyback. The scan ramp itself is set by "
                             "line time and size.")
        self.z_settle = QDoubleSpinBox()
        self.z_settle.setRange(0, 10)
        self.z_settle.setDecimals(3)
        self.z_settle.setValue(self.cfg.motion.z_settle)
        self.z_settle.setSuffix(" s")
        fm.addRow("Max slew", self.slew)
        fm.addRow("Z settle (stack)", self.z_settle)
        al.addLayout(fm)
        tabs.addTab(ax, "Axes")

        # -- inputs -------------------------------------------------------------------
        inp = QWidget()
        il = QVBoxLayout(inp)
        self.inputs_table = QTableWidget(0, 5)
        self.inputs_table.setHorizontalHeaderLabels(["On", "Channel", "Name", "Range ±V", "Coupling"])
        hh = self.inputs_table.horizontalHeader()
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        il.addWidget(self.inputs_table)
        tabs.addTab(inp, "Inputs")

        # -- profiles -------------------------------------------------------------------
        pr = QWidget()
        pl = QVBoxLayout(pr)
        self.prof_table = QTableWidget(0, 7)
        self.prof_table.setHorizontalHeaderLabels(
            ["Name", "Vmin", "Vmax", "Scale /V", "Unit", "Offset", "Calibrated"])
        self.prof_table.setToolTip("position = offset + scale × volts, in the unit. Vmin…Vmax is "
                                   "the safe output window; every trajectory is checked against it.")
        self.prof_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        pl.addWidget(self.prof_table)
        prow = QHBoxLayout()
        add, rem = QPushButton("Add"), QPushButton("Remove")
        add.clicked.connect(lambda: self._add_profile(
            ScannerProfile("New", 0.0, 10.0, 1.0, "µm", 0.0, calibrated=False)))
        rem.clicked.connect(lambda: self.prof_table.removeRow(self.prof_table.currentRow()))
        prow.addWidget(add)
        prow.addWidget(rem)
        prow.addStretch(1)
        pl.addLayout(prow)
        tabs.addTab(pr, "Profiles")

        for p in self.cfg.profiles.values():
            self._add_profile(p)
        self._devices_changed()

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # -- devices ------------------------------------------------------------------------
    def _device_list(self) -> list[str]:
        return [d.strip() for d in self.devices.text().split(",") if d.strip()]

    def _detected_text(self) -> str:
        if not self.detected:
            return "NI-DAQmx sees no devices (driver missing or nothing connected)."
        return "Found: " + ", ".join(
            f"{d['name']} ({d['product']}{', simulated' if d['simulated'] else ''})" for d in self.detected)

    def _detect(self) -> None:
        self.detected = list_devices()
        self.detect_label.setText(self._detected_text())
        if self.detected and not self._device_list():
            self.devices.setText(", ".join(d["name"] for d in self.detected if d["ai"] or d["ao"]))
        self._devices_changed()

    def _devices_changed(self) -> None:
        devs = self._device_list()
        ao = _channels(devs, "ao", self.detected)
        ai = _channels(devs, "ai", self.detected)
        names = self._profile_names() or list(self.cfg.profiles)
        for r, a in enumerate(AXES):
            cur_ch = self._axis_channel(r) if self.axes_table.cellWidget(r, 0) else self.cfg.axes[a].channel
            cur_pr = self._axis_profile(r) if self.axes_table.cellWidget(r, 1) else self.cfg.axes[a].profile
            ch = QComboBox()
            ch.addItem("— disabled —", "")
            for c in ao:
                ch.addItem(c, c)
            i = ch.findData(cur_ch)
            ch.setCurrentIndex(i if i >= 0 else 0)
            self.axes_table.setCellWidget(r, 0, ch)
            pc = QComboBox()
            pc.addItems(names)
            if cur_pr in names:
                pc.setCurrentText(cur_pr)
            self.axes_table.setCellWidget(r, 1, pc)
            cur_rg = (float(self.axes_table.cellWidget(r, 2).currentData())
                      if self.axes_table.cellWidget(r, 2) else self.cfg.axes[a].range)
            rg = QComboBox()
            for v in AO_RANGES:
                rg.addItem(f"{v:g}", v)
            j = rg.findData(cur_rg)
            rg.setCurrentIndex(j if j >= 0 else len(AO_RANGES) - 1)
            self.axes_table.setCellWidget(r, 2, rg)

        existing = {i.channel: i for i in self._read_inputs()} or {i.channel: i for i in self.cfg.inputs}
        self.inputs_table.setRowCount(len(ai))
        for r, c in enumerate(ai):
            cfg = existing.get(c, InputConfig(c, f"AI {r + 1}", False))
            on = QCheckBox()
            on.setChecked(cfg.enabled)
            w = QWidget()
            hl = QHBoxLayout(w)
            hl.setContentsMargins(6, 0, 0, 0)
            hl.addWidget(on)
            self.inputs_table.setCellWidget(r, 0, w)
            lab = QLabel(c)
            self.inputs_table.setCellWidget(r, 1, lab)
            self.inputs_table.setCellWidget(r, 2, QLineEdit(cfg.name))
            rng = QComboBox()
            for v in AI_RANGES:
                rng.addItem(f"{v:g}", v)
            j = rng.findData(cfg.range)
            rng.setCurrentIndex(j if j >= 0 else AI_RANGES.index(10.0))
            self.inputs_table.setCellWidget(r, 3, rng)
            cp = QComboBox()
            cp.addItems(["DC", "AC"])
            cp.setCurrentText(cfg.coupling)
            self.inputs_table.setCellWidget(r, 4, cp)
        self.inputs_table.resizeColumnsToContents()
        self.inputs_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def _axis_channel(self, r: int) -> str:
        return self.axes_table.cellWidget(r, 0).currentData() or ""

    def _axis_profile(self, r: int) -> str:
        return self.axes_table.cellWidget(r, 1).currentText()

    def _read_inputs(self) -> list[InputConfig]:
        out = []
        for r in range(self.inputs_table.rowCount()):
            w = self.inputs_table.cellWidget(r, 0)
            if w is None:
                continue
            out.append(InputConfig(
                channel=self.inputs_table.cellWidget(r, 1).text(),
                name=self.inputs_table.cellWidget(r, 2).text().strip() or f"AI {r + 1}",
                enabled=w.findChild(QCheckBox).isChecked(),
                range=float(self.inputs_table.cellWidget(r, 3).currentData()),
                coupling=self.inputs_table.cellWidget(r, 4).currentText(),
            ))
        return out

    # -- profiles ------------------------------------------------------------------------
    def _add_profile(self, p: ScannerProfile) -> None:
        r = self.prof_table.rowCount()
        self.prof_table.insertRow(r)
        self.prof_table.setCellWidget(r, 0, QLineEdit(p.name))
        for c, (v, lo, hi, dec) in enumerate(((p.vmin, -200, 200, 3), (p.vmax, -200, 200, 3),
                                              (p.scale, -1e6, 1e6, 5)), start=1):
            s = QDoubleSpinBox()
            s.setRange(lo, hi)
            s.setDecimals(dec)
            s.setValue(v)
            self.prof_table.setCellWidget(r, c, s)
        unit = QComboBox()
        unit.setEditable(True)
        unit.addItems(UNITS)
        unit.setCurrentText(p.unit)
        self.prof_table.setCellWidget(r, 4, unit)
        off = QDoubleSpinBox()
        off.setRange(-1e9, 1e9)
        off.setDecimals(4)
        off.setValue(p.offset)
        self.prof_table.setCellWidget(r, 5, off)
        cb = QCheckBox()
        cb.setChecked(p.calibrated)
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(6, 0, 0, 0)
        hl.addWidget(cb)
        self.prof_table.setCellWidget(r, 6, w)

    def _profile_names(self) -> list[str]:
        return [self.prof_table.cellWidget(r, 0).text().strip()
                for r in range(self.prof_table.rowCount()) if self.prof_table.cellWidget(r, 0)]

    def _read_profiles(self) -> dict[str, ScannerProfile]:
        out = {}
        for r in range(self.prof_table.rowCount()):
            name = self.prof_table.cellWidget(r, 0).text().strip()
            if not name:
                continue
            old = self.cfg.profiles.get(name)
            out[name] = ScannerProfile(
                name=name,
                vmin=self.prof_table.cellWidget(r, 1).value(),
                vmax=self.prof_table.cellWidget(r, 2).value(),
                scale=self.prof_table.cellWidget(r, 3).value(),
                unit=self.prof_table.cellWidget(r, 4).currentText().strip() or "V",
                offset=self.prof_table.cellWidget(r, 5).value(),
                calibrated=self.prof_table.cellWidget(r, 6).findChild(QCheckBox).isChecked(),
                notes=old.notes if old else "",
            )
        return out

    # -- result ------------------------------------------------------------------------------
    def _accept(self) -> None:
        cfg = self.cfg
        cfg.daq.devices = self._device_list()
        cfg.daq.sample_rate = float(self.rate.currentData())
        cfg.daq.sync = self.sync.isChecked()
        cfg.daq.simulate = self.simulate.isChecked()
        cfg.profiles = self._read_profiles()
        for r, a in enumerate(AXES):
            cfg.axes[a].channel = self._axis_channel(r)
            cfg.axes[a].profile = self._axis_profile(r)
            cfg.axes[a].range = float(self.axes_table.cellWidget(r, 2).currentData())
        cfg.inputs = self._read_inputs()
        cfg.motion.max_slew = self.slew.value()
        cfg.motion.z_settle = self.z_settle.value()
        for p in cfg.profiles.values():
            if p.vmax <= p.vmin:
                QMessageBox.warning(self, "Hardware", f"Profile {p.name}: Vmax must exceed Vmin.")
                return
            if p.scale == 0:
                QMessageBox.warning(self, "Hardware", f"Profile {p.name}: scale can't be zero.")
                return
        problems = cfg.validate()
        if problems:
            QMessageBox.warning(self, "Hardware", "\n".join(problems))
            return
        self.accept()

    def result_config(self) -> AppConfig:
        return self.cfg

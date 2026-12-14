"""Grouped editor for persistent transition-tracker setup settings."""
import json

from PySide2 import QtCore, QtWidgets
from qudi.logic.transition_tracker_settings import DIGITAL_DELAY_CHANNELS, SCHEMA


class SetupParametersDock(QtWidgets.QDockWidget):
    def __init__(self, tracker, parent=None):
        super().__init__("OPX setup parameters", parent)
        self.setObjectName("opx_setup_parameters")
        self.tracker = tracker
        self.editors, self.dirty = {}, set()
        self._last_optical_power = None
        body = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(body)
        info = QtWidgets.QLabel(
            "Apply saves defaults for the next queued experiment. Running experiments keep their snapshot. "
            "General A1/B2 powers override group powers when checked. "
            "Qinu sets powers once at program startup; pulse helpers leave them unchanged by default.")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs)
        for group, fields in SCHEMA.items():
            page = QtWidgets.QWidget()
            form = QtWidgets.QFormLayout(page)
            for name, spec in fields.items():
                key = (group, name)
                if key == ("optical_pi_pulse", "pi_power_percent"):
                    editor = QtWidgets.QDoubleSpinBox()
                    editor.setRange(50, 100)
                    editor.setDecimals(1)
                    editor.setSingleStep(1)
                    signal = editor.valueChanged
                elif spec.choices:
                    editor = QtWidgets.QComboBox()
                    editor.addItems(spec.choices)
                    signal = editor.currentTextChanged
                elif isinstance(spec.default, bool):
                    editor = QtWidgets.QCheckBox()
                    signal = editor.toggled
                else:
                    editor = QtWidgets.QLineEdit()
                    signal = editor.textEdited
                editor.setToolTip(spec.description or f"{group}.{name}")
                signal.connect(lambda *args, key=key: self.mark_dirty(key))
                self.editors[key] = editor
                label = name.replace("_", " ")
                if group == "digital_delays":
                    element, digital_input = DIGITAL_DELAY_CHANNELS[name]
                    label = f"{element} / {digital_input}"
                    editor.setToolTip("Applied to the quantum machine before each userscript run; physical ns.")
                elif key == ("measurement", "analyze_type"):
                    label = "Analysis mode"
                elif key == ("measurement", "consecutive_valid_result_numbers"):
                    label = "Consecutive valid result numbers"
                elif key == ("measurement", "save_smartly"):
                    label = "Save nonzero trace entries only"
                elif key == ("measurement", "no_trace"):
                    label = "Do not save raw traces"
                elif key == ("measurement", "save_trace_efficient"):
                    label = "Save traces in separate compressed files"
                elif key == ("ple_refocus", "do_ple_refocus_A1"):
                    label = "Enable A1 PLE refocus"
                elif key == ("ple_refocus", "ple_refocus_interval"):
                    label = "Refocus interval"
                elif key == ("confocal_refocus", "do_confocal_refocus_red"):
                    label = "Enable red confocal refocus"
                elif key == ("confocal_refocus", "do_confocal_refocus_green"):
                    label = "Enable green confocal refocus"
                elif key == ("confocal_refocus", "confocal_refocus_interval"):
                    label = "Refocus interval"
                elif key == ("general", "override_operation_powers"):
                    label = "Use general A1/B2 powers for all groups"
                elif key == ("csr", "use_crc_threshold"):
                    label = "Use CRC threshold"
                elif key == ("crc", "repump_laser"):
                    label = "CRC repump laser"
                elif key == ("crc", "laser_power_repump"):
                    label = "520 nm repump power"
                elif key == ("crc", "laser_power_repump_450"):
                    label = "450 nm repump power"
                elif key == ("electron", "electron_pi_opx_amp"):
                    label = "Pi gate MW amplitude"
                elif key == ("electron", "electron_pi_half_opx_amp"):
                    label = "Pi/2 gate MW amplitude"
                elif key == ("electron", "electron_rabi_opx_amp"):
                    label = "Coarse/calibration MW amplitude"
                elif key == ("electron", "electron_rabi_period"):
                    label = "Coarse Rabi period (auto-scan seed)"
                elif key == ("electron", "electron_pi_duration"):
                    label = "Pi gate duration (actual OPX timing)"
                elif key == ("electron", "electron_pi_half_duration"):
                    label = "Pi/2 gate duration (actual OPX timing)"
                elif key == ("ssr", "threshold"):
                    label = "SSR threshold"
                elif key == ("ssr", "init_threshold"):
                    label = "Init SSR threshold"
                elif key == ("optical_pi_pulse", "pi_power_percent"):
                    label = "Pi-pulse power fraction on sqrt(P) axis"
                elif key == ('optical_pi_pulse', 'pulse_duration'):
                    label = 'Continuous AOM base duration'
                elif key == ('optical_pi_pulse', 'pulse_shape_ppg'):
                    label = 'Optical pulse shape (PPG)'
                elif key == ('optical_pi_pulse', 'pulse_width_ppg'):
                    label = 'Optical pulse width (Gaussian FWHM / square duration)'
                elif key == ('optical_pi_pulse', 'pulse_delay_ppg'):
                    label = 'PPG waveform delay'
                elif key == ('optical_pi_pulse', 'pulse_spacing_ppg'):
                    label = 'Two Gaussians: peak-to-peak spacing'
                elif key == ('optical_pi_pulse', 'split_aom_gates'):
                    label = 'Open the AOM separately for each Gaussian'
                elif group == 'optical_pi_pulse' and name.startswith('aom_gate_'):
                    _, _, pulse, field, _ = name.split('_')
                    label = f'AOM gate {pulse} {"start delay" if field == "delay" else "duration"}'
                if spec.unit:
                    label += f" ({spec.unit})"
                form.addRow(label, editor)
            if group == "optical_pi_pulse":
                self.editors[group, 'pulse_shape_ppg'].currentTextChanged.connect(self.update_optical_gate_controls)
                self.editors[group, 'split_aom_gates'].toggled.connect(self.update_optical_gate_controls)
                self.update_optical_gate_controls()
                explanation = QtWidgets.QLabel(
                    "P = [(percentage/100) x fitted sqrt-power period / 2]^2 nW. "
                    "Two Gaussians share one PPG trigger. Split AOM delays are relative to each Gaussian center. "
                    "Use negative delays to open early and adjust the duration to set the falling edge. "
                    "The OPX uses a 4 ns grid and needs at least 16 ns per gate and between gates. "
                    "Global AOM and PPG offsets are in OPX DELAYS.")
                explanation.setWordWrap(True)
                form.addRow(explanation)
                self.optical_rabi_button = QtWidgets.QPushButton("Use fitted optical pi power")
                self.optical_rabi_button.clicked.connect(self.use_optical_pi_power)
                form.addRow(self.optical_rabi_button)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            title = "OPX DELAYS" if group == "digital_delays" else group.replace("_", " ").upper()
            self.tabs.addTab(scroll, title)
        buttons = QtWidgets.QHBoxLayout()
        self.apply_button = QtWidgets.QPushButton("Apply and save")
        self.reload_button = QtWidgets.QPushButton("Discard edits")
        self.rabi_button = QtWidgets.QPushButton("Calibrate Rabi period and power")
        self.rabi_button.setToolTip(
            "Use the measured period at the saved amplitude, round to 16 ns, "
            "then adjust the amplitude using the measured curve in 1% steps.")
        for button in (self.apply_button, self.reload_button, self.rabi_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.setWidget(body)
        self.apply_button.clicked.connect(self.apply)
        self.reload_button.clicked.connect(self.discard)
        self.rabi_button.clicked.connect(self.use_rabi_period)
        tracker.setup_parameters_changed.connect(self.refresh, QtCore.Qt.QueuedConnection)
        self.refresh()

    def mark_dirty(self, key):
        self.dirty.add(key)
        if key == ("general", "override_operation_powers"):
            self.update_power_override_controls()
        if key == ("csr", "use_crc_threshold"):
            self.update_threshold_controls()
        self.status.setText("Unsaved edits. Apply to use them in the next experiment.")

    def refresh(self):
        values = self.tracker.setup_parameters.to_dict()
        optical_power = values["optical_pi_pulse"]["laser_power"]
        if self._last_optical_power is not None and optical_power != self._last_optical_power:
            # A successful optical calibration explicitly replaces this field.
            self.dirty.discard(("optical_pi_pulse", "laser_power"))
            if not self.dirty:
                self.status.setText(f"Optical pi-pulse laser power updated: {optical_power:.6g} nW.")
        self._last_optical_power = optical_power
        for (group, name), editor in self.editors.items():
            if (group, name) in self.dirty:
                continue
            value = values[group][name]
            blocker = QtCore.QSignalBlocker(editor)
            if isinstance(editor, QtWidgets.QDoubleSpinBox):
                editor.setValue(value)
            elif isinstance(editor, QtWidgets.QComboBox):
                editor.setCurrentText(value)
            elif isinstance(editor, QtWidgets.QCheckBox):
                editor.setChecked(value)
            else:
                editor.setText(f"{value:.12g}" if ((group, name) == ("optical_pi_pulse", "laser_power") or (group == "electron" and name.endswith("opx_amp"))) else str(value))
            del blocker
        self.update_power_override_controls()
        self.update_threshold_controls()
        self.update_optical_gate_controls()

    def update_optical_gate_controls(self):
        group = 'optical_pi_pulse'
        pair = self.editors[group, 'pulse_shape_ppg'].currentText() == 'two_gaussians'
        self.editors[group, 'pulse_spacing_ppg'].setEnabled(pair)
        split = self.editors[group, 'split_aom_gates']
        split.setEnabled(pair)
        for pulse in (1, 2):
            for field in ('delay', 'duration'):
                self.editors[group, f'aom_gate_{pulse}_{field}_ns'].setEnabled(pair and split.isChecked())

    def update_threshold_controls(self):
        linked = self.editors["csr", "use_crc_threshold"].isChecked()
        editor = self.editors["csr", "csr_threshold"]
        editor.setEnabled(not linked)
        editor.setToolTip("Stored independent CSR value; CRC threshold is used while checked."
                          if linked else SCHEMA["csr"]["csr_threshold"].description)

    def update_power_override_controls(self):
        override = self.editors["general", "override_operation_powers"].isChecked()
        for (group, name), editor in self.editors.items():
            if group != "general" and name in ("laser_power_A1", "laser_power_B2"):
                editor.setEnabled(not override)
                editor.setToolTip(
                    "Stored group value; general A1/B2 power is used while override is checked."
                    if override else "Group value used when explicitly setting this operation's power.")

    def discard(self):
        self.dirty.clear()
        self.refresh()
        self.status.setText("Showing saved settings.")

    def apply(self):
        try:
            changes = {}
            for group, name in self.dirty:
                editor = self.editors[group, name]
                if isinstance(editor, QtWidgets.QDoubleSpinBox):
                    value = editor.value()
                elif isinstance(editor, QtWidgets.QComboBox):
                    value = editor.currentText()
                elif isinstance(editor, QtWidgets.QCheckBox):
                    value = editor.isChecked()
                elif isinstance(SCHEMA[group][name].default, list):
                    value = json.loads(editor.text())
                else:
                    value = float(editor.text())
                changes.setdefault(group, {})[name] = value
            if changes:
                self.tracker.update_setup_parameters(changes)
            self.dirty.clear()
            self.refresh()
            self.status.setText("Saved for the next experiment. After changing gate amplitude, click Calibrate Rabi period and power to match both values.")
        except (ValueError, OSError) as exc:
            self.status.setText(f"Settings were not saved: {exc}")

    def use_rabi_period(self):
        if self.dirty:
            self.status.setText("Apply or discard pending edits before calibrating Rabi period and power.")
            return
        try:
            period = self.tracker.apply_rabi_period()
            amplitude = self.tracker.setup_parameters.electron.electron_rabi_opx_amp
            self.refresh()
            self.status.setText(
                f"Saved gate period: {period} ns; adjusted OPX amplitude: {amplitude:g}% "
                f"(16 ns and 1% steps). Seed gate times: pi/2={period//4} ns, pi={period//2} ns. "
                "Use the MW gate-timing calibration tab to optimize these independently.")
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def use_optical_pi_power(self):
        if self.dirty:
            self.status.setText("Apply or discard pending edits before applying the fitted optical pi power.")
            return
        try:
            power = self.tracker.apply_optical_pi_power()
            self.refresh()
            percent = self.tracker.setup_parameters.optical_pi_pulse.pi_power_percent
            self.status.setText(f"Saved optical pi-pulse laser power: {power:.6g} nW ({percent:g}% of sqrt-power half-period).")
        except (ValueError, OSError, KeyError) as exc:
            self.status.setText(str(exc))

    def disconnect_tracker(self):
        self.tracker.setup_parameters_changed.disconnect(self.refresh)

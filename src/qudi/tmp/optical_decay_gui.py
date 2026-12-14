from pathlib import Path
p=Path('gui/transition_tracker/setup_parameters.py');s=p.read_text(encoding='utf-8')
s=s.replace('                if spec.choices:\n','''                if key == ("optical_pi_pulse", "pi_power_percent"):
                    editor = QtWidgets.QDoubleSpinBox()
                    editor.setRange(50, 100)
                    editor.setDecimals(1)
                    editor.setSingleStep(1)
                    signal = editor.valueChanged
                elif spec.choices:
''',1)
s=s.replace('                if spec.unit:\n','''                elif key == ("optical_pi_pulse", "pi_power_percent"):
                    label = "Pi-pulse power fraction on sqrt(P) axis"
                if spec.unit:
''',1)
s=s.replace('            scroll = QtWidgets.QScrollArea()','''            if group == "optical_pi_pulse":
                explanation = QtWidgets.QLabel(
                    "P = [(percentage/100) x fitted sqrt-power period / 2]^2 nW. "
                    "This changes optical power; the physical pulse duration stays fixed.")
                explanation.setWordWrap(True)
                form.addRow(explanation)
                self.optical_rabi_button = QtWidgets.QPushButton("Use fitted optical pi power")
                self.optical_rabi_button.clicked.connect(self.use_optical_pi_power)
                form.addRow(self.optical_rabi_button)
            scroll = QtWidgets.QScrollArea()''',1)
s=s.replace('        self.editors, self.dirty = {}, set()','        self.editors, self.dirty = {}, set()\n        self._last_optical_power = None',1)
s=s.replace('        for (group, name), editor in self.editors.items():\n            if (group, name) in self.dirty:', '''        optical_power = values["optical_pi_pulse"]["laser_power"]
        if self._last_optical_power is not None and optical_power != self._last_optical_power:
            # A successful optical calibration explicitly replaces this field.
            self.dirty.discard(("optical_pi_pulse", "laser_power"))
        self._last_optical_power = optical_power
        for (group, name), editor in self.editors.items():
            if (group, name) in self.dirty:''',1)
s=s.replace('            if isinstance(editor, QtWidgets.QComboBox):\n                editor.setCurrentText(value)','''            if isinstance(editor, QtWidgets.QDoubleSpinBox):
                editor.setValue(value)
            elif isinstance(editor, QtWidgets.QComboBox):
                editor.setCurrentText(value)''',1)
s=s.replace('                if isinstance(editor, QtWidgets.QComboBox):\n                    value = editor.currentText()','''                if isinstance(editor, QtWidgets.QDoubleSpinBox):
                    value = editor.value()
                elif isinstance(editor, QtWidgets.QComboBox):
                    value = editor.currentText()''',1)
s=s.replace('    def disconnect_tracker(self):','''    def use_optical_pi_power(self):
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

    def disconnect_tracker(self):''',1)
p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8')
s=s.replace('                self.emit(status=f"Optical sine fit saved; R²={fit.r_squared:.3f}", fits={"Optical power": fit})','''                pi_power = self.queue.tt.save_optical_rabi_calibration(
                    fit, optical_power_limits(self.queue.power_calibration_logic),
                    source_run=self.save_dir, init_state=str(frame.init_state.iloc[0]),
                    pulse_shape_ppg="gaussian", pulse_width_ppg=2, pulse_delay_ppg=0)
                percent = self.queue.tt.setup_parameters.optical_pi_pulse.pi_power_percent
                self.emit(status=f"Decaying sine fit R²={fit.r_squared:.3f}; saved pi power {pi_power:.6g} nW ({percent:g}%)",
                          fits={"Optical power": fit})''',1)
s=s.replace('summary = dict(frequency_per_sqrt_nw=fit.frequency, error_per_sqrt_nw=fit.error,','''summary = dict(frequency_per_sqrt_nw=fit.frequency, error_per_sqrt_nw=fit.error,
                               model="offset + exp(-decay*(sqrt(P)-x_min)) * sine_with_free_phase",
                               decay_per_sqrt_nw=fit.decay_per_sqrt_nw,
                               decay_error_per_sqrt_nw=fit.decay_error_per_sqrt_nw,
                               period_sqrt_nw=1/fit.frequency, pi_power_percent=percent,
                               pi_power_nw=pi_power,''',1)
p.write_text(s,encoding='utf-8')
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8').replace('name=f"Sine fit, R²={fit.r_squared:.3f}"','name=f"Decaying sine fit, R²={fit.r_squared:.3f}"');p.write_text(s,encoding='utf-8')

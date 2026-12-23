"""Persistent SnV calibration docks; all hardware work is queued."""

import numpy as np
import pyqtgraph as pg
from PySide2 import QtCore, QtWidgets
from qudi.gui.queue.acquisition_progress import CalibrationRunProgressWidget
from qudi.logic.transition_tracker_settings import optical_aom_gates


class SnVCalibrationDock(QtWidgets.QDockWidget):
    def __init__(self, kind, queue, parent):
        super().__init__("SnV ODMR refocus" if kind == "odmr" else "SnV Rabi calibration", parent)
        self.kind, self.queue = kind, queue
        self.setObjectName("snv_" + kind + "_dock")
        self.setFeatures(self.DockWidgetMovable | self.DockWidgetFloatable)
        body = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(body)
        form = QtWidgets.QFormLayout()
        layout.addLayout(form)
        self.controls = {}

        def number(key, label, value, minimum, maximum, decimals=3):
            widget = QtWidgets.QDoubleSpinBox()
            widget.setDecimals(decimals)
            widget.setRange(minimum, maximum)
            widget.setValue(value)
            form.addRow(label, widget)
            self.controls[key] = widget

        number("frequency_mhz", "e1 ↔ e2 OPX IF (MHz)", queue.tt.snv_frequency_mhz, 0.001, 500)
        self.follow_tracker = QtWidgets.QCheckBox("Use latest tracked frequency when run starts")
        self.follow_tracker.setChecked(True)
        self.controls["frequency_mhz"].setEnabled(False)
        self.follow_tracker.toggled.connect(lambda checked: self.controls["frequency_mhz"].setEnabled(not checked))
        form.addRow(self.follow_tracker)
        self.initial_state = QtWidgets.QComboBox()
        self.initial_state.addItems(["e1", "e2"])
        form.addRow("Initial state", self.initial_state)
        if kind == "odmr":
            number("span_mhz", "Frequency span (MHz)", 10, 0.001, 200)
            number("points", "Frequency points", 81, 8, 5001, 0)
            number("duration_ns", "Pulse duration (ns, multiple of 4)", 512, 20, 1000000, 0)
            number("amplitude_percent", "OPX amplitude (%)", 50, 0.01, 100)
        else:
            self.amplitudes = QtWidgets.QLineEdit("20, 40, 60, 80, 100")
            form.addRow("Fixed OPX amplitudes (%)", self.amplitudes)
            number("time_start_ns", "Duration start (ns)", 20, 20, 1000000, 0)
            number("time_stop_ns", "Duration end (ns, inclusive)", 2000, 20, 1000000, 0)
            number("time_step_ns", "Duration step (ns)", 20, 4, 1000000, 0)
        number("sweeps", "Sweeps", 5, 1, 10000, 0)
        number("repetitions", "Repetitions per point", 200, 1, 100000, 0)
        self.ple_refocus = QtWidgets.QCheckBox("Enable PLE refocus for this calibration")
        self.ple_refocus.setChecked(queue.tt.setup_parameters.ple_refocus.do_ple_refocus_A1)
        self.ple_refocus.setToolTip(
            "Refocus before acquisition and at the tracker's refocus interval. "
            "This selection applies only to the queued calibration.")
        form.addRow(self.ple_refocus)
        buttons = QtWidgets.QHBoxLayout()
        self.start = QtWidgets.QPushButton("Queue calibration")
        stop = QtWidgets.QPushButton("Stop queue")
        self.start.clicked.connect(self.enqueue)
        stop.clicked.connect(queue.set_stop_request, QtCore.Qt.DirectConnection)
        buttons.addWidget(self.start)
        buttons.addWidget(stop)
        layout.addLayout(buttons)
        self.status = QtWidgets.QLabel("Ready — e1 ↔ e2")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.run_progress = CalibrationRunProgressWidget(queue, body)
        layout.addWidget(self.run_progress)
        self.plot = pg.PlotWidget()
        self.plot.setMinimumHeight(200)
        self.plot.addLegend()
        self.plot.setLabel("bottom", "OPX IF (MHz)" if kind == "odmr" else "Pulse duration (ns)")
        self.plot.setLabel("left", "Readout result")
        layout.addWidget(self.plot)
        if kind == "rabi":
            explanation = QtWidgets.QLabel("One time-trace fit per amplitude. Frequencies are Ω/2π in MHz.")
            explanation.setWordWrap(True)
            layout.addWidget(explanation)
            self.omega_plot = pg.PlotWidget()
            self.omega_plot.setMinimumHeight(180)
            self.omega_plot.addLegend()
            self.omega_plot.setLabel("bottom", "OPX amplitude (%)")
            self.omega_plot.setLabel("left", "Ω/2π (MHz)")
            layout.addWidget(self.omega_plot)
            dummy = QtWidgets.QPushButton("Preview synthetic calibration")
            dummy.clicked.connect(self.preview_dummy)
            layout.addWidget(dummy)
        self.setWidget(body)
        queue.snv_calibration_updated.connect(self.update_result, QtCore.Qt.QueuedConnection)

    @QtCore.Slot()
    def enqueue(self):
        try:
            options = {key: widget.value() for key, widget in self.controls.items()}
            if self.follow_tracker.isChecked():
                options.pop("frequency_mhz")
            options["init_state"] = self.initial_state.currentText()
            options["do_ple_refocus_A1"] = self.ple_refocus.isChecked()
            if self.kind == "rabi":
                amplitudes = [float(value.strip()) for value in self.amplitudes.text().split(",")]
                if (len(amplitudes) < 2 or not np.isfinite(amplitudes).all()
                        or any(a <= 0 or a > 100 for a in amplitudes) or np.any(np.diff(amplitudes) <= 0)):
                    raise ValueError("Use at least two increasing amplitudes in (0, 100]%.")
                options["amplitudes_percent"] = amplitudes
                start, stop, step = (int(options.pop(key)) for key in
                                     ("time_start_ns", "time_stop_ns", "time_step_ns"))
                if start >= stop or any(t % 4 for t in (start, stop, step)) or (stop-start) % step:
                    raise ValueError("Use a rising time grid in multiples of 4 ns; the step must land on the end.")
                points = (stop-start)//step + 1
                if not 12 <= points <= 5001:
                    raise ValueError("Choose 12 to 5001 duration points.")
                options["durations_ns"] = np.arange(start, stop+1, step).tolist()
            elif options["duration_ns"] % 4:
                raise ValueError("Pulse duration must be a multiple of 4 ns.")
            status = self.queue.add_snv_calibration(self.kind, options)
            self.status.setText(status or "Queued; waiting to start")
            self.status.setStyleSheet("")
        except Exception as exc:
            self.status.setText(f"Could not queue calibration: {exc}")
            self.status.setStyleSheet("color: #c0392b; font-weight: bold;")
            self.status.setToolTip(str(exc))

    @QtCore.Slot(object)
    def update_result(self, payload):
        if payload["kind"] != self.kind:
            return
        if "status" in payload:
            self.status.setText(payload["status"])
            self.status.setStyleSheet("")
        if "progress" in payload:
            self.run_progress.update_run(payload["progress"])
        if payload.get("clear"):
            self.plot.clear()
            if self.kind == "rabi":
                self.omega_plot.clear()
        if "data" in payload:
            frame = payload["data"].dropna(subset=["result_0"])
            self.plot.clear()
            groups = frame.groupby("MW_amp") if self.kind == "rabi" else [("e1 ↔ e2", frame)]
            for index, (amplitude, rows) in enumerate(groups):
                key = "MW_pulse_len" if self.kind == "rabi" else "MW_f"
                values = rows.groupby(key).result_0.mean().sort_index()
                x = values.index.to_numpy() / (1 if self.kind == "rabi" else 1e6)
                label = f"{amplitude:g}%" if self.kind == "rabi" else str(amplitude)
                self.plot.plot(x, values.to_numpy(), pen=pg.intColor(index), symbol="o", symbolSize=4, name=label)
        if "fits" in payload:
            self.plot.clear()
            for index, (amplitude, fit) in enumerate(payload["fits"].items()):
                scale = 1000 if self.kind == "rabi" else 1
                label = f"{amplitude:g}%" if self.kind == "rabi" else str(amplitude)
                color = pg.intColor(index)
                self.plot.plot(fit.x*scale, fit.y, pen=None, symbol="o", symbolSize=5, symbolBrush=color, name=label)
                self.plot.plot(fit.fit_x*scale, fit.fit_y, pen=color, name=f"Fit {label}, R²={fit.r_squared:.3f}")
        if "omega" in payload:
            self.omega_plot.clear()
            self.omega_plot.plot(payload["amplitude"]*100, payload["omega"], pen=None, symbol="o", name="Time-fit Ω(A)")
            self.omega_plot.plot(payload["interpolation_x"]*100, payload["interpolation_y"], pen="y", name="RabiParameters interpolation")

    @QtCore.Slot()
    def preview_dummy(self):
        rp = self.queue.tt.rabi_parameters.get("snv_e1_e2_dummy")
        if rp is None:
            self.status.setText("Synthetic calibration file not found.")
            return
        amplitude, omega = rp.amp_rabi_freq
        sample = np.linspace(amplitude.min(), amplitude.max(), 300)
        self.update_result(dict(kind="rabi", status="SYNTHETIC preview — not a measured calibration",
            amplitude=amplitude, omega=omega, interpolation_x=sample, interpolation_y=rp.omega(amplitude=sample)))


class OpticalPowerCalibrationDock(QtWidgets.QDockWidget):
    """Optical pulse-area sweep; all acquisition runs through the NuclearOps queue."""
    def __init__(self, queue, parent):
        super().__init__("Optical power Rabi calibration", parent)
        self.kind, self.queue = "optical_power", queue
        self.setObjectName("snv_optical_power_dock")
        self.setFeatures(self.DockWidgetMovable | self.DockWidgetFloatable)
        body = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(body)
        form = QtWidgets.QFormLayout()
        layout.addLayout(form)
        self.controls = {}

        def number(key, label, value, minimum, maximum, decimals=3):
            widget = QtWidgets.QDoubleSpinBox()
            widget.setDecimals(decimals)
            widget.setRange(minimum, maximum)
            widget.setValue(value)
            self.controls[key] = widget
            form.addRow(label, widget)

        self.initial_state = QtWidgets.QComboBox()
        self.initial_state.addItems(["e1", "e2"])
        form.addRow("Initialization state", self.initial_state)
        number("power_start_nw", "Start power (nW)", 100, 0, 1e9)
        self.start_power_label = form.labelForField(self.controls['power_start_nw'])
        number("power_stop_nw", "Stop power (nW)", 24964, 0, 1e9)
        number("intermediate_points", "Intermediate power points", 48, 10, 4999, 0)
        self.controls["intermediate_points"].setToolTip(
            "Number of power settings between the endpoints; 48 means 50 total points. "
            "Each trial contains one optical pulse, not a train of pulses.")
        self.spacing = QtWidgets.QComboBox()
        self.spacing.addItem("Linear in power", "linear")
        self.spacing.addItem("Squared (uniform sqrt(power))", "squared")
        self.spacing.setCurrentIndex(1)
        form.addRow("Power spacing", self.spacing)
        self.use_limits = QtWidgets.QCheckBox("Use power-calibration minimum and maximum")
        self.use_limits.setToolTip("Use the loaded Laser_620_pi power calibration at run start; skip its first power point.")
        form.addRow(self.use_limits)
        self.limits_label = QtWidgets.QLabel("Laser_620_pi calibration limits")
        self.limits_label.setWordWrap(True)
        form.addRow(self.limits_label)
        number("sweeps", "Sweeps", 5, 1, 10000, 0)
        number("repetitions", "Repetitions per point", 30000, 1, 100000, 0)
        self.readout_source = QtWidgets.QComboBox()
        self.readout_source.addItem('Rabi calibration (gated counts)', 'gated')
        self.readout_source.addItem('Rabi calibration (histogram window)', 'histogram')
        self.readout_source.addItem('Pulse timing only (no CRC, SSR or CSR)', 'pulse_timing')
        self.readout_source.setToolTip('Pulse timing shows the live histogram at one power and skips spin initialization and refocus.')
        form.addRow('Acquisition mode', self.readout_source)
        number('histogram_start_ns','Histogram window start (ns after trigger)',220.,0.,1e6,2)
        number('histogram_stop_ns','Histogram window stop (ns after trigger)',245.,0.,1e6,2)
        self.ple_refocus = QtWidgets.QCheckBox("Enable PLE refocus for this calibration")
        self.ple_refocus.setChecked(queue.tt.setup_parameters.ple_refocus.do_ple_refocus_A1)
        form.addRow(self.ple_refocus)
        self.optical_settings = QtWidgets.QLabel()
        self.optical_settings.setWordWrap(True)
        layout.addWidget(self.optical_settings)
        optical = queue.tt.setup_parameters.optical_pi_pulse
        self.show_optical_settings(dict(pulse_shape_ppg=optical.pulse_shape_ppg,
            pulse_width_ppg=optical.pulse_width_ppg, pulse_delay_ppg=optical.pulse_delay_ppg,
            pulse_spacing_ppg=optical.pulse_spacing_ppg,
            aom_gates_ns=optical_aom_gates(optical),
            aom_ttl_delay_ns=queue.tt.setup_parameters.digital_delays.laser_620_pi_aom))
        buttons = QtWidgets.QHBoxLayout()
        self.start = QtWidgets.QPushButton("Queue calibration")
        self.start.clicked.connect(self.enqueue)
        stop = QtWidgets.QPushButton("Stop queue")
        stop.clicked.connect(queue.set_stop_request, QtCore.Qt.DirectConnection)
        buttons.addWidget(self.start)
        buttons.addWidget(stop)
        layout.addLayout(buttons)
        self.status = QtWidgets.QLabel("Ready")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.run_progress = CalibrationRunProgressWidget(queue, body)
        layout.addWidget(self.run_progress)
        self.plot = pg.PlotWidget()
        self.plot.addLegend()
        self.plot.setMinimumHeight(240)
        self.plot.setLabel("bottom", "sqrt(pi-pulse laser power)", units="sqrt(nW)")
        self.plot.setLabel("left", "Average counts per accepted trial")
        self.plot_tabs = QtWidgets.QTabWidget()
        self.plot_tabs.addTab(self.plot, 'Power Rabi')
        self.histogram_plot = pg.PlotWidget()
        self.histogram_plot.setLabel('bottom', 'Delay from histogram trigger', units='ns')
        self.histogram_plot.setLabel('left', 'Photon counts')
        self.histogram_plot.setTitle('Cumulative histogram across scanned powers (TimeTagger settings)')
        self.histogram_plot.setMinimumHeight(240)
        self.histogram_curve = self.histogram_plot.plot(pen='#4477AA')
        self.histogram_region=pg.LinearRegionItem(values=(220.,245.),brush=pg.mkBrush(0,158,115,45),
                                                 pen=pg.mkPen('#009E73'),bounds=(0,None))
        self.histogram_plot.addItem(self.histogram_region)
        self.histogram_region.sigRegionChangeFinished.connect(self.histogram_region_changed)
        self.controls['histogram_start_ns'].valueChanged.connect(self.histogram_fields_changed)
        self.controls['histogram_stop_ns'].valueChanged.connect(self.histogram_fields_changed)
        self.readout_source.currentIndexChanged.connect(self.update_readout_controls)
        self.use_limits.toggled.connect(self.update_readout_controls)
        self.histogram_plot.showGrid(x=True, y=True, alpha=.2)
        self.plot_tabs.addTab(self.histogram_plot, 'Live photon histogram')
        layout.addWidget(self.plot_tabs)
        self._histogram_active = False
        counter = getattr(queue, '_counter', None)
        signal = getattr(counter, 'sigHistDataChanged', None)
        if signal is not None:
            signal.connect(self.update_histogram, QtCore.Qt.QueuedConnection)
        self.setWidget(body)
        queue.snv_calibration_updated.connect(self.update_result, QtCore.Qt.QueuedConnection)
        self.refresh_limits()
        self.update_readout_controls()

    def refresh_limits(self):
        from qudi.logic.snv_calibration import optical_power_limits
        try:
            limits = optical_power_limits(self.queue.power_calibration_logic)
            self.limits_label.setText(f"Calibrated range: {limits[0]:g} to {limits[1]:g} nW")
            return limits
        except Exception as exc:
            self.limits_label.setText(f"Power calibration unavailable: {exc}")
            return None

    def update_readout_controls(self):
        mode = self.readout_source.currentData()
        timing_only = mode == 'pulse_timing'
        histogram_window = mode == 'histogram'
        use_limits = self.use_limits.isChecked() and not timing_only
        self.initial_state.setEnabled(not timing_only)
        self.spacing.setEnabled(not timing_only)
        self.use_limits.setEnabled(not timing_only)
        self.ple_refocus.setEnabled(not timing_only)
        self.controls['intermediate_points'].setEnabled(not timing_only)
        self.controls['intermediate_points'].setMinimum(11 if use_limits else 10)
        self.controls['power_start_nw'].setEnabled(not use_limits)
        self.controls['power_stop_nw'].setEnabled(not timing_only and not use_limits)
        if use_limits:
            limits = self.refresh_limits()
            if limits is not None:
                self.controls['power_start_nw'].setValue(limits[0])
                self.controls['power_stop_nw'].setValue(limits[1])
        self.start_power_label.setText('Laser power (nW)' if timing_only else 'Start power (nW)')
        self.start.setText('Queue timing check' if timing_only else 'Queue calibration')
        for key in ('histogram_start_ns', 'histogram_stop_ns'):
            self.controls[key].setEnabled(histogram_window)
        self.histogram_region.setVisible(histogram_window)
        self.plot.setLabel('left', 'Histogram photons per accepted trial' if histogram_window else 'Average counts per accepted trial')
        if timing_only:
            self.plot_tabs.setCurrentWidget(self.histogram_plot)

    def histogram_fields_changed(self,*_):
        blocker=QtCore.QSignalBlocker(self.histogram_region)
        try:
            self.histogram_region.setRegion((self.controls['histogram_start_ns'].value(),self.controls['histogram_stop_ns'].value()))
        finally:
            blocker.unblock()

    def histogram_region_changed(self):
        start,stop=self.histogram_region.getRegion()
        for key,value in [('histogram_start_ns',start),('histogram_stop_ns',stop)]:
            blocker=QtCore.QSignalBlocker(self.controls[key])
            try:self.controls[key].setValue(value)
            finally:blocker.unblock()

    def show_optical_settings(self, values):
        pair = (f"Two-Gaussian peak spacing {values.get('pulse_spacing_ppg', 56):g} ns. "
                if values['pulse_shape_ppg'] == 'two_gaussians' else '')
        gates = values['aom_gates_ns']
        if len(gates) == 2:
            windows = ', '.join(f'{start:+g} to {start + duration:+g}' for start, duration in gates)
            gating = f'Split AOM gates {windows} ns relative to the PPG trigger (before TTL offsets). '
        else:
            gating = f'Continuous AOM gate {gates[0][1]:g} ns. '
        if values.get('readout_source') == 'pulse_timing':
            counting = f"Pulse timing at {values['effective_power_nw'][0]:g} nW. "
        elif values.get('readout_source') == 'histogram':
            start_ns, stop_ns = values['histogram_window_ns']
            counting = f'Signal: histogram {start_ns:g} to {stop_ns:g} ns after trigger; initialization/CSR cuts retained. '
        else:
            counting = 'Counting includes a 50 ns tail. '
        self.optical_settings.setText(
            f"Tracker optical pulse: {values['pulse_shape_ppg']}, width {values['pulse_width_ppg']:g} ns "
            f"(Gaussian FWHM / square duration), PPG delay {values['pulse_delay_ppg']:g} ns. "
            f"AOM TTL delay {values['aom_ttl_delay_ns']:g} ns. "
            + gating + pair + counting + 'Settings are captured at run start.')

    @QtCore.Slot(object)
    def update_histogram(self, payload):
        if self._histogram_active and 'hist_data' in payload:
            time_s, counts = payload['hist_data']
            self.histogram_curve.setData(np.asarray(time_s)*1e9, np.asarray(counts))

    @QtCore.Slot()
    def enqueue(self):
        from qudi.logic.snv_calibration import optical_power_axis
        try:
            mode = self.readout_source.currentData()
            timing_only = mode == 'pulse_timing'
            options = {key: widget.value() for key, widget in self.controls.items()}
            options.update(init_state=self.initial_state.currentText(), spacing=self.spacing.currentData(),
                           use_calibrated_limits=self.use_limits.isChecked() and not timing_only,
                           do_ple_refocus_A1=self.ple_refocus.isChecked() and not timing_only,
                           readout_source=mode)
            if mode == 'histogram' and options['histogram_stop_ns'] <= options['histogram_start_ns']:
                raise ValueError('Histogram stop must be greater than start (ns after trigger).')
            limits = self.refresh_limits()
            if limits is None:
                raise ValueError("Load a valid Laser_620_pi power calibration before queueing.")
            if timing_only:
                powers = np.array([options['power_start_nw']])
            else:
                start, stop = limits if options['use_calibrated_limits'] else (options['power_start_nw'], options['power_stop_nw'])
                powers = optical_power_axis(start, stop, options['intermediate_points'], options['spacing'])
                if options['use_calibrated_limits']:
                    powers = powers[1:]
                if len(powers) < 12:
                    raise ValueError('Need at least 12 acquired power settings for the fit.')
            tolerance = max(1e-6, limits[1]*1e-9)
            if powers.min() < limits[0]-tolerance or powers.max() > limits[1]+tolerance:
                raise ValueError("Start and stop must lie within the calibrated power range.")
            self.status.setText(self.queue.add_snv_calibration(self.kind, options) or "Queued")
            self.status.setStyleSheet("")
        except Exception as exc:
            self.status.setText(f"Could not queue calibration: {exc}")
            self.status.setStyleSheet("color: #c0392b; font-weight: bold;")

    @QtCore.Slot(object)
    def update_result(self, payload):
        if payload.get("kind") != self.kind:
            return
        if 'optical_settings' in payload:
            self.show_optical_settings(payload['optical_settings'])
            mode = payload['optical_settings'].get('readout_source')
            if mode == 'pulse_timing':
                self.histogram_plot.setTitle('Optical pulse timing (cumulative)')
                self.plot_tabs.setCurrentWidget(self.histogram_plot)
            elif mode == 'histogram':
                self.histogram_plot.setTitle('Current power-point histogram (all shots); selected window uses init/CSR cuts')
            else:
                self.histogram_plot.setTitle('Cumulative histogram across scanned powers (TimeTagger settings)')
        if 'histogram_active' in payload:
            self._histogram_active = bool(payload['histogram_active'])
        snapshot = payload.get('histogram')
        if snapshot is not None:
            self.histogram_curve.setData(np.asarray(snapshot['time_s'])*1e9, snapshot['counts'])
        if "status" in payload:
            self.status.setText(payload["status"])
            self.status.setStyleSheet("")
        if "progress" in payload:
            self.run_progress.update_run(payload["progress"])
        if payload.get("clear"):
            self.plot.clear()
            self.histogram_curve.setData([], [])
        if "data" in payload:
            frame = payload["data"].dropna(subset=["average_counts", "Laser_620_pi_power"])
            frame = frame.loc[frame.events > 0]
            grouped = frame.assign(total=frame.average_counts*frame.events).groupby("Laser_620_pi_power")
            counts = grouped.total.sum()/grouped.events.sum()
            self.plot.clear()
            self.plot.plot(np.sqrt(counts.index.to_numpy()), counts.to_numpy(), pen=None,
                           symbol="o", symbolSize=5, name="Average counts")
            excluded=len(payload['data'])-len(frame)
            self.status.setText(f"{payload.get('status','Calibration')} | {len(counts)} power points"
                                +(f"; {excluded} acquisitions without valid shot statistics" if excluded else ''))
        if "fits" in payload:
            self.plot.clear()
            for fit in payload["fits"].values():
                self.plot.plot(fit.x, fit.y, pen=None, symbol="o", symbolSize=5, name="Average counts")
                self.plot.plot(fit.fit_x, fit.fit_y, pen="y", name=f"Decaying sine fit, R²={fit.r_squared:.3f}")


class SSRFidelityCalibrationDock(QtWidgets.QDockWidget):
    """Both-state readout calibration, with independently labelled assignment matrices."""
    def __init__(self, queue, parent=None):
        super().__init__('SSR readout fidelity',parent)
        self.kind,self.queue='ssr',queue
        self.setObjectName('snv_ssr_fidelity_dock')
        self.setFeatures(self.DockWidgetMovable|self.DockWidgetFloatable)
        body=QtWidgets.QWidget(self);layout=QtWidgets.QVBoxLayout(body)
        intro=QtWidgets.QLabel('Calibrate one-pulse readout on both e1 and e2 transitions, with both prepared inputs. Powers, durations and thresholds come from the tracker at run start.')
        intro.setWordWrap(True);layout.addWidget(intro)
        self.settings_label=QtWidgets.QLabel();self.settings_label.setWordWrap(True)
        layout.addWidget(self.settings_label)
        self.latest_label=QtWidgets.QLabel();self.latest_label.setWordWrap(True);layout.addWidget(self.latest_label)
        form=QtWidgets.QFormLayout();layout.addLayout(form)
        self.controls={}
        for key,label,value,maximum in [('sweeps','Sweeps',5,10000),('repetitions','Trials per preparation / probe / sweep',1000,100000)]:
            widget=QtWidgets.QSpinBox();widget.setRange(1,maximum);widget.setValue(value)
            self.controls[key]=widget;form.addRow(label,widget)
        self.init_cut=QtWidgets.QCheckBox('Require dark initialization check')
        self.csr_cut=QtWidgets.QCheckBox('Require final CSR check')
        form.addRow(self.init_cut);form.addRow(self.csr_cut)
        self.ple_refocus=QtWidgets.QCheckBox('Enable PLE refocus for this calibration')
        self.ple_refocus.setChecked(queue.tt.setup_parameters.ple_refocus.do_ple_refocus_A1)
        form.addRow(self.ple_refocus)
        self.start=QtWidgets.QPushButton('Queue SSR fidelity calibration')
        stop=QtWidgets.QPushButton('Stop queue')
        self.start.clicked.connect(self.enqueue)
        stop.clicked.connect(queue.set_stop_request, QtCore.Qt.DirectConnection)
        buttons=QtWidgets.QHBoxLayout();buttons.addWidget(self.start);buttons.addWidget(stop);layout.addLayout(buttons)
        self.status=QtWidgets.QLabel('Ready');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.run_progress=CalibrationRunProgressWidget(queue,body);layout.addWidget(self.run_progress)
        self.summary=QtWidgets.QTableWidget(2,5)
        self.summary.setHorizontalHeaderLabels(['Probe','Correct e1','Correct e2','Balanced','Acceptance/raw'])
        self.summary.verticalHeader().hide();self.summary.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.summary.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.summary.setMaximumHeight(110);layout.addWidget(self.summary)
        tabs=QtWidgets.QTabWidget();layout.addWidget(tabs)
        self.matrices={};self.histograms={}
        for state in ('e1','e2'):
            page=QtWidgets.QWidget();page_layout=QtWidgets.QVBoxLayout(page)
            label=QtWidgets.QLabel('Matrix columns: prepared input. Rows: reported answer. Each column sums to 100%.')
            label.setWordWrap(True);page_layout.addWidget(label)
            matrix=QtWidgets.QTableWidget(2,2)
            matrix.setHorizontalHeaderLabels(['Prepared e1','Prepared e2'])
            matrix.setVerticalHeaderLabels(['Answer e1','Answer e2'])
            matrix.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
            matrix.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
            matrix.verticalHeader().setDefaultSectionSize(42)
            matrix.setMaximumHeight(130);page_layout.addWidget(matrix);self.matrices[state]=matrix
            graph=pg.PlotWidget();graph.addLegend();graph.setMinimumHeight(190)
            graph.setLabel('bottom','SSR photons');graph.setLabel('left','Probability per count bin')
            page_layout.addWidget(graph);self.histograms[state]=graph
            tabs.addTab(page,f'Probe {state}')
        note=QtWidgets.QLabel('Fidelities assume perfect preparation. Cuts condition the result; acceptance is reported separately. Calibration is copied into future runs, never silently applied as a correction.')
        note.setWordWrap(True);layout.addWidget(note)
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(body);self.setWidget(scroll)
        queue.snv_calibration_updated.connect(self.update_result,QtCore.Qt.QueuedConnection)
        self.refresh_settings()
        self._tracker_signal=getattr(queue.tt,'setup_parameters_changed',None)
        if self._tracker_signal is not None:
            self._tracker_signal.connect(self.refresh_settings,QtCore.Qt.QueuedConnection)
        try:
            from qudi.logic.ssr_fidelity_calibration import load_latest
            record=load_latest(queue.tt.log_folder)
            if record is not None:
                self.update_result(dict(kind='ssr',status='Last calibration: '+record['timestamp_utc'],ssr_results=record['results']))
        except (AttributeError,OSError,ValueError,KeyError):
            pass

    def disconnect_tracker(self):
        if self._tracker_signal is not None:
            try:self._tracker_signal.disconnect(self.refresh_settings)
            except (RuntimeError,TypeError):pass

    @QtCore.Slot()
    def refresh_settings(self):
        s=self.queue.tt.setup_parameters
        self.settings_label.setText(f'Tracker SSR: {s.ssr.duration/1000:g} us | e1 {s.ssr.laser_power_A1:g} nW | '
            f'e2 {s.ssr.laser_power_B2:g} nW | bright >= {s.ssr.threshold:g} photons\n'
            f'Optional checks: init < {s.ssr.init_threshold:g}; CSR > {s.csr.csr_threshold:g}. Settings are captured when the run starts.')
        try:
            from qudi.logic.ssr_fidelity_calibration import load_latest,run_record
            latest=load_latest(self.queue.tt.log_folder)
            if latest is None:
                self.latest_label.setText('No saved SSR fidelity calibration yet.')
            else:
                match=run_record(latest,s)['matches_tracker_settings']
                self.latest_label.setText(f"Last calibration: {latest['timestamp_utc']} | "
                    +('Tracker settings match.' if match else 'Tracker settings differ: recalibration recommended.'))
                self.latest_label.setStyleSheet('color: #18733c;' if match else 'color: #b45f06;')
        except (AttributeError,OSError,ValueError,KeyError):
            self.latest_label.setText('No readable saved SSR fidelity calibration.')

    @QtCore.Slot()
    def enqueue(self):
        try:
            self.refresh_settings()
            options={key:widget.value() for key,widget in self.controls.items()}
            options.update(apply_init_cut=self.init_cut.isChecked(),apply_csr_cut=self.csr_cut.isChecked(),
                           do_ple_refocus_A1=self.ple_refocus.isChecked())
            status=self.queue.add_snv_calibration('ssr',options)
            self.status.setText(status if isinstance(status,str) else 'Queued')
            self.status.setStyleSheet('')
        except Exception as exc:
            self.status.setText(f'Could not queue calibration: {exc}')
            self.status.setStyleSheet('color: #c0392b;')

    @QtCore.Slot(object)
    def update_result(self,payload):
        if payload.get('kind')!='ssr':return
        if 'status' in payload:
            self.status.setText(payload['status'])
            if 'saved for both probe states' in payload['status']:self.refresh_settings()
        if 'progress' in payload:self.run_progress.update_run(payload['progress'])
        if payload.get('clear'):
            self.summary.clearContents()
            for matrix in self.matrices.values():matrix.clearContents()
            for graph in self.histograms.values():graph.clear()
        if 'ssr_results' not in payload:return
        from PySide2 import QtGui
        for row,state in enumerate(('e1','e2')):
            result=payload['ssr_results'][state]
            if not result['complete']:continue
            values=[state]+[f"{100*result[k]:.2f} +/- {100*result[e]:.2f}%" for k,e in
                [('e1_fidelity','e1_standard_error'),('e2_fidelity','e2_standard_error'),('balanced_fidelity','balanced_standard_error')]]+[f"{100*result['balanced_acceptance']:.2f}%"]
            for col,value in enumerate(values):self.summary.setItem(row,col,QtWidgets.QTableWidgetItem(value))
            for i in range(2):
                for j in range(2):
                    v=result['matrix'][i][j]
                    item=QtWidgets.QTableWidgetItem(f'{100*v:.2f}%\nN = {result["counts"][i][j]}')
                    item.setTextAlignment(QtCore.Qt.AlignCenter)
                    item.setBackground(QtGui.QColor.fromRgbF(1-.25*v,1-.10*v,1))
                    self.matrices[state].setItem(i,j,item)
            graph=self.histograms[state];graph.clear()
            for i,prepared in enumerate(('e1','e2')):
                hist=np.asarray(result['histograms'][prepared],dtype=float)
                graph.plot(np.arange(len(hist)+1)-.5,hist/hist.sum(),stepMode="center",
                           pen=pg.mkPen(['#56B4E9','#E69F00'][i],width=2),
                           name=f'Prepared {prepared} (N={result["selected_trials"][i]})')


class MWGateTimingCalibrationDock(QtWidgets.QDockWidget):
    """Independent pi/2 and pi timings selected from paired preparation contrast."""
    def __init__(self,queue,parent=None):
        super().__init__('MW pi/2 and pi calibration',parent)
        self.kind,self.queue='mw_gate',queue
        self.setObjectName('snv_mw_gate_timing_dock')
        self.setFeatures(self.DockWidgetMovable|self.DockWidgetFloatable)
        body=QtWidgets.QWidget(self);layout=QtWidgets.QVBoxLayout(body)
        layout.setContentsMargins(10,8,10,8);layout.setSpacing(7)
        note=QtWidgets.QLabel('1. Gate durations   →   2. Fine amplitudes   →   Save to tracker')
        note.setWordWrap(True)
        note.setToolTip('Both pi/2 and pi are measured from e1/e2 preparations. Pi/2 minimizes the preparation difference; pi maximizes it.')
        layout.addWidget(note)
        form=QtWidgets.QFormLayout();form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.addLayout(form);self.controls={}
        for key,value,low,high,decimals in [
            ('amplitude_percent',queue.tt.setup_parameters.electron.electron_rabi_opx_amp,.01,100,2),
            ('sweeps',5,1,10000,0),('repetitions',1000,1,100000,0)]:
            w=QtWidgets.QDoubleSpinBox();w.setDecimals(decimals);w.setRange(low,high);w.setValue(value)
            self.controls[key]=w
        form.addRow('MW amplitude (%)',self.controls['amplitude_percent'])
        repeats=QtWidgets.QWidget();repeats_layout=QtWidgets.QHBoxLayout(repeats);repeats_layout.setContentsMargins(0,0,0,0)
        repeats_layout.addWidget(self.controls['sweeps']);repeats_layout.addWidget(QtWidgets.QLabel('sweeps ×'))
        repeats_layout.addWidget(self.controls['repetitions']);repeats_layout.addWidget(QtWidgets.QLabel('trials / point'))
        self.controls['repetitions'].setToolTip('Trials per prepared state, per scan setting and per sweep.')
        form.addRow('Acquisition',repeats)
        self.auto_period=QtWidgets.QCheckBox('Use tracker period ±3 steps')
        self.auto_period.setToolTip('Estimate the full Rabi period at this MW amplitude; scan seven periods at 16 ns spacing.')
        self.auto_period.setChecked(True);form.addRow(self.auto_period)
        self.periods=QtWidgets.QLineEdit('368, 384, 400, 416, 432, 448, 464')
        self.periods.setToolTip('Full Rabi periods in ns; at least three increasing values, >=80 ns and >=16 ns apart.')
        self.manual_label=QtWidgets.QLabel('Periods (ns)');form.addRow(self.manual_label,self.periods)
        self.preview=QtWidgets.QLabel();self.preview.setWordWrap(True);form.addRow(self.preview)
        choices=QtWidgets.QWidget();choice_layout=QtWidgets.QHBoxLayout(choices);choice_layout.setContentsMargins(0,0,0,0)
        self.fine_after=QtWidgets.QCheckBox('Refine amplitudes afterward');self.fine_after.setChecked(True)
        self.fine_after.setToolTip('Queue the ±10% amplitude stage after both gate durations are saved.')
        self.ple_refocus=QtWidgets.QCheckBox('PLE refocus')
        self.ple_refocus.setChecked(queue.tt.setup_parameters.ple_refocus.do_ple_refocus_A1)
        choice_layout.addWidget(self.fine_after);choice_layout.addWidget(self.ple_refocus);form.addRow(choices)
        self.advanced_toggle=QtWidgets.QToolButton();self.advanced_toggle.setText('More settings')
        self.advanced_toggle.setCheckable(True);self.advanced_toggle.setArrowType(QtCore.Qt.RightArrow)
        self.advanced_toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        layout.addWidget(self.advanced_toggle)
        self.advanced=QtWidgets.QWidget();advanced_form=QtWidgets.QFormLayout(self.advanced)
        advanced_form.setContentsMargins(8,0,0,0);layout.addWidget(self.advanced)
        self.ssr_state=QtWidgets.QComboBox();self.ssr_state.addItems(['e1','e2']);advanced_form.addRow('SSR probe',self.ssr_state)
        self.axis=QtWidgets.QComboBox();self.axis.addItems(['x','y','-x','-y']);advanced_form.addRow('MW axis',self.axis)
        self.fine_points=QtWidgets.QSpinBox();self.fine_points.setRange(5,101);self.fine_points.setSingleStep(2);self.fine_points.setValue(21)
        advanced_form.addRow('Fine amplitude points',self.fine_points)
        self.fine_preview=QtWidgets.QLabel();self.fine_preview.setWordWrap(True);advanced_form.addRow(self.fine_preview)
        self.fine_start=QtWidgets.QPushButton('Queue fine stage only');self.fine_start.clicked.connect(self.enqueue_fine)
        advanced_form.addRow(self.fine_start)
        self.advanced.setVisible(False)
        self.advanced_toggle.toggled.connect(self.toggle_advanced)
        self.auto_period.toggled.connect(self.refresh_preview)
        self.controls['amplitude_percent'].valueChanged.connect(self.refresh_preview)
        self.periods.textEdited.connect(self.refresh_preview)
        self.fine_points.valueChanged.connect(lambda value:self.refresh_fine_preview())
        buttons=QtWidgets.QHBoxLayout()
        self.start=QtWidgets.QPushButton('Queue calibration');stop=QtWidgets.QPushButton('Stop queue')
        self.start.clicked.connect(self.enqueue)
        stop.clicked.connect(queue.set_stop_request, QtCore.Qt.DirectConnection)
        buttons.addWidget(self.start,1);buttons.addWidget(stop);layout.addLayout(buttons)
        self.status=QtWidgets.QLabel('Ready');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.run_progress=CalibrationRunProgressWidget(queue,body);layout.addWidget(self.run_progress)
        self.results=QtWidgets.QTableWidget(2,5)
        self.results.setHorizontalHeaderLabels(['Gate','Period (ns)','Gate time (ns)','Difference ± SE','SE'])
        self.results.setColumnHidden(4,True)
        self.results.verticalHeader().hide();self.results.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.results.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.results.setMaximumHeight(95);layout.addWidget(self.results)
        self.plot_tabs=QtWidgets.QTabWidget();self.plot_tabs.setMinimumHeight(275)
        self.plot_tabs.setSizePolicy(QtWidgets.QSizePolicy.Expanding,QtWidgets.QSizePolicy.Ignored)
        layout.addWidget(self.plot_tabs,1);self.plots={}
        for gate in ('pi/2','pi'):
            plot=pg.PlotWidget();plot.addLegend();plot.setMinimumHeight(240)
            plot.setSizePolicy(QtWidgets.QSizePolicy.Expanding,QtWidgets.QSizePolicy.Ignored)
            plot.setLabel('bottom','Full Rabi period',units='ns')
            plot.setLabel('left','Preparation difference')
            plot.setTitle('Minimum for pi/2' if gate=='pi/2' else 'Maximum for pi')
            self.plot_tabs.addTab(plot,'π/2' if gate=='pi/2' else 'π');self.plots[gate]=plot
        self.results.setToolTip('Difference = abs(result_0 from init e1 - result_0 from init e2). '
            'SE is descriptive statistical error, not gate-fidelity uncertainty. Gate times are actual 4 ns-grid durations.')
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(body);self.setWidget(scroll)
        queue.snv_calibration_updated.connect(self.update_result,QtCore.Qt.QueuedConnection)
        self.refresh_preview()
        self.refresh_fine_preview()

    def toggle_advanced(self, checked):
        self.advanced.setVisible(checked)
        self.advanced_toggle.setArrowType(QtCore.Qt.DownArrow if checked else QtCore.Qt.RightArrow)

    def scan_periods(self):
        from qudi.logic.snv_calibration import mw_gate_periods
        automatic=self.auto_period.isChecked()
        amplitude=self.controls['amplitude_percent'].value()
        estimate=self.queue.tt.estimate_snv_rabi_period(amplitude) if automatic else None
        manual=[] if automatic else [float(v.strip()) for v in self.periods.text().split(',') if v.strip()]
        return mw_gate_periods(manual,automatic,estimate)

    def refresh_preview(self,*args):
        from qudi.logic.snv_calibration import mw_gate_duration_ns
        self.periods.setVisible(not self.auto_period.isChecked())
        self.manual_label.setVisible(not self.auto_period.isChecked())
        try:
            periods=self.scan_periods()
            self.preview.setText(f'{len(periods)} periods: {periods[0]}–{periods[-1]} ns')
            self.preview.setToolTip('Periods: '+', '.join(map(str,periods))+' ns\nActual pi/2: '
                +', '.join(str(mw_gate_duration_ns(p,'pi/2')) for p in periods)+' ns\nActual pi: '
                +', '.join(str(mw_gate_duration_ns(p,'pi')) for p in periods)+' ns')
            self.preview.setStyleSheet('')
        except Exception as exc:
            self.preview.setText(str(exc));self.preview.setStyleSheet('color: #b45f06;')
        if hasattr(self,'fine_preview'):
            try:self.refresh_fine_preview()
            except ValueError:pass

    def refresh_fine_preview(self):
        from qudi.logic.snv_calibration import fine_mw_amplitude_axis
        e=self.queue.tt.setup_parameters.electron
        parts=[]
        for name,amp,duration in [('pi/2',e.electron_pi_half_opx_amp,e.electron_pi_half_duration),
                                  ('pi',e.electron_pi_opx_amp,e.electron_pi_duration)]:
            grid=fine_mw_amplitude_axis(amp,self.fine_points.value())
            parts.append(f'{name}: fixed {duration} ns, {grid[0]:g}-{grid[-1]:g}% MW')
        planned=fine_mw_amplitude_axis(self.controls['amplitude_percent'].value(),self.fine_points.value())
        self.fine_preview.setText(f'After timing: {planned[0]:g}–{planned[-1]:g}% MW.\nSaved gates: '+' | '.join(parts))
        self.fine_preview.setToolTip('Relative ±10%; capped at 100%. Automatic refinement holds the newly selected durations fixed. '
            'Fine-only uses the saved tracker gates. Progress estimates are per stage.')

    @QtCore.Slot()
    def enqueue_fine(self):
        try:
            self.refresh_fine_preview()
            options={key:self.controls[key].value() for key in ('sweeps','repetitions')}
            options.update(fine_points=self.fine_points.value(),ssr_state=self.ssr_state.currentText(),
                           axis=self.axis.currentText(),do_ple_refocus_A1=self.ple_refocus.isChecked())
            status=self.queue.add_snv_calibration('mw_gate_amplitude',options)
            self.status.setText(status if isinstance(status,str) else 'Queued fine amplitude calibration')
        except Exception as exc:self.status.setText(f'Could not queue fine calibration: {exc}')

    @QtCore.Slot()
    def enqueue(self):
        try:
            periods=self.scan_periods() # automatic estimate is resolved again at run start
            options={key:w.value() for key,w in self.controls.items()}
            from qudi.logic.snv_calibration import fine_mw_amplitude_axis
            fine_mw_amplitude_axis(self.controls['amplitude_percent'].value(),self.fine_points.value())
            options.update(fine_after_timing=self.fine_after.isChecked(),fine_points=self.fine_points.value(),
                use_tracker_period=self.auto_period.isChecked(),
                rabi_periods_ns=periods.tolist(),
                ssr_state=self.ssr_state.currentText(),axis=self.axis.currentText(),
                do_ple_refocus_A1=self.ple_refocus.isChecked())
            status=self.queue.add_snv_calibration('mw_gate',options)
            self.status.setText(status if isinstance(status,str) else 'Queued')
        except Exception as exc:self.status.setText(f'Could not queue calibration: {exc}')

    @QtCore.Slot(object)
    def update_result(self,payload):
        if payload.get('kind') not in ('mw_gate','mw_gate_amplitude'):return
        fine=payload.get('kind')=='mw_gate_amplitude'
        if 'status' in payload:self.status.setText(payload['status'])
        if 'progress' in payload:self.run_progress.update_run(payload['progress'])
        if payload.get('clear'):
            self.results.clearContents()
            for plot in self.plots.values():plot.clear()
        curves_key='gate_amplitude_curves' if fine else 'gate_curves'
        selection_key='gate_amplitude_selected' if fine else 'gate_selected'
        if curves_key not in payload:return
        self.results.setHorizontalHeaderLabels(['Gate','MW amplitude (%)' if fine else 'Period (ns)',
                                                'Gate time (ns)','Difference ± SE','SE'])
        for row,gate in enumerate(('pi/2','pi')):
            plot=self.plots[gate];plot.clear()
            plot.setLabel('bottom','MW amplitude' if fine else 'Full Rabi period',units='%' if fine else 'ns')
            g=payload[curves_key].get(gate)
            if g is None or g.empty:continue
            x=g['MW_amp' if fine else 'Rabi_period'].to_numpy(dtype=float);y=g.difference.to_numpy(dtype=float)
            err=g.difference_se.to_numpy(dtype=float)
            plot.plot(x,y,pen=pg.mkPen('#56B4E9',width=2),symbol='o',symbolSize=6,name='Measured')
            beam=.15*float(np.min(np.diff(x))) if fine and len(x)>1 else 3
            plot.addItem(pg.ErrorBarItem(x=x,y=y,top=err,bottom=np.minimum(y,err),beam=beam,pen='#56B4E9'))
            selected=payload.get(selection_key,{}).get(gate)
            if selected is None:continue
            best=selected['amplitude_percent' if fine else 'rabi_period_ns'];duration=selected['duration_ns']
            unit='%' if fine else 'ns period'
            plot.plot([best],[selected['difference']],pen=None,symbol='d',symbolSize=13,symbolBrush='#009E73',
                      name=f'Best: {best:g} {unit}')
            plot.addItem(pg.InfiniteLine(best,angle=90,pen=pg.mkPen('#009E73',style=QtCore.Qt.DotLine)))
            for col,value in enumerate([gate,f'{best:g}',str(duration),f"{selected['difference']:.4f} ± {selected['difference_se']:.4f}",f"{selected['difference_se']:.5f}"]):
                self.results.setItem(row,col,QtWidgets.QTableWidgetItem(value))
        if fine and payload.get(selection_key):self.refresh_fine_preview()

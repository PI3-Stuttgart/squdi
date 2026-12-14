"""Reusable piezo-scanner GUI derived from the existing PLE scan GUI."""

import time
from collections import deque

import numpy as np
import pyqtgraph as pg
from PySide2 import QtCore, QtWidgets

from qudi.core.configoption import ConfigOption
from qudi.gui.ple.ple_gui import PLEScanGui


class FiberStretcherGui(PLEScanGui):
    """PLE-style ramp plotting plus an ADwin-local PID control panel."""

    _DETECTOR_TRACE_DURATION = 30.0

    # Direct intensity-to-phase conversion remains well conditioned while
    # the selected fringe slope is at least half its quadrature value.
    _DIRECT_PHASE_MIN_SINE = 0.5

    _window_title = ConfigOption(
        name="window_title", default="Fiber Stretcher Interferometer Scan"
    )
    _pid_dock_object_name = ConfigOption(
        name="pid_dock_object_name", default="fiber_stretcher_pid_dock"
    )

    sigPidParametersChanged = QtCore.Signal(object)
    sigTogglePid = QtCore.Signal(bool, object)
    sigStartPidOptimization = QtCore.Signal(object, object)
    sigStopPidOptimization = QtCore.Signal()
    sigAomConfiguration = QtCore.Signal(object)

    def on_activate(self):
        # PLEScanGui.on_activate() immediately calls our overridden
        # scan_state_updated(). Initialize every attribute used by that
        # callback before entering the base activation sequence.
        # The connector is resolved to the actual logic object inside the
        # base activation. Use safe temporary modes for its early callback.
        self._peak_lock_mode = False
        self._phase_lock_mode = False
        self._scan_running = False
        self._pid_optimization_active = False
        self._fit_start_lines = []
        self._detector_trace_time = deque()
        self._detector_trace_raw = deque()
        self._detector_trace_filtered = deque()
        self._detector_trace_dac = deque()
        self._detector_trace_counts = deque()
        self._detector_trace_mode = None
        super().on_activate()
        self._peak_lock_mode = self._scanning_logic.pid_mode == "peak"
        self._phase_lock_mode = self._scanning_logic.pid_mode == "phase"
        self._mw.setWindowTitle(str(self._window_title))
        self._mw.actionCalibrate_frequency_axis.setVisible(False)
        self._pid_phase_selected = False
        self._phase_lock_fit = None
        self._phase_lock_target = None
        self._pid_capture_voltage = None
        self._pid_peak_polarity = 1
        self._pid_peak_selected = False
        self._configure_scan_rate_widgets()
        self._pid_widgets_initialized = False
        self._create_pid_dock()
        self._create_detector_trace_dock()
        self._set_channel(self._scanning_logic._channel)
        self._create_lock_output_lines()
        self._create_fit_start_lines()

        self.sigPidParametersChanged.connect(
            self._scanning_logic.apply_pid_parameters, QtCore.Qt.QueuedConnection
        )
        self.sigTogglePid.connect(
            self._scanning_logic.toggle_pid, QtCore.Qt.QueuedConnection
        )
        self.sigStartPidOptimization.connect(
            self._scanning_logic.start_pid_optimization,
            QtCore.Qt.QueuedConnection,
        )
        self.sigStopPidOptimization.connect(
            self._scanning_logic.stop_pid_optimization,
            QtCore.Qt.QueuedConnection,
        )
        self.sigAomConfiguration.connect(
            self._scanning_logic.configure_aom, QtCore.Qt.QueuedConnection
        )
        self._scanning_logic.sigPidStatusUpdated.connect(
            self.pid_status_updated, QtCore.Qt.QueuedConnection
        )
        self._scanning_logic.sigLockStateChanged.connect(
            self.lock_state_updated, QtCore.Qt.QueuedConnection
        )
        self._scanning_logic.sigPidCommandResult.connect(
            self.pid_command_result, QtCore.Qt.QueuedConnection
        )
        self._scanning_logic.sigPidOptimizationUpdated.connect(
            self.pid_optimization_updated, QtCore.Qt.QueuedConnection
        )
        self.lock_state_updated(self._scanning_logic.lock_state)

    def _configure_scan_rate_widgets(self):
        unit = self._scanning_logic.scan_rate_unit
        if unit == "Hz":
            return
        axis = self._scanning_logic.scanner_constraints.axes[self.scan_axis]
        speed = self._mw.frequencyDoubleSpinBox
        speed.setDecimals(3)
        speed.setRange(*axis.frequency_range)
        speed.setSingleStep(0.01)
        speed.setSuffix(f" {unit}")
        self._mw.speedLabel.setText("Scan speed:")

        widgets = self._psd.settings_widget.axes_widgets.values()
        for axis_widgets in widgets:
            forward = axis_widgets["forward_freq_spinbox"]
            backward = axis_widgets["backward_freq_spinbox"]
            for spinbox in (forward, backward):
                spinbox.setDecimals(3)
                spinbox.setRange(*axis.frequency_range)
                spinbox.setSingleStep(0.01)
                spinbox.setSuffix(f" {unit}")
            group = forward.parentWidget()
            if isinstance(group, QtWidgets.QGroupBox):
                group.setTitle("Scan speed")

    def _set_channel(self, value):
        previous = self._scanning_logic._channel
        success, message = self._scanning_logic.set_detector_channel(value)
        if not success:
            blocked = self._mw.channel_comboBox.blockSignals(True)
            self._mw.channel_comboBox.setCurrentText(previous)
            self._mw.channel_comboBox.blockSignals(blocked)
            if hasattr(self, "_pid_status_label"):
                self._pid_status_label.setText(message)
            self._mw.statusBar().showMessage(message, 6000)
            return
        super()._set_channel(value)
        if hasattr(self, "_pid_setpoint_spinbox"):
            self._pid_setpoint_spinbox.setRange(*self._scanning_logic.pid_input_range)
            unit = {"apd": " counts/s", "differential": ""}.get(value, " V")
            self._pid_setpoint_spinbox.setSuffix(unit)
            if value != previous and self._phase_lock_mode:
                self._invalidate_phase_selection()

    def on_deactivate(self):
        self._set_lock_plot_state(False)
        self.sigPidParametersChanged.disconnect()
        self.sigTogglePid.disconnect()
        self.sigStartPidOptimization.disconnect()
        self.sigStopPidOptimization.disconnect()
        self.sigAomConfiguration.disconnect()
        self._scanning_logic.sigPidStatusUpdated.disconnect(self.pid_status_updated)
        self._scanning_logic.sigLockStateChanged.disconnect(
            self.lock_state_updated
        )
        self._scanning_logic.sigPidCommandResult.disconnect(
            self.pid_command_result
        )
        self._scanning_logic.sigPidOptimizationUpdated.disconnect(
            self.pid_optimization_updated
        )
        return super().on_deactivate()

    def _create_lock_output_lines(self):
        """Add a read-only marker for the live ADwin PID output voltage."""
        self._lock_plot_active = False
        self._lock_output_lines = []
        for widget in (self._mw.ple_widget, self._mw.ple_averaged_widget):
            line = pg.InfiniteLine(
                angle=90,
                movable=False,
                pen=pg.mkPen(color=(255, 165, 0), width=2),
                # The plotted coordinate can be frequency rather than volts.
                # _set_lock_plot_state() supplies a static physical-voltage
                # label instead of formatting that display coordinate as V.
                label="Lock output -- V",
                labelOpts={
                    "position": 0.9,
                    "color": (255, 165, 0),
                    "fill": (30, 30, 30, 180),
                },
            )
            line.setZValue(20)
            line.setVisible(False)
            widget.plot_widget.addItem(line)
            self._lock_output_lines.append((widget, line))

    def _create_fit_start_lines(self):
        """Add the manual lower boundary used for interferometer fitting."""
        self._fit_start_lines = []
        # A manually selected fit start is only meaningful for the
        # interferometer fringe fit.  The Fabry-Perot peak fit uses the
        # selected peak/fit model and must not show this cursor.
        if not self._phase_lock_mode:
            return
        display_range = self._scanning_logic.get_scan_x_range()
        start = float(min(display_range))
        for widget in (self._mw.ple_widget, self._mw.ple_averaged_widget):
            line = pg.InfiniteLine(
                pos=start,
                angle=90,
                movable=True,
                pen=pg.mkPen(
                    color=(0, 220, 220),
                    width=2,
                    style=QtCore.Qt.DashLine,
                ),
                hoverPen=pg.mkPen(color=(120, 255, 255), width=3),
                label="Fit start {value:.4f} V",
                labelOpts={
                    "position": 0.12,
                    "color": (0, 220, 220),
                    "fill": (30, 30, 30, 180),
                },
            )
            line.setZValue(19)
            line.sigPositionChangeFinished.connect(
                self._fit_start_line_moved
            )
            widget.plot_widget.addItem(line)
            self._fit_start_lines.append(line)
        self._scanning_logic.set_interferometer_fit_start(start)

    def _fit_start_line_moved(self, line):
        """Synchronize both fit cursors and invalidate fits using old data."""
        if not self._phase_lock_mode:
            return
        value = float(line.value())
        for other in self._fit_start_lines:
            if other is line:
                continue
            other.blockSignals(True)
            other.setValue(value)
            other.blockSignals(False)
        self._scanning_logic.set_interferometer_fit_start(value)
        self._pid_phase_selected = False
        self._phase_lock_fit = None
        self._phase_lock_target = None
        self._pid_phase_model_label.setText(
            "Fit region changed: fit/select the phase again"
        )
        if self.scan_data is not None:
            self.sigDoFit.emit(
                "No Fit", self._scanning_logic._channel, False
            )

    def _update_fit_start_lines(self, scan_data, reset=False):
        """Keep both manual fit-boundary cursors synchronized with a scan."""
        if not self._phase_lock_mode or scan_data is None:
            return
        display_range = self._scanning_logic.get_scan_x_range(scan_data)
        current = (
            float(min(display_range))
            if reset or not self._fit_start_lines
            else float(self._fit_start_lines[0].value())
        )
        for line in self._fit_start_lines:
            line.blockSignals(True)
            line.setValue(current)
            line.blockSignals(False)
        self._scanning_logic.set_interferometer_fit_start(current)

    def _set_lock_plot_state(self, active, output_voltage=None):
        """Subdue stored scan context and show the live lock position."""
        if not hasattr(self, "_lock_output_lines"):
            return
        active = bool(active)
        self._lock_plot_active = active
        target_pen = (
            pg.mkPen(color=(130, 130, 130, 150), width=2)
            if active
            else pg.mkPen(color="green", width=2)
        )
        finite_output = (
            output_voltage is not None and np.isfinite(float(output_voltage))
        )
        for widget, line in self._lock_output_lines:
            widget.data_curve.setOpacity(0.4 if active else 1.0)
            if hasattr(widget, "_data_item"):
                widget._data_item.setOpacity(0.4 if active else 1.0)
            widget.target_point.setPen(target_pen)
            # The green line remains a freely movable scan/cursor reference.
            # During PID mode the logic deliberately does not send it to the DAC.
            widget.target_point.setMovable(True)
            if active and finite_output:
                display_voltage = self._display_value_from_scan_value(
                    float(output_voltage)
                )
                line.setValue(display_voltage)
                line.label.setFormat(
                    f"Lock output {float(output_voltage):.4f} V"
                )
                line.setVisible(True)
            else:
                line.setVisible(False)

    def _create_pid_dock(self):
        self._pid_dock = QtWidgets.QDockWidget("ADwin PID", self._mw)
        self._pid_dock.setObjectName(str(self._pid_dock_object_name))
        content = QtWidgets.QWidget(self._pid_dock)
        layout = QtWidgets.QFormLayout(content)
        layout.setContentsMargins(6, 3, 6, 3)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(2)

        self._pid_p_spinbox = self._new_pid_gain_spinbox()
        self._pid_i_spinbox = self._new_pid_gain_spinbox()
        self._pid_d_spinbox = self._new_pid_gain_spinbox()
        if self._peak_lock_mode:
            self._pid_p_spinbox.setSingleStep(0.00001)
            self._pid_i_spinbox.setSingleStep(0.0001)
            self._pid_d_spinbox.setSingleStep(0.00001)

        self._pid_tuning_mode_combo = QtWidgets.QComboBox(content)
        self._pid_tuning_mode_combo.addItems(("Scan estimate", "Lorentzian fit"))
        self._pid_fit_rules_group = QtWidgets.QGroupBox("Fit-derived PID rules", content)
        fit_rules_layout = QtWidgets.QFormLayout(self._pid_fit_rules_group)
        fit_rules_layout.setContentsMargins(5, 3, 5, 3)
        fit_rules_layout.setVerticalSpacing(2)
        self._pid_fit_p_factor = self._new_rule_spinbox(0.01, signed=True)
        self._pid_fit_p_power = self._new_rule_spinbox(2.0)
        self._pid_fit_i_factor = self._new_rule_spinbox(0.1, signed=True)
        self._pid_fit_i_power = self._new_rule_spinbox(2.0)
        self._pid_fit_d_factor = self._new_rule_spinbox(0.0005, signed=True)
        self._pid_fit_d_power = self._new_rule_spinbox(2.0)
        self._pid_fit_dither_factor = self._new_rule_spinbox(0.05)
        self._pid_fit_search_factor = self._new_rule_spinbox(10.0)
        fit_rules_layout.addRow("P = factor x FWHM^power", self._pid_fit_p_factor)
        fit_rules_layout.addRow("P power", self._pid_fit_p_power)
        fit_rules_layout.addRow("I = factor x FWHM^power", self._pid_fit_i_factor)
        fit_rules_layout.addRow("I power", self._pid_fit_i_power)
        fit_rules_layout.addRow("D = factor x FWHM^power", self._pid_fit_d_factor)
        fit_rules_layout.addRow("D power", self._pid_fit_d_power)
        fit_rules_layout.addRow("Dither = factor x FWHM", self._pid_fit_dither_factor)
        fit_rules_layout.addRow("Search = factor x FWHM", self._pid_fit_search_factor)
        self._pid_fit_rules_group.setVisible(self._peak_lock_mode)

        self._pid_rate_spinbox = QtWidgets.QSpinBox(content)
        self._pid_rate_spinbox.setRange(1, 10000)
        self._pid_rate_spinbox.setValue(50)
        self._pid_rate_spinbox.setSuffix(" Hz")

        self._pid_filter_cutoff_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_filter_cutoff_spinbox.setDecimals(2)
        self._pid_filter_cutoff_spinbox.setRange(0.1, 25.0)
        self._pid_filter_cutoff_spinbox.setValue(10.0)
        self._pid_filter_cutoff_spinbox.setSuffix(" Hz")
        self._pid_filter_cutoff_spinbox.setToolTip(
            "Temporal low-pass integration applied locally on the ADwin to "
            "the photodiode feedback and dither-derived lock error."
        )
        if self._phase_lock_mode:
            self._pid_derivative_cutoff_spinbox = QtWidgets.QDoubleSpinBox(content)
            self._pid_derivative_cutoff_spinbox.setDecimals(2)
            self._pid_derivative_cutoff_spinbox.setRange(
                0.01, self._pid_rate_spinbox.value() / 2.0
            )
            self._pid_derivative_cutoff_spinbox.setSingleStep(0.05)
            self._pid_derivative_cutoff_spinbox.setValue(0.30)
            self._pid_derivative_cutoff_spinbox.setSuffix(" Hz")
            self._pid_derivative_cutoff_spinbox.setToolTip(
                "Additional low-pass filter on the derivative term only. "
                "Lower values reduce fast DAC corrections without slowing P and I."
            )
        self._pid_rate_spinbox.valueChanged.connect(
            self._update_filter_cutoff_limit
        )

        self._pid_max_step_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_max_step_spinbox.setDecimals(6)
        self._pid_max_step_spinbox.setRange(0.0001, 1.0)
        self._pid_max_step_spinbox.setSingleStep(0.0001)
        self._pid_max_step_spinbox.setValue(0.01)
        self._pid_max_step_spinbox.setSuffix(" V/update")
        self._pid_max_step_spinbox.setToolTip(
            "Maximum change of the PID bias in one update. The dither is "
            "applied around this slew-limited bias."
            + (
                " The 0-10 V cavity DAC changes in approximately "
                "0.000305 V hardware steps."
                if self._peak_lock_mode
                else ""
            )
        )

        self._pid_average_samples_spinbox = QtWidgets.QSpinBox(content)
        self._pid_average_samples_spinbox.setRange(1, 64)
        self._pid_average_samples_spinbox.setValue(8)
        self._pid_average_samples_spinbox.setToolTip(
            "ADC/counter samples averaged at each -dither, center and "
            "+dither position. More samples reduce noise without changing "
            "the requested full PID update rate."
        )
        self._pid_settle_samples_spinbox = QtWidgets.QSpinBox(content)
        self._pid_settle_samples_spinbox.setRange(0, 64)
        self._pid_settle_samples_spinbox.setValue(2)
        self._pid_settle_samples_spinbox.setToolTip(
            "Samples discarded after every dither voltage change before "
            "averaging starts."
        )

        self._pid_auto_relock_checkbox = QtWidgets.QCheckBox(content)
        self._pid_auto_relock_checkbox.setChecked(True)

        self._pid_relock_ramp_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_relock_ramp_spinbox.setDecimals(3)
        self._pid_relock_ramp_spinbox.setRange(0.01, 5.0)
        self._pid_relock_ramp_spinbox.setSingleStep(0.05)
        self._pid_relock_ramp_spinbox.setValue(0.5)
        self._pid_relock_ramp_spinbox.setSuffix(" V/s")

        self._pid_relock_travel_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_relock_travel_spinbox.setDecimals(2)
        self._pid_relock_travel_spinbox.setRange(
            *self._scanning_logic.pid_relock_travel_range
        )
        self._pid_relock_travel_spinbox.setSingleStep(0.05)
        self._pid_relock_travel_spinbox.setValue(0.5)
        self._pid_relock_travel_spinbox.setSuffix(" V")

        self._pid_setpoint_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_setpoint_spinbox.setDecimals(6)
        if self._phase_lock_mode:
            self._pid_setpoint_spinbox.setRange(-1.0e9, 1.0e9)
        else:
            self._pid_setpoint_spinbox.setRange(*self._scanning_logic.pid_input_range)
        self._pid_setpoint_spinbox.setSuffix(" V")

        self._pid_dither_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_dither_spinbox.setDecimals(4)
        self._pid_dither_spinbox.setRange(0.001, 2.5)
        self._pid_dither_spinbox.setSingleStep(0.001)
        self._pid_dither_spinbox.setValue(0.01)
        self._pid_dither_spinbox.setSuffix(" V")

        self._pid_phase_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_phase_spinbox.setDecimals(1)
        self._pid_phase_spinbox.setRange(0.0, 359.9)
        self._pid_phase_spinbox.setSingleStep(5.0)
        self._pid_phase_spinbox.setValue(90.0)
        self._pid_phase_spinbox.setSuffix(" deg")

        self._pid_edge_margin_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_edge_margin_spinbox.setDecimals(3)
        axis_range = self._scanning_logic.scanner_constraints.axes[self.scan_axis].value_range
        self._pid_edge_margin_spinbox.setRange(0.01, (axis_range[1] - axis_range[0]) / 2.0 - 0.01)
        self._pid_edge_margin_spinbox.setSingleStep(0.05)
        self._pid_edge_margin_spinbox.setValue(0.25)
        self._pid_edge_margin_spinbox.setSuffix(" V")

        self._pid_phase_model_label = QtWidgets.QLabel("Fit a full trace first", content)

        self._pid_phase_auto_tune_checkbox = QtWidgets.QCheckBox(content)
        self._pid_phase_auto_tune_checkbox.setChecked(True)
        self._pid_phase_auto_tune_checkbox.setEnabled(False)
        self._pid_phase_auto_tune_checkbox.setToolTip(
            "Direct phase fits scale the live-tuned gains by the fringe period. "
            "Dithered phase fits use the bandwidth and loop gain below."
        )
        self._pid_phase_bandwidth_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_phase_bandwidth_spinbox.setDecimals(2)
        self._pid_phase_bandwidth_spinbox.setRange(0.01, 5.0)
        self._pid_phase_bandwidth_spinbox.setSingleStep(0.1)
        self._pid_phase_bandwidth_spinbox.setValue(0.2)
        self._pid_phase_bandwidth_spinbox.setSuffix(" Hz")
        self._pid_phase_loop_gain_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_phase_loop_gain_spinbox.setDecimals(2)
        self._pid_phase_loop_gain_spinbox.setRange(0.02, 0.8)
        self._pid_phase_loop_gain_spinbox.setSingleStep(0.05)
        self._pid_phase_loop_gain_spinbox.setValue(0.2)
        self._pid_phase_dither_fraction_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._pid_phase_dither_fraction_spinbox.setDecimals(2)
        self._pid_phase_dither_fraction_spinbox.setRange(0.2, 8.0)
        self._pid_phase_dither_fraction_spinbox.setSingleStep(0.25)
        self._pid_phase_dither_fraction_spinbox.setValue(2.0)
        self._pid_phase_dither_fraction_spinbox.setSuffix(" % of period")

        self._pid_live_input_label = QtWidgets.QLabel("-- V", content)
        self._pid_filtered_input_label = QtWidgets.QLabel("-- V", content)
        self._pid_output_label = QtWidgets.QLabel("-- V", content)
        self._pid_bias_label = QtWidgets.QLabel("-- V", content)
        self._pid_applied_max_step_label = QtWidgets.QLabel("-- V/update", content)
        self._pid_error_label = QtWidgets.QLabel("-- V", content)
        self._pid_phase_error_estimate_label = QtWidgets.QLabel("--", content)
        self._pid_reference_residual_label = QtWidgets.QLabel("-- V", content)
        self._pid_curvature_label = QtWidgets.QLabel("--", content)
        self._pid_lock_state_label = QtWidgets.QLabel("Unknown", content)
        self._pid_status_label = QtWidgets.QLabel("Waiting for ADwin status", content)
        self._aom_group = QtWidgets.QGroupBox("AOM trigger blanking", content)
        self._aom_available = False
        aom_layout = QtWidgets.QFormLayout(self._aom_group)
        aom_layout.setContentsMargins(5, 3, 5, 3)
        aom_layout.setHorizontalSpacing(8)
        aom_layout.setVerticalSpacing(2)
        self._aom_armed_checkbox = QtWidgets.QCheckBox("Enable EVENT IN", content)
        self._aom_armed_checkbox.setEnabled(False)
        self._aom_delay_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._aom_delay_spinbox.setDecimals(0)
        # PySide2 on Windows can coerce Python ints through a 32-bit C long.
        aom_max_ns = 10e9
        self._aom_delay_spinbox.setRange(0.0, aom_max_ns)
        self._aom_delay_spinbox.setSingleStep(100)
        self._aom_delay_spinbox.setSuffix(" ns")
        self._aom_delay_spinbox.setToolTip(
            "0 uses the immediate trigger path. Positive short delays are rounded "
            "to 10 ns steps with a 100 ns minimum. Delays over 10,000 ns use the "
            "100 microsecond background timer."
        )
        self._aom_off_time_spinbox = QtWidgets.QDoubleSpinBox(content)
        self._aom_off_time_spinbox.setDecimals(0)
        self._aom_off_time_spinbox.setRange(100.0, aom_max_ns)
        self._aom_off_time_spinbox.setValue(1_000)
        self._aom_off_time_spinbox.setSingleStep(100)
        self._aom_off_time_spinbox.setSuffix(" ns")
        self._aom_off_time_spinbox.setToolTip(
            "Nominal DIO7 low time. Up to 10,000 ns uses a short ADwin wait; "
            "longer intervals use the 100 microsecond background timer."
        )
        self._aom_manual_checkbox = QtWidgets.QCheckBox("AOM on (DIO7 high)", content)
        self._aom_manual_checkbox.setChecked(True)
        self._aom_manual_checkbox.setEnabled(False)
        self._aom_status_label = QtWidgets.QLabel("Waiting for ADwin status", content)
        aom_layout.addRow(self._aom_armed_checkbox)
        aom_layout.addRow("Delay after trigger", self._aom_delay_spinbox)
        aom_layout.addRow("AOM off time", self._aom_off_time_spinbox)
        aom_layout.addRow("Manual state", self._aom_manual_checkbox)
        aom_layout.addRow("Status", self._aom_status_label)
        self._aom_group.setVisible(self._phase_lock_mode)
        self._pid_optimization_group = QtWidgets.QGroupBox(
            "PID optimization", content
        )
        optimization_layout = QtWidgets.QFormLayout(
            self._pid_optimization_group
        )
        optimization_layout.setContentsMargins(5, 3, 5, 3)
        optimization_layout.setHorizontalSpacing(8)
        optimization_layout.setVerticalSpacing(2)
        self._pid_optimization_variation = QtWidgets.QDoubleSpinBox(content)
        self._pid_optimization_variation.setRange(1.0, 50.0)
        self._pid_optimization_variation.setValue(10.0)
        self._pid_optimization_variation.setSuffix(" %")
        self._pid_optimization_evaluation = QtWidgets.QDoubleSpinBox(content)
        self._pid_optimization_evaluation.setRange(3.0, 60.0)
        self._pid_optimization_evaluation.setValue(
            30.0 if self._phase_lock_mode else 20.0 if self._peak_lock_mode else 8.0
        )
        self._pid_optimization_evaluation.setSuffix(" s")
        self._pid_optimization_settling = QtWidgets.QDoubleSpinBox(content)
        self._pid_optimization_settling.setRange(0.5, 15.0)
        self._pid_optimization_settling.setValue(
            5.0 if self._phase_lock_mode or self._peak_lock_mode else 2.0
        )
        self._pid_optimization_settling.setSuffix(" s")
        self._pid_optimization_rounds = QtWidgets.QSpinBox(content)
        self._pid_optimization_rounds.setRange(1, 5)
        self._pid_optimization_rounds.setValue(3 if self._peak_lock_mode else 2)
        self._pid_optimization_button = QtWidgets.QPushButton(
            "Start PID optimization", content
        )
        self._pid_optimization_button.setCheckable(True)
        self._pid_optimization_result = QtWidgets.QLabel(
            "Not yet optimized", content
        )
        self._pid_optimization_result.setWordWrap(True)
        optimization_layout.addRow(
            "Parameter variation", self._pid_optimization_variation
        )
        optimization_layout.addRow(
            "Evaluation per trial", self._pid_optimization_evaluation
        )
        optimization_layout.addRow(
            "Settling per trial", self._pid_optimization_settling
        )
        optimization_layout.addRow(
            "Maximum rounds", self._pid_optimization_rounds
        )
        optimization_layout.addRow(self._pid_optimization_button)
        optimization_layout.addRow("Progress", self._pid_optimization_result)
        self._pid_optimization_group.setVisible(
            self._phase_lock_mode or self._peak_lock_mode
        )
        cursor_text = (
            "Select resonance at scan cursor"
            if self._peak_lock_mode
            else ("Fit fringe and select phase" if self._phase_lock_mode
                  else "Use photodiode value at scan cursor")
        )
        self._pid_cursor_button = QtWidgets.QPushButton(cursor_text, content)
        self._pid_apply_button = QtWidgets.QPushButton("Apply PID parameters", content)
        self._pid_enable_button = QtWidgets.QPushButton("Enable PID", content)
        self._pid_enable_button.setCheckable(True)

        if self._peak_lock_mode:
            layout.addRow("Peak parameter source", self._pid_tuning_mode_combo)
            layout.addRow(self._pid_fit_rules_group)
        if self._phase_lock_mode:
            layout.addRow("Desired phase (0 deg = max)", self._pid_phase_spinbox)
            layout.addRow("Voltage edge margin", self._pid_edge_margin_spinbox)
            layout.addRow("Automatic tuning from fit", self._pid_phase_auto_tune_checkbox)
            layout.addRow("Target bandwidth (dithered)", self._pid_phase_bandwidth_spinbox)
            layout.addRow("Loop gain (dithered)", self._pid_phase_loop_gain_spinbox)
            layout.addRow(
                "Automatic dither size (dithered)", self._pid_phase_dither_fraction_spinbox
            )
            layout.addRow("Dither amplitude", self._pid_dither_spinbox)
            layout.addRow("Selected lock model", self._pid_phase_model_label)
        layout.addRow("P", self._pid_p_spinbox)
        layout.addRow("I", self._pid_i_spinbox)
        layout.addRow("D", self._pid_d_spinbox)
        layout.addRow("Update rate", self._pid_rate_spinbox)
        layout.addRow("Error filter cutoff", self._pid_filter_cutoff_spinbox)
        if self._phase_lock_mode:
            layout.addRow("Derivative filter cutoff", self._pid_derivative_cutoff_spinbox)
        layout.addRow("Max bias correction", self._pid_max_step_spinbox)
        if self._peak_lock_mode:
            layout.addRow("Average samples / position", self._pid_average_samples_spinbox)
            layout.addRow("Settling samples / position", self._pid_settle_samples_spinbox)
            layout.addRow("Capture ramp", self._pid_relock_ramp_spinbox)
            layout.addRow("Peak search half-width", self._pid_relock_travel_spinbox)
            layout.addRow("Dither amplitude", self._pid_dither_spinbox)
            layout.addRow("Peak transmission reference", self._pid_setpoint_spinbox)
        else:
            layout.addRow("Automatic relock", self._pid_auto_relock_checkbox)
            layout.addRow("Relock ramp", self._pid_relock_ramp_spinbox)
            layout.addRow("Min relock travel", self._pid_relock_travel_spinbox)
            layout.addRow(
                "Scan-fit intensity reference"
                if self._phase_lock_mode else "Setpoint",
                self._pid_setpoint_spinbox,
            )
        layout.addRow(self._pid_cursor_button)
        layout.addRow(self._pid_apply_button)
        layout.addRow(self._pid_enable_button)
        if self._phase_lock_mode or self._peak_lock_mode:
            layout.addRow(self._pid_optimization_group)
        if self._phase_lock_mode:
            layout.addRow(self._aom_group)
        layout.addRow("Detector raw", self._pid_live_input_label)
        layout.addRow("Detector filtered", self._pid_filtered_input_label)
        layout.addRow("DAC output", self._pid_output_label)
        if self._peak_lock_mode:
            layout.addRow("PID bias (dither center)", self._pid_bias_label)
            layout.addRow("Applied max bias step", self._pid_applied_max_step_label)
        layout.addRow(
            (
                "Peak-slope error" if self._peak_lock_mode
                else "Phase error (dimensionless)" if self._phase_lock_mode
                else "PID error"
            ),
            self._pid_error_label,
        )
        if self._phase_lock_mode:
            layout.addRow(
                "Estimated phase error",
                self._pid_phase_error_estimate_label,
            )
            layout.addRow(
                "Intensity-reference residual",
                self._pid_reference_residual_label,
            )
            self._pid_limit_label = QtWidgets.QLabel("--", content)
            self._pid_limit_label.setToolTip(
                "Fraction of ADwin PID updates limited since Enable PID or "
                "Apply PID parameters. Ramp and blanked intervals are excluded."
            )
            layout.addRow("Correction limits", self._pid_limit_label)
        if self._peak_lock_mode:
            layout.addRow("Peak curvature", self._pid_curvature_label)
        layout.addRow("Lock state", self._pid_lock_state_label)
        layout.addRow("State", self._pid_status_label)

        for widget in content.findChildren(QtWidgets.QAbstractSpinBox):
            widget.setMaximumHeight(22)
        for widget in content.findChildren(QtWidgets.QComboBox):
            widget.setMaximumHeight(22)
        for widget in content.findChildren(QtWidgets.QCheckBox):
            widget.setMaximumHeight(19)
        for widget in content.findChildren(QtWidgets.QPushButton):
            widget.setMaximumHeight(24)

        scroll_area = QtWidgets.QScrollArea(self._pid_dock)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarAlwaysOff
        )
        scroll_area.setWidget(content)
        self._pid_dock.setWidget(scroll_area)
        self._mw.addDockWidget(QtCore.Qt.RightDockWidgetArea, self._pid_dock)

        self._pid_cursor_button.clicked.connect(self.use_scan_cursor_setpoint)
        self._pid_phase_spinbox.valueChanged.connect(
            self._invalidate_phase_selection
        )
        self._pid_tuning_mode_combo.currentIndexChanged.connect(
            self._update_pid_tuning_mode
        )
        self._update_pid_tuning_mode()
        self._pid_apply_button.clicked.connect(self.apply_pid_parameters)
        self._pid_enable_button.toggled.connect(self.toggle_pid)
        self._pid_optimization_button.toggled.connect(
            self.toggle_pid_optimization
        )
        self._aom_armed_checkbox.toggled.connect(self._apply_aom_settings)
        self._aom_manual_checkbox.toggled.connect(self._apply_aom_settings)
        self._aom_delay_spinbox.editingFinished.connect(self._apply_aom_settings)
        self._aom_off_time_spinbox.editingFinished.connect(self._apply_aom_settings)

    @QtCore.Slot()
    def _apply_aom_settings(self):
        if not self._phase_lock_mode or not self._aom_available:
            return
        armed = self._aom_armed_checkbox.isChecked()
        self._aom_manual_checkbox.setEnabled(not armed)
        self.sigAomConfiguration.emit({
            "armed": armed,
            "trigger_delay": self._aom_delay_spinbox.value() / 1e9,
            "off_time": self._aom_off_time_spinbox.value() / 1e9,
            "manual_on": self._aom_manual_checkbox.isChecked(),
        })

    def _update_aom_status(self, status):
        self._aom_available = bool(status.get("aom_available", False))
        valid = self._aom_available and bool(status.get("aom_valid", False))
        trigger_count = int(status["aom_trigger_count"]) & 0xFFFFFFFF if valid else None
        self._update_event_trace(trigger_count)
        self._aom_armed_checkbox.setEnabled(valid)
        if not valid:
            self._aom_manual_checkbox.setEnabled(False)
            self._aom_status_label.setText(
                "AOM status unavailable" if self._aom_available
                else "EVENT IN disabled in hardware configuration"
            )
            return

        armed = bool(status["aom_armed"])
        manual_on = bool(status["aom_manual_on"])
        output_on = bool(status["aom_output_on"])
        state_text = {
            0: "Manual",
            1: "Armed; waiting for rising edge",
            2: "Trigger received; waiting for delay",
            3: "AOM off",
        }.get(status["aom_state"], "Unknown")
        for checkbox, checked in (
            (self._aom_armed_checkbox, armed),
            (self._aom_manual_checkbox, manual_on),
        ):
            previous = checkbox.blockSignals(True)
            checkbox.setChecked(checked)
            checkbox.blockSignals(previous)
        for spinbox, seconds in (
            (self._aom_delay_spinbox, status["aom_trigger_delay"]),
            (self._aom_off_time_spinbox, status["aom_off_time"]),
        ):
            if not spinbox.hasFocus():
                spinbox.setValue(seconds * 1e9)
        self._aom_manual_checkbox.setEnabled(not armed)
        self._aom_status_label.setText(
            f"{state_text}; DIO7 command {'HIGH' if output_on else 'LOW'}; "
            f"accepted triggers {trigger_count}"
        )

    def _create_detector_trace_dock(self):
        """Place the rolling detector trace between the two PLE plot docks."""
        self._detector_trace_dock = QtWidgets.QDockWidget(
            "Detector time trace (last 30 seconds)", self._mw
        )
        self._detector_trace_dock.setObjectName(
            f"{self._pid_dock_object_name}_detector_trace"
        )
        self._detector_trace_dock.setFeatures(
            QtWidgets.QDockWidget.AllDockWidgetFeatures
        )

        content = QtWidgets.QWidget(self._detector_trace_dock)
        content_layout = QtWidgets.QVBoxLayout(content)
        content_layout.setContentsMargins(6, 6, 6, 6)
        self._detector_trace_plot = pg.PlotWidget(content)
        self._detector_trace_plot.setMinimumHeight(160)
        self._detector_trace_plot.setLabel("bottom", "Time", units="s")
        self._detector_trace_plot.setLabel(
            "left", "Detector signal"
        )
        self._detector_trace_plot.setXRange(
            -self._DETECTOR_TRACE_DURATION, 0.0, padding=0.0
        )
        self._detector_trace_plot.enableAutoRange(axis="y", enable=True)
        self._detector_trace_plot.showGrid(x=True, y=True, alpha=0.25)
        self._detector_trace_plot.addLegend(offset=(10, 10))
        self._detector_trace_raw_curve = self._detector_trace_plot.plot(
            pen=pg.mkPen((120, 170, 255), width=1), name="raw"
        )
        self._detector_trace_filtered_curve = self._detector_trace_plot.plot(
            pen=pg.mkPen((255, 170, 0), width=2), name="filtered"
        )
        self._detector_target_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen((0, 220, 120), width=2),
            label="reference {value:.6g}",
            labelOpts={
                "position": 0.92,
                "color": (0, 220, 120),
                "fill": (30, 30, 30, 180),
            },
        )
        self._detector_target_line.setVisible(False)
        self._detector_trace_plot.addItem(self._detector_target_line)
        content_layout.addWidget(self._detector_trace_plot)

        plot_item = self._detector_trace_plot.getPlotItem()
        dac_color = "#d690ed"
        dac_axis = plot_item.getAxis("right")
        dac_axis.setLabel("DAC output", units="V", color=dac_color)
        dac_view = self._create_detector_trace_overlay(plot_item, dac_axis)
        self._detector_trace_dac_curve = pg.PlotDataItem(
            pen=pg.mkPen(dac_color, width=1), connect="finite"
        )
        dac_view.addItem(self._detector_trace_dac_curve)

        trace_controls = QtWidgets.QHBoxLayout()
        for label, curve in (
            ("Show raw", self._detector_trace_raw_curve),
            ("Show filtered", self._detector_trace_filtered_curve),
        ):
            checkbox = QtWidgets.QCheckBox(label, content)
            checkbox.setChecked(True)
            checkbox.toggled.connect(curve.setVisible)
            trace_controls.addWidget(checkbox)
        dac_checkbox = QtWidgets.QCheckBox("Show DAC voltage", content)
        dac_checkbox.toggled.connect(dac_axis.setVisible)
        dac_checkbox.toggled.connect(dac_view.setVisible)
        trace_controls.addWidget(dac_checkbox)
        if self._phase_lock_mode:
            self._add_event_trace(plot_item, trace_controls)
            if self._mw.channel_comboBox.findText("differential") >= 0:
                self._add_counter_traces(plot_item, trace_controls)
        trace_controls.addStretch()
        content_layout.addLayout(trace_controls)
        self._detector_trace_dock.setWidget(content)

        self._mw.addDockWidget(
            QtCore.Qt.LeftDockWidgetArea, self._detector_trace_dock
        )
        self._mw.splitDockWidget(
            self._mw.ple_data_dockWidget,
            self._detector_trace_dock,
            QtCore.Qt.Vertical,
        )
        self._mw.splitDockWidget(
            self._detector_trace_dock,
            self._mw.ple_matrix_dockWidget,
            QtCore.Qt.Vertical,
        )
        self._mw.resizeDocks(
            [
                self._mw.ple_data_dockWidget,
                self._detector_trace_dock,
                self._mw.ple_matrix_dockWidget,
            ],
            [360, 220, 300],
            QtCore.Qt.Vertical,
        )

    @staticmethod
    def _create_detector_trace_overlay(plot_item, axis):
        detector_view = plot_item.getViewBox()
        overlay = pg.ViewBox(enableMenu=False)
        plot_item.scene().addItem(overlay)
        overlay.setXLink(detector_view)
        overlay.setEnabled(False)
        overlay.setMouseEnabled(x=False, y=False)
        overlay.enableAutoRange(axis="y", enable=True)
        axis.linkToView(overlay)

        def sync_overlay():
            overlay.setGeometry(detector_view.mapRectToScene(detector_view.rect()))
            overlay.linkedViewChanged(detector_view, pg.ViewBox.XAxis)

        detector_view.sigResized.connect(sync_overlay)
        sync_overlay()
        axis.hide()
        overlay.hide()
        return overlay

    def _add_event_trace(self, plot_item, layout):
        self._event_trace_bins = deque()
        self._event_trace_last_sample = None
        self._event_trace_checkbox = QtWidgets.QCheckBox("Show EVENT IN trace")
        self._event_trace_checkbox.setToolTip(
            "Show accepted rising edges counted by the ADwin between status reads. "
            "Gaps indicate unavailable status."
        )
        layout.addWidget(self._event_trace_checkbox)

        event_color = "#53c8c0"
        event_axis = pg.AxisItem("right")
        event_axis.setLabel("EVENT IN (triggers/poll)", color=event_color)
        event_axis.setTextPen(event_color)
        # Add an outer right axis so EVENT IN can stay visible alongside DAC volts.
        plot_item.layout.addItem(event_axis, 2, 3)
        event_view = self._create_detector_trace_overlay(plot_item, event_axis)
        event_view.setYRange(-0.15, 1, padding=0)
        event_view.setLimits(yMin=-0.15, minYRange=1)
        event_view.enableAutoRange(axis="y", enable=True)
        self._event_trace_curve = pg.PlotDataItem(pen=pg.mkPen(event_color, width=2))
        event_view.addItem(self._event_trace_curve)
        self._event_trace_checkbox.toggled.connect(event_axis.setVisible)
        self._event_trace_checkbox.toggled.connect(event_view.setVisible)
        self._event_trace_checkbox.toggled.connect(self._draw_event_trace)

    def _add_counter_traces(self, plot_item, layout):
        self._counter_trace_axis = pg.AxisItem("right")
        self._counter_trace_axis.setLabel("SNSPD count rate", units="counts/s")
        plot_item.layout.addItem(self._counter_trace_axis, 2, 4)
        self._counter_trace_view = self._create_detector_trace_overlay(
            plot_item, self._counter_trace_axis
        )
        self._counter_trace_curves = []
        self._counter_trace_checkboxes = []
        for label, color in (("CNT1", "#e085b5"), ("CNT3", "#9ace70")):
            curve = pg.PlotDataItem(pen=pg.mkPen(color, width=1), connect="finite")
            self._counter_trace_view.addItem(curve)
            checkbox = QtWidgets.QCheckBox(f"Show {label}")
            checkbox.setStyleSheet(f"color: {color}")
            checkbox.setChecked(True)
            checkbox.hide()
            checkbox.toggled.connect(self._update_counter_trace_visibility)
            layout.addWidget(checkbox)
            self._counter_trace_curves.append(curve)
            self._counter_trace_checkboxes.append(checkbox)

    def _update_counter_trace_visibility(self):
        differential = self._detector_trace_mode == "differential"
        axis_visible = False
        for checkbox, curve in zip(self._counter_trace_checkboxes, self._counter_trace_curves):
            checkbox.setVisible(differential)
            visible = differential and checkbox.isChecked()
            curve.setVisible(visible)
            axis_visible |= visible
        self._counter_trace_view.setVisible(axis_visible)
        self._counter_trace_axis.setVisible(axis_visible)

    def _update_event_trace(self, trigger_count):
        now = time.monotonic()
        previous = self._event_trace_last_sample
        self._event_trace_last_sample = (
            None if trigger_count is None else (now, trigger_count)
        )
        cutoff = now - self._DETECTOR_TRACE_DURATION
        if previous is not None and trigger_count is not None:
            start, previous_count = previous
            if start >= cutoff and trigger_count >= previous_count:
                self._event_trace_bins.append((start, now, trigger_count - previous_count))

        while self._event_trace_bins and self._event_trace_bins[0][1] <= cutoff:
            self._event_trace_bins.popleft()
        if self._event_trace_checkbox.isChecked():
            self._draw_event_trace()

    def _draw_event_trace(self):
        now = time.monotonic()
        bins = np.asarray(self._event_trace_bins, dtype=float).reshape(-1, 3)
        x = bins[:, :2].ravel() - now
        y = np.repeat(bins[:, 2], 2)
        # Connect each interval and draw vertical steps only at shared endpoints.
        connect = np.ones(x.size, dtype=bool)
        connect[1:-1:2] = bins[:-1, 1] == bins[1:, 0]
        self._event_trace_curve.setData(x, y, connect=connect)

    @staticmethod
    def _new_pid_gain_spinbox():
        spinbox = QtWidgets.QDoubleSpinBox()
        spinbox.setDecimals(8)
        spinbox.setRange(-1.0e9, 1.0e9)
        spinbox.setSingleStep(0.01)
        return spinbox

    @staticmethod
    def _new_rule_spinbox(value, signed=False):
        spinbox = QtWidgets.QDoubleSpinBox()
        spinbox.setDecimals(6)
        spinbox.setRange(-1.0e6 if signed else 0.0, 1.0e6)
        spinbox.setSingleStep(0.1)
        spinbox.setValue(value)
        return spinbox

    @QtCore.Slot()
    def _invalidate_phase_selection(self):
        if self._phase_lock_mode:
            self._pid_phase_selected = False
            self._pid_phase_model_label.setText(
                "Phase changed: fit/apply the completed trace again"
            )

    @QtCore.Slot()
    def _update_pid_tuning_mode(self):
        if not self._peak_lock_mode:
            self._pid_fit_rules_group.setVisible(False)
            self._pid_cursor_button.setText(
                "Fit fringe and select phase" if self._phase_lock_mode
                else "Use photodiode value at scan cursor"
            )
            return
        fit_mode = self._pid_tuning_mode_combo.currentIndex() == 1
        self._pid_fit_rules_group.setVisible(fit_mode)
        self._pid_cursor_button.setText(
            "Use Lorentzian fit nearest cursor"
            if fit_mode
            else "Estimate resonance from scan near cursor"
        )

    def _pid_parameters(self):
        parameters = {
            "p": self._pid_p_spinbox.value(),
            "i": self._pid_i_spinbox.value(),
            "d": self._pid_d_spinbox.value(),
            "setpoint": self._pid_setpoint_spinbox.value(),
            "update_rate": float(self._pid_rate_spinbox.value()),
            "filter_cutoff": self._pid_filter_cutoff_spinbox.value(),
            "auto_relock": self._pid_auto_relock_checkbox.isChecked(),
            "relock_ramp_rate": self._pid_relock_ramp_spinbox.value(),
            "relock_min_travel": self._pid_relock_travel_spinbox.value(),
            "max_step": self._pid_max_step_spinbox.value(),
        }
        if self._peak_lock_mode:
            parameters.update(
                {
                    "capture_voltage": self._pid_capture_voltage,
                    "dither_amplitude": self._pid_dither_spinbox.value(),
                    "peak_polarity": self._pid_peak_polarity,
                    "average_samples": self._pid_average_samples_spinbox.value(),
                    "settle_samples": self._pid_settle_samples_spinbox.value(),
                    "auto_relock": False,
                }
            )
        elif self._phase_lock_mode:
            parameters["derivative_cutoff"] = self._pid_derivative_cutoff_spinbox.value()
            parameters.update(getattr(self, "_phase_lock_parameters", {
                "lock_mode": 0, "fringe_period": 0.0,
                "edge_margin": self._pid_edge_margin_spinbox.value(),
                "dither_amplitude": self._pid_dither_spinbox.value(),
                "desired_slope": 0.0,
            }))
            parameters["edge_margin"] = self._pid_edge_margin_spinbox.value()
            dither = self._pid_dither_spinbox.value()
            if (
                parameters.get("lock_mode") == 1
                and self._phase_lock_fit is not None
                and self._phase_lock_target is not None
            ):
                minimum_dither = self._scanning_logic.minimum_phase_dither(
                    self._phase_lock_fit, self._phase_lock_target
                )
                maximum_dither = 0.02 * self._phase_lock_fit["period"]
                dither = max(dither, min(minimum_dither, maximum_dither))
                if dither > self._pid_dither_spinbox.value():
                    self._pid_dither_spinbox.setValue(dither)
                    self._pid_status_label.setText(
                        "Dither raised to the scan-noise floor to avoid "
                        "noise-amplified PID steps"
                    )
            parameters["dither_amplitude"] = dither
        return parameters

    @QtCore.Slot(int)
    def _update_filter_cutoff_limit(self, update_rate):
        self._pid_filter_cutoff_spinbox.setMaximum(max(0.1, update_rate / 2.0))
        if self._phase_lock_mode:
            self._pid_derivative_cutoff_spinbox.setMaximum(update_rate / 2.0)
        if hasattr(self, "_pid_phase_bandwidth_spinbox"):
            self._pid_phase_bandwidth_spinbox.setMaximum(
                max(0.01, update_rate / 10.0)
            )

    @QtCore.Slot()
    def apply_pid_parameters(self):
        self.sigPidParametersChanged.emit(self._pid_parameters())

    @QtCore.Slot(bool)
    def toggle_pid(self, enable):
        if self._pid_optimization_active:
            self._pid_enable_button.blockSignals(True)
            self._pid_enable_button.setChecked(True)
            self._pid_enable_button.blockSignals(False)
            self._pid_status_label.setText(
                "Abort PID optimization before stopping the lock"
            )
            return
        if enable and ((self._peak_lock_mode and not self._pid_peak_selected) or (self._phase_lock_mode and not self._pid_phase_selected)):
            self._pid_enable_button.blockSignals(True)
            self._pid_enable_button.setChecked(False)
            self._pid_enable_button.blockSignals(False)
            self._pid_status_label.setText(
                "Fit the completed fringe scan and select a phase before enabling the lock" if self._phase_lock_mode else "Select a resonance with the scan cursor before enabling the lock"
            )
            return
        self._pid_status_label.setText("Starting PID..." if enable else "Stopping PID...")
        initial_output = None
        if enable:
            initial_output = self._scan_value_from_display(
                self._mw.ple_widget.target_point.value()
            )
        self._set_lock_plot_state(enable, initial_output)
        self.sigTogglePid.emit(enable, self._pid_parameters())

    @QtCore.Slot(bool)
    def toggle_pid_optimization(self, enable):
        if not (self._phase_lock_mode or self._peak_lock_mode):
            return
        if enable:
            selection_ready = (
                self._pid_phase_selected
                if self._phase_lock_mode else self._pid_peak_selected
            )
            if self._scan_running or not selection_ready:
                self._pid_optimization_button.blockSignals(True)
                self._pid_optimization_button.setChecked(False)
                self._pid_optimization_button.blockSignals(False)
                self._pid_status_label.setText(
                    "Fit the completed fringe and select a phase before optimization"
                    if self._phase_lock_mode
                    else "Select a cavity resonance before optimization"
                )
                return
            settings = {
                "variation": self._pid_optimization_variation.value() / 100.0,
                "evaluation_time": self._pid_optimization_evaluation.value(),
                "settling_time": self._pid_optimization_settling.value(),
                "max_rounds": self._pid_optimization_rounds.value(),
            }
            self._pid_optimization_active = True
            self._pid_optimization_button.setText("Abort and restore best")
            self._pid_optimization_result.setText("Starting optimizer...")
            self._set_lock_plot_state(
                True,
                self._scan_value_from_display(
                    self._mw.ple_widget.target_point.value()
                ),
            )
            self.sigStartPidOptimization.emit(self._pid_parameters(), settings)
        else:
            if self._pid_optimization_active:
                self._pid_optimization_result.setText(
                    "Aborting; restoring best parameters..."
                )
                self.sigStopPidOptimization.emit()

    def toggle_scan(self):
        if self._mw.actionToggle_scan.isChecked():
            # A fit belongs to the previous trace and must not be reused for a
            # newly acquired cavity scan.
            self.fit_result = None
            self._pid_peak_selected = False
            self._pid_phase_selected = False
            self.sigDoFit.emit(
                "No Fit", self._scanning_logic._channel, False
            )
            # Commit the exact visible green-line voltage before starting. This
            # also covers programmatic cursor moves that do not emit a drag-
            # finished signal in the base PLE GUI.
            target = self._scan_value_from_display(
                self._mw.ple_widget.target_point.value()
            )
            self.sigScannerTargetChanged.emit({self.scan_axis: target})
        super().toggle_scan()

    @staticmethod
    def _estimate_peak_lock_tuning(x_data, y_data, cursor_x, polarity):
        """Estimate conservative peak-lock settings around the selected resonance."""
        valid = np.isfinite(x_data) & np.isfinite(y_data)
        if np.count_nonzero(valid) < 7:
            return None

        x_values = np.asarray(x_data[valid], dtype=float)
        y_values = np.asarray(y_data[valid], dtype=float)
        order = np.argsort(x_values)
        x_values = x_values[order]
        y_values = y_values[order]
        signal = float(polarity) * y_values

        window = min(7, len(signal) if len(signal) % 2 else len(signal) - 1)
        half_window = window // 2
        padded = np.pad(signal, (half_window, half_window), mode="edge")
        smooth = np.convolve(padded, np.ones(window) / window, mode="valid")

        candidates = np.flatnonzero(
            (smooth[1:-1] >= smooth[:-2])
            & (smooth[1:-1] >= smooth[2:])
        ) + 1
        if not len(candidates):
            return None
        peak_index = int(candidates[np.argmin(np.abs(x_values[candidates] - cursor_x))])

        baseline = float(np.percentile(smooth, 10.0))
        peak_height = float(smooth[peak_index] - baseline)
        noise = float(1.4826 * np.median(np.abs(np.diff(smooth))))
        if peak_height <= max(1.0e-9, 5.0 * noise):
            return None

        half_height = baseline + peak_height / 2.0
        left = peak_index
        while left > 0 and smooth[left] > half_height:
            left -= 1
        right = peak_index
        while right < len(smooth) - 1 and smooth[right] > half_height:
            right += 1
        if left == 0 and smooth[left] > half_height:
            return None
        if right == len(smooth) - 1 and smooth[right] > half_height:
            return None

        def interpolate_crossing(index_a, index_b):
            x_a, x_b = x_values[index_a], x_values[index_b]
            y_a, y_b = smooth[index_a], smooth[index_b]
            if abs(y_b - y_a) < 1.0e-15:
                return float((x_a + x_b) / 2.0)
            fraction = (half_height - y_a) / (y_b - y_a)
            return float(x_a + fraction * (x_b - x_a))

        left_crossing = interpolate_crossing(left, left + 1)
        right_crossing = interpolate_crossing(right - 1, right)
        fwhm = right_crossing - left_crossing
        point_spacing = float(np.median(np.diff(x_values)))
        if not np.isfinite(fwhm) or fwhm <= 2.0 * point_spacing:
            return None

        # For a Lorentzian peak the normalized slope close to resonance is
        # approximately -8*x/FWHM^2. These deliberately conservative gains
        # give a small closed-loop correction per 20 Hz update. Live cavity
        # tests showed that 0.01*FWHM^2 retains ample stability margin while
        # tracking drift faster than the original 0.005 coefficient.
        p_gain = 0.01 * fwhm * fwhm
        i_gain = 10.0 * p_gain
        # Seed D with one update interval of derivative time. A zero seed is
        # a poor starting point for the bounded optimizer and provides no
        # damping during the first lock attempt.
        d_gain = p_gain / 20.0
        # Keep a correction small compared with the resonance width while
        # respecting the approximately 0.305 mV cavity-DAC resolution.
        max_step = float(np.clip(0.05 * fwhm, 0.0004, 0.0010))
        # The voltage of a piezo resonance can move noticeably between a
        # continuously moving scan and a subsequent static hold. Search a
        # window substantially wider than the linewidth before engaging the
        # small-signal dither lock. The hardware clamps this window to the
        # configured output limits.
        search_half_width = min(0.25, max(0.005, 10.0 * fwhm))
        other_peaks = candidates[candidates != peak_index]
        if len(other_peaks):
            neighbor_distance = float(
                np.min(np.abs(x_values[other_peaks] - x_values[peak_index]))
            )
            # Stay well inside the midpoint to the neighboring resonance.
            search_half_width = min(
                search_half_width,
                max(0.005, 0.4 * neighbor_distance),
            )
        return {
            "index": peak_index,
            "capture_voltage": float(x_values[peak_index]),
            "setpoint": float(y_values[peak_index]),
            "fwhm": float(fwhm),
            "p": float(p_gain),
            "i": float(i_gain),
            "d": float(d_gain),
            "dither_amplitude": float(max(0.001, 0.05 * fwhm)),
            "max_step": max_step,
            "search_half_width": float(search_half_width),
            "update_rate": 20,
            "filter_cutoff": 0.5,
        }

    def _lorentzian_fit_peak_tuning(self, cursor_voltage):
        """Create voltage-domain lock settings from the fitted peak nearest the cursor."""
        if self.fit_result is None or len(self.fit_result) != 2:
            raise ValueError("Run a Lorentzian fit on the completed scan first")
        fit_name, fit_result = self.fit_result
        if "lorentzian" not in str(fit_name).lower() or fit_result is None:
            raise ValueError("The active fit must be Lorentzian, double Lorentzian, or triple Lorentzian")

        params = fit_result.params
        center_keys = []
        if "center" in params:
            center_keys.append("center")
        center_keys.extend(
            sorted(
                (key for key in params if key.startswith("center_")),
                key=lambda key: int(key.rsplit("_", 1)[1]),
            )
        )
        if not center_keys:
            raise ValueError("The Lorentzian fit contains no peak center")

        cursor_display = self._display_value_from_scan_value(cursor_voltage)
        center_key = min(
            center_keys,
            key=lambda key: abs(float(params[key].value) - cursor_display),
        )
        suffix = center_key[len("center"):]
        sigma_key = f"sigma{suffix}"
        amplitude_key = f"amplitude{suffix}"
        if sigma_key not in params or amplitude_key not in params:
            raise ValueError("The selected Lorentzian component has incomplete parameters")

        center_display = float(params[center_key].value)
        fwhm_display = 2.0 * abs(float(params[sigma_key].value))
        if not np.isfinite(center_display) or not np.isfinite(fwhm_display) or fwhm_display <= 0:
            raise ValueError("The fitted Lorentzian center or linewidth is invalid")

        capture_voltage = self._scan_value_from_display(center_display)
        left_voltage = self._scan_value_from_display(center_display - fwhm_display / 2.0)
        right_voltage = self._scan_value_from_display(center_display + fwhm_display / 2.0)
        fwhm_voltage = abs(float(right_voltage - left_voltage))
        if not np.isfinite(fwhm_voltage) or fwhm_voltage <= 0:
            raise ValueError("The fitted linewidth could not be converted from Hz to volts")

        try:
            setpoint = float(np.asarray(fit_result.eval(x=np.asarray([center_display])))[0])
        except Exception:
            offset = float(params["offset"].value) if "offset" in params else 0.0
            setpoint = offset + float(params[amplitude_key].value)
        if not np.isfinite(setpoint):
            raise ValueError("The fitted peak transmission is invalid")

        p_gain = self._pid_fit_p_factor.value() * fwhm_voltage ** self._pid_fit_p_power.value()
        i_gain = self._pid_fit_i_factor.value() * fwhm_voltage ** self._pid_fit_i_power.value()
        d_gain = self._pid_fit_d_factor.value() * fwhm_voltage ** self._pid_fit_d_power.value()
        dither = max(0.001, self._pid_fit_dither_factor.value() * fwhm_voltage)
        max_step = float(np.clip(0.05 * fwhm_voltage, 0.0004, 0.0010))
        search_half_width = min(
            0.25,
            max(0.005, self._pid_fit_search_factor.value() * fwhm_voltage),
        )

        other_centers = [
            self._scan_value_from_display(float(params[key].value))
            for key in center_keys
            if key != center_key
        ]
        if other_centers:
            neighbor_distance = min(abs(value - capture_voltage) for value in other_centers)
            search_half_width = min(
                search_half_width,
                max(0.005, 0.4 * neighbor_distance),
            )

        return {
            "capture_voltage": float(capture_voltage),
            "setpoint": setpoint,
            "fwhm": float(fwhm_voltage),
            "p": float(p_gain),
            "i": float(i_gain),
            "d": float(d_gain),
            "dither_amplitude": float(dither),
            "max_step": max_step,
            "search_half_width": float(search_half_width),
            "update_rate": 20,
            "filter_cutoff": 0.5,
            "source": str(fit_name),
            "fitted_center_display": center_display,
            "fitted_fwhm_display": fwhm_display,
        }

    @QtCore.Slot()
    def use_scan_cursor_setpoint(self):
        if self._scan_running or self.scan_data is None:
            self._pid_status_label.setText("A completed scan is required")
            return

        channel = self._scanning_logic._channel
        if channel not in self.scan_data.data:
            self._pid_status_label.setText(f"Run a scan with {channel} selected first")
            return

        # Keep peak-lock tuning in physical volts even when the graph is
        # configured to display a relative-frequency x axis.
        x_data = np.linspace(
            self.scan_data.scan_range[0][0],
            self.scan_data.scan_range[0][1],
            int(self.scan_data.scan_resolution[0]),
        )
        y_data = np.asarray(self.scan_data.data[channel], dtype=float)
        cursor_x = self._scan_value_from_display(
            self._mw.ple_widget.target_point.value()
        )
        valid = np.isfinite(x_data) & np.isfinite(y_data)
        if not np.any(valid):
            self._pid_status_label.setText(f"The scan contains no valid {channel} samples")
            return

        valid_indices = np.flatnonzero(valid)
        nearest = valid_indices[np.argmin(np.abs(x_data[valid] - cursor_x))]
        measured_setpoint = float(y_data[nearest])
        tuning = None
        if self._peak_lock_mode:
            if self._pid_tuning_mode_combo.currentIndex() == 1:
                try:
                    tuning = self._lorentzian_fit_peak_tuning(cursor_x)
                except ValueError as error:
                    self._pid_status_label.setText(str(error))
                    return
            else:
                tuning = self._estimate_peak_lock_tuning(
                    x_data, y_data, cursor_x, self._pid_peak_polarity
                )
            if tuning is not None:
                measured_setpoint = tuning["setpoint"]

        if self._phase_lock_mode:
            self._pid_phase_selected = False
            try:
                fit_start = self._scanning_logic.interferometer_fit_start
                if fit_start is not None and cursor_x < fit_start:
                    raise ValueError(
                        "Move the green lock cursor to the right of the "
                        "cyan fit-start cursor"
                    )
                fit = self._scanning_logic.fit_interferometer_scan_region(
                    x_data, y_data
                )
                axis_range = self._scanning_logic.scanner_constraints.axes[self.scan_axis].value_range
                phase_target = self._scanning_logic.phase_lock_target(
                    fit, self._pid_phase_spinbox.value(), cursor_x, axis_range,
                    self._pid_edge_margin_spinbox.value()
                )
            except ValueError as error:
                self._pid_phase_selected = False
                self._pid_status_label.setText(str(error))
                return
            measured_setpoint = phase_target["setpoint"]
            slope = phase_target["desired_slope"]
            target_phase_radians = np.deg2rad(phase_target["target_phase"])
            target_sin = float(np.sin(target_phase_radians))
            target_cos = float(np.cos(target_phase_radians))
            direct_phase_lock = (
                abs(target_sin) >= self._DIRECT_PHASE_MIN_SINE
            )
            adwin_lock_mode = 2 if direct_phase_lock else 1
            mode = (
                "direct phase (no dither)"
                if direct_phase_lock
                else "dithered phase"
            )
            tuning = None
            if self._pid_phase_auto_tune_checkbox.isChecked():
                try:
                    rate = self._pid_rate_spinbox.value()
                    if direct_phase_lock:
                        tuning = self._scanning_logic.automatic_direct_phase_pid_tuning(
                            fit, rate
                        )
                    else:
                        tuning = self._scanning_logic.automatic_phase_pid_tuning(
                            fit,
                            phase_target,
                            rate,
                            self._pid_phase_bandwidth_spinbox.value(),
                            self._pid_phase_loop_gain_spinbox.value(),
                            self._pid_phase_dither_fraction_spinbox.value() / 100.0,
                            axis_range,
                        )
                except ValueError as error:
                    self._pid_phase_selected = False
                    self._pid_status_label.setText(str(error))
                    return
                self._pid_p_spinbox.setValue(tuning["p"])
                self._pid_i_spinbox.setValue(tuning["i"])
                self._pid_d_spinbox.setValue(tuning["d"])
                if direct_phase_lock:
                    self._pid_derivative_cutoff_spinbox.setValue(
                        tuning["derivative_cutoff"]
                    )
                else:
                    self._pid_dither_spinbox.setValue(tuning["dither_amplitude"])
                self._pid_filter_cutoff_spinbox.setValue(tuning["filter_cutoff"])
            else:
                self._pid_p_spinbox.setValue(abs(self._pid_p_spinbox.value()))
                self._pid_i_spinbox.setValue(abs(self._pid_i_spinbox.value()))
            fit_signal = fit["offset"] + fit["amplitude"] * np.cos(
                2.0 * np.pi * x_data / fit["period"] + fit["phase_offset"]
            )
            # The phase-selection fit has already succeeded. Reuse exactly
            # that result for the queued native PLE fit display instead of
            # fitting the noisy trace a second time.
            self._scanning_logic.set_interferometer_fit_seed(fit)
            self.sigDoFit.emit(
                "Interferometer sine", self._scanning_logic._channel, False
            )
            self._phase_lock_parameters = {
                "lock_mode": adwin_lock_mode,
                "fringe_period": fit["period"],
                "edge_margin": self._pid_edge_margin_spinbox.value(),
                "dither_amplitude": self._pid_dither_spinbox.value(),
                "desired_slope": slope,
                "phase_offset": fit["offset"],
                "phase_amplitude": fit["amplitude"],
                "phase_target_cos": target_cos,
                "phase_target_sin": target_sin,
            }
            if tuning is not None:
                tuning_source = "period-scaled" if direct_phase_lock else "auto"
                tuning_label = (
                    f", {tuning_source} P {tuning['p']:.3g}, I {tuning['i']:.3g}, "
                    f"D {tuning['d']:.3g}"
                    + (
                        ", DAC dither disabled"
                        if direct_phase_lock
                        else f", dither {tuning['dither_amplitude']:.3g} V"
                    )
                )
            else:
                tuning_label = (
                    ", manual gains, DAC dither disabled"
                    if direct_phase_lock
                    else ", manual gains/dither"
                )
            self._pid_phase_model_label.setText(
                f"{mode.capitalize()} lock; period {fit['period']:.5g} V"
                f"{tuning_label}; R2 {fit['r_squared']:.3f}"
            )
        if str(channel).lower() == "apd":
            setpoint_valid = (
                np.isfinite(measured_setpoint)
                and 0.0 <= measured_setpoint <= 1.0e9
            )
            invalid_setpoint_message = (
                "Selected APD target must be between 0 and 1e9 counts/s"
            )
        elif channel == "differential":
            setpoint_valid = np.isfinite(measured_setpoint) and -1.0 <= measured_setpoint <= 1.0
            invalid_setpoint_message = "Differential target must be between -1 and 1"
        else:
            minimum, maximum = self._scanning_logic.pid_input_range
            setpoint_valid = (
                np.isfinite(measured_setpoint)
                and minimum <= measured_setpoint <= maximum
            )
            invalid_setpoint_message = (
                "Cursor value is outside the configured ADC input range"
            )
        if not setpoint_valid:
            self._pid_phase_selected = False
            self._pid_status_label.setText(invalid_setpoint_message)
            return

        self._pid_setpoint_spinbox.setValue(measured_setpoint)
        if self._detector_trace_plot is not None:
            self._set_detector_trace_reference(
                measured_setpoint, str(channel).lower()
            )
        if self._phase_lock_mode:
            self._phase_lock_fit = dict(fit)
            self._phase_lock_target = dict(phase_target)
            self._phase_lock_parameters["setpoint"] = measured_setpoint
            self._pid_phase_selected = True
            capture = phase_target["capture_voltage"]
            display_capture = self._display_value_from_scan_value(capture)
            self._mw.ple_widget.target_point.setValue(display_capture)
            self._mw.ple_averaged_widget.target_point.setValue(display_capture)
            self.sigScannerTargetChanged.emit({self.scan_axis: capture})
        if self._peak_lock_mode:
            if tuning is None:
                self._pid_capture_voltage = float(x_data[nearest])
                tuning_text = "linewidth could not be estimated; keeping current gains"
            else:
                self._pid_capture_voltage = tuning["capture_voltage"]
                axis_range = self._scanning_logic.scanner_constraints.axes[
                    self.scan_axis
                ].value_range
                headroom = min(
                    self._pid_capture_voltage - axis_range[0],
                    axis_range[1] - self._pid_capture_voltage,
                )
                if headroom < 0.001:
                    self._pid_status_label.setText(
                        "Selected peak is too close to a voltage limit for dithering"
                    )
                    return
                dither = min(tuning["dither_amplitude"], headroom)
                self._pid_p_spinbox.setValue(tuning["p"])
                self._pid_i_spinbox.setValue(tuning["i"])
                self._pid_d_spinbox.setValue(tuning["d"])
                self._pid_dither_spinbox.setValue(dither)
                self._pid_max_step_spinbox.setValue(tuning["max_step"])
                self._pid_relock_travel_spinbox.setValue(
                    tuning["search_half_width"]
                )
                self._pid_rate_spinbox.setValue(tuning["update_rate"])
                self._pid_filter_cutoff_spinbox.setValue(tuning["filter_cutoff"])
                source = tuning.get("source", "scan estimate")
                tuning_text = (
                    f"{source}: FWHM {tuning['fwhm']:.4g} V, "
                    f"search +/-{tuning['search_half_width']:.3g} V, "
                    f"P {tuning['p']:.3g}, I {tuning['i']:.3g}, "
                    f"D {tuning['d']:.3g}, dither {dither:.3g} V, "
                    f"max step {tuning['max_step']:.3g} V"
                )
            self._pid_peak_selected = True
            self._pid_status_label.setText(
                f"Selected peak at {self._pid_capture_voltage:.6g} V "
                f"(transmission {measured_setpoint:.6g} V); {tuning_text}"
            )
        elif self._phase_lock_mode:
            self._pid_status_label.setText(
                f"Phase {phase_target['target_phase']:.1f} deg at "
                f"{phase_target['capture_voltage']:.6g} V; "
                f"{mode} model, fringe period {fit['period']:.6g} V; "
                f"fit R2 {fit['r_squared']:.3f}, robust noise "
                f"{fit['robust_noise']:.3g}{tuning_label}"
            )
        else:
            self._pid_status_label.setText(
                f"Setpoint from scan: {measured_setpoint:.6g} V at "
                f"{x_data[nearest]:.6g} V"
            )
        self.apply_pid_parameters()

    @QtCore.Slot(object)
    def pid_status_updated(self, status):
        valid = bool(status.get("valid", False))
        active = bool(status.get("active", False))
        if self._phase_lock_mode:
            limit_text = "--"
            samples = status.get("pid_updates", np.nan)
            step_hits = status.get("pid_step_limited", np.nan)
            rail_hits = status.get("pid_rail_limited", np.nan)
            if valid and np.all(np.isfinite([samples, step_hits, rail_hits])) and samples > 0:
                limit_text = (
                    f"Step {step_hits / samples:.1%} · Rail {rail_hits / samples:.1%} "
                    f"({samples:.0f} updates)"
                )
            self._pid_limit_label.setText(limit_text)
        if valid:
            plot_output = (
                status.get("capture_voltage")
                if self._peak_lock_mode
                else status.get("output_voltage")
            )
            self._set_lock_plot_state(active, plot_output)

        if self._phase_lock_mode:
            self._update_aom_status(status)

        if valid:
            if status.get("detector_mode") == "differential":
                raw = status.get("differential_raw", np.nan)
                filtered_input = status.get("differential_filtered", np.nan)
                self._pid_live_input_label.setText(self._format_number(raw))
                self._pid_filtered_input_label.setText(self._format_number(filtered_input))
                reference = float(status.get("setpoint", np.nan))
                self._pid_reference_residual_label.setText(
                    self._format_number(filtered_input - reference)
                )
            elif status.get("detector_mode") == "apd":
                filtered_input = float(
                    status.get("apd_filtered_rate", float("nan"))
                )
                self._pid_live_input_label.setText(
                    f"{status.get('apd_count_rate', float('nan')):.1f} counts/s"
                )
                self._pid_filtered_input_label.setText(
                    f"{filtered_input:.1f} counts/s"
                )
                reference = float(status.get("setpoint", float("nan")))
                self._pid_reference_residual_label.setText(
                    f"{filtered_input - reference:+.1f} counts/s"
                )
            else:
                filtered_input = float(
                    status.get("filtered_input_voltage", float("nan"))
                )
                self._pid_live_input_label.setText(
                    self._format_voltage(status.get("input_voltage"))
                )
                self._pid_filtered_input_label.setText(
                    self._format_voltage(filtered_input)
                )
                reference = float(status.get("setpoint", float("nan")))
                self._pid_reference_residual_label.setText(
                    self._format_voltage(filtered_input - reference)
                )
            self._update_detector_trace(status)
            self._pid_output_label.setText(
                self._format_voltage(status.get("output_voltage"))
            )
            if self._peak_lock_mode:
                self._pid_bias_label.setText(
                    self._format_voltage(status.get("capture_voltage"))
                )
                max_step = float(status.get("max_step", float("nan")))
                self._pid_applied_max_step_label.setText(
                    f"{max_step:.6f} V/update" if np.isfinite(max_step) else "-- V/update"
                )
                self._pid_error_label.setText(
                    self._format_number(status.get("error"))
                )
                self._pid_curvature_label.setText(
                    self._format_number(status.get("peak_curvature"))
                )
            else:
                error = float(status.get("error", float("nan")))
                self._pid_error_label.setText(
                    self._format_number(error)
                    if status.get("detector_mode") in ("apd", "differential")
                    else self._format_voltage(error)
                )
                if self._phase_lock_mode and np.isfinite(error):
                    phase_error = float(np.arcsin(np.clip(error, -1.0, 1.0)))
                    self._pid_phase_error_estimate_label.setText(
                        f"{phase_error:+.5f} rad "
                        f"({np.degrees(phase_error):+.2f} deg)"
                    )
                else:
                    self._pid_phase_error_estimate_label.setText("--")
            state_names = {
                0: "Idle (holding output)",
                1: "Scanning",
                2: "Scan complete (holding output)",
                3: "PID active",
                4: "Relocking",
                5: "Relock failed (holding output)",
                7: "Transferring to equivalent phase point",
                -1: "ADwin process error",
            }
            state = status.get("state")
            if active and not status.get("differential_valid", True):
                self._pid_status_label.setText("Holding output while differential input is unavailable")
            elif state == 7:
                direction = status.get("relock_direction", 0)
                self._pid_status_label.setText(
                    f"Phase transfer {'+' if direction > 0 else '-'} one fitted period"
                )
            elif state == 4:
                if self._peak_lock_mode:
                    self._pid_status_label.setText(
                        "Acquiring the selected peak locally before locking"
                    )
                else:
                    direction = status.get("relock_direction", 0)
                    destination = (
                        status.get("output_max", 5.0)
                        if direction > 0
                        else status.get("output_min", 0.0)
                    )
                    self._pid_status_label.setText(
                        f"Relocking: smooth ramp toward {destination:g} V"
                    )
            else:
                self._pid_status_label.setText(
                    state_names.get(state, "Unknown ADwin state")
                )
        else:
            self._pid_live_input_label.setText("-- V")
            self._pid_filtered_input_label.setText("-- V")
            self._pid_output_label.setText("-- V")
            self._pid_bias_label.setText("-- V")
            self._pid_applied_max_step_label.setText("-- V/update")
            self._pid_error_label.setText("-- V")
            self._pid_phase_error_estimate_label.setText("--")
            self._pid_reference_residual_label.setText("-- V")
            self._pid_curvature_label.setText("--")
            self._pid_status_label.setText("ADwin status read failed")

        if valid and not self._pid_widgets_initialized:
            self._pid_p_spinbox.setValue(status["p"])
            self._pid_i_spinbox.setValue(status["i"])
            self._pid_d_spinbox.setValue(status["d"])
            self._pid_setpoint_spinbox.setValue(status["setpoint"])
            self._pid_rate_spinbox.setValue(int(round(status["update_rate"])))
            self._pid_filter_cutoff_spinbox.setValue(status["filter_cutoff"])
            if self._phase_lock_mode:
                derivative_cutoff = status.get("derivative_cutoff", np.nan)
                if np.isfinite(derivative_cutoff) and derivative_cutoff > 0:
                    self._pid_derivative_cutoff_spinbox.setValue(derivative_cutoff)
            self._pid_max_step_spinbox.setValue(status["max_step"])
            self._pid_auto_relock_checkbox.setChecked(status["auto_relock"])
            self._pid_relock_ramp_spinbox.setValue(status["relock_ramp_rate"])
            self._pid_relock_travel_spinbox.setValue(
                status["relock_min_travel"]
            )
            if self._peak_lock_mode:
                self._pid_capture_voltage = status["capture_voltage"]
                self._pid_dither_spinbox.setValue(status["dither_amplitude"])
                self._pid_peak_polarity = status["peak_polarity"]
                self._pid_average_samples_spinbox.setValue(
                    status.get("average_samples", 8)
                )
                self._pid_settle_samples_spinbox.setValue(
                    status.get("settle_samples", 2)
                )
            self._pid_widgets_initialized = True

        if valid and self._peak_lock_mode:
            self._pid_capture_voltage = status.get(
                "capture_voltage", self._pid_capture_voltage
            )

        self._pid_enable_button.blockSignals(True)
        self._pid_enable_button.setChecked(active)
        self._pid_enable_button.setText("Disable PID (hold output)" if active else "Enable PID")
        self._pid_enable_button.blockSignals(False)

        self._pid_active = active
        self._mw.actionToggle_scan.setEnabled(not active)
        self._mw.channel_comboBox.setEnabled(
            not active and not self._scan_running and not self._pid_optimization_active
        )
        self._mw.constDoubleSpinBox.setEnabled(not active and not self._scan_running)
        self._mw.ple_widget.target_point.setMovable(
            not active and not self._scan_running
        )
        self._mw.ple_averaged_widget.target_point.setMovable(
            not active and not self._scan_running
        )
        self._pid_enable_button.setEnabled(
            valid
            and not self._scan_running
            and not self._pid_optimization_active
        )
        self._pid_cursor_button.setEnabled(
            not self._scan_running
            and self.scan_data is not None
            and not self._pid_optimization_active
        )
        if self._pid_optimization_active:
            self._pid_status_label.setText(
                self._pid_optimization_result.text()
            )

    def _set_detector_trace_reference(self, target, detector_mode):
        if self._detector_trace_plot is None or not np.isfinite(float(target)):
            return
        if detector_mode == "apd":
            label_format = "reference {value:.0f} counts/s"
        elif detector_mode == "differential":
            label_format = "reference {value:.4f}"
        else:
            label_format = "reference {value:.6f} V"
        self._detector_target_line.label.setFormat(label_format)
        self._detector_target_line.setValue(float(target))
        self._detector_target_line.setVisible(True)

    def _set_detector_trace_mode(self, detector_mode):
        if detector_mode == self._detector_trace_mode:
            return
        self._detector_trace_mode = detector_mode
        self._detector_trace_time.clear()
        self._detector_trace_raw.clear()
        self._detector_trace_filtered.clear()
        self._detector_trace_dac.clear()
        self._detector_trace_counts.clear()
        self._detector_trace_raw_curve.setData([], [])
        self._detector_trace_filtered_curve.setData([], [])
        self._detector_trace_dac_curve.setData([], [])
        if hasattr(self, "_counter_trace_curves"):
            for curve in self._counter_trace_curves:
                curve.setData([], [])
            self._update_counter_trace_visibility()
        self._detector_target_line.hide()
        if detector_mode == "differential":
            self._detector_trace_dock.setWindowTitle("Differential time trace (last 30 seconds)")
            self._detector_trace_plot.setLabel("left", "Normalized difference")
        elif detector_mode == "apd":
            self._detector_trace_dock.setWindowTitle(
                "APD time trace (last 30 seconds)"
            )
            self._detector_trace_plot.setLabel(
                "left", "APD count rate", units="counts/s"
            )
        else:
            self._detector_trace_dock.setWindowTitle(
                "Photodiode time trace (last 30 seconds)"
            )
            self._detector_trace_plot.setLabel(
                "left", "Photodiode signal", units="V"
            )

    def _update_detector_trace(self, status):
        """Keep 30 seconds of detector display data; nothing is persisted."""
        if self._detector_trace_plot is None:
            return
        detector_mode = str(status.get("detector_mode", "photodiode")).lower()
        self._set_detector_trace_mode(detector_mode)
        now = time.monotonic()
        if detector_mode == "differential":
            raw = float(status.get("differential_raw", np.nan))
            filtered = float(status.get("differential_filtered", np.nan))
            self._detector_trace_counts.append((status["cnt1_rate"], status["cnt3_rate"]))
        elif detector_mode == "apd":
            raw = float(status.get("apd_count_rate", np.nan))
            filtered = float(status.get("apd_filtered_rate", np.nan))
        else:
            raw = float(status.get("input_voltage", np.nan))
            filtered = float(status.get("filtered_input_voltage", np.nan))
        self._detector_trace_time.append(now)
        self._detector_trace_raw.append(raw)
        self._detector_trace_filtered.append(filtered)
        output_voltage = status.get("output_voltage")
        self._detector_trace_dac.append(
            np.nan if output_voltage is None else float(output_voltage)
        )
        while (
            self._detector_trace_time
            and now - self._detector_trace_time[0]
            > self._DETECTOR_TRACE_DURATION
        ):
            self._detector_trace_time.popleft()
            self._detector_trace_raw.popleft()
            self._detector_trace_filtered.popleft()
            self._detector_trace_dac.popleft()
            if detector_mode == "differential":
                self._detector_trace_counts.popleft()
        x = np.asarray(self._detector_trace_time, dtype=float) - now
        self._detector_trace_raw_curve.setData(
            x, np.asarray(self._detector_trace_raw)
        )
        self._detector_trace_filtered_curve.setData(
            x, np.asarray(self._detector_trace_filtered)
        )
        self._detector_trace_dac_curve.setData(
            x, np.asarray(self._detector_trace_dac)
        )
        if detector_mode == "differential":
            counts = np.asarray(self._detector_trace_counts, dtype=float)
            for curve, values in zip(self._counter_trace_curves, counts.T):
                curve.setData(x, values)
        target = status.get("setpoint")
        if target is not None and np.isfinite(float(target)) and (
            detector_mode != "differential" or self._pid_phase_selected
        ):
            self._set_detector_trace_reference(target, detector_mode)

    @staticmethod
    def _format_voltage(value):
        if value is None or not np.isfinite(value):
            return "-- V"
        return f"{float(value):.6f} V"

    @staticmethod
    def _format_number(value):
        if value is None or not np.isfinite(value):
            return "--"
        return f"{float(value):.6g}"

    @QtCore.Slot(str)
    def lock_state_updated(self, state):
        labels = {
            "inactive": "Inactive",
            "active": "Active",
            "relocking": "Relocking",
            "relock_failed": "Relock failed",
            "unknown": "Unknown",
        }
        self._pid_lock_state_label.setText(labels.get(state, str(state)))

    @QtCore.Slot(bool, bool, str)
    def pid_command_result(self, requested_enable, success, message):
        """Show command failures that would otherwise be hidden by polling."""
        if success:
            self._pid_status_label.setText(message)
            return
        self._pid_enable_button.blockSignals(True)
        self._pid_enable_button.setChecked(
            bool(self._pid_active) if hasattr(self, "_pid_active") else False
        )
        self._pid_enable_button.blockSignals(False)
        self._pid_status_label.setText(f"PID command failed: {message}")

    @QtCore.Slot(object)
    def pid_optimization_updated(self, update):
        active = bool(update.get("active", False))
        self._pid_optimization_active = active
        message = str(update.get("message", "PID optimization update"))
        score = update.get("score", update.get("best_score"))
        if score is not None and np.isfinite(float(score)):
            message += f"; score {float(score):.4g}"
        self._pid_optimization_result.setText(message)
        self._pid_status_label.setText(message)
        parameters = update.get("parameters")
        if parameters:
            self._pid_p_spinbox.setValue(float(parameters["p"]))
            self._pid_i_spinbox.setValue(float(parameters["i"]))
            self._pid_d_spinbox.setValue(float(parameters["d"]))
        self._pid_optimization_button.blockSignals(True)
        self._pid_optimization_button.setChecked(active)
        self._pid_optimization_button.setText(
            "Abort and restore best" if active else "Start PID optimization"
        )
        self._pid_optimization_button.blockSignals(False)
        for widget in (
            self._pid_optimization_variation,
            self._pid_optimization_evaluation,
            self._pid_optimization_settling,
            self._pid_optimization_rounds,
            self._pid_cursor_button,
            self._pid_apply_button,
        ):
            widget.setEnabled(not active)
        self._mw.actionToggle_scan.setEnabled(
            not active and not getattr(self, "_pid_active", False)
        )

    def scan_state_updated(self, is_running, scan_data=None, caller_id=None):
        was_running = getattr(self, "_scan_running", False)
        super().scan_state_updated(is_running, scan_data, caller_id)
        self._scan_running = bool(is_running)
        self._update_fit_start_lines(
            scan_data,
            reset=bool(is_running) and not was_running,
        )
        if hasattr(self, "_pid_enable_button"):
            self._mw.channel_comboBox.setEnabled(
                not self._scan_running and not getattr(self, "_pid_active", False)
                and not self._pid_optimization_active
            )
            self._pid_enable_button.setEnabled(
                not self._scan_running
                and not self._pid_optimization_active
            )
            self._pid_cursor_button.setEnabled(
                not self._scan_running
                and self.scan_data is not None
                and not self._pid_optimization_active
            )
            movable = not self._scan_running and not getattr(
                self, "_pid_active", False
            )
            self._mw.ple_widget.target_point.setMovable(movable)
            self._mw.ple_averaged_widget.target_point.setMovable(movable)
            for line in getattr(self, "_fit_start_lines", ()):
                line.setMovable(movable)

"""Reusable PLE-style scan and ADwin-local PID logic for a piezo actuator."""

import time
import threading
import numpy as np
from scipy.optimize import least_squares
from scipy.ndimage import median_filter
from PySide2 import QtCore

from qudi.core.configoption import ConfigOption
from qudi.logic.ple.ple_scanner_logic import PLEScannerLogic


class FiberStretcherLogic(PLEScannerLogic):
    """Reuse PLE scanning, averaging, fitting, and target-line behavior.

    By default the x axis is the physical piezo-drive voltage. A configured
    linear GHz/V scale can optionally present it as relative frequency while all
    hardware commands and PID capture positions remain in volts.
    """

    sigPidStatusUpdated = QtCore.Signal(object)
    sigLockStateChanged = QtCore.Signal(str)
    sigPidCommandResult = QtCore.Signal(bool, bool, str)
    sigPidOptimizationUpdated = QtCore.Signal(object)

    LOCK_INACTIVE = "inactive"
    LOCK_ACTIVE = "active"
    LOCK_RELOCKING = "relocking"
    LOCK_RELOCK_FAILED = "relock_failed"
    LOCK_UNKNOWN = "unknown"

    _detector_claim_lock = threading.RLock()
    _detector_claims = {}

    @staticmethod
    def fit_interferometer_trace(voltage, signal):
        """Fit offset + amplitude*cos(2*pi*V/period + phase)."""
        voltage = np.asarray(voltage, dtype=float)
        signal = np.asarray(signal, dtype=float)
        valid = np.isfinite(voltage) & np.isfinite(signal)
        voltage, signal = voltage[valid], signal[valid]
        if voltage.size < 12 or np.ptp(voltage) <= 0:
            raise ValueError("A completed scan with at least 12 points is required")
        order = np.argsort(voltage)
        voltage, signal = voltage[order], signal[order]
        spacing = float(np.median(np.diff(voltage)))
        filter_size = max(3, min(21, 2 * (voltage.size // 300) + 1))
        smoothed_signal = median_filter(signal, size=filter_size, mode="nearest")
        centered = smoothed_signal - np.median(smoothed_signal)
        window = np.hanning(voltage.size)
        spectrum = np.abs(np.fft.rfft(centered * window))
        frequencies = np.fft.rfftfreq(voltage.size, spacing)
        spectrum[0] = 0.0
        index = int(np.argmax(spectrum))
        if index == 0 or frequencies[index] <= 0 or np.ptp(signal) <= 0:
            raise ValueError("Could not estimate a measurable fringe period")
        period0 = 1.0 / frequencies[index]
        robust_span = float(
            np.nanpercentile(smoothed_signal, 95)
            - np.nanpercentile(smoothed_signal, 5)
        )
        amplitude0 = max(robust_span / 2.0, np.finfo(float).eps)
        angular0 = 2.0 * np.pi / period0
        design = np.column_stack(
            (
                np.ones(voltage.size),
                np.cos(angular0 * voltage),
                np.sin(angular0 * voltage),
            )
        )
        offset0, cosine0, sine0 = np.linalg.lstsq(
            design, signal, rcond=None
        )[0]
        amplitude0 = max(
            float(np.hypot(cosine0, sine0)),
            amplitude0,
            np.finfo(float).eps,
        )
        phase0 = float(np.arctan2(-sine0, cosine0))
        def residual(values):
            offset, amplitude, period, phase = values
            return offset + amplitude * np.cos(2.0 * np.pi * voltage / period + phase) - signal
        span = float(np.ptp(voltage))
        initial_noise = 1.4826 * np.median(
            np.abs(signal - smoothed_signal)
        )
        result = least_squares(
            residual,
            (float(offset0), amplitude0, period0, phase0),
            bounds=(
                (-np.inf, 0.0, max(2.0 * spacing, span / voltage.size), -8.0 * np.pi),
                (np.inf, np.inf, 4.0 * span, 8.0 * np.pi),
            ),
            loss="soft_l1",
            f_scale=max(
                float(initial_noise),
                0.01 * amplitude0,
                np.finfo(float).eps,
            ),
        )
        if not result.success:
            raise ValueError("The sinusoidal fit did not converge")
        offset, amplitude, period, phase = map(float, result.x)
        fit_residual = residual(result.x)
        rms = float(np.sqrt(np.mean(np.square(fit_residual))))
        robust_noise = float(
            1.4826 * np.median(np.abs(fit_residual - np.median(fit_residual)))
        )
        signal_variance = float(np.sum(np.square(signal - np.mean(signal))))
        r_squared = (
            1.0 - float(np.sum(np.square(fit_residual))) / signal_variance
            if signal_variance > 0.0 else 0.0
        )
        if amplitude <= max(0.03 * robust_span, np.finfo(float).eps):
            raise ValueError("The fitted fringe amplitude is negligible")
        if r_squared < 0.05:
            raise ValueError("The scan is not sufficiently sinusoidal for phase locking")
        return {
            "offset": offset,
            "amplitude": amplitude,
            "period": period,
            "phase_offset": phase,
            "rms": rms,
            "robust_noise": robust_noise,
            "r_squared": r_squared,
        }

    @staticmethod
    def phase_lock_target(fit, phase_degrees, reference_voltage, limits, edge_margin):
        """Select the equivalent requested phase nearest the cursor."""
        period = float(fit["period"])
        phase = np.deg2rad(float(phase_degrees) % 360.0)
        base = (phase - float(fit["phase_offset"])) * period / (2.0 * np.pi)
        low, high = map(float, limits)
        margin = float(edge_margin)
        n_min = int(np.ceil((low + margin - base) / period))
        n_max = int(np.floor((high - margin - base) / period))
        if n_min > n_max:
            raise ValueError("No equivalent phase point remains inside the edge margin")
        candidates = base + period * np.arange(n_min, n_max + 1)
        capture = float(candidates[np.argmin(np.abs(candidates - reference_voltage))])
        setpoint = float(fit["offset"] + fit["amplitude"] * np.cos(phase))
        slope = float(-fit["amplitude"] * 2.0 * np.pi / period * np.sin(phase))
        curvature = float(
            -fit["amplitude"] * (2.0 * np.pi / period) ** 2 * np.cos(phase)
        )
        return {
            "capture_voltage": capture,
            "setpoint": setpoint,
            "desired_slope": slope,
            "curvature": curvature,
            "lock_mode": "phase",
            "target_phase": float(phase_degrees) % 360.0,
        }

    @staticmethod
    def automatic_direct_phase_pid_tuning(fit, update_rate):
        """Scale the live-tuned quadrature gains to the fitted V/fringe."""
        period = float(fit["period"])
        update_rate = float(update_rate)
        if not np.isfinite(period) or period <= 0.0:
            raise ValueError("The fitted fringe period must be positive and finite.")
        if not 1.0 <= update_rate <= 10000.0:
            raise ValueError("PID update rate must be between 1 Hz and 10000 Hz.")

        # Live tuning at 90 degrees, 20 Hz and a measured 0.40615 V fringe.
        # The ADwin error is already normalized by detector amplitude.
        # V/fringe scaling keeps the correction in phase units comparable.
        scale = period / 0.40615
        return {
            "p": 0.050 * scale,
            "i": 0.115 * scale,
            "d": 0.16160282 * scale,
            "filter_cutoff": min(0.70, update_rate / 4.0),
            "derivative_cutoff": min(0.30, update_rate / 4.0),
        }

    @staticmethod
    def automatic_phase_pid_tuning(
        fit, phase_target, update_rate, bandwidth, loop_gain,
        dither_fraction, output_limits
    ):
        """Return conservative scan-derived gains for dithered phase locking."""
        update_rate = float(update_rate)
        bandwidth = float(bandwidth)
        loop_gain = float(loop_gain)
        if not 1.0 <= update_rate <= 10000.0:
            raise ValueError("PID update rate must be between 1 Hz and 10000 Hz")
        if not 0.01 <= bandwidth <= update_rate / 10.0:
            raise ValueError("Target bandwidth must be at most one tenth of the update rate")
        if not 0.02 <= loop_gain <= 0.8:
            raise ValueError("Automatic loop gain must be between 0.02 and 0.8")
        period = float(fit["period"])
        voltage_per_radian = period / (2.0 * np.pi)
        p_gain = loop_gain * voltage_per_radian
        i_gain = bandwidth * period
        # The ADwin applies D to d(error)/dt, so D/P has units of seconds.
        # This interferometer needs strong derivative damping; the previous
        # 0.1/(2*pi*bw) seed was roughly two orders of magnitude below the
        # experimentally stable range and gave the optimizer a poor start.
        derivative_time = 2.5 / bandwidth
        d_gain = p_gain * derivative_time
        noise_limited_dither = FiberStretcherLogic.minimum_phase_dither(
            fit, phase_target
        )
        dither = max(float(dither_fraction) * period, noise_limited_dither)
        capture = float(phase_target["capture_voltage"])
        low, high = map(float, output_limits)
        headroom = min(capture - low, high - capture)
        dither = float(np.clip(dither, 0.001, min(0.02 * period, 0.8 * headroom)))
        filter_cutoff = float(np.clip(2.0 * bandwidth, 0.1, update_rate / 4.0))
        return {
            "p": p_gain,
            "i": i_gain,
            "d": d_gain,
            "dither_amplitude": dither,
            "filter_cutoff": filter_cutoff,
            "bandwidth": bandwidth,
            "loop_gain": loop_gain,
            "minimum_dither": noise_limited_dither,
        }

    @staticmethod
    def minimum_phase_dither(fit, phase_target):
        """Return a dither floor from fringe amplitude and measured noise.

        The previous curvature-based rule diverged at quadrature, where the
        fringe curvature is zero but the slope (and therefore the available
        phase information) is maximal.  Estimate the probe excursion needed
        for a four-sigma endpoint difference instead.
        """
        noise = max(float(fit.get("robust_noise", 0.0)), 0.0)
        amplitude = max(abs(float(fit["amplitude"])), np.finfo(float).eps)
        period = float(fit["period"])
        maximum_phase_excursion = 2.0 * np.pi * 0.02
        phase_excursion = np.arcsin(
            np.clip(4.0 * noise / amplitude, 0.0, np.sin(maximum_phase_excursion))
        )
        return float(period * phase_excursion / (2.0 * np.pi))

    _scan_repeats = ConfigOption(name="scan_repeats", default=1)
    _ghz_per_volt = ConfigOption(name="ghz_per_volt", default=None, missing="nothing")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pid_status_timer = None
        self._lock_state = self.LOCK_UNKNOWN
        self._pending_interferometer_fit = None
        self._interferometer_fit_start = None
        self._pid_optimizer = None
        self._claimed_detector_resources = frozenset()

    def on_activate(self):
        self._relative_frequency_hz_per_volt = self._validated_frequency_scale()
        super().on_activate()
        if "Interferometer sine" not in self._fit_config_model.configuration_names:
            self._fit_config_model.add_configuration(
                "Interferometer sine", "Sine"
            )
        repeats = int(self._scan_repeats)
        if repeats < 1:
            raise ValueError("scan_repeats must be at least 1.")
        self._number_of_repeats = repeats
        self._repeated = 0
        self.display_repeated = 0

        # Status variables can contain values saved with an older hardware
        # constraint. Clip them here so a formerly valid scan speed (for
        # example 10 V/s) cannot make the first scan silently fail after the
        # configured range has been tightened.
        self.set_scan_range(dict(self._scan_ranges))
        self.set_scan_resolution(dict(self._scan_resolution))
        self.set_scan_frequency(dict(self._scan_frequency))
        selected, message = self._select_detector(self._channel)
        if not selected:
            self.log.warning(message)
            self._select_detector("photodiode")

        self._pid_status_timer = QtCore.QTimer()
        self._pid_status_timer.setInterval(200)
        self._pid_status_timer.timeout.connect(
            self.poll_pid_status, QtCore.Qt.QueuedConnection
        )
        self._pid_status_timer.start()
        self.poll_pid_status()

    def set_interferometer_fit_seed(self, fit):
        """Cache the successful GUI fit for the queued native fit display."""
        self._pending_interferometer_fit = dict(fit)

    def set_interferometer_fit_start(self, value):
        """Set the displayed x coordinate from which fringe fitting begins."""
        value = float(value)
        self._interferometer_fit_start = value if np.isfinite(value) else None
        self._pending_interferometer_fit = None

    @property
    def interferometer_fit_start(self):
        return self._interferometer_fit_start

    def _interferometer_fit_region(self, x_data, y_data):
        """Return finite samples at or to the right of the manual fit cursor."""
        x_data = np.asarray(x_data, dtype=float)
        y_data = np.asarray(y_data, dtype=float)
        valid = np.isfinite(x_data) & np.isfinite(y_data)
        if self._interferometer_fit_start is not None:
            valid &= x_data >= self._interferometer_fit_start
        if np.count_nonzero(valid) < 12:
            raise ValueError(
                "Move the fit-start cursor left: at least 12 scan points "
                "are required to fit the fringe"
            )
        return x_data[valid], y_data[valid]

    def fit_interferometer_scan_region(self, x_data, y_data):
        """Fit only the scan section selected by the manual fit-start cursor."""
        fit_x, fit_y = self._interferometer_fit_region(x_data, y_data)
        return self.fit_interferometer_trace(fit_x, fit_y)

    def _seed_native_interferometer_fit(self, fit):
        """Seed the standard Qudi Sine fit from the robust fringe estimate."""
        config = self._fit_config_model.get_configuration_by_name(
            "Interferometer sine"
        )
        parameters = config.default_parameters
        period = float(fit["period"])
        phase = float(fit["phase_offset"]) + np.pi / 2.0
        phase = (phase + np.pi) % (2.0 * np.pi) - np.pi
        amplitude = float(fit["amplitude"])
        parameters["offset"].set(value=float(fit["offset"]), vary=True)
        parameters["amplitude"].set(
            value=amplitude,
            min=max(0.0, 0.2 * amplitude),
            max=max(2.0 * amplitude, np.finfo(float).eps),
            vary=True,
        )
        parameters["frequency"].set(
            value=1.0 / period,
            min=0.5 / period,
            max=1.5 / period,
            vary=True,
        )
        parameters["phase"].set(
            value=phase, min=-np.pi, max=np.pi, vary=True
        )
        config.estimator = None
        config.custom_parameters = parameters

    @QtCore.Slot(str, str, bool)
    def do_fit(self, fit_config, channel, averaged=False):
        if fit_config != "Interferometer sine":
            return super().do_fit(fit_config, channel, averaged)
        if self.scan_data is None:
            return
        y_data = (
            self.get_average(self.scan_data)[self._channel]
            if averaged else self.scan_data.data[self._channel]
        )
        x_data = self.get_scan_x_data(self.scan_data)
        try:
            fit_x, fit_y = self._interferometer_fit_region(x_data, y_data)
            robust_fit = self._pending_interferometer_fit
            self._pending_interferometer_fit = None
            if robust_fit is None:
                robust_fit = self.fit_interferometer_trace(fit_x, fit_y)
            self._seed_native_interferometer_fit(robust_fit)
            fit_name, fit_result = self._fit_container.fit_data(
                fit_config, fit_x, fit_y
            )
        except Exception:
            self.log.exception("Interferometer sine fitting failed:")
            return
        self._fit_results[self._channel] = (fit_name, fit_result)
        self.sigFitUpdated.emit(
            self._fit_results[self._channel], self._channel
        )

    def _validated_frequency_scale(self):
        """Return the optional positive relative-frequency scale in Hz/V."""
        if self._ghz_per_volt is None:
            return None
        try:
            ghz_per_volt = float(self._ghz_per_volt)
        except (TypeError, ValueError) as error:
            raise ValueError("ghz_per_volt must be a positive numeric value.") from error
        if not np.isfinite(ghz_per_volt) or ghz_per_volt <= 0:
            raise ValueError("ghz_per_volt must be a positive finite value.")
        return ghz_per_volt * 1e9

    @property
    def has_relative_frequency_axis(self):
        return self._relative_frequency_hz_per_volt is not None

    def _relative_frequency_origin(self, scan_data=None):
        """Use the global scanner-range minimum as the fixed 0 Hz origin."""
        axis = self.scanner_constraints.axes[self._scan_axis]
        return float(axis.min_value)

    def get_scan_x_data(self, scan_data=None):
        if not self.has_relative_frequency_axis:
            return super().get_scan_x_data(scan_data)
        if scan_data is None:
            scan_range = self.scan_ranges[self._scan_axis]
            resolution = int(self.scan_resolution[self._scan_axis])
        else:
            scan_range = scan_data.scan_range[0]
            resolution = int(scan_data.scan_resolution[0])
        voltage_axis = np.linspace(scan_range[0], scan_range[1], resolution)
        return (
            voltage_axis - self._relative_frequency_origin(scan_data)
        ) * self._relative_frequency_hz_per_volt

    def get_scan_x_range(self, scan_data=None):
        if not self.has_relative_frequency_axis:
            return super().get_scan_x_range(scan_data)
        x_data = self.get_scan_x_data(scan_data)
        return float(x_data[0]), float(x_data[-1])

    def get_scan_x_label(self):
        if self.has_relative_frequency_axis:
            return "Relative frequency", "Hz"
        return super().get_scan_x_label()

    def display_to_scan_value(self, value):
        if not self.has_relative_frequency_axis:
            return super().display_to_scan_value(value)
        return float(
            self._relative_frequency_origin()
            + float(value) / self._relative_frequency_hz_per_volt
        )

    def scan_value_to_display(self, value):
        if not self.has_relative_frequency_axis:
            return super().scan_value_to_display(value)
        return float(
            (float(value) - self._relative_frequency_origin())
            * self._relative_frequency_hz_per_volt
        )

    def get_frequency_calibration_metadata(self):
        if not self.has_relative_frequency_axis:
            return super().get_frequency_calibration_metadata()
        return {
            "frequency_axis_mode": "linear_relative_hz",
            "frequency_axis_label": "Relative frequency",
            "frequency_axis_unit": "Hz",
            "frequency_axis_origin_voltage": self._relative_frequency_origin(),
            "frequency_axis_hz_per_volt": self._relative_frequency_hz_per_volt,
        }

    def on_deactivate(self):
        if self._pid_optimizer is not None:
            self.stop_pid_optimization()
        if self._pid_status_timer is not None:
            self._pid_status_timer.stop()
            self._pid_status_timer.timeout.disconnect(self.poll_pid_status)
            self._pid_status_timer = None
        if self._scanner().is_pid_active():
            self._scanner().stop_pid()
        self._release_detector_resource()
        self._set_lock_state(self.LOCK_INACTIVE)
        super().on_deactivate()

    @property
    def lock_state(self):
        """Current ADwin lock state for GUIs and other Qudi logic modules."""
        return self._lock_state

    def _set_lock_state(self, state):
        if state != self._lock_state:
            self._lock_state = state
            self.sigLockStateChanged.emit(state)

    def _update_lock_state(self, status):
        if not status.get("valid", False):
            state = self.LOCK_UNKNOWN
        elif status.get("state") == 3:
            state = self.LOCK_ACTIVE
        elif status.get("state") in (4, 7):
            state = self.LOCK_RELOCKING
        elif status.get("state") == 5:
            state = self.LOCK_RELOCK_FAILED
        else:
            state = self.LOCK_INACTIVE
        self._set_lock_state(state)

    @property
    def pid_input_range(self):
        return self._scanner().pid_input_range

    @property
    def pid_mode(self):
        return self._scanner().pid_mode

    @property
    def scan_rate_unit(self):
        return self._scanner().scan_rate_unit

    @property
    def pid_relock_travel_range(self):
        return self._scanner().pid_relock_travel_range

    @QtCore.Slot(object)
    def apply_pid_parameters(self, parameters):
        success = self._scanner().configure_pid(parameters)
        self.poll_pid_status()
        return success

    def set_detector_channel(self, channel):
        """Apply the GUI detector selection even while no PID is running."""
        return self._select_detector(channel)

    def _select_detector(self, channel, for_lock=False):
        scanner = self._scanner()
        if channel not in self.scanner_channels:
            return False, "The requested detector is unavailable"
        resources = frozenset(
            resource for resource in scanner.detector_resources(channel)
            if for_lock or resource[0] == "counter"
        )
        with self._detector_claim_lock:
            if channel == self._channel and scanner.is_pid_active():
                resources |= self._claimed_detector_resources
            for kind, index in sorted(resources):
                owner = self._detector_claims.get((kind, index))
                if owner is not None and owner is not self:
                    return False, f"{kind.upper()} {index} is already selected in the other scanner"
            if not scanner.set_detector_mode(channel):
                return False, "Could not select the detector while a scan or lock is active"
            for resource in self._claimed_detector_resources - resources:
                self._detector_claims.pop(resource, None)
            for resource in resources:
                self._detector_claims[resource] = self
            self._claimed_detector_resources = resources
            self._channel = channel
        return True, ""

    def _release_detector_resource(self, keep_counters=False):
        with self._detector_claim_lock:
            keep = frozenset(
                resource for resource in self._claimed_detector_resources
                if keep_counters and resource[0] == "counter"
            )
            for resource in self._claimed_detector_resources - keep:
                self._detector_claims.pop(resource, None)
            self._claimed_detector_resources = keep

    @QtCore.Slot(bool, object)
    def toggle_pid(self, enable, parameters=None):
        if enable:
            claimed, claim_message = self._select_detector(self._channel, for_lock=True)
            if not claimed:
                self.log.error(claim_message)
                success = False
                message = claim_message
            elif self.module_state() != "idle":
                self._release_detector_resource(keep_counters=True)
                self.log.error("Cannot start the PID while a scan is running.")
                success = False
                message = "Cannot start the PID while a scan is running"
            else:
                success = self._scanner().start_pid(parameters)
                if not success:
                    self._release_detector_resource(keep_counters=True)
                message = (
                    "PID started"
                    if success
                    else "ADwin did not accept the PID start command"
                )
        else:
            success = self._scanner().stop_pid()
            if success:
                self._release_detector_resource(keep_counters=True)
            message = (
                "PID stopped (holding output)"
                if success
                else "ADwin did not accept the PID stop command"
            )
        self.poll_pid_status()
        self.sigPidCommandResult.emit(bool(enable), bool(success), message)
        return success

    @QtCore.Slot()
    def poll_pid_status(self):
        status = self._scanner().get_pid_status()
        self._update_lock_state(status)
        self.sigPidStatusUpdated.emit(status)
        self._update_pid_optimization(status)

    @QtCore.Slot(object)
    def configure_aom(self, settings):
        """Forward non-real-time GUI settings to the ADwin-local AOM handler."""
        success = self._scanner().configure_aom(
            settings.get("armed", False),
            settings.get("trigger_delay", 0.0),
            settings.get("off_time", 1e-6),
            settings.get("manual_on", True),
        )
        if not success:
            self.log.error("The ADwin rejected the fiber AOM configuration.")
        self.poll_pid_status()
        return success

    @QtCore.Slot(object, object)
    def start_pid_optimization(self, parameters, settings):
        """Tune P, D, then I using bounded closed-loop coordinate trials."""
        if self._pid_optimizer is not None:
            self.sigPidOptimizationUpdated.emit({
                "active": True,
                "message": "PID optimization is already running",
            })
            return False
        try:
            evaluation_time = float(settings.get("evaluation_time", 8.0))
            settling_time = float(settings.get("settling_time", 2.0))
            variation = float(settings.get("variation", 0.10))
            max_rounds = int(settings.get("max_rounds", 2))
        except (TypeError, ValueError):
            self.sigPidOptimizationUpdated.emit({
                "active": False,
                "failed": True,
                "message": "Invalid PID optimization settings",
            })
            return False
        if not (3.0 <= evaluation_time <= 60.0):
            return self._optimization_start_failed(
                "Evaluation time must be between 3 and 60 seconds"
            )
        if not (0.5 <= settling_time <= 15.0):
            return self._optimization_start_failed(
                "Settling time must be between 0.5 and 15 seconds"
            )
        if not (0.01 <= variation <= 0.5) or not (1 <= max_rounds <= 5):
            return self._optimization_start_failed(
                "Variation must be 1-50% and rounds must be 1-5"
            )

        candidate = dict(parameters)
        claimed, claim_message = self._select_detector(self._channel, for_lock=True)
        if not claimed:
            return self._optimization_start_failed(claim_message)
        if self._scanner().is_pid_active():
            started = self._scanner().configure_pid(candidate)
        else:
            started = self._scanner().start_pid(candidate)
        if not started:
            self._release_detector_resource(keep_counters=True)
            return self._optimization_start_failed(
                "Could not start the ADwin PID for optimization"
            )

        now = time.monotonic()
        peak_mode = self.pid_mode == "peak"
        self._pid_optimizer = {
            "evaluation_time": evaluation_time,
            "settling_time": settling_time,
            "step": variation,
            "max_rounds": max_rounds,
            "round": 1,
            # Peak-mode ADC averaging now makes a small temporal derivative
            # term testable without letting single-sample detector noise
            # dominate it. Keep D last so P and I establish a stable baseline.
            "axis_order": ("p", "i", "d") if peak_mode else ("p", "d", "i"),
            "lock_mode": self.pid_mode,
            "detector_channel": self._channel,
            "axis_index": -1,
            "trial": "baseline",
            "trial_parameters": candidate,
            "best_parameters": dict(candidate),
            "best_score": np.inf,
            "axis_base_score": np.inf,
            "axis_results": {},
            "stage": "settling",
            "deadline": now + settling_time,
            "errors": [],
            "outputs": [],
            "raw_inputs": [],
            "input_references": [],
            "peak_centers": [],
            "peak_curvatures": [],
            "setpoints": [],
            "peak_polarities": [],
            "bad_states": 0,
            "samples": 0,
        }
        self.sigPidOptimizationUpdated.emit({
            "active": True,
            "stage": "settling",
            "round": 1,
            "message": "PID optimization: settling baseline",
            "parameters": dict(candidate),
        })
        return True

    def _optimization_start_failed(self, message):
        self.sigPidOptimizationUpdated.emit({
            "active": False,
            "failed": True,
            "message": message,
        })
        return False

    @QtCore.Slot()
    def stop_pid_optimization(self):
        """Abort tuning and restore the best candidate found so far."""
        optimizer = self._pid_optimizer
        if optimizer is None:
            return False
        best = dict(optimizer["best_parameters"])
        self._pid_optimizer = None
        restored = self._scanner().configure_pid(best)
        self.sigPidOptimizationUpdated.emit({
            "active": False,
            "aborted": True,
            "failed": not restored,
            "message": (
                "PID optimization aborted; restored best parameters"
                if restored
                else "PID optimization aborted; best parameters could not be restored"
            ),
            "parameters": best,
            "score": optimizer["best_score"],
        })
        return restored

    def _update_pid_optimization(self, status):
        optimizer = self._pid_optimizer
        if optimizer is None:
            return
        now = time.monotonic()
        if optimizer["stage"] == "settling":
            if now < optimizer["deadline"]:
                return
            optimizer["stage"] = "evaluating"
            optimizer["deadline"] = now + optimizer["evaluation_time"]
            optimizer["errors"] = []
            optimizer["outputs"] = []
            optimizer["raw_inputs"] = []
            optimizer["input_references"] = []
            optimizer["peak_centers"] = []
            optimizer["peak_curvatures"] = []
            optimizer["setpoints"] = []
            optimizer["peak_polarities"] = []
            optimizer["bad_states"] = 0
            optimizer["samples"] = 0
            self.sigPidOptimizationUpdated.emit({
                "active": True,
                "stage": "evaluating",
                "round": optimizer["round"],
                "message": self._optimization_trial_message(optimizer),
                "parameters": dict(optimizer["trial_parameters"]),
            })

        optimizer["samples"] += 1
        if (
            status.get("valid", False) and int(status.get("state", -1)) == 3
            and status.get("differential_valid", True)
        ):
            error = float(status.get("error", np.nan))
            output = float(
                status.get(
                    "capture_voltage"
                    if optimizer["lock_mode"] == "peak"
                    else "output_voltage",
                    np.nan,
                )
            )
            if np.isfinite(error) and np.isfinite(output):
                optimizer["errors"].append(error)
                optimizer["outputs"].append(output)
                if optimizer["lock_mode"] == "peak":
                    center = float(status.get("peak_center", np.nan))
                    curvature = float(status.get("peak_curvature", np.nan))
                    setpoint = float(status.get("setpoint", np.nan))
                    polarity = float(status.get("peak_polarity", 1))
                    if all(np.isfinite(value) for value in (
                        center, curvature, setpoint, polarity
                    )):
                        optimizer["peak_centers"].append(center)
                        optimizer["peak_curvatures"].append(curvature)
                        optimizer["setpoints"].append(setpoint)
                        optimizer["peak_polarities"].append(polarity)
                else:
                    signal_key = {
                        "apd": "apd_count_rate",
                        "differential": "differential_raw",
                    }.get(status.get("detector_mode"), "input_voltage")
                    raw_input = float(status.get(signal_key, np.nan))
                    reference = float(status.get("setpoint", np.nan))
                    if np.isfinite(raw_input) and np.isfinite(reference):
                        optimizer["raw_inputs"].append(raw_input)
                        optimizer["input_references"].append(reference)
            else:
                optimizer["bad_states"] += 1
        else:
            optimizer["bad_states"] += 1
        if now >= optimizer["deadline"]:
            self._finish_pid_optimization_trial()

    @staticmethod
    def _optimization_trial_message(optimizer):
        if optimizer["trial"] == "baseline":
            return "PID optimization: measuring baseline"
        axis = optimizer["axis_order"][optimizer["axis_index"]].upper()
        direction = "+" if optimizer["trial"] == "plus" else "-"
        return f"PID optimization: testing {axis} {direction}{optimizer['step']:.0%}"

    def _pid_optimization_score(self, optimizer):
        errors = np.asarray(optimizer["errors"], dtype=float)
        outputs = np.asarray(optimizer["outputs"], dtype=float)
        minimum_samples = max(5, int(0.5 * optimizer["evaluation_time"] / 0.2))
        if errors.size < minimum_samples:
            return 1.0e6 + 1000.0 * optimizer["bad_states"]
        rms_error = float(np.sqrt(np.mean(np.square(errors))))
        output_span = max(
            self._scanner()._voltage_limits[1] - self._scanner()._voltage_limits[0],
            np.finfo(float).eps,
        )
        output_activity = (
            float(np.sqrt(np.mean(np.square(np.diff(outputs))))) / output_span
            if outputs.size > 1 else 0.0
        )
        edge_distance = np.minimum(
            outputs - self._scanner()._voltage_limits[0],
            self._scanner()._voltage_limits[1] - outputs,
        )
        edge_threshold = 0.05 * output_span
        edge_penalty = float(
            np.mean(np.clip((edge_threshold - edge_distance) / edge_threshold, 0.0, 1.0))
        )
        bad_fraction = optimizer["bad_states"] / max(optimizer["samples"], 1)
        score = (
            rms_error
            + 0.1 * output_activity
            + 2.0 * edge_penalty
            + 10.0 * bad_fraction
        )
        if optimizer.get("lock_mode") == "peak":
            centers = np.asarray(optimizer["peak_centers"], dtype=float)
            curvatures = np.asarray(optimizer["peak_curvatures"], dtype=float)
            setpoints = np.asarray(optimizer["setpoints"], dtype=float)
            polarities = np.asarray(optimizer["peak_polarities"], dtype=float)
            if centers.size < minimum_samples:
                return 1.0e6 + 1000.0 * optimizer["bad_states"]
            normalization = np.maximum(np.abs(setpoints), 1.0e-6)
            # Penalize sitting below a selected maximum (or above a selected
            # minimum). Slope error alone can also be small on a flat
            # background, which previously allowed a deceptively good score.
            transmission_loss = np.clip(
                polarities * (setpoints - centers) / normalization,
                0.0,
                None,
            )
            center_fluctuation = (
                centers - float(np.median(centers))
            ) / normalization
            # At the desired extremum the polarity-adjusted second difference
            # is negative. A non-negative value indicates a wrong extremum or
            # a locally flat trace.
            wrong_curvature = np.mean(curvatures >= 0.0)
            score += float(np.sqrt(np.mean(np.square(transmission_loss))))
            score += 0.5 * float(
                np.sqrt(np.mean(np.square(center_fluctuation)))
            )
            score += 2.0 * float(wrong_curvature)
        elif int(optimizer["trial_parameters"].get("lock_mode", 0)) == 2:
            # In direct phase mode the experiment sees the unfiltered APD/PD
            # signal. Optimize its instantaneous deviation as well as the
            # controller's filtered phase error so a deceptively smooth
            # average cannot win while the raw trace oscillates.
            raw_inputs = np.asarray(optimizer["raw_inputs"], dtype=float)
            references = np.asarray(
                optimizer["input_references"], dtype=float
            )
            if raw_inputs.size < minimum_samples:
                return 1.0e6 + 1000.0 * optimizer["bad_states"]
            normalization = max(
                abs(float(np.median(references))),
                abs(float(np.median(raw_inputs))),
                np.finfo(float).eps,
            )
            if optimizer["detector_channel"] == "differential":
                normalization = max(float(optimizer["trial_parameters"]["phase_amplitude"]), normalization)
            raw_target_rms = float(
                np.sqrt(np.mean(np.square(raw_inputs - references)))
                / normalization
            )
            score += raw_target_rms
        return score

    def _finish_pid_optimization_trial(self):
        optimizer = self._pid_optimizer
        if optimizer is None:
            return
        score = self._pid_optimization_score(optimizer)
        trial = optimizer["trial"]
        if trial == "baseline":
            optimizer["best_score"] = score
            optimizer["axis_base_score"] = score
            optimizer["axis_index"] = 0
            self._schedule_pid_optimization_trial("plus")
            return

        optimizer["axis_results"][trial] = (
            score,
            dict(optimizer["trial_parameters"]),
        )
        if trial == "plus":
            self._schedule_pid_optimization_trial("minus")
            return

        choices = [
            (
                optimizer["axis_base_score"],
                dict(optimizer["best_parameters"]),
            ),
            optimizer["axis_results"]["plus"],
            optimizer["axis_results"]["minus"],
        ]
        chosen_score, chosen_parameters = min(choices, key=lambda item: item[0])
        improvement_required = 0.005 * max(optimizer["axis_base_score"], 1.0e-9)
        if chosen_score < optimizer["axis_base_score"] - improvement_required:
            optimizer["best_score"] = chosen_score
            optimizer["best_parameters"] = dict(chosen_parameters)
        else:
            chosen_score = optimizer["axis_base_score"]
            chosen_parameters = dict(optimizer["best_parameters"])
        optimizer["axis_base_score"] = chosen_score
        optimizer["axis_results"] = {}
        self._scanner().configure_pid(chosen_parameters)

        optimizer["axis_index"] += 1
        if optimizer["axis_index"] < len(optimizer["axis_order"]):
            self._schedule_pid_optimization_trial("plus")
            return
        if optimizer["round"] >= optimizer["max_rounds"]:
            self._complete_pid_optimization()
            return
        optimizer["round"] += 1
        optimizer["step"] *= 0.5
        optimizer["axis_index"] = 0
        self._schedule_pid_optimization_trial("plus")

    def _schedule_pid_optimization_trial(self, trial):
        optimizer = self._pid_optimizer
        axis = optimizer["axis_order"][optimizer["axis_index"]]
        base = dict(optimizer["best_parameters"])
        base_value = max(float(base[axis]), 0.0)
        if base_value == 0.0:
            p_scale = max(float(base.get("p", 0.0)), 1.0e-6)
            base_value = p_scale / max(float(base.get("update_rate", 20.0)), 1.0)
        factor = 1.0 + optimizer["step"] if trial == "plus" else 1.0 - optimizer["step"]
        candidate = dict(base)
        candidate[axis] = max(base_value * factor, 0.0)
        if not self._scanner().configure_pid(candidate):
            self._optimization_failed(
                f"Could not apply candidate {axis.upper()} parameter"
            )
            return
        optimizer["trial"] = trial
        optimizer["trial_parameters"] = candidate
        optimizer["stage"] = "settling"
        optimizer["deadline"] = time.monotonic() + optimizer["settling_time"]
        self.sigPidOptimizationUpdated.emit({
            "active": True,
            "stage": "settling",
            "round": optimizer["round"],
            "message": self._optimization_trial_message(optimizer).replace(
                "testing", "settling after"
            ),
            "parameters": dict(candidate),
            "best_score": optimizer["best_score"],
        })

    def _complete_pid_optimization(self):
        optimizer = self._pid_optimizer
        best = dict(optimizer["best_parameters"])
        score = float(optimizer["best_score"])
        self._pid_optimizer = None
        restored = self._scanner().configure_pid(best)
        self.sigPidOptimizationUpdated.emit({
            "active": False,
            "complete": restored,
            "failed": not restored,
            "message": (
                "PID optimization complete; best parameters applied"
                if restored
                else "PID optimization finished but could not restore the best parameters"
            ),
            "parameters": best,
            "score": score,
        })

    def _optimization_failed(self, message):
        optimizer = self._pid_optimizer
        if optimizer is None:
            return
        best = dict(optimizer["best_parameters"])
        self._pid_optimizer = None
        self._scanner().configure_pid(best)
        self.sigPidOptimizationUpdated.emit({
            "active": False,
            "failed": True,
            "message": f"{message}; restored best parameters",
            "parameters": best,
            "score": optimizer["best_score"],
        })

    def start_scan(self, scan_axes, caller_id=None):
        if self._scanner().is_pid_active():
            self.log.error("Stop the ADwin PID before starting a scan.")
            self._curr_caller_id = self.module_uuid if caller_id is None else caller_id
            self.sigScanStateChanged.emit(False, self.scan_data, self._curr_caller_id)
            return -1
        return super().start_scan(scan_axes, caller_id)

    def set_target_position(self, pos_dict, caller_id=None, move_blocking=False):
        """Keep the green cursor movable without disturbing an active PID."""
        if self._scanner().is_pid_active():
            return pos_dict.copy()
        return super().set_target_position(pos_dict, caller_id, move_blocking)

    def load_latest_frequency_calibration(self):
        self._clear_frequency_calibration()
        return False

    def calibrate_frequency_axis(self):
        self.log.warning(
            "Interactive frequency calibration is not available for this piezo scanner; "
            "use the optional ghz_per_volt configuration value."
        )
        return False

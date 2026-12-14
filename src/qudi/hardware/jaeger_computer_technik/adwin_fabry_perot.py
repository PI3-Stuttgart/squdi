"""Fabry–Perot cavity scanner using the shared ADwin piezo implementation."""

import numpy as np

from qudi.core.configoption import ConfigOption
from qudi.hardware.jaeger_computer_technik.adwin_base import AdwinStatus
from qudi.hardware.jaeger_computer_technik.adwin_fiber_stretcher import (
    AdwinFiberStretcherScanner,
)


class AdwinFabryPerotScanner(AdwinFiberStretcherScanner):
    """Independent slot-8, PAR/FPAR-60+ Fabry–Perot scanner instance."""

    _process_file = ConfigOption(name="process_file", default="fabry_perot_scan.TB8")
    _output_channel = ConfigOption(name="output_channel", default=8)
    _input_channel = ConfigOption(name="input_channel", default=7)
    _voltage_range = ConfigOption(name="voltage_range", default=(0.0, 10.0))
    _pid_dither_amplitude = ConfigOption(name="pid_dither_amplitude", default=0.01)
    _pid_peak_polarity = ConfigOption(name="pid_peak_polarity", default=1)
    _pid_average_samples = ConfigOption(name="pid_average_samples", default=8)
    _pid_settle_samples = ConfigOption(name="pid_settle_samples", default=2)

    PROCESS_NUMBER = 8
    DEVICE_LABEL = "Fabry–Perot cavity"
    SCAN_RATE_UNIT = "V/s"
    DEFAULT_DAC_CHANNEL = 8
    DEFAULT_ADC_CHANNEL = 7

    PAR_COMMAND = 60
    PAR_LENGTH = 61
    PAR_ACQUIRED = 62
    PAR_STATE = 63
    PAR_ERROR = 64
    PAR_OUTPUT_CHANNEL = 65
    PAR_INPUT_CHANNEL = 66
    PAR_PROGRAM_SIGNATURE = 67
    PAR_HEARTBEAT = 68
    PAR_AUTO_RELOCK = 69
    PAR_RELOCK_DIRECTION = 70

    PAR_PEAK_POLARITY = 71
    PAR_DETECTOR_MODE = 72
    PAR_APD_COUNTER = 73
    PAR_COUNTER_ENABLE_MASK = 74
    PAR_COUNTER_STATUS = 75
    PAR_APD_TRACE_INDEX = 76

    PROGRAM_SIGNATURE = 805407

    FPAR_TARGET = 60
    FPAR_SCAN_FREQUENCY = 61
    FPAR_LATEST_INPUT = 62
    FPAR_ADC_HALF_RANGE = 63
    FPAR_PID_P = 64
    FPAR_PID_I = 65
    FPAR_PID_D = 66
    FPAR_PID_SETPOINT = 67
    FPAR_PID_UPDATE_RATE = 68
    FPAR_PID_ERROR = 69
    FPAR_PID_FILTER_CUTOFF = 70
    FPAR_FILTERED_INPUT = 71
    FPAR_RELOCK_RAMP_RATE = 72
    FPAR_RELOCK_MIN_TRAVEL = 73
    FPAR_OUTPUT_MIN = 74
    FPAR_OUTPUT_MAX = 75
    FPAR_CAPTURE_VOLTAGE = 76
    FPAR_DITHER_AMPLITUDE = 77
    FPAR_PEAK_CURVATURE = 78
    FPAR_PEAK_MINUS = 79
    FPAR_PEAK_CENTER = 80
    FPAR_PEAK_PLUS = 39

    DATA_VOLTAGES = 60
    DATA_PHOTODIODE = 61
    DATA_CONTROL = 62
    DATA_APD_STATUS = 63
    DATA_APD_SCAN = 64

    MAX_PID_SAMPLE_EVENT_RATE = 30000.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._peak_parameters = {
            "capture_voltage": float(np.mean(self._voltage_limits)),
            "dither_amplitude": float(self._pid_dither_amplitude),
            "peak_polarity": int(self._pid_peak_polarity),
            "average_samples": int(self._pid_average_samples),
            "settle_samples": int(self._pid_settle_samples),
        }

    @property
    def pid_mode(self):
        return "peak"

    @property
    def pid_relock_travel_range(self):
        """Fabry peak searches may be narrower than fiber relock travel."""
        minimum = 0.005
        return minimum, max(
            minimum,
            self._voltage_limits[1] - self._voltage_limits[0] - minimum,
        )

    def on_activate(self):
        super().on_activate()
        self._peak_parameters["capture_voltage"] = float(
            np.clip(
                self._peak_parameters["capture_voltage"],
                *self._voltage_limits,
            )
        )
        if not self.configure_pid(self._peak_parameters):
            self.on_deactivate()
            raise RuntimeError("Could not initialize Fabry–Perot peak-lock parameters.")

    def _validated_peak_parameters(self, parameters):
        merged = dict(self._peak_parameters)
        merged.update(
            {
                key: value
                for key, value in (parameters or {}).items()
                if key in merged
            }
        )
        try:
            capture_voltage = float(merged["capture_voltage"])
            dither_amplitude = float(merged["dither_amplitude"])
            peak_polarity = int(merged["peak_polarity"])
            average_samples = int(merged["average_samples"])
            settle_samples = int(merged["settle_samples"])
        except (TypeError, ValueError) as error:
            raise ValueError("Peak-lock parameters must be numeric.") from error

        if not np.isfinite(capture_voltage) or not np.isfinite(dither_amplitude):
            raise ValueError("Peak-lock parameters must be finite.")
        maximum_dither = (
            self._voltage_limits[1] - self._voltage_limits[0]
        ) / 4.0
        if not 0.001 <= dither_amplitude <= maximum_dither:
            raise ValueError(
                f"Peak-lock dither amplitude must be between 0.001 V and "
                f"{maximum_dither:g} V."
            )
        if not (
            self._voltage_limits[0] + dither_amplitude
            <= capture_voltage
            <= self._voltage_limits[1] - dither_amplitude
        ):
            raise ValueError(
                "The selected peak voltage must leave one dither amplitude of "
                "headroom at both output rails."
            )
        if peak_polarity not in (-1, 1):
            raise ValueError("peak_polarity must be +1 or -1.")
        if not 1 <= average_samples <= 64:
            raise ValueError("Peak-lock average samples must be between 1 and 64.")
        if not 0 <= settle_samples <= 64:
            raise ValueError("Peak-lock settling samples must be between 0 and 64.")
        update_rate = float(
            (parameters or {}).get(
                "update_rate", self._pid_parameters["update_rate"]
            )
        )
        sample_event_rate = (
            3.0 * update_rate * (average_samples + settle_samples)
        )
        if sample_event_rate > self.MAX_PID_SAMPLE_EVENT_RATE:
            raise ValueError(
                "The requested PID rate and peak averaging require "
                f"{sample_event_rate:g} ADwin samples/s; reduce the update "
                f"rate or samples below {self.MAX_PID_SAMPLE_EVENT_RATE:g} samples/s."
            )
        return {
            "capture_voltage": capture_voltage,
            "dither_amplitude": dither_amplitude,
            "peak_polarity": peak_polarity,
            "average_samples": average_samples,
            "settle_samples": settle_samples,
        }

    def configure_pid(self, parameters):
        try:
            peak_parameters = self._validated_peak_parameters(parameters)
        except ValueError as error:
            self.log.error(str(error))
            return False

        peak_results = (
            self.write_fpar(
                self.FPAR_DITHER_AMPLITUDE,
                peak_parameters["dither_amplitude"],
            ),
            self.write_par(
                self.PAR_PEAK_POLARITY,
                peak_parameters["peak_polarity"],
            ),
            self.write_data_float(
                np.asarray(
                    [
                        peak_parameters["average_samples"],
                        peak_parameters["settle_samples"],
                    ],
                    dtype=np.float32,
                ),
                self.DATA_CONTROL,
                9,
                2,
            ),
        )
        if self._pid_active:
            # FPAR_CAPTURE_VOLTAGE is the live PID bias once peak lock is
            # running. Rewriting the scan-time capture position here would
            # jump the lock on every Apply action and optimizer trial.
            peak_parameters["capture_voltage"] = self._peak_parameters[
                "capture_voltage"
            ]
        else:
            peak_results += (
                self.write_fpar(
                    self.FPAR_CAPTURE_VOLTAGE,
                    peak_parameters["capture_voltage"],
                ),
            )
        if any(result != AdwinStatus.EXECUTED for result in peak_results):
            self.log.error("Could not write the ADwin peak-lock parameters.")
            return False
        if not super().configure_pid(parameters):
            return False
        self._peak_parameters = peak_parameters
        return True

    def start_pid(self, parameters=None):
        if parameters is not None and not self.configure_pid(parameters):
            return False
        return super().start_pid(None)

    def get_pid_status(self):
        status = super().get_pid_status()
        peak_indices = {
            "capture_voltage": self.FPAR_CAPTURE_VOLTAGE,
            "dither_amplitude": self.FPAR_DITHER_AMPLITUDE,
            "peak_curvature": self.FPAR_PEAK_CURVATURE,
            "peak_minus": self.FPAR_PEAK_MINUS,
            "peak_center": self.FPAR_PEAK_CENTER,
            "peak_plus": self.FPAR_PEAK_PLUS,
        }
        for name, index in peak_indices.items():
            value, read_status = self.read_fpar(index)
            status["valid"] = (
                status["valid"] and read_status == AdwinStatus.EXECUTED
            )
            status[name] = None if value is None else float(value)
        polarity, polarity_status = self.read_par(self.PAR_PEAK_POLARITY)
        status["valid"] = (
            status["valid"] and polarity_status == AdwinStatus.EXECUTED
        )
        status["peak_polarity"] = 1 if polarity is None else int(polarity)
        sampling, sampling_status = self.read_data_float(
            self.DATA_CONTROL, 9, 2
        )
        status["valid"] = (
            status["valid"] and sampling_status == AdwinStatus.EXECUTED
        )
        sampling = np.asarray(
            sampling if sampling is not None else [np.nan, np.nan],
            dtype=float,
        )
        status["average_samples"] = int(round(sampling[0])) if np.isfinite(sampling[0]) else 0
        status["settle_samples"] = int(round(sampling[1])) if np.isfinite(sampling[1]) else 0
        status["active"] = status["active"] and status["valid"]
        if status["valid"]:
            self._peak_parameters = {
                "capture_voltage": status["capture_voltage"],
                "dither_amplitude": status["dither_amplitude"],
                "peak_polarity": status["peak_polarity"],
                "average_samples": status["average_samples"],
                "settle_samples": status["settle_samples"],
            }
        return status

    def get_max_move_velocity(self):
        return float(self._frequency_range[1])

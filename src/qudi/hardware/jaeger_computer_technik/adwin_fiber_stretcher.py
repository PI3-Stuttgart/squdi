"""Reusable ADwin-backed one-dimensional piezo scanner.

This module deliberately does not boot or reset the shared ADwin. Subclasses
reserve distinct process slots, global parameter banks, and DATA arrays.
"""

import os
import time

import numpy as np
from fysom import FysomError

from qudi.core.configoption import ConfigOption
from qudi.hardware.jaeger_computer_technik.adwin_base import (
    AdwinBase,
    AdwinProcessStatus,
    AdwinStatus,
)
from qudi.interface.scanning_probe_interface import (
    ScanConstraints,
    ScanData,
    ScannerAxis,
    ScannerChannel,
    ScanningProbeInterface,
)
from qudi.util.mutex import RecursiveMutex


class AdwinFiberStretcherScanner(AdwinBase, ScanningProbeInterface):
    """Scan a configured DAC and acquire voltage from a configured ADC."""

    _process_file = ConfigOption(
        name="process_file", default="fiber_stretcher_scan.TB7"
    )
    _aom_event_process_file = ConfigOption(
        name="aom_event_process_file", default="fiber_aom_event.TBA"
    )
    _aom_timer_process_file = ConfigOption(
        name="aom_timer_process_file", default="fiber_aom_timer.TBB"
    )
    _aom_trigger_delay = ConfigOption(name="aom_trigger_delay", default=0.0)
    _aom_off_time = ConfigOption(name="aom_off_time", default=1e-6)
    _enable_aom_event = ConfigOption(name="enable_aom_event", default=False)
    _adc_half_range = ConfigOption(name="adc_half_range", default=10.0)
    _output_channel = ConfigOption(name="output_channel", default=7)
    _input_channel = ConfigOption(name="input_channel", default=5)
    _apd_counter = ConfigOption(name="apd_counter", default=1)
    _differential_balance = ConfigOption(name="differential_balance", default=1.0)
    _differential_min_rate = ConfigOption(name="differential_min_rate", default=1000.0)
    _counter_enable_mask = ConfigOption(name="counter_enable_mask", default=1)
    _voltage_range = ConfigOption(name="voltage_range", default=(0.0, 5.0))
    _verify_process_slot_status = ConfigOption(
        name="verify_process_slot_status", default=True
    )
    _replace_process_on_start = ConfigOption(
        name="replace_process_on_start", default=False
    )
    _pid_p = ConfigOption(name="pid_p", default=0.0)
    _pid_i = ConfigOption(name="pid_i", default=0.0)
    _pid_d = ConfigOption(name="pid_d", default=0.0)
    _pid_setpoint = ConfigOption(name="pid_setpoint", default=0.0)
    _pid_update_rate = ConfigOption(name="pid_update_rate", default=50.0)
    _pid_filter_cutoff = ConfigOption(name="pid_filter_cutoff", default=10.0)
    _pid_auto_relock = ConfigOption(name="pid_auto_relock", default=True)
    _pid_relock_ramp_rate = ConfigOption(
        name="pid_relock_ramp_rate", default=0.5
    )
    _pid_relock_min_travel = ConfigOption(
        name="pid_relock_min_travel", default=0.5
    )
    _pid_phase_edge_margin = ConfigOption(name="pid_phase_edge_margin", default=0.25)
    _pid_phase_dither_amplitude = ConfigOption(name="pid_phase_dither_amplitude", default=0.01)
    _pid_max_step = ConfigOption(name="pid_max_step", default=0.01)
    _scan_first_settle_time = ConfigOption(name="scan_first_settle_time", default=2.0)
    _scan_point_settle_time = ConfigOption(name="scan_point_settle_time", default=0.002)
    _scan_integration_time = ConfigOption(name="scan_integration_time", default=0.01)
    _frequency_range = ConfigOption(name="frequency_range", default=(0.001, 2.0))
    _resolution_range = ConfigOption(name="resolution_range", default=(2, 10000))

    PROCESS_NUMBER = 7
    DEVICE_LABEL = "fiber stretcher"
    SCAN_RATE_UNIT = "V/s"
    DEFAULT_DAC_CHANNEL = 7
    DEFAULT_ADC_CHANNEL = 5
    MIN_ANALOG_CHANNEL = 1
    MAX_ANALOG_CHANNEL = 8
    PAR_COMMAND = 40
    PAR_LENGTH = 41
    PAR_ACQUIRED = 42
    PAR_STATE = 43
    PAR_ERROR = 44
    PAR_OUTPUT_CHANNEL = 45
    PAR_INPUT_CHANNEL = 46
    PAR_PROGRAM_SIGNATURE = 47
    PAR_HEARTBEAT = 48
    PAR_AUTO_RELOCK = 49
    PAR_RELOCK_DIRECTION = 50
    PAR_LOCK_MODE = 51
    PAR_PHASE_TRANSFER_COUNT = 52
    PAR_DETECTOR_MODE = 53
    PAR_APD_COUNTER = 54
    PAR_COUNTER_ENABLE_MASK = 55
    PAR_COUNTER_STATUS = 56
    PAR_APD_TRACE_INDEX = 57

    PROGRAM_SIGNATURE = 705415

    FPAR_TARGET = 40
    FPAR_SCAN_FREQUENCY = 41
    FPAR_LATEST_INPUT = 42
    FPAR_ADC_HALF_RANGE = 43
    FPAR_PID_P = 44
    FPAR_PID_I = 45
    FPAR_PID_D = 46
    FPAR_PID_SETPOINT = 47
    FPAR_PID_UPDATE_RATE = 48
    FPAR_PID_ERROR = 49
    FPAR_PID_FILTER_CUTOFF = 50
    FPAR_FILTERED_INPUT = 51
    FPAR_RELOCK_RAMP_RATE = 52
    FPAR_RELOCK_MIN_TRAVEL = 53
    FPAR_OUTPUT_MIN = 54
    FPAR_OUTPUT_MAX = 55
    FPAR_FRINGE_PERIOD = 56
    FPAR_PHASE_EDGE_MARGIN = 57
    FPAR_PHASE_DITHER_AMPLITUDE = 58
    FPAR_PHASE_DESIRED_SLOPE = 59

    DATA_VOLTAGES = 40
    DATA_PHOTODIODE = 41
    DATA_CONTROL = 42
    DATA_APD_STATUS = 43
    DATA_APD_SCAN = 44
    DATA_DIFFERENTIAL_SCAN = 45

    DIFFERENTIAL_CHANNEL = "differential"
    DIFFERENTIAL_COUNTERS = (1, 3)
    DIFFERENTIAL_COUNTER_MASK = 0b0101
    DETECTOR_MODES = {"photodiode": 0, "apd": 1, DIFFERENTIAL_CHANNEL: 2}

    AOM_EVENT_PROCESS_NUMBER = 11
    AOM_TIMER_PROCESS_NUMBER = 12
    PAR_AOM_ARMED = 80
    PAR_AOM_MANUAL_ON = 34
    PAR_AOM_EVENT_SIGNATURE = 35
    PAR_AOM_TIMER_SIGNATURE = 36
    PAR_AOM_STATE = 37
    PAR_AOM_BLANK_ACTIVE = 58
    PAR_AOM_DISCARD_NEXT = 59
    PAR_AOM_TRIGGER_COUNT = 38
    PAR_AOM_OUTPUT_ON = 39
    FPAR_AOM_TRIGGER_DELAY = 36
    FPAR_AOM_OFF_TIME = 37
    FPAR_AOM_ELAPSED = 38
    AOM_EVENT_SIGNATURE = 118209
    AOM_TIMER_SIGNATURE = 128209

    COMMAND_NONE = 0
    COMMAND_START = 1
    COMMAND_STOP_AND_ZERO = 2
    COMMAND_START_PID = 3
    COMMAND_STOP_PID_HOLD = 4
    COMMAND_UPDATE_PID = 5

    STATE_IDLE = 0
    STATE_SCANNING = 1
    STATE_COMPLETE = 2
    STATE_PID = 3
    STATE_RELOCK = 4
    STATE_RELOCK_FAILED = 5
    STATE_PHASE_TRANSFER = 7
    STATE_ERROR = -1

    PID_MIN_UPDATE_RATE = 1.0
    PID_MAX_UPDATE_RATE = 10000.0
    PID_MIN_FILTER_CUTOFF = 0.1
    PID_MIN_RELOCK_RAMP_RATE = 0.01
    PID_MAX_RELOCK_RAMP_RATE = 5.0
    PID_MIN_RELOCK_TRAVEL = 0.05

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._thread_lock = RecursiveMutex()
        self._voltage_limits = self._configured_voltage_range()
        self._constraints = None
        self._scan_data = None
        self._scan_settings = {
            "axes": ("voltage",),
            "range": (self._voltage_limits,),
            "resolution": (100,),
            "frequency": 10.0,
        }
        self._target = {"voltage": self._voltage_limits[0]}
        self._scan_return_target = float(self._target["voltage"])
        self._last_read_index = 0
        self._owns_process = False
        self._owns_aom_processes = False
        self._pid_active = False
        self._pid_parameters = {
            "p": float(self._pid_p),
            "i": float(self._pid_i),
            "d": float(self._pid_d),
            "setpoint": float(self._pid_setpoint),
            "update_rate": float(self._pid_update_rate),
            "filter_cutoff": float(self._pid_filter_cutoff),
            "auto_relock": bool(self._pid_auto_relock),
            "relock_ramp_rate": float(self._pid_relock_ramp_rate),
            "relock_min_travel": float(self._pid_relock_min_travel),
            "lock_mode": 0,
            "fringe_period": 0.0,
            "edge_margin": float(self._pid_phase_edge_margin),
            "dither_amplitude": float(self._pid_phase_dither_amplitude),
            "desired_slope": 0.0,
            "phase_offset": 0.0,
            "phase_amplitude": 1.0,
            "phase_target_cos": 1.0,
            "phase_target_sin": 0.0,
            "max_step": float(self._pid_max_step),
        }
        self._active_output_channel = None
        self._active_input_channel = None
        self._detector_mode = 0

    def _configured_voltage_range(self):
        try:
            limits = tuple(float(value) for value in self._voltage_range)
        except (TypeError, ValueError) as error:
            raise ValueError("voltage_range must contain two numeric values.") from error
        if (
            len(limits) != 2
            or not np.all(np.isfinite(limits))
            or limits[0] != 0.0
            or limits[1] < 0.1
            or limits[1] > 10.0
        ):
            raise ValueError(
                "voltage_range must be [0, maximum] with maximum between "
                "0.1 V and 10 V."
            )
        return limits

    @property
    def voltage_range(self):
        return self._voltage_limits

    @property
    def pid_mode(self):
        return "phase"

    @property
    def scan_rate_unit(self):
        return self.SCAN_RATE_UNIT

    @property
    def pid_relock_travel_range(self):
        return self.PID_MIN_RELOCK_TRAVEL, max(
            self.PID_MIN_RELOCK_TRAVEL,
            self._voltage_limits[1]
            - self._voltage_limits[0]
            - self.PID_MIN_RELOCK_TRAVEL,
        )

    def on_activate(self):
        """Load this scanner process without rebooting the shared ADwin."""
        self._detector_mode = 0
        self._voltage_limits = self._configured_voltage_range()
        expected_suffix = f"TB{self.PROCESS_NUMBER}"
        if not self._process_file.upper().endswith(expected_suffix):
            raise ValueError(
                f"The {self.DEVICE_LABEL} process must use reserved slot "
                f"{self.PROCESS_NUMBER} (.{expected_suffix})."
            )
        process_path = os.path.join(
            os.path.dirname(__file__), "processes", self._process_file
        )
        if not os.path.isfile(process_path):
            raise FileNotFoundError(
                f"Compiled {self.DEVICE_LABEL} process not found: {process_path}"
            )
        if not 0 < float(self._adc_half_range) <= 10:
            raise ValueError("adc_half_range must be greater than 0 V and at most 10 V.")
        self._pid_parameters = self._validated_pid_parameters(self._pid_parameters)

        output_channel_value = float(self._output_channel)
        input_channel_value = float(self._input_channel)
        if not output_channel_value.is_integer():
            raise ValueError("output_channel must be an integer from 1 through 8.")
        if not input_channel_value.is_integer():
            raise ValueError("input_channel must be an integer from 1 through 8.")
        output_channel = int(output_channel_value)
        input_channel = int(input_channel_value)
        if not self.MIN_ANALOG_CHANNEL <= output_channel <= self.MAX_ANALOG_CHANNEL:
            raise ValueError("output_channel must be an integer from 1 through 8.")
        if not self.MIN_ANALOG_CHANNEL <= input_channel <= self.MAX_ANALOG_CHANNEL:
            raise ValueError("input_channel must be an integer from 1 through 8.")
        apd_counter = int(self._apd_counter)
        counter_enable_mask = int(self._counter_enable_mask)
        if apd_counter < 1 or apd_counter > 4:
            raise ValueError("apd_counter must be an integer from 1 through 4.")
        if counter_enable_mask < 1 or counter_enable_mask > 15:
            raise ValueError("counter_enable_mask must be between 1 and 15.")
        if not counter_enable_mask & (1 << (apd_counter - 1)):
            raise ValueError("counter_enable_mask must enable the configured APD counter.")
        if self._supports_differential:
            balance = float(self._differential_balance)
            min_rate = float(self._differential_min_rate)
            if not np.isfinite(balance) or not 1e-6 <= balance <= 1e6:
                raise ValueError("differential_balance must be between 1e-6 and 1e6.")
            if not np.isfinite(min_rate) or not 0 < min_rate <= 4e7:
                raise ValueError("differential_min_rate must be above 0 and at most 4e7 counts/s.")

        axis = ScannerAxis(
            name="voltage",
            unit="V",
            value_range=self._voltage_limits,
            step_range=(0.0, self._voltage_limits[1] - self._voltage_limits[0]),
            resolution_range=self._resolution_range,
            frequency_range=self._frequency_range,
        )
        channels = (
            ScannerChannel(name="photodiode", unit="V", dtype=np.float64),
            ScannerChannel(name="apd", unit="counts/s", dtype=np.float64),
        )
        if self._supports_differential:
            channels += (ScannerChannel(name=self.DIFFERENTIAL_CHANNEL, unit="", dtype=np.float64),)
        self._constraints = ScanConstraints(
            axes=(axis,),
            channels=channels,
            backscan_configurable=False,
            has_position_feedback=False,
            square_px_only=False,
        )

        verify_slot = bool(self._verify_process_slot_status)
        if verify_slot:
            status = self.check_adw_process_status(self._process_file)
            if status in (
                AdwinProcessStatus.RUNNING,
                AdwinProcessStatus.STOPPING,
            ):
                if bool(self._replace_process_on_start):
                    self.log.warning(
                        f"Replacing the program in dedicated ADwin process slot "
                        f"{self.PROCESS_NUMBER}."
                    )
                    stop_status = self.stop_adwin_processes(
                        [self._process_file], clear_processes=True
                    )
                    if stop_status != AdwinStatus.EXECUTED:
                        raise RuntimeError(
                            f"Dedicated ADwin process slot {self.PROCESS_NUMBER} is stuck in the pending-stop "
                            "state. It cannot be safely cleared or reloaded. Coordinate "
                            "an ADwin reboot with the other computer before retrying."
                        )
                else:
                    raise RuntimeError(
                        f"ADwin process slot {self.PROCESS_NUMBER} is already running. Refusing to replace it on the "
                        "shared ADwin."
                    )
            elif status == AdwinProcessStatus.ERROR:
                raise RuntimeError(
                    f"Could not determine the state of ADwin process slot {self.PROCESS_NUMBER}."
                )
        else:
            self.log.warning(
                "Skipping the unreliable Process_Status check for exclusively "
                f"reserved slot {self.PROCESS_NUMBER}. The loaded image will instead be verified by "
                "signature and heartbeat."
            )
            if bool(self._replace_process_on_start):
                self.log.warning(
                    f"Stopping and clearing exclusively reserved slot {self.PROCESS_NUMBER} without "
                    "Process_Status before loading the current image."
                )
                stop_status = self.stop_adwin_processes(
                    [self._process_file],
                    clear_processes=True,
                    wait_timeout=1.25,
                    verify_process_status=False,
                )
                if stop_status != AdwinStatus.EXECUTED:
                    raise RuntimeError(
                        "Could not stop and clear exclusively reserved ADwin "
                        f"process slot {self.PROCESS_NUMBER} before loading the current image."
                    )

        # Do not call boot_adwin(): another computer uses this ADwin independently.
        initialization_results = (
            self.write_fpar(self.FPAR_TARGET, 0.0),
            self.write_fpar(self.FPAR_ADC_HALF_RANGE, float(self._adc_half_range)),
            self.write_fpar(self.FPAR_PID_P, self._pid_parameters["p"]),
            self.write_fpar(self.FPAR_PID_I, self._pid_parameters["i"]),
            self.write_fpar(self.FPAR_PID_D, self._pid_parameters["d"]),
            self.write_fpar(
                self.FPAR_PID_SETPOINT, self._pid_parameters["setpoint"]
            ),
            self.write_fpar(
                self.FPAR_PID_UPDATE_RATE, self._pid_parameters["update_rate"]
            ),
            self.write_fpar(
                self.FPAR_PID_FILTER_CUTOFF,
                self._pid_parameters["filter_cutoff"],
            ),
            self.write_fpar(
                self.FPAR_RELOCK_RAMP_RATE,
                self._pid_parameters["relock_ramp_rate"],
            ),
            self.write_fpar(
                self.FPAR_RELOCK_MIN_TRAVEL,
                self._pid_parameters["relock_min_travel"],
            ),
            self.write_fpar(self.FPAR_OUTPUT_MIN, self._voltage_limits[0]),
            self.write_fpar(self.FPAR_OUTPUT_MAX, self._voltage_limits[1]),
            self.write_par(self.PAR_COMMAND, self.COMMAND_NONE),
            self.write_par(self.PAR_OUTPUT_CHANNEL, output_channel),
            self.write_par(self.PAR_INPUT_CHANNEL, input_channel),
            self.write_par(self.PAR_DETECTOR_MODE, self._detector_mode),
            self.write_par(self.PAR_APD_COUNTER, apd_counter),
            self.write_par(self.PAR_COUNTER_ENABLE_MASK, counter_enable_mask),
            self.write_par(
                self.PAR_AUTO_RELOCK,
                int(self._pid_parameters["auto_relock"]),
            ),
        )
        if self.pid_mode == "phase":
            initialization_results += (
                self.write_fpar(self.FPAR_FRINGE_PERIOD, self._pid_parameters["fringe_period"]),
                self.write_fpar(self.FPAR_PHASE_EDGE_MARGIN, self._pid_parameters["edge_margin"]),
                self.write_fpar(self.FPAR_PHASE_DITHER_AMPLITUDE, self._pid_parameters["dither_amplitude"]),
                self.write_fpar(self.FPAR_PHASE_DESIRED_SLOPE, self._pid_parameters["desired_slope"]),
                self.write_par(self.PAR_LOCK_MODE, self._pid_parameters["lock_mode"]),
            )
        if any(result != AdwinStatus.EXECUTED for result in initialization_results):
            raise RuntimeError(
                f"Could not initialize the reserved {self.DEVICE_LABEL} ADwin parameters."
            )

        start_status = self.start_adwin_processes(
            [self._process_file],
            load_processes=True,
            verify_process_status=verify_slot,
        )
        if start_status != AdwinStatus.EXECUTED:
            raise RuntimeError(
                f"Could not load and start reserved ADwin process slot "
                f"{self.PROCESS_NUMBER}."
            )
        self._owns_process = True

        if verify_slot and (
            self.check_adw_process_status(self._process_file)
            != AdwinProcessStatus.RUNNING
        ):
            self._owns_process = False
            raise RuntimeError(
                f"ADwin process slot {self.PROCESS_NUMBER} did not remain "
                "running after startup."
            )

        # Verify the exact program image without relying only on Process_Status.
        # The signature rejects a stale process image and the heartbeat proves
        # that its Event section is executing and updating the analog input.
        verification_deadline = time.monotonic() + 4.0
        first_heartbeat = None
        process_verified = False
        while time.monotonic() < verification_deadline:
            signature, signature_status = self.read_par(
                self.PAR_PROGRAM_SIGNATURE
            )
            heartbeat, heartbeat_status = self.read_par(self.PAR_HEARTBEAT)
            if (
                signature_status == AdwinStatus.EXECUTED
                and heartbeat_status == AdwinStatus.EXECUTED
                and int(signature) == self.PROGRAM_SIGNATURE
            ):
                if first_heartbeat is None:
                    first_heartbeat = int(heartbeat)
                elif int(heartbeat) != first_heartbeat:
                    process_verified = True
                    break
            time.sleep(0.15)
        if not process_verified:
            self.stop_adwin_processes(
                [self._process_file],
                clear_processes=True,
                wait_timeout=1.25,
                verify_process_status=verify_slot,
            )
            self._owns_process = False
            raise RuntimeError(
                f"ADwin process slot {self.PROCESS_NUMBER} did not execute the current "
                f"{self.DEVICE_LABEL} "
                "program (signature/heartbeat verification failed)."
            )
        if self._supports_differential:
            status = self.write_data_float(
                np.asarray([balance, min_rate], dtype=np.float32), self.DATA_CONTROL, 10, 2
            )
            if status != AdwinStatus.EXECUTED:
                self.stop_adwin_processes(
                    [self._process_file], clear_processes=True, verify_process_status=verify_slot
                )
                self._owns_process = False
                raise RuntimeError("Could not initialize the differential detector settings.")
        self._active_output_channel = output_channel
        self._active_input_channel = input_channel
        self.log.info(
            f"{self.DEVICE_LABEL.capitalize()} process uses DAC {output_channel} and ADC "
            f"{input_channel}; APD input uses CNT {apd_counter}."
        )
        if self.pid_mode == "phase" and bool(self._enable_aom_event):
            self._start_aom_processes()

    @staticmethod
    def _validated_aom_timing(trigger_delay, off_time):
        delay, duration = float(trigger_delay), float(off_time)
        if not (0.0 <= delay <= 10.0 and 1e-7 <= duration <= 10.0):
            raise ValueError("AOM delay must be 0..10 s and off time 100 ns..10 s.")
        # Preserve the zero-delay path. Positive short waits use the T11
        # CPU_Sleep quantum and its minimum supported instruction duration.
        ticks_per_second = 100_000_000
        delay_ticks = max(10, round(delay * ticks_per_second)) if delay > 0 else 0
        duration_ticks = round(duration * ticks_per_second)
        return delay_ticks / ticks_per_second, duration_ticks / ticks_per_second

    def _start_aom_processes(self):
        """Start the isolated EVENT-IN/DIO7 handler without touching slot 7."""
        process_dir = os.path.join(os.path.dirname(__file__), "processes")
        expected = (
            (self._aom_timer_process_file, self.AOM_TIMER_PROCESS_NUMBER),
            (self._aom_event_process_file, self.AOM_EVENT_PROCESS_NUMBER),
        )
        for filename, slot in expected:
            if self._process_slot_from_filename(filename) != slot:
                raise ValueError(f"Fiber AOM process must use reserved slot {slot}.")
            # Load_Process uses the slot stored in the compiler image.
            with open(os.path.join(process_dir, filename), "rb") as binary:
                header = binary.read(12)
            if len(header) != 12 or int.from_bytes(header[8:12], "little") != slot:
                raise ValueError(f"Compiled fiber AOM file must target reserved slot {slot}.")
        delay, off_time = self._validated_aom_timing(
            self._aom_trigger_delay, self._aom_off_time
        )
        initialization = (
            self.write_par(self.PAR_AOM_ARMED, 0),
            self.write_par(self.PAR_AOM_MANUAL_ON, 1),
            self.write_par(self.PAR_AOM_STATE, 0),
            self.write_par(self.PAR_AOM_BLANK_ACTIVE, 0),
            self.write_par(self.PAR_AOM_DISCARD_NEXT, 0),
            self.write_fpar(self.FPAR_AOM_TRIGGER_DELAY, delay),
            self.write_fpar(self.FPAR_AOM_OFF_TIME, off_time),
        )
        if any(result != AdwinStatus.EXECUTED for result in initialization):
            raise RuntimeError("Could not initialize the isolated fiber AOM parameters.")
        started = []
        try:
            for filename, slot in expected:
                status = self.start_adwin_processes(
                    [filename], load_processes=True, verify_process_status=False
                )
                if status != AdwinStatus.EXECUTED:
                    raise RuntimeError(f"Could not load and start fiber AOM slot {slot}.")
                started.append(filename)
            time.sleep(0.03)
            event_signature, es = self.read_par(self.PAR_AOM_EVENT_SIGNATURE)
            timer_signature, ts = self.read_par(self.PAR_AOM_TIMER_SIGNATURE)
            if (
                es != AdwinStatus.EXECUTED
                or ts != AdwinStatus.EXECUTED
                or int(event_signature or 0) != self.AOM_EVENT_SIGNATURE
                or int(timer_signature or 0) != self.AOM_TIMER_SIGNATURE
            ):
                raise RuntimeError("Fiber AOM process signature verification failed.")
        except RuntimeError:
            if started:
                self.stop_adwin_processes(
                    started[::-1], clear_processes=True, verify_process_status=False
                )
            raise
        self._owns_aom_processes = True

    def configure_aom(self, armed, trigger_delay, off_time, manual_on=True):
        """Configure EVENT-IN blanking or the disarmed manual DIO7 state."""
        if self.pid_mode != "phase" or not self._owns_aom_processes:
            return False
        try:
            delay, duration = self._validated_aom_timing(trigger_delay, off_time)
        except (TypeError, ValueError):
            return False
        with self._thread_lock:
            if self.write_par(self.PAR_AOM_ARMED, 0) != AdwinStatus.EXECUTED:
                return False
            results = (
                self.write_fpar(self.FPAR_AOM_TRIGGER_DELAY, delay),
                self.write_fpar(self.FPAR_AOM_OFF_TIME, duration),
                self.write_par(self.PAR_AOM_MANUAL_ON, int(bool(manual_on))),
            )
            if any(result != AdwinStatus.EXECUTED for result in results):
                return False
            return not armed or self.write_par(self.PAR_AOM_ARMED, 1) == AdwinStatus.EXECUTED

    def get_aom_status(self):
        """Read GUI-only AOM status; no value participates in real-time timing."""
        if self.pid_mode != "phase" or not self._owns_aom_processes:
            return {"aom_available": False, "aom_valid": False}
        names = {
            "aom_armed": self.PAR_AOM_ARMED,
            "aom_manual_on": self.PAR_AOM_MANUAL_ON,
            "aom_state": self.PAR_AOM_STATE,
            "aom_blank_active": self.PAR_AOM_BLANK_ACTIVE,
            "aom_trigger_count": self.PAR_AOM_TRIGGER_COUNT,
            "aom_output_on": self.PAR_AOM_OUTPUT_ON,
        }
        result = {"aom_available": True}
        valid = True
        for name, index in names.items():
            value, status = self.read_par(index)
            valid = valid and status == AdwinStatus.EXECUTED
            result[name] = 0 if value is None else int(value)
        for name, index in (
            ("aom_trigger_delay", self.FPAR_AOM_TRIGGER_DELAY),
            ("aom_off_time", self.FPAR_AOM_OFF_TIME),
            ("aom_elapsed", self.FPAR_AOM_ELAPSED),
        ):
            value, status = self.read_fpar(index)
            valid = valid and status == AdwinStatus.EXECUTED
            result[name] = 0.0 if value is None else float(value)
        result["aom_valid"] = valid
        return result

    @property
    def _supports_differential(self):
        return (
            self.pid_mode == "phase"
            and (int(self._counter_enable_mask) & self.DIFFERENTIAL_COUNTER_MASK)
            == self.DIFFERENTIAL_COUNTER_MASK
        )

    def set_detector_mode(self, channel):
        """Select the ADwin-local detector while scanning and PID are idle."""
        if channel not in self._constraints.channels:
            return False
        mode = self.DETECTOR_MODES[channel]
        with self._thread_lock:
            if mode == self._detector_mode:
                return True
            if self._pid_active or self.module_state() != "idle":
                return False
            state, status = self.read_par(self.PAR_STATE)
            if status != AdwinStatus.EXECUTED or state not in (
                self.STATE_IDLE, self.STATE_COMPLETE, self.STATE_RELOCK_FAILED,
            ):
                return False
            if self.write_par(self.PAR_DETECTOR_MODE, mode) != AdwinStatus.EXECUTED:
                return False
            self._detector_mode = mode
            return True

    def detector_resources(self, channel):
        """Return every physical input used by the selected detector."""
        if channel == self.DIFFERENTIAL_CHANNEL:
            return tuple(("counter", index) for index in self.DIFFERENTIAL_COUNTERS)
        if channel == "apd":
            return (("counter", int(self._apd_counter)),)
        return (("adc", int(self._input_channel)),)

    def on_deactivate(self):
        """Zero the configured DAC and stop only the process owned by this module."""
        if self._owns_aom_processes:
            self.write_par(self.PAR_AOM_ARMED, 0)
            self.write_par(self.PAR_AOM_MANUAL_ON, 1)
            time.sleep(0.02)
            self.stop_adwin_processes(
                [self._aom_event_process_file, self._aom_timer_process_file],
                clear_processes=True,
                wait_timeout=1.25,
                verify_process_status=False,
            )
            self._owns_aom_processes = False
        if self._owns_process:
            self.write_fpar(self.FPAR_TARGET, 0.0)
            self.write_par(self.PAR_COMMAND, self.COMMAND_STOP_AND_ZERO)
            time.sleep(0.05)
            self.stop_adwin_processes(
                [self._process_file],
                clear_processes=True,
                wait_timeout=1.25,
                verify_process_status=bool(self._verify_process_slot_status),
            )
            self._owns_process = False
        self._pid_active = False
        self._target["voltage"] = 0.0
        self._active_output_channel = None
        self._active_input_channel = None
        self._unlock_module_state()

    @property
    def scan_settings(self):
        with self._thread_lock:
            return {
                "axes": tuple(self._scan_settings["axes"]),
                "range": tuple(self._scan_settings["range"]),
                "resolution": tuple(self._scan_settings["resolution"]),
                "frequency": float(self._scan_settings["frequency"]),
            }

    def get_constraints(self):
        return self._constraints

    def configure_scan(self, scan_settings):
        with self._thread_lock:
            if self._pid_active:
                self.log.error("Cannot configure a scan while the ADwin PID is active.")
                return True, self.scan_settings
            if self.module_state() != "idle":
                self.log.error(
                    f"Cannot configure the {self.DEVICE_LABEL} while a scan is running."
                )
                return True, self.scan_settings

            axes = tuple(scan_settings.get("axes", ("voltage",)))
            ranges = tuple(
                tuple(r)
                for r in scan_settings.get("range", (self._voltage_limits,))
            )
            resolution = tuple(scan_settings.get("resolution", (100,)))
            frequency = float(scan_settings.get("frequency", 10.0))
            axis = self._constraints.axes["voltage"]

            if axes != ("voltage",) or len(ranges) != 1 or len(resolution) != 1:
                self.log.error(
                    f"The {self.DEVICE_LABEL} supports only a 1D voltage scan."
                )
                return True, self.scan_settings
            if ranges[0][0] < axis.min_value or ranges[0][1] > axis.max_value:
                self.log.error(
                    f"The scan range must remain within "
                    f"{self._voltage_limits[0]:g} V to "
                    f"{self._voltage_limits[1]:g} V."
                )
                return True, self.scan_settings
            if not axis.min_resolution <= int(resolution[0]) <= axis.max_resolution:
                self.log.error("The requested scan resolution is outside the configured limits.")
                return True, self.scan_settings
            if not axis.min_frequency <= frequency <= axis.max_frequency:
                self.log.error("The requested scan frequency is outside the configured limits.")
                return True, self.scan_settings

            self._scan_settings = {
                "axes": axes,
                "range": ((float(ranges[0][0]), float(ranges[0][1])),),
                "resolution": (int(resolution[0]),),
                "frequency": frequency,
            }
            return False, self.scan_settings

    def move_absolute(self, position, velocity=None, blocking=False):
        del velocity, blocking
        with self._thread_lock:
            if self._pid_active:
                self.log.error("Cannot set a manual voltage while the ADwin PID is active.")
                return self.get_target()
            if self.module_state() != "idle":
                self.log.error(
                    f"Cannot set the {self.DEVICE_LABEL} voltage during a scan."
                )
                return self.get_target()
            if "voltage" not in position:
                return self.get_target()

            value = float(np.clip(position["voltage"], *self._voltage_limits))
            if value != float(position["voltage"]):
                self.log.warning(
                    f"{self.DEVICE_LABEL.capitalize()} voltage was clipped to "
                    f"the {self._voltage_limits[0]:g}-"
                    f"{self._voltage_limits[1]:g} V range."
                )
            if self.write_fpar(self.FPAR_TARGET, value) == AdwinStatus.EXECUTED:
                self._target["voltage"] = value
            return self.get_target()

    def move_relative(self, distance, velocity=None, blocking=False):
        value = self._target["voltage"] + float(distance.get("voltage", 0.0))
        return self.move_absolute({"voltage": value}, velocity, blocking)

    def get_target(self):
        return self._target.copy()

    def get_position(self):
        # There is no independent stretcher-position feedback; return the DAC target.
        return self.get_target()

    def get_max_move_velocity(self):
        return float(self._frequency_range[1])

    @property
    def pid_input_range(self):
        if self._detector_mode == 2:
            return -1.0, 1.0
        if self._detector_mode == 1:
            return 0.0, 1.0e9
        half_range = float(self._adc_half_range)
        return -half_range, half_range

    def _validated_pid_parameters(self, parameters):
        merged = dict(self._pid_parameters)
        merged.update(parameters or {})
        try:
            validated = {
                "p": float(merged["p"]),
                "i": float(merged["i"]),
                "d": float(merged["d"]),
                "setpoint": float(merged["setpoint"]),
                "update_rate": float(merged["update_rate"]),
                "filter_cutoff": float(merged["filter_cutoff"]),
                "auto_relock": bool(merged["auto_relock"]),
                "relock_ramp_rate": float(merged["relock_ramp_rate"]),
                "relock_min_travel": float(merged["relock_min_travel"]),
                "lock_mode": int(merged.get("lock_mode", 0)),
                "fringe_period": float(merged.get("fringe_period", 0.0)),
                "edge_margin": float(merged.get("edge_margin", self._pid_phase_edge_margin)),
                "dither_amplitude": float(merged.get("dither_amplitude", self._pid_phase_dither_amplitude)),
                "desired_slope": float(merged.get("desired_slope", 0.0)),
                "phase_offset": float(merged.get("phase_offset", 0.0)),
                "phase_amplitude": float(merged.get("phase_amplitude", 1.0)),
                "phase_target_cos": float(merged.get("phase_target_cos", 1.0)),
                "phase_target_sin": float(merged.get("phase_target_sin", 0.0)),
                "max_step": float(merged.get("max_step", self._pid_max_step)),
            }
            if self.pid_mode == "phase":
                validated["derivative_cutoff"] = float(
                    merged.get("derivative_cutoff", 0.30)
                )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("PID parameters must be numeric.") from error

        numeric_values = (
            value
            for name, value in validated.items()
            if name not in ("auto_relock", "lock_mode")
        )
        if not all(np.isfinite(value) for value in numeric_values):
            raise ValueError("PID parameters must be finite numbers.")
        if not self.pid_input_range[0] <= validated["setpoint"] <= self.pid_input_range[1]:
            raise ValueError(
                "PID setpoint must be inside the selected detector's signal range."
            )
        if not self.PID_MIN_UPDATE_RATE <= validated["update_rate"] <= self.PID_MAX_UPDATE_RATE:
            raise ValueError("PID update rate must be between 1 Hz and 10000 Hz.")
        if not (
            self.PID_MIN_FILTER_CUTOFF
            <= validated["filter_cutoff"]
            <= validated["update_rate"] / 2.0
        ):
            raise ValueError(
                "PID filter cutoff must be at least 0.1 Hz and no more than "
                "half the PID update rate."
            )
        if self.pid_mode == "phase" and not (
            0.01 <= validated["derivative_cutoff"] <= validated["update_rate"] / 2.0
        ):
            raise ValueError(
                "Derivative filter cutoff must be at least 0.01 Hz and no more than "
                "half the PID update rate."
            )
        if not (
            self.PID_MIN_RELOCK_RAMP_RATE
            <= validated["relock_ramp_rate"]
            <= self.PID_MAX_RELOCK_RAMP_RATE
        ):
            raise ValueError("Relock ramp rate must be between 0.01 V/s and 5 V/s.")
        if validated["lock_mode"] not in (0, 1, 2):
            raise ValueError(
                "Phase lock mode must be level (0), dithered phase (1), "
                "or direct phase (2)."
            )
        output_span = self._voltage_limits[1] - self._voltage_limits[0]
        if not 0.0001 <= validated["max_step"] <= output_span:
            raise ValueError(
                "Maximum PID correction per update must be between 0.0001 V "
                "and the configured output span."
            )
        if validated["fringe_period"] < 0 or validated["fringe_period"] > output_span:
            raise ValueError("Fringe period must be positive and no larger than the output span.")
        if not 0.01 <= validated["edge_margin"] < output_span / 2.0:
            raise ValueError("Phase edge margin must remain inside the output range.")
        if not 0.0001 <= validated["dither_amplitude"] < output_span / 2.0:
            raise ValueError("Phase dither amplitude is outside the output range.")
        if validated["phase_amplitude"] <= 0.0:
            raise ValueError("Fitted phase-lock amplitude must be positive.")
        travel_min, travel_max = self.pid_relock_travel_range
        if not travel_min <= validated["relock_min_travel"] <= travel_max:
            raise ValueError(
                f"Relock minimum travel must be between {travel_min:g} V "
                f"and {travel_max:g} V."
            )
        return validated

    def configure_pid(self, parameters):
        """Write PID settings; the loop itself remains entirely on the ADwin."""
        with self._thread_lock:
            try:
                validated = self._validated_pid_parameters(parameters)
            except ValueError as error:
                self.log.error(str(error))
                return False

            controls = [
                self._scan_first_settle_time,
                self._scan_point_settle_time,
                validated["max_step"],
                self._scan_integration_time,
                validated["phase_offset"],
                validated["phase_amplitude"],
                validated["phase_target_cos"],
                validated["phase_target_sin"],
            ]
            if self.pid_mode == "phase":
                controls.append(validated["derivative_cutoff"])
            results = (
                self.write_data_float(
                    np.asarray(controls, dtype=np.float32),
                    self.DATA_CONTROL,
                    1,
                    len(controls),
                ),
                self.write_fpar(self.FPAR_PID_P, validated["p"]),
                self.write_fpar(self.FPAR_PID_I, validated["i"]),
                self.write_fpar(self.FPAR_PID_D, validated["d"]),
                self.write_fpar(self.FPAR_PID_SETPOINT, validated["setpoint"]),
                self.write_fpar(
                    self.FPAR_PID_UPDATE_RATE, validated["update_rate"]
                ),
                self.write_fpar(
                    self.FPAR_PID_FILTER_CUTOFF, validated["filter_cutoff"]
                ),
                self.write_fpar(
                    self.FPAR_RELOCK_RAMP_RATE,
                    validated["relock_ramp_rate"],
                ),
                self.write_fpar(
                    self.FPAR_RELOCK_MIN_TRAVEL,
                    validated["relock_min_travel"],
                ),
                self.write_par(
                    self.PAR_AUTO_RELOCK, int(validated["auto_relock"])
                ),
            )
            if self.pid_mode == "phase":
                results += (
                    self.write_par(self.PAR_LOCK_MODE, validated["lock_mode"]),
                    self.write_fpar(self.FPAR_FRINGE_PERIOD, validated["fringe_period"]),
                    self.write_fpar(self.FPAR_PHASE_EDGE_MARGIN, validated["edge_margin"]),
                    self.write_fpar(self.FPAR_PHASE_DITHER_AMPLITUDE, validated["dither_amplitude"]),
                    self.write_fpar(self.FPAR_PHASE_DESIRED_SLOPE, validated["desired_slope"]),
                )
            if any(result != AdwinStatus.EXECUTED for result in results):
                self.log.error("Could not write the ADwin PID parameters.")
                return False
            self._pid_parameters = validated
            if self._pid_active:
                if (
                    self.write_par(self.PAR_COMMAND, self.COMMAND_UPDATE_PID)
                    != AdwinStatus.EXECUTED
                ):
                    return False
            return True

    def start_pid(self, parameters=None):
        with self._thread_lock:
            if self.module_state() != "idle":
                self.log.error("Cannot start the PID while a scan is running.")
                return False
            if parameters is not None or self.pid_mode == "phase":
                if not self.configure_pid(parameters):
                    return False
            if (
                self.write_par(self.PAR_COMMAND, self.COMMAND_START_PID)
                != AdwinStatus.EXECUTED
            ):
                return False

            # The idle process runs at 10 Hz, so allow one idle event to accept
            # the command before checking its state.
            time.sleep(0.12)
            state, status = self.read_par(self.PAR_STATE)
            self._pid_active = (
                status == AdwinStatus.EXECUTED
                and int(state) in (self.STATE_PID, self.STATE_RELOCK, self.STATE_PHASE_TRANSFER)
            )
            if not self._pid_active:
                self.log.error("The ADwin process did not enter PID mode.")
            return self._pid_active

    def stop_pid(self):
        """Disable PID without changing the last DAC output value."""
        with self._thread_lock:
            if (
                self.write_par(self.PAR_COMMAND, self.COMMAND_STOP_PID_HOLD)
                != AdwinStatus.EXECUTED
            ):
                return False

            # At the minimum 1 Hz rate the process may need up to one full
            # event period to acknowledge the stop command.
            deadline = time.monotonic() + 1.2
            state = self.STATE_PID
            controlled_states = (self.STATE_PID, self.STATE_RELOCK, self.STATE_PHASE_TRANSFER)
            while state in controlled_states and time.monotonic() < deadline:
                time.sleep(0.01)
                state, status = self.read_par(self.PAR_STATE)
                if status != AdwinStatus.EXECUTED:
                    return False
                state = int(state)
            self._pid_active = state in controlled_states
            if self._pid_active:
                self.log.error("The ADwin process did not leave PID mode.")
                return False
            output, status = self.read_fpar(self.FPAR_TARGET)
            if status == AdwinStatus.EXECUTED:
                self._target["voltage"] = float(
                    np.clip(output, *self._voltage_limits)
                )
            return status == AdwinStatus.EXECUTED

    def is_pid_active(self):
        return bool(self._pid_active)

    def get_pid_status(self):
        """Return display/status values; these reads are not part of the PID loop."""
        with self._thread_lock:
            state, state_status = self.read_par(self.PAR_STATE)
            relock_direction, relock_direction_status = self.read_par(
                self.PAR_RELOCK_DIRECTION
            )
            auto_relock, auto_relock_status = self.read_par(self.PAR_AUTO_RELOCK)
            detector_mode, detector_mode_status = self.read_par(self.PAR_DETECTOR_MODE)
            counter_status, counter_status_status = self.read_par(self.PAR_COUNTER_STATUS)
            indices = {
                "output_voltage": self.FPAR_TARGET,
                "input_voltage": self.FPAR_LATEST_INPUT,
                "p": self.FPAR_PID_P,
                "i": self.FPAR_PID_I,
                "d": self.FPAR_PID_D,
                "setpoint": self.FPAR_PID_SETPOINT,
                "update_rate": self.FPAR_PID_UPDATE_RATE,
                "error": self.FPAR_PID_ERROR,
                "filter_cutoff": self.FPAR_PID_FILTER_CUTOFF,
                "filtered_input_voltage": self.FPAR_FILTERED_INPUT,
                "relock_ramp_rate": self.FPAR_RELOCK_RAMP_RATE,
                "relock_min_travel": self.FPAR_RELOCK_MIN_TRAVEL,
            }
            phase_values = {}
            lock_mode = 0
            transfer_count = 0
            lock_mode_status = AdwinStatus.EXECUTED
            transfer_count_status = AdwinStatus.EXECUTED
            if self.pid_mode == "phase":
                lock_mode, lock_mode_status = self.read_par(self.PAR_LOCK_MODE)
                transfer_count, transfer_count_status = self.read_par(
                    self.PAR_PHASE_TRANSFER_COUNT
                )
                phase_indices = {
                    "fringe_period": self.FPAR_FRINGE_PERIOD,
                    "edge_margin": self.FPAR_PHASE_EDGE_MARGIN,
                    "dither_amplitude": self.FPAR_PHASE_DITHER_AMPLITUDE,
                    "desired_slope": self.FPAR_PHASE_DESIRED_SLOPE,
                }
                for name, index in phase_indices.items():
                    value, status = self.read_fpar(index)
                    valid_phase = status == AdwinStatus.EXECUTED
                    lock_mode_status = (
                        lock_mode_status if valid_phase else status
                    )
                    phase_values[name] = None if value is None else float(value)
            values = {}
            valid = (
                state_status == AdwinStatus.EXECUTED
                and relock_direction_status == AdwinStatus.EXECUTED
                and auto_relock_status == AdwinStatus.EXECUTED
                and lock_mode_status == AdwinStatus.EXECUTED
                and transfer_count_status == AdwinStatus.EXECUTED
                and detector_mode_status == AdwinStatus.EXECUTED
                and counter_status_status == AdwinStatus.EXECUTED
            )
            for name, index in indices.items():
                value, status = self.read_fpar(index)
                valid = valid and status == AdwinStatus.EXECUTED
                values[name] = None if value is None else float(value)

            state_value = None if state is None else int(state)
            active = valid and state_value in (self.STATE_PID, self.STATE_RELOCK, self.STATE_PHASE_TRANSFER)
            self._pid_active = active
            if valid:
                self._target["voltage"] = float(
                    np.clip(values["output_voltage"], *self._voltage_limits)
                )
            status_count = 8 if self.pid_mode == "phase" else 4
            differential = self._supports_differential and detector_mode == 2
            if differential:
                status_count = 13
            apd_data, apd_status = self.read_data_float(self.DATA_APD_STATUS, 1, status_count)
            valid = valid and apd_status == AdwinStatus.EXECUTED
            apd_data = np.asarray(
                apd_data if apd_data is not None else [np.nan] * status_count,
                dtype=float,
            )
            if self.pid_mode == "phase":
                phase_values.update(
                    pid_updates=float(apd_data[4]),
                    pid_step_limited=float(apd_data[5]),
                    pid_rail_limited=float(apd_data[6]),
                    derivative_cutoff=float(apd_data[7]),
                )
            if differential:
                differential_valid = bool(np.isfinite(apd_data[12]) and apd_data[12] == 1)
                phase_values.update(
                    cnt1_rate=float(apd_data[8]),
                    cnt3_rate=float(apd_data[9]),
                    differential_valid=differential_valid,
                    differential_raw=float(apd_data[10]) if differential_valid else np.nan,
                    differential_filtered=float(apd_data[11]) if differential_valid else np.nan,
                )
            max_step_data, max_step_status = self.read_data_float(
                self.DATA_CONTROL, 3, 1
            )
            valid = valid and max_step_status == AdwinStatus.EXECUTED
            max_step_data = np.asarray(
                max_step_data if max_step_data is not None else [np.nan],
                dtype=float,
            )
            applied_max_step = (
                float(max_step_data[0])
                if np.isfinite(max_step_data[0])
                else float(self._pid_parameters["max_step"])
            )
            if valid:
                self._pid_parameters["max_step"] = applied_max_step
            aom_values = self.get_aom_status() if self.pid_mode == "phase" else {}
            return {
                "valid": valid,
                "active": active,
                "pid_mode": self.pid_mode,
                "state": state_value,
                "auto_relock": False if auto_relock is None else bool(auto_relock),
                "lock_mode": 0 if lock_mode is None else int(lock_mode),
                "phase_transfer_count": 0 if transfer_count is None else int(transfer_count),
                "detector_mode": self.DIFFERENTIAL_CHANNEL if differential else (
                    "apd" if detector_mode == 1 else "photodiode"
                ),
                "counter_status": 0 if counter_status is None else int(counter_status),
                "apd_count_rate": float(apd_data[0]),
                "apd_filtered_rate": float(apd_data[1]),
                "apd_count_delta": float(apd_data[2]),
                "apd_counter_value": float(apd_data[3]),
                "relock_direction": (
                    0 if relock_direction is None else int(relock_direction)
                ),
                "output_min": self._voltage_limits[0],
                "output_max": self._voltage_limits[1],
                "max_step": applied_max_step,
                **aom_values,
                **phase_values,
                **values,
            }

    def start_scan(self):
        with self._thread_lock:
            if self._pid_active:
                self.log.error("Cannot start a scan while the ADwin PID is active.")
                return -1
            if self.module_state() != "idle":
                self.log.error(f"A {self.DEVICE_LABEL} scan is already running.")
                return -1

            start, stop = self._scan_settings["range"][0]
            points = self._scan_settings["resolution"][0]
            frequency = self._scan_settings["frequency"]
            self._scan_return_target = float(self._target["voltage"])
            voltages = np.linspace(start, stop, points, dtype=np.float32)
            voltages = np.clip(voltages, *self._voltage_limits)

            if self.write_data_float(
                voltages, self.DATA_VOLTAGES, 1, points
            ) != AdwinStatus.EXECUTED:
                return -1
            if self.write_data_float(
                np.zeros(points, dtype=np.float32),
                self.DATA_PHOTODIODE,
                1,
                points,
            ) != AdwinStatus.EXECUTED:
                return -1
            if self.write_data_float(
                np.zeros(points, dtype=np.float32),
                self.DATA_APD_SCAN,
                1,
                points,
            ) != AdwinStatus.EXECUTED:
                return -1
            if self.write_data_float(
                np.asarray(
                    [
                        self._scan_first_settle_time,
                        self._scan_point_settle_time,
                        self._pid_parameters["max_step"],
                        self._scan_integration_time,
                        self._pid_parameters["phase_offset"],
                        self._pid_parameters["phase_amplitude"],
                        self._pid_parameters["phase_target_cos"],
                        self._pid_parameters["phase_target_sin"],
                    ],
                    dtype=np.float32,
                ),
                self.DATA_CONTROL,
                1,
                8,
            ) != AdwinStatus.EXECUTED:
                return -1

            self.write_par(self.PAR_LENGTH, points)
            self.write_par(self.PAR_ACQUIRED, 0)
            self.write_par(self.PAR_ERROR, 0)
            self.write_fpar(self.FPAR_SCAN_FREQUENCY, frequency)
            self.write_fpar(self.FPAR_ADC_HALF_RANGE, float(self._adc_half_range))

            self._scan_data = ScanData(
                channels=tuple(self._constraints.channels.values()),
                scan_axes=(self._constraints.axes["voltage"],),
                scan_range=self._scan_settings["range"],
                scan_resolution=self._scan_settings["resolution"],
                scan_frequency=frequency,
                target_at_start={"voltage": self._scan_return_target},
            )
            self._scan_data.new_scan()
            self._last_read_index = 0
            self.module_state.lock()
            if (
                self.write_par(self.PAR_COMMAND, self.COMMAND_START)
                != AdwinStatus.EXECUTED
            ):
                self._unlock_module_state()
                return -1

            # The idle ADwin process runs at 10 Hz. Until it consumes the
            # command, PAR_STATE can still contain COMPLETE from the previous
            # scan. Do not expose that stale state to the first Qudi data poll.
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                state, state_status = self.read_par(self.PAR_STATE)
                acquired, acquired_status = self.read_par(self.PAR_ACQUIRED)
                if (
                    state_status == AdwinStatus.EXECUTED
                    and acquired_status == AdwinStatus.EXECUTED
                ):
                    state = int(state)
                    acquired = int(acquired)
                    if state == self.STATE_SCANNING:
                        return 0
                    # A very short scan may finish between status polls. Since
                    # PAR_ACQUIRED was reset above, a non-zero value proves the
                    # new command was accepted and its data can be collected.
                    if state == self.STATE_COMPLETE and acquired > 0:
                        return 0
                    if state == self.STATE_ERROR:
                        error_code, _ = self.read_par(self.PAR_ERROR)
                        self.log.error(
                            f"ADwin {self.DEVICE_LABEL} rejected the scan "
                            f"with error {error_code}."
                        )
                        self.emergency_stop()
                        return -1
                time.sleep(0.005)

            self.log.error(
                f"ADwin {self.DEVICE_LABEL} process did not acknowledge "
                "the scan command."
            )
            self.emergency_stop()
            return -1

    def get_scan_data(self):
        with self._thread_lock:
            if self._scan_data is None:
                return None
            if self.module_state() == "idle":
                return self._scan_data

            acquired, acquired_status = self.read_par(self.PAR_ACQUIRED)
            state, state_status = self.read_par(self.PAR_STATE)
            if (
                acquired_status != AdwinStatus.EXECUTED
                or state_status != AdwinStatus.EXECUTED
            ):
                self.log.error(
                    f"Could not read the {self.DEVICE_LABEL} scan status."
                )
                self.emergency_stop()
                return self._scan_data

            acquired = min(max(int(acquired), 0), self._scan_settings["resolution"][0])
            if acquired > self._last_read_index:
                count = acquired - self._last_read_index
                values, read_status = self.read_data_float(
                    self.DATA_PHOTODIODE, self._last_read_index + 1, count
                )
                if read_status != AdwinStatus.EXECUTED:
                    self.emergency_stop()
                    return self._scan_data
                self._scan_data.data["photodiode"][self._last_read_index:acquired] = values
                apd_values, apd_status = self.read_data_float(
                    self.DATA_APD_SCAN, self._last_read_index + 1, count
                )
                if apd_status != AdwinStatus.EXECUTED:
                    self.emergency_stop()
                    return self._scan_data
                self._scan_data.data["apd"][self._last_read_index:acquired] = apd_values
                if self._detector_mode == 2:
                    differential, result = self.read_data_float(
                        self.DATA_DIFFERENTIAL_SCAN, self._last_read_index + 1, count
                    )
                    if result != AdwinStatus.EXECUTED:
                        self.emergency_stop()
                        return self._scan_data
                    differential = np.asarray(differential, dtype=float)
                    self._scan_data.data[self.DIFFERENTIAL_CHANNEL][self._last_read_index:acquired] = (
                        np.where(np.abs(differential) <= 1, differential, np.nan)
                    )
                self._last_read_index = acquired

            if acquired:
                start, stop = self._scan_settings["range"][0]
                target = np.linspace(start, stop, self._scan_settings["resolution"][0])[
                    acquired - 1
                ]
                self._target["voltage"] = float(
                    np.clip(target, *self._voltage_limits)
                )

            if int(state) == self.STATE_ERROR:
                error_code, _ = self.read_par(self.PAR_ERROR)
                self.log.error(
                    f"ADwin {self.DEVICE_LABEL} process reported error {error_code}."
                )
                self.emergency_stop()
            elif int(state) == self.STATE_COMPLETE:
                self._target["voltage"] = float(
                    np.clip(self._scan_return_target, *self._voltage_limits)
                )
                self._unlock_module_state()

            return self._scan_data

    def stop_scan(self):
        with self._thread_lock:
            if self.module_state() != "idle" and not self._pid_active:
                self.write_par(self.PAR_COMMAND, self.COMMAND_STOP_AND_ZERO)
                self.write_fpar(self.FPAR_TARGET, 0.0)
                self._target["voltage"] = 0.0
                self._unlock_module_state()
            return 0

    def emergency_stop(self):
        self.write_fpar(self.FPAR_TARGET, 0.0)
        self.write_par(self.PAR_COMMAND, self.COMMAND_STOP_AND_ZERO)
        self._target["voltage"] = 0.0
        self._pid_active = False
        self._unlock_module_state()
        self.log.warning(
            f"{self.DEVICE_LABEL.capitalize()} control was stopped and DAC "
            f"{self._active_output_channel or self._output_channel} was commanded to 0 V."
        )
        return 0

    def reset(self):
        """Safely stop this feature; never reboot the shared ADwin."""
        return self.emergency_stop()

    def _unlock_module_state(self):
        if self.module_state() != "idle":
            try:
                self.module_state.unlock()
            except FysomError:
                pass

import json
import sys

if sys.version_info.major == 2:
    pass
else:
    pass


import importlib
import time

from qudi.logic import misc

importlib.reload(misc)
import collections
import datetime
import os
import threading
import traceback

import numpy as np
import pandas as pd
from PySide2 import QtTest
from qm import SimulationConfig

simulation_config = SimulationConfig(duration=1_000)  # In clock cycles = 4ns

# TODO replace import with a connector to that
import base64
import hashlib
from collections import OrderedDict
from collections.abc import Sequence
from numbers import Number
from typing import Any

from qudi.logic import efficient_trace_store, recording_storage
from qudi.logic.qudip_enhanced import data_handling, save_qutip_enhanced
from qudi.logic.qudip_enhanced.data_generation import DataGeneration
from qudi.logic.qudip_enhanced.util import ret_property_list_element
from qudi.logic.queue.queue_logic import queue_logic
from qudi.util.mutex import Mutex


class NuclearOPs(DataGeneration):
    """High-level measurement runner used by queue userscripts.

    ``NuclearOPs`` coordinates sequence generation, hardware setup, trace
    acquisition, analysis, refocus actions, and result persistence. Long-running
    methods accept a cooperative ``abort`` event so the queue can stop them
    cleanly without forcing thread termination.

    Special keys in current iterator:

    'sweeps': list of sweep indices, used to track progress through the iterator and for saving intermediate results.
    'click_channel': Timetagger channel for click detection.

    'Laser_freqs_MHz': can be used to sweep the laser frequency. this input is converted from Hz to voltage used in the Quantummachine code to tune the laser.

    'B_amp': magnetic field amplitude in mT
    'B_theta': magnetic field polar angle in degree
    'B_phi': magnetic field azimuthal angle in degree
    'smiq_freq': SMIQ CW microwave frequency in Hz
    'laser_frequency_offset_hz': slow laser-frequency offset from the PLE resonance;
        positive values increase optical frequency. Requires PLE refocus and wavemeter lock.

    """

    queue: queue_logic

    # TODO use the qudi state machine instead maybe?
    state = ret_property_list_element(
        "state",
        [
            "idle",
            "run",
            "sequence_testing",
            "sequence_debug_interrupted",
            "sequence_ok",
        ],
    )
    #
    # # Tracking stuff:
    refocus_interval = misc.ret_property_typecheck("refocus_interval", int)
    odmr_interval = misc.ret_property_typecheck("odmr_interval", Number)
    additional_recalibration_interval = misc.ret_property_typecheck(
        "additional_recalibration_interval", int
    )

    __TITLE_DATE_FORMAT__ = "%Y%m%dh%Hm%Ms%S"
    IDLE_LASERSCANNER_DLC_SET_VOLTAGE = 60

    def __init__(self) -> None:  # TODO - revert back here from the self.queue.
        """Initialize measurement defaults and runtime state."""

        super().__init__()
        self.queue: queue_logic

        self.state = "idle"
        self._state = self.state

        # Options
        self.lock_laser_to_wavemeter: bool = False

        self.do_ple_refocus_A1: bool = False
        self.ple_refocus_interval: int = 60

        self.do_crc: bool = False

        self.do_confocal_refocus_red: bool = False
        self.do_confocal_refocus_green: bool = False
        self.measure_A1_power: bool = False
        self.measure_A2_power: bool = False

        self.use_defect_frame: bool = False

        # Parameters
        self.default_slow_changing_parameters = [
            "sweeps",
            "B_amp",
            "B_theta",
            "B_phi",
            "smiq_freq",
            "smiq_power_dbm",
            "laser_frequency_offset_hz",
        ]
        self.slow_changing_parameters = list(self.default_slow_changing_parameters)
        self.fast_changing_parameters = []
        self.parameter_loop_modes = {}
        self.sweeps_OPX: list = []
        self.sweep_keys_OPX: list = []
        self.i_1_array: np.ndarray
        self.i_2_array: np.ndarray

        self.manual_pause = False
        self.hashed = False
        self._rf_sequence_names_this_run: set[str] = set()
        self.start_pause_time = 1.75
        self.end_pause_time = 6.50

        # FIXME: Go through all that and set it correctly from QUDI
        self.A1LaserPower = 1  # nW
        self.A2LaserPower = 1  # nW
        self.refocus_cw_odmr = False
        self.refocus_pulsed_odmr = False
        self.do_interferometerPhase_locking = False
        self.wavemeter_lock = False
        self.yellow_repump_compensation = False
        self.last_red_confocal_refocus = -10000
        self.last_odmr_refocus = -10000
        self.last_ple_refocus = -10000
        self.confocal_refocus_interval = 0
        self.ple_refocus_interval = 0
        self.odmr_refocus_interval = 0
        self.last_interferometer_refocus = -10000
        self.interferometer_refocus_interval = 0
        self.save_smartly = False
        # Opt in before run(): raw traces go to disk; live results stay in RAM.
        self.save_trace_efficient = False
        self.use_hist = False
        # Only the chosen histogram detector is recorded, plus shot markers.
        self.save_hist_timetags = True
        # Finalize raw blocks here; validate/compress on demand in analysis.
        self.defer_histogram_conversion = True
        self._histogram_logic = None
        self._histogram_owner_token = None
        self._histogram_snapshot = None
        self.histogram_per_acquisition = False
        self._ple_resonance_wavelength_nm = None
        self._laser_offset_applied_hz = None
        self._laser_offset_state = {}
        self.laser_lock_tolerance_hz = 50e6
        self.laser_lock_timeout_s = 30.0
        self.no_trace = False
        self.delay_ps_list = []
        self.window_ps_list = []
        self.two_zpl_apd = False
        self.raw_clicks_processing = False
        self.raw_clicks_processing_channels = [0, 1, 2, 3, 4, 5, 6, 7]
        self._thread_lock = Mutex()
        self.performedRefocus = False
        self.mode = 1

        # self._confocal = self.confocal()
        # self._tt = self.transition_tracker()
        # self._mcas_dict = self.mcas_dict()
        # self._gated_counter = self.gated_counter()

        # activate connectors..

    @property
    def ana_trace(self) -> Any:
        """Shortcut to the gated-counter trace object exposed by the queue."""
        # return np.array([0]) #FIXME

        return self.queue.gated_counter.trace  # self.queue.gated_counter.trace

    @property
    def analyze_type(self) -> Any:
        """Return the active trace-analysis mode from the gated counter."""
        try:
            return self.ana_trace.analyze_type
        except Exception:
            exc_type, exc_value, exc_tb = sys.exc_info()
            traceback.print_exception(exc_type, exc_value, exc_tb)

    @analyze_type.setter
    def analyze_type(self, val: Any) -> None:
        """Set the trace-analysis mode used for newly acquired traces."""
        self.ana_trace.analyze_type = val

    @property
    def number_of_simultaneous_measurements(self) -> int:
        """Return the number of parallel measurements expected per sequence shot."""
        return self.ana_trace.number_of_simultaneous_measurements

    @number_of_simultaneous_measurements.setter
    def number_of_simultaneous_measurements(self, val: int) -> None:
        """Set the number of parallel measurements expected in the analysis trace."""
        self.ana_trace.number_of_simultaneous_measurements = val

    @property  # this comes form data generation.
    def observation_names(self) -> Sequence[str]:
        """Return the observation columns produced by the current run mode."""
        try:
            if hasattr(self, "_observation_names"):
                return self._observation_names
            else:
                zpl_counters = []
                laser_observations = (["laser_resonance_hz", "laser_lock_target_hz", "laser_lock_measured_hz"]
                                      if self.laser_frequency_offset_enabled else [])

                for i, delay_ps in enumerate(self.delay_ps_list):
                    for j, window_ps in enumerate(self.window_ps_list):
                        name = f"zpl_counter_data_{i}_{j}"
                        zpl_counters.append(name)
                        if self.two_zpl_apd:
                            name = f"zpl_2_counter_data_{i}_{j}"
                            zpl_counters.append(name)

                if self.save_smartly:
                    return (
                        [f"result_{i}" for i in range(self.number_of_results)]
                        + zpl_counters
                        + laser_observations
                        + [
                            "trace",
                            "ple_A2",
                            "ple_A1",
                            "average_counts",
                            "events",
                            "thresholds",
                            "start_time",
                            "end_time",
                            "mw_mixing_frequency",
                            "local_oscillator_freq",
                            "confocal_x",
                            "confocal_y",
                            "confocal_z",
                            "A2_Power",
                            "windows_ps",
                            "delays_ps",
                        ]
                    )

                if self.raw_clicks_processing:
                    return zpl_counters + laser_observations + [
                        "average_counts",
                        "events",
                        "start_time",
                        "end_time",
                        "ple_A2",
                        "ple_A1",
                        "confocal_x",
                        "confocal_y",
                        "confocal_z",
                        "A2_Power",
                        "windows_ps",
                        "delays_ps",
                    ]

                else:
                    return (
                        [f"result_{i}" for i in range(self.number_of_results)]
                        + zpl_counters
                        + laser_observations
                        + [
                            "trace",
                            "ple_A2",
                            "ple_A1",
                            "average_counts",
                            "events",
                            "thresholds",
                            "start_time",
                            "end_time",
                            "mw_mixing_frequency",
                            "local_oscillator_freq",
                            "confocal_x",
                            "confocal_y",
                            "confocal_z",
                            "A2_Power",
                            "windows_ps",
                            "delays_ps",
                        ]
                    )
        except Exception:
            exc_type, exc_value, exc_tb = sys.exc_info()
            traceback.print_exception(exc_type, exc_value, exc_tb)

    @property
    def dtypes(self) -> dict[str, Any]:
        """Return dtype hints for the observations stored in the data object."""
        print('Nuclear OPS called "def dtypes"')
        if not hasattr(self, "_dtypes"):
            if self.save_smartly:
                self._dtypes = dict(
                    delays_ps="object",
                    windows_ps="object",
                    trace="object",
                    events="int",
                    start_time="datetime",
                    end_time="datetime",
                    local_oscillator_freq="float",
                    thresholds="object",
                    confocal_x="float",
                    confocal_y="float",
                    confocal_z="float",
                    average_counts="float",
                )

            elif self.raw_clicks_processing:
                self._dtypes = dict(
                    delays_ps="object",
                    windows_ps="object",
                    start_time="datetime",
                    end_time="datetime",
                    events="int",
                    confocal_x="float",
                    confocal_y="float",
                    confocal_z="float",
                    average_counts="float",
                )

            else:
                self._dtypes = dict(
                    delays_ps="object",
                    windows_ps="object",
                    trace="object",
                    events="int",
                    start_time="datetime",
                    end_time="datetime",
                    local_oscillator_freq="float",
                    thresholds="object",
                    confocal_x="float",
                    confocal_y="float",
                    confocal_z="float",
                    average_counts="float",
                )

            for i, delay_ps in enumerate(self.delay_ps_list):
                for j, window_ps in enumerate(self.window_ps_list):
                    name = f"zpl_counter_data_{i}_{j}"
                    self._dtypes.update({name: "object"})

                    if self.two_zpl_apd:
                        name = f"zpl_2_counter_data_{i}_{j}"
                        self._dtypes.update({name: "object"})

        return self._dtypes

    @property
    def number_of_results(self) -> int:
        """Return how many scalar result fields are produced by the trace analysis."""
        return self.ana_trace.number_of_results

    @property
    def setup_parameters(self):
        snapshot = getattr(self, "_setup_parameters", None)
        return snapshot if snapshot is not None else self.queue.transition_tracker.setup_parameters

    def capture_setup_parameters(self):
        """Call before script settings so scan defaults and QUA use one snapshot."""
        self._setup_parameters = self.queue.transition_tracker.setup_parameters
        self.capture_ssr_fidelity_calibration()
        return self._setup_parameters

    def capture_ssr_fidelity_calibration(self):
        """Freeze the latest available SSR calibration with this run's settings snapshot."""
        from qudi.logic.ssr_fidelity_calibration import load_latest
        folder=getattr(self.queue.transition_tracker,'log_folder',None)
        self._ssr_calibration_at_start=None
        self._ssr_calibration_load_error=None
        if folder is not None:
            try:
                self._ssr_calibration_at_start=load_latest(folder)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self._ssr_calibration_load_error=str(exc)

    def save_ssr_fidelity_calibration(self):
        from qudi.logic.ssr_fidelity_calibration import run_record
        if not hasattr(self,'_ssr_calibration_at_start'):
            self.capture_ssr_fidelity_calibration()
            captured_at='first save (script did not capture settings at startup)'
        else:
            captured_at='setup snapshot capture'
        counter=getattr(self.queue,'gated_counter',None)
        sequence=getattr(getattr(counter,'trace',None),'analyze_sequence',None)
        record=run_record(self._ssr_calibration_at_start,self.setup_parameters,
                          getattr(self,"parameters",{}),sequence)
        record['captured_at']=captured_at
        if self._ssr_calibration_load_error:
            record.update(status='invalid_or_unreadable',load_error=self._ssr_calibration_load_error)
        path=os.path.join(self.save_dir,'ssr_fidelity_calibration.json')
        def encode(value):
            if isinstance(value,np.ndarray):return value.tolist()
            if isinstance(value,np.generic):return value.item()
            return str(value)
        with open(path+'.tmp','w',encoding='utf-8') as stream:
            json.dump(record,stream,indent=2,default=encode,allow_nan=False)
        os.replace(path+'.tmp',path)

    def apply_measurement_settings(self) -> None:
        """Use the run's tracker snapshot for analysis, saving and refocus."""
        settings = self.setup_parameters
        for name, value in vars(settings.measurement).items():
            if name in ("consecutive_valid_result_numbers", "average_results"):
                setattr(self.ana_trace, name, value)
            else:
                setattr(self, name, value)
        for name in ("do_ple_refocus_A1", "lock_laser_to_wavemeter", "ple_refocus_interval"):
            setattr(self, name, getattr(settings.ple_refocus, name))
        for name, value in vars(settings.confocal_refocus).items():
            setattr(self, name, value)
        # Cached column types can depend on the previous run's saving mode.
        self.__dict__.pop("_dtypes", None)

    def report_data_progress(self, phase, **values):
        signal = getattr(self.queue, "acquisition_progress", None)
        if signal is not None:
            signal.emit(dict(phase=phase, **values))

    def run(self, abort: Any, **kwargs: Any) -> None:
        """Start either the normal measurement thread or the debug sequence."""
        if abort.is_set():
            return

        self.apply_measurement_settings()
        # Also cover scripts that rely on the run entry point rather than an explicit capture.
        self.capture_ssr_fidelity_calibration()
        if self.laser_frequency_offset_enabled:
            if not (self.do_ple_refocus_A1 and self.lock_laser_to_wavemeter):
                raise ValueError('laser_frequency_offset_hz requires PLE refocus and wavemeter locking')
            self._ple_resonance_wavelength_nm = None
            self._laser_offset_applied_hz = None
            self._laser_offset_state = {}
            self.last_ple_refocus = float('-inf')
        # Rebuild each parameter-specific program once per script start. Older
        # programs stay registered, but are not eligible for reuse in this run.
        self._rf_sequence_names_this_run = set()
        self.report_data_progress("preparing")
        if abort.is_set():
            return

        opx_utils = self.queue.nuclear_ops_opx_utils
        opx_utils.set_setup_parameters(self.setup_parameters)
        if abort.is_set():
            return
        opx_utils.apply_digital_delays(self.queue.awg.qm)
        if abort.is_set():
            return

        self._md = self.queue.awg.mcas_dict
        target = self.run_debug_sequence if getattr(self, "debug_mode", False) else self.run_measurement
        self.thread = threading.Thread(target=target, args=(abort,), kwargs=kwargs)
        self.thread.start()

    def checktime(self, abort: Any) -> bool:
        """Wait within the daily local-time window; return whether we waited.

        Bounds are decimal hours (1.75 = 01:45), start inclusive and end
        exclusive. Overnight windows are supported; equal bounds disable the
        pause. Acquisition blocks already running are allowed to finish.
        """
        start, end = float(self.start_pause_time), float(self.end_pause_time)
        if not all(np.isfinite(value) and 0 <= value <= 24 for value in (start, end)):
            raise ValueError("Pause times must be finite decimal hours between 0 and 24")
        start, end = start % 24, end % 24
        waited = False
        while start != end and not abort.is_set():
            now = datetime.datetime.now()
            hour = (now.hour + now.minute / 60 + now.second / 3600
                    + now.microsecond / 3_600_000_000)
            inside = start <= hour < end if start < end else hour >= start or hour < end
            if not inside:
                break
            if not waited:
                prepare_pause=getattr(self,'prepare_scheduled_pause',None)
                if prepare_pause is not None:
                    prepare_pause()
                resume = (datetime.datetime.combine(now.date(), datetime.time())
                          + datetime.timedelta(hours=end))
                if resume <= now:
                    resume += datetime.timedelta(days=1)
                message = f"Scheduled pause until {resume:%Y-%m-%d %H:%M:%S} (local time)"
                self.queue.log.info(message)
                self.report_data_progress("paused", message=message)
                waited = True
            # Event.wait releases the thread and wakes immediately on Stop.
            abort.wait(timeout=1)
        if waited and not abort.is_set():
            self.queue.log.info("Resuming NuclearOps after scheduled pause")
            self.report_data_progress("preparing")
        return waited

    def check_manual_pause(self, abort: Any) -> None:
        """Wait while manual pause is enabled unless an abort is requested."""
        while self.manual_pause:
            if abort.is_set():
                break
            QtTest.QTest.qSleep(1000)

    def init_run(self, **kwargs: Any) -> None:
        if self.save_trace_efficient:
            if kwargs.get("init_from_file") is not None or kwargs.get("iff") is not None:
                raise ValueError("Efficient trace storage currently supports new measurements only")
            if getattr(self, "do_save", True) is False:
                raise ValueError("save_trace_efficient requires do_save=True")
            if self.raw_clicks_processing or "trace" not in self.observation_names:
                raise ValueError("Efficient trace storage requires the standard trace acquisition path")
        super().init_run(**kwargs)

    def run_measurement(self, abort: Any, **kwargs: Any) -> None:
        """Execute the main measurement loop used during normal queue operation."""
        if abort.is_set():
            return

        acquisition_setup_started = False
        startup_counter_owned = False
        scan_started = False
        try:
            self.queue.log.info("cun: NuclearOps run measurement")
            self.init_run(**kwargs)
            if abort.is_set():
                return
            self.ensure_smiq_cw()
            if abort.is_set():
                return

            position = self.queue.confocal.scanner_position
            self.df_refocus_pos = pd.DataFrame(OrderedDict(
                confocal_x=[position["x"]], confocal_y=[position["y"]], confocal_z=[position["z"]]
            ))
            if abort.is_set():
                return

            # Setup gated counter
            acquisition_setup_started = True
            self.start_histogram_recording()
            if abort.is_set():
                return
            startup_counter_owned = True
            self.queue.gated_counter.set_counter()
            if abort.is_set():
                return

            # Lock laser to wavemeter if specified and not continously updated by PLE refocus
            if self.lock_laser_to_wavemeter and not self.do_ple_refocus_A1:
                self.start_laser_lock()
            if abort.is_set():
                return

            scan_started = True
            for idx, _ in enumerate(self.iterator()):
                if abort.is_set():
                    break

                while True:
                    if abort.is_set():
                        break

                    self.report_data_progress("preparing")

                    # we can pause the mesurement by setting the variable self.manual_pause to True, setting it to False will continue the measurement
                    self.check_manual_pause(abort)
                    self.checktime(abort)
                    if abort.is_set():
                        break

                    # updates click channel for gated counter if defined
                    if "click_channel" in self.current_iterator_df.keys():
                        self.queue.fast_counter_device._count_between_markers["click_channel"] = (
                            self.current_iterator_df["click_channel"].unique()[0]
                        )

                    if "B_amp" in self.current_iterator_df.keys() and any(
                        self.slow_parameter_changed(parameter_name)
                        for parameter_name in ("B_amp", "B_theta", "B_phi")
                        if parameter_name in self.current_iterator_df.keys()
                    ):
                        self.ramp_magnet()

                    if (
                        "smiq_freq" in self.current_iterator_df.keys()
                        and (
                            self.slow_parameter_changed("smiq_freq")
                            or (
                                "smiq_power_dbm" in self.current_iterator_df.keys()
                                and self.slow_parameter_changed("smiq_power_dbm")
                            )
                        )
                    ):
                        self.set_smiq_frequency()

                    if self.do_confocal_refocus_green:
                        self.refocus_confocal_green(abort)

                    if self.do_ple_refocus_A1:
                        self.refocus_ple_A1(abort)

                    if self.do_confocal_refocus_red:
                        self.refocus_confocal_red(abort)

                    if "laser_frequency_offset_hz" in self.current_iterator_df:
                        if not self.apply_laser_frequency_offset(abort):
                            break

                    if "pulse_shape_ppg" in self.current_iterator_df.keys():
                        self.update_waveform_ppg(abort)

                    self.queue.log.info("Cun: Starting measurement sequence")
                    self.setup_rf(self.current_iterator_df, hashed=self.hashed)

                    if abort.is_set():
                        break

                    # Refocusing/compilation may have crossed the pause start.
                    # After an overnight wait, repeat preparation so refocus is
                    # fresh rather than starting with yesterday's laser lock.
                    waited = self.checktime(abort)
                    if abort.is_set():
                        break
                    if waited:
                        continue

                    # Save relevant data from transition tracker to data set
                    self.data.set_observations(
                        [
                            OrderedDict(
                                mw_mixing_frequency=self.queue.transition_tracker.mw_mixing_frequency_L
                            )
                        ]
                        * self.number_of_simultaneous_measurements
                    )
                    self.data.set_observations(
                        [
                            OrderedDict(
                                mw_mixing_frequency=self.queue.transition_tracker.mw_mixing_frequency_R
                            )
                        ]
                        * self.number_of_simultaneous_measurements
                    )
                    self.data.set_observations(
                        [
                            OrderedDict(
                                local_oscillator_freq=self.queue.transition_tracker.current_local_oscillator_freq
                            )
                        ]
                        * self.number_of_simultaneous_measurements
                    )
                    self.data.set_observations(
                        [OrderedDict(ple_A2=self.queue.transition_tracker.ple_A2)]
                        * self.number_of_simultaneous_measurements
                    )  # already inlcuded in raw_clicks_processing
                    self.data.set_observations(
                        [OrderedDict(ple_A1=self.queue.transition_tracker.ple_A1)]
                        * self.number_of_simultaneous_measurements
                    )  # already inlcuded in raw_clicks_processing
                    if "laser_frequency_offset_hz" in self.current_iterator_df:
                        self.data.set_observations([OrderedDict(self._laser_offset_state)]
                                                   * self.number_of_simultaneous_measurements)
                    self.data.set_observations(
                        pd.concat(
                            [self.df_refocus_pos.iloc[-1:, :]]
                            * self.number_of_simultaneous_measurements
                        ).reset_index(drop=True)
                    )  # already inlcuded in raw_clicks_processing

                    self.data.set_observations(
                        [OrderedDict(start_time=datetime.datetime.now())]
                        * self.number_of_simultaneous_measurements
                    )

                    # start measurement
                    self.get_trace(
                        abort,
                        delay_ps_list=self.delay_ps_list,
                        window_ps_list=self.window_ps_list,
                    )
                    startup_counter_owned = False
                    if abort.is_set():
                        break

                    self.data.set_observations(
                        [OrderedDict(end_time=datetime.datetime.now())]
                        * self.number_of_simultaneous_measurements
                    )

                    if self.save_trace_efficient and not getattr(self,'omit_progress_trace',False):
                        # Publish a lightweight reference only after the full array
                        # and per-acquisition analysis settings were written.
                        reference = self._recording_trace_reference or efficient_trace_store.write_trace(
                            self.save_dir, self.ana_trace.trace,
                            {key: getattr(self.ana_trace, key)
                             for key in efficient_trace_store.ANALYSIS_FIELDS},
                            block_id=self._recording_block_id,
                        )
                        self.data.set_observations(
                            [OrderedDict(trace=reference)]
                            * self.number_of_simultaneous_measurements
                        )
                    elif self.save_smartly:  # non zero to the data
                        # FIXME:  TEMP SOLUTION FIXME LATER, Only for HOM , just uncomment this code
                        dd = self.ana_trace.trace
                        idx = np.nonzero(dd)
                        ddd = dd[idx]
                        self.data.set_observations(
                            [OrderedDict({"trace": (idx, ddd)})]
                            * self.number_of_simultaneous_measurements
                        )
                    elif self.raw_clicks_processing or self.no_trace:
                        pass
                    else:
                        self.data.set_observations(
                            [OrderedDict(trace=self.ana_trace.trace)]
                            * self.number_of_simultaneous_measurements
                        )

                    if abort.is_set():
                        break

                    repeat_measurement = self.analyze()

                    if abort.is_set():
                        break

                    if repeat_measurement:
                        self.queue.log.info("cun:repeat_measurement ")
                    else:
                        break

                if hasattr(self, "_pld"):
                    self.pld.new_data_arrived()
                    self.queue.log.info("Cun: New data arrived")
                    if not abort.is_set():
                        self.report_data_progress("data_arrived")

                if abort.is_set():
                    break

                self.save()

        except Exception as e:
            abort.set()
            self.queue.log.error("cun ERROR: Nuclear op failed in run measurement: %s", e)
            self.report_data_progress("failed", message=str(e))
            raise
        finally:
            if startup_counter_owned:
                try:
                    self.queue.gated_counter.stop_timetaggers()
                except Exception:
                    self.queue.log.exception("Failed to stop the startup gated counter")
            if acquisition_setup_started:
                try:
                    self.stop_histogram_recording()
                except Exception:
                    self.queue.log.exception('Failed to finalize the NuclearOps histogram')
            self.state = "idle"
            try:
                # The iterator initializes the completed-row bookkeeping.
                if scan_started:
                    self.mark_completed_rows_done()
                    if hasattr(self, "iterator_df_done"):
                        self.data._df = data_handling.df_take_duplicate_rows(
                            self.data.df, self.iterator_df_done
                        )
                    self.pld.new_data_arrived()
                    self.update_current_str()
                    if self.session_meas_count == 0:
                        if hasattr(self.pld, "_gui"):
                            self.pld.gui.close_gui()
                        if hasattr(self.data, "init_from_file") and self.data.init_from_file is not None:
                            self.move_init_from_file_folder_back()

                    if os.path.exists(self.save_dir) and not os.listdir(self.save_dir):
                        os.rmdir(self.save_dir)

                    self.queue.log.info("cun: Finished function run_measurement")
                    if len(self.data.df) > 0:
                        self.save()
            finally:
                if acquisition_setup_started:
                    self.stop_laser_lock()
                if abort.is_set():
                    self.report_data_progress("stopped")

    @property
    def session_meas_count(self) -> int:
        """Return how many measurements were completed during this session."""
        if len(self.data.df) == 0 or len(self.iterator_df_done) == 0:
            return 0
        else:
            return len(self.iterator_df_done) - len(
                self.data.df[
                    (self.data.df.start_time < self.start_time)
                    & (self.data.df.start_time > datetime.datetime(1900, 1, 1))
                ]
            )

    def run_debug_sequence(self, abort: Any, **kwargs: Any) -> None:
        """Run the sequence in debug/simulation mode instead of live acquisition."""
        if abort.is_set():
            return

        initialized = False
        awg_setup_started = False
        try:
            if "iff" in kwargs or "init_from_file" in kwargs:
                raise ValueError("Data initialization from file is unavailable in sequence debug mode.")
            if len(self.parameters["sweeps"]) != 1:
                print("cun:Debug mode, number of sweeps set to one.")
                self.parameters["sweeps"] = [0]
            self.init_run(**kwargs)
            initialized = True
            if abort.is_set():
                return
            self.state = "sequence_testing"
            awg_setup_started = True
            self.queue.awg.debug_mode = True
            for idx, _ in enumerate(self.iterator()):
                if abort.is_set():
                    break
                self.data.set_observations(
                    [OrderedDict(start_time=datetime.datetime.now())]
                    * self.number_of_simultaneous_measurements
                )

                # self.dowork()
                self.setup_rf(
                    self.current_iterator_df, hashed=False
                )  # self.hashed) ##Is this guy stops the main loop?
                if getattr(self.mcas, "_simulation_plotted", False):
                    self.queue.log.info(
                        f"cun: run_debug_sequence: skipping repeated simulation: {self.mcas.name}"
                    )
                else:
                    self.queue.awg.simulate(self.mcas.program, plot=True)
                    self.mcas._simulation_plotted = True

                # self.queue.awg.simulate(self.queue._awg.mcas_dict[self.sequence_name], plot = True)
                self.data.set_observations(
                    [OrderedDict(end_time=datetime.datetime.now())]
                    * self.number_of_simultaneous_measurements
                )
            if not abort.is_set():
                self.state = "sequence_ok"  # FIXME why never this reaches the state?
        except Exception as exc:
            self.state = "sequence_debug_interrupted"
            abort.set()
            self.report_data_progress("failed", message=str(exc))
            if not initialized:
                raise
            exc_type, exc_value, exc_tb = sys.exc_info()
            traceback.print_exception(exc_type, exc_value, exc_tb)
        finally:
            try:
                if awg_setup_started:
                    self.queue.awg.stop_awgs()
                if initialized:
                    self.update_current_str()
                    if os.path.exists(self.save_dir) and not os.listdir(self.save_dir):
                        os.rmdir(self.save_dir)
            finally:
                self.state = "idle"

    def dowork(
        self,
    ) -> None:
        """Legacy placeholder hook kept for experimentation."""
        # QtTest.QTest.qSleep(1000)

    def confocal_pos_moving_average(self, n: int) -> pd.DataFrame:
        """Return a moving average over the stored confocal refocus positions."""
        # FIXME ?
        return (
            self.df_refocus_pos[["confocal_x", "confocal_y", "confocal_z"]]
            .rolling(n, win_type="boxcar", center=True)
            .sum()
            .dropna()
            / n
        )

    @property
    def refocus_moving_average_num(self) -> int:
        """Return the window size used for averaging stored refocus positions."""
        return getattr(self, "_refocus_moving_average_num", 10)

    @refocus_moving_average_num.setter
    def refocus_moving_average_num(self, val: int) -> None:
        """Set the moving-average window size for refocus position smoothing."""
        self._refocus_moving_average_num = val

    @property
    def sweeps(self) -> Any:
        """Expose the configured sweep indices from the parameter dictionary."""
        return self.parameters["sweeps"]

    @property
    def parameters(self):
        return self._parameters

    @parameters.setter
    def parameters(self, val) -> None:
        """Set scan parameters and apply optional per-parameter loop modes.

        Supported forms:
            OrderedDict((("MW_f", values), ...))
            OrderedDict((("Init_state", (["e1", "e2"], "slow")), ...))
            nuclear.scan_parameters((("Init_state", ["e1", "e2"], "slow"), ...))
        """
        parameters, loop_modes = self.parse_scan_parameters(val)
        if 'Laser_620_pi_power' in parameters:
            # Explicit waveform sweeps are allowed; ordinary optical scripts all
            # load and record the run's shared PPG configuration before acquisition.
            optical = self.setup_parameters.optical_pi_pulse
            for key in ('pulse_shape_ppg', 'pulse_width_ppg', 'pulse_delay_ppg', 'pulse_spacing_ppg'):
                if key not in parameters or len(parameters[key]) == 1:
                    parameters[key] = [getattr(optical, key)]
                    loop_modes[key] = 'slow'
        if "laser_frequency_offset_hz" in parameters:
            if loop_modes.get("laser_frequency_offset_hz") == "fast":
                raise ValueError('laser_frequency_offset_hz is a slow hardware parameter')
            offsets = np.asarray(parameters["laser_frequency_offset_hz"], dtype=float)
            if offsets.ndim != 1 or not offsets.size or not np.isfinite(offsets).all():
                raise ValueError('laser_frequency_offset_hz needs a nonempty list of finite frequencies in Hz')
        DataGeneration.parameters.fset(self, parameters)
        self.parameter_loop_modes = loop_modes
        self.apply_parameter_loop_modes(loop_modes)

    @staticmethod
    def scan_parameters(parameter_specs) -> OrderedDict:
        """Build an ``OrderedDict`` from ``(name, values, mode)`` scan specs."""
        return OrderedDict(
            (parameter_name, (values, loop_mode))
            for parameter_name, values, loop_mode in parameter_specs
        )

    @classmethod
    def parse_scan_parameters(cls, val) -> tuple[OrderedDict, dict[str, str]]:
        """Normalize scan parameters and extract optional slow/fast annotations."""
        if isinstance(val, OrderedDict):
            items = list(val.items())
        else:
            try:
                items = list(val)
            except TypeError as exc:
                raise TypeError(
                    "NuclearOPs parameters must be an OrderedDict or an iterable "
                    "of (name, values, mode) tuples."
                ) from exc

        parameters = OrderedDict()
        loop_modes = {}
        for item in items:
            if len(item) == 3:
                parameter_name, values, loop_mode = item
            elif len(item) == 2:
                parameter_name, values = item
                values, loop_mode = cls.split_parameter_values_and_loop_mode(
                    parameter_name, values
                )
            else:
                raise ValueError(
                    "Scan parameter entries must be (name, values) or "
                    "(name, values, 'slow'/'fast'), got {!r}".format(item)
                )

            if loop_mode is not None:
                loop_mode = cls.normalize_parameter_loop_mode(parameter_name, loop_mode)
                loop_modes[parameter_name] = loop_mode
            parameters[parameter_name] = values

        return parameters, loop_modes

    @staticmethod
    def split_parameter_values_and_loop_mode(parameter_name: str, values) -> tuple[Any, str | None]:
        """Extract ``("values", "slow"/"fast")`` annotations from pair-style entries."""
        if (
            isinstance(values, tuple)
            and len(values) == 2
            and isinstance(values[1], str)
            and values[1].lower() in ("slow", "fast")
        ):
            return values[0], values[1]

        if isinstance(values, dict) and "values" in values:
            loop_mode = values.get("mode", values.get("loop", values.get("speed")))
            return values["values"], loop_mode

        return values, None

    @staticmethod
    def normalize_parameter_loop_mode(parameter_name: str, loop_mode: str) -> str:
        """Validate and normalize a per-parameter loop mode."""
        if not isinstance(loop_mode, str):
            raise TypeError(
                "Loop mode for '{}' must be 'slow' or 'fast', got {!r}".format(
                    parameter_name,
                    loop_mode,
                )
            )

        loop_mode = loop_mode.lower()
        if loop_mode not in ("slow", "fast"):
            raise ValueError(
                "Loop mode for '{}' must be 'slow' or 'fast', got {!r}".format(
                    parameter_name,
                    loop_mode,
                )
            )
        return loop_mode

    def apply_parameter_loop_modes(self, loop_modes: dict[str, str]) -> None:
        """Apply scan-local slow/fast overrides to the iterator and OPX fast sweeps."""
        slow_parameters = list(self.default_slow_changing_parameters)
        fast_parameters = []

        for parameter_name, loop_mode in loop_modes.items():
            if loop_mode == "slow":
                if parameter_name not in slow_parameters:
                    slow_parameters.append(parameter_name)
                if parameter_name in fast_parameters:
                    fast_parameters.remove(parameter_name)
            elif loop_mode == "fast":
                if parameter_name in slow_parameters:
                    slow_parameters.remove(parameter_name)
                if parameter_name not in fast_parameters:
                    fast_parameters.append(parameter_name)

        self.slow_changing_parameters = slow_parameters
        self.fast_changing_parameters = fast_parameters

    def set_iterator_df(self) -> None:
        """Create the iterator and group slow hardware parameters together."""
        super().set_iterator_df()

        slow_parameters = [
            key for key in self.iterator_df.columns if key in self.slow_changing_parameters
        ]
        if not slow_parameters:
            return

        self.iterator_df = self.iterator_df.sort_values(
            by=slow_parameters,
            kind="mergesort",
        ).reset_index(drop=True)

    def slow_parameter_changed(self, parameter_name: str) -> bool:
        """Return whether a slow parameter changed for the current iterator block."""
        if not hasattr(self, "current_iterator_df_changes"):
            return True
        if parameter_name not in self.current_iterator_df_changes.columns:
            return True
        return bool(self.current_iterator_df_changes[parameter_name].any())

    def rf_sequence_iterator_df(self, current_iterator_df: pd.DataFrame) -> pd.DataFrame:
        """Return iterator columns that can affect the OPX/QUA sequence cache."""
        slow_parameters = [
            parameter_name
            for parameter_name in self.default_slow_changing_parameters
            if parameter_name in self.slow_changing_parameters
            if parameter_name in current_iterator_df.columns
            # Scripts may branch on resonance, e.g. CRC only at zero offset.
            if parameter_name != "laser_frequency_offset_hz"
        ]
        if slow_parameters:
            current_iterator_df = current_iterator_df.drop(labels=slow_parameters, axis=1)
        return current_iterator_df.reset_index(drop=True)

    def current_slow_parameter_value(self, parameter_name: str) -> Any:
        """Return a unique slow parameter value from the current iterator block."""
        values = self.current_iterator_df[parameter_name].unique()
        if len(values) != 1:
            raise ValueError(
                f"Slow-changing parameter '{parameter_name}' has multiple values in the current "
                f"iterator block: {values}. Reduce number_of_simultaneous_measurements "
                "or group the scan so this parameter is constant per block."
            )
        return values[0]

    def set_smiq_frequency(self) -> None:
        """Set the SMIQ CW frequency requested by the current iterator row."""
        smiq_freq = float(self.current_slow_parameter_value("smiq_freq"))

        if not hasattr(self.queue, "mw_source_smiq"):
            raise RuntimeError(
                "queue_logic does not expose 'mw_source_smiq'. Connect "
                "Microwave_connector to 'mw_source_smiq' in the active config."
            )

        microwave = self.queue.mw_source_smiq
        was_active = microwave.module_state() != "idle"
        cw_power = (
            float(self.current_slow_parameter_value("smiq_power_dbm"))
            if "smiq_power_dbm" in self.current_iterator_df.keys()
            else microwave.cw_power
        )

        if hasattr(microwave, "set_cw_parameters_live"):
            microwave.set_cw_parameters_live(frequency=smiq_freq, power=cw_power)
            if microwave.module_state() == "idle":
                microwave.cw_on()
        else:
            if was_active:
                microwave.off()
            microwave.set_cw(frequency=smiq_freq, power=cw_power)
            if was_active or microwave.module_state() == "idle":
                microwave.cw_on()

        self.queue.log.info(f"Set SMIQ frequency to {smiq_freq:.9e} Hz")
        self.update_tracker_smiq_frequency(smiq_freq)

    def update_tracker_smiq_frequency(self, frequency_hz: float) -> None:
        """Record the applied SnV LO in the tracker's MHz metadata/readout."""
        tracker = getattr(self.queue, "transition_tracker", None)
        if tracker is not None and getattr(tracker, "electron_spin", None) == 0.5:
            frequency_mhz = float(frequency_hz) / 1e6
            if tracker.current_local_oscillator_freq != frequency_mhz:
                tracker.current_local_oscillator_freq = frequency_mhz

    def mark_completed_rows_done(self) -> None:
        """Keep completed measurements when final cleanup runs before another iterator step."""
        if not hasattr(self, "data") or len(self.data.df) == 0:
            return
        if "end_time" not in self.data.df.columns:
            return

        end_times = pd.to_datetime(self.data.df["end_time"], errors="coerce")
        completed_rows = self.data.df[
            pd.notnull(end_times)
            & (end_times > datetime.datetime(1900, 1, 1))
        ]
        if len(completed_rows) == 0:
            return

        completed_iterator_df = completed_rows.loc[:, self.data.parameter_names]
        if hasattr(self, "iterator_df_done") and len(self.iterator_df_done) > 0:
            self.iterator_df_done = pd.concat(
                [self.iterator_df_done, completed_iterator_df],
                ignore_index=True,
            ).drop_duplicates()
        else:
            self.iterator_df_done = completed_iterator_df.drop_duplicates()

    def ensure_smiq_cw(self) -> None:
        """Ensure the SMIQ is running as the fixed CW LO for OPX IQ mixing."""
        if not hasattr(self.queue, "mw_source_smiq"):
            self.queue.log.warning(
                "queue_logic does not expose 'mw_source_smiq'; fixed SMIQ CW setup skipped."
            )
            return

        if "smiq_freq" in getattr(self, "parameters", {}):
            self.queue.log.info(
                "Fixed SMIQ CW setup skipped because this measurement provides smiq_freq."
            )
            return

        smiq_params = self.setup_parameters.smiq
        target_frequency_hz = float(smiq_params.frequency_ghz) * 1e9
        target_power_dbm = float(smiq_params.power_dbm)
        microwave = self.queue.mw_source_smiq

        if microwave.is_scanning:
            raise RuntimeError(
                "Unable to ensure fixed SMIQ CW. The SMIQ is currently in scan mode."
            )

        if hasattr(microwave, "read_cw_parameters"):
            microwave.read_cw_parameters()

        frequency_matches = (
            abs(float(microwave.cw_frequency) - target_frequency_hz)
            <= smiq_params.frequency_tolerance_hz
        )
        power_matches = (
            abs(float(microwave.cw_power) - target_power_dbm)
            <= smiq_params.power_tolerance_dbm
        )
        smiq_is_on = microwave.module_state() != "idle"

        if not (frequency_matches and power_matches):
            if smiq_is_on:
                if not hasattr(microwave, "set_cw_parameters_live"):
                    raise RuntimeError(
                        "Unable to update fixed SMIQ CW while output is on. "
                        "The microwave source does not support set_cw_parameters_live()."
                    )
                microwave.set_cw_parameters_live(
                    frequency=target_frequency_hz,
                    power=target_power_dbm,
                )
            else:
                microwave.set_cw(
                    frequency=target_frequency_hz,
                    power=target_power_dbm,
                )

            self.queue.log.info(
                f"Set fixed SMIQ CW to {target_frequency_hz:.9e} Hz, "
                f"{target_power_dbm:.2f} dBm"
            )

        if microwave.module_state() == "idle":
            microwave.cw_on()
            self.queue.log.info("Turned fixed SMIQ CW output on.")
        self.update_tracker_smiq_frequency(target_frequency_hz)

    def ramp_magnet(self) -> None:
        """Ramp the magnet to the field vector requested by the current iterator row."""
        if self.use_defect_frame:
            B_vec_SnV = np.array(
                [
                    self.current_iterator_df["B_amp"].unique()[0] * 1e-3,
                    self.current_iterator_df["B_theta"].unique()[0],
                    self.current_iterator_df["B_phi"].unique()[0],
                ]
            )

            B_vec_cart_SnV = self.spherical_to_carthesian(B_vec_SnV)

            # FIXME: Implement all this within the magnet logic and make it SnV orientation agnostic
            B_vec_cart_Lab = self.queue.magnet_logic.rotate_vector(B_vec_cart_SnV, 55, 225)
            B_vec_Lab = self.queue.magnet_logic.cartesian_to_spherical(B_vec_cart_Lab)

        else:
            B_vec_Lab = np.array(
                [
                    self.current_iterator_df["B_amp"].unique()[0] * 1e-3,
                    self.current_iterator_df["B_theta"].unique()[0],
                    self.current_iterator_df["B_phi"].unique()[0],
                ]
            )

        self.queue.magnet_logic.ramp(B_vec_Lab)
        time.sleep(0.5)
        while min(self.queue.magnet_logic._magnet.get_ramping_state()) == 1:
            time.sleep(0.1)
        time.sleep(3)

    def refocus_confocal_green(self, abort):
        now = time.time()
        delta_t = now - self.last_red_confocal_refocus

        if delta_t < self.confocal_refocus_interval:
            remaining = max(0, self.confocal_refocus_interval - delta_t)
            self.queue.log.info(f"Not time for confocal refocus yet. Time left: {remaining:.1f}s")
            return False

        self.queue.log.info("--------- doing confocal refocus ---------")

        success = self._run_confocal_sequence_green(abort)

        if success:
            self.last_red_confocal_refocus = time.time()
            self.performedRefocus = True

        return success

    def refocus_confocal_red(self, abort) -> bool:
        now = time.time()
        delta_t = now - self.last_red_confocal_refocus

        if delta_t < self.confocal_refocus_interval:
            remaining = max(0, self.confocal_refocus_interval - delta_t)
            self.queue.log.info(f"Not time for confocal refocus yet. Time left: {remaining:.1f}s")
            return False

        self.queue.log.info("--------- doing confocal refocus ---------")

        success = self._run_confocal_sequence_red(abort)

        if success:
            self.last_red_confocal_refocus = time.time()
            self.performedRefocus = True

        return success

    def _run_confocal_sequence_red(self, abort) -> bool:
        """Execute the SnV PLE refocus sequence."""
        REPUMP_TIME_S = 5
        OPTIMIZER_POLL_S = 0.1
        AFTER_OPTIMIZER_WAIT_S = 0.5
        LOCK_SETTLE_TIME_S = 2.0
        RESONANT_POWER_NW = 10

        q = self.queue

        def wait_or_abort(seconds, step=0.1):
            """Sleep in small increments and return early if ``abort`` is set."""
            end_time = time.time() + seconds
            while time.time() < end_time:
                if abort.is_set():
                    q.log.info("Confocal refocus aborted.")
                    return False
                time.sleep(min(step, end_time - time.time()))
            return True

        if abort.is_set():
            return False
        q.awg.run_cw_mode()
        # q.awg.stop_awgs()

        if not self.setup_parameters.ple_refocus.use_gui_powers:
            q.ao.set_setpoint("Laser_620", RESONANT_POWER_NW * 1e-9)  # nW -> W
            q.ao.set_setpoint(
                "Laser_620_pi", self.setup_parameters.ple_refocus.laser_power_B2 * 1e-9
            )  # nW -> W
            q.ao.set_setpoint(
                "Laser_520", self.setup_parameters.ple_refocus.laser_power_repump * 1e-9
            )  # nW -> W
        time.sleep(0.1)

        # Green repump

        q.do.set_state("Laser_520", "on")
        if not wait_or_abort(REPUMP_TIME_S):
            q.do.set_state("Laser_520", "off")
            return False
        q.do.set_state("Laser_520", "off")

        if abort.is_set():
            return False

        # Start optimization
        try:
            q.optimizer.toggle_optimize(True)
            time.sleep(OPTIMIZER_POLL_S)
            q.do.set_state("Laser_620", "on")
            while q.optimizer.optimizer_running:
                if abort.is_set():
                    q.log.info("Abort during confocal optimization.")
                    q.optimizer.toggle_optimize(False)
                    return False
                time.sleep(OPTIMIZER_POLL_S)
        finally:
            q.do.set_state("Laser_620", "off")

        q.do.set_state("Laser_520", "on")
        if not wait_or_abort(REPUMP_TIME_S):
            q.do.set_state("Laser_520", "off")
            return False
        q.do.set_state("Laser_520", "off")

        if abort.is_set():
            return False

        # Start optimization
        try:
            q.optimizer.toggle_optimize(True)
            time.sleep(OPTIMIZER_POLL_S)
            q.do.set_state("Laser_620", "on")
            while q.optimizer.optimizer_running:
                if abort.is_set():
                    q.log.info("Abort during confocal optimization.")
                    q.optimizer.toggle_optimize(False)
                    return False
                time.sleep(OPTIMIZER_POLL_S)
        finally:
            q.do.set_state("Laser_620", "off")

        """
        q.ple_optimize_logic.toggle_optimize(True)
        while q.ple_optimize_logic.optimizer_running:
            if abort.is_set():
                q.log.info("Abort during PLE optimization.")
                return False
            time.sleep(OPTIMIZER_POLL_S)
        """

        q.ao.set_setpoint("Laser_620", 20 * 1e-9)  # nW -> W

        if not wait_or_abort(AFTER_OPTIMIZER_WAIT_S):
            return False

        if not wait_or_abort(LOCK_SETTLE_TIME_S):
            return False

        return True

    def _run_confocal_sequence_green(self, abort) -> bool:
        """Execute the SnV PLE refocus sequence."""
        REPUMP_TIME_S = 2
        OPTIMIZER_POLL_S = 0.1
        AFTER_OPTIMIZER_WAIT_S = 0.5
        LOCK_SETTLE_TIME_S = 2.0
        RESONANT_POWER_NW = 10

        q = self.queue

        def wait_or_abort(seconds, step=0.1):
            """Sleep in small increments and return early if ``abort`` is set."""
            end_time = time.time() + seconds
            while time.time() < end_time:
                if abort.is_set():
                    q.log.info("Confocal refocus aborted.")
                    return False
                time.sleep(min(step, end_time - time.time()))
            return True

        if abort.is_set():
            return False
        q.awg.run_cw_mode()
        # q.awg.stop_awgs()

        # Green start
        q.do.set_state("Laser_520", "on")

        if abort.is_set():
            return False

        # Start optimization
        try:
            q.optimizer.toggle_optimize(True)
            time.sleep(OPTIMIZER_POLL_S)
            while q.optimizer.optimizer_running:
                if abort.is_set():
                    q.log.info("Abort during confocal optimization.")
                    q.optimizer.toggle_optimize(False)
                    return False
                time.sleep(OPTIMIZER_POLL_S)
        finally:
            q.do.set_state("Laser_520", "off")

        """
        q.ple_optimize_logic.toggle_optimize(True)
        while q.ple_optimize_logic.optimizer_running:
            if abort.is_set():
                q.log.info("Abort during PLE optimization.")
                return False
            time.sleep(OPTIMIZER_POLL_S)
        """

        if not wait_or_abort(AFTER_OPTIMIZER_WAIT_S):
            return False

        if not wait_or_abort(LOCK_SETTLE_TIME_S):
            return False

        return True

    def refocus_ple_A1(self, abort) -> bool:
        """Run SnV PLE refocus only when the refocus interval has elapsed."""
        now = time.time()
        delta_t = now - self.last_ple_refocus

        if delta_t < self.ple_refocus_interval:
            remaining = max(0, self.ple_refocus_interval - delta_t)
            self.queue.log.info(f"Not time for PLE refocus yet. Time left: {remaining:.1f}s")
            return False

        self.queue.log.info("--------- doing ple refocus ---------")

        success = self._run_refocus_ple_A1_sequence(abort)

        if success:
            self.last_ple_refocus = time.time()
            self.performedRefocus = True

        return success

    def _run_refocus_ple_A1_sequence(self, abort) -> bool:
        """Execute the SnV PLE refocus sequence."""
        REPUMP_TIME_S = 0.5
        OPTIMIZER_POLL_S = 0.1
        AFTER_OPTIMIZER_WAIT_S = 0.5
        LOCK_SETTLE_TIME_S = 2.0

        q = self.queue

        def wait_or_abort(seconds, step=0.1):
            """Sleep in small increments and return early if ``abort`` is set."""
            end_time = time.time() + seconds
            while time.time() < end_time:
                if abort.is_set():
                    q.log.info("PLE refocus aborted.")
                    return False
                time.sleep(min(step, end_time - time.time()))
            return True

        if abort.is_set():
            return False
        q.awg.run_cw_mode()
        # q.awg.stop_awgs()
        self.stop_laser_lock()

        if not self.setup_parameters.ple_refocus.use_gui_powers:
            q.ao.set_setpoint(
                "Laser_620", self.setup_parameters.ple_refocus.laser_power_A1 * 1e-9
            )  # nW -> W
            q.ao.set_setpoint(
                "Laser_620_pi", self.setup_parameters.ple_refocus.laser_power_B2 * 1e-9
            )  # nW -> W
            q.ao.set_setpoint(
                "Laser_520", self.setup_parameters.ple_refocus.laser_power_repump * 1e-9
            )  # nW -> W
        time.sleep(0.1)

        # Green repump
        if self.setup_parameters.ple_refocus.do_green_repump:
            q.do.set_state("Laser_520", "on")
            if not wait_or_abort(REPUMP_TIME_S):
                q.do.set_state("Laser_520", "off")
                return False
            q.do.set_state("Laser_520", "off")

        if abort.is_set():
            return False

        # Start optimization
        q.ple_optimize_logic.toggle_optimize(True)
        while q.ple_optimize_logic.optimizer_running:
            if abort.is_set():
                q.log.info("Abort during PLE optimization.")
                return False
            time.sleep(OPTIMIZER_POLL_S)

        if not wait_or_abort(AFTER_OPTIMIZER_WAIT_S):
            return False

        if self.laser_frequency_offset_enabled:
            if not q.ple_optimize_logic.optimal_position:
                raise RuntimeError('PLE optimization did not produce a valid fitted resonance')
            resonance = float(q.wavemeter.get_current_wavelength(kind="nm"))
            self.offset_wavelength_nm(resonance, 0.0)  # Validate before recording the reference.
            self._ple_resonance_wavelength_nm = resonance
            self._laser_offset_applied_hz = None
            q.tt.update_ple(resonance)
            if not self.apply_laser_frequency_offset(abort):
                return False
        elif self.lock_laser_to_wavemeter:
            self.start_laser_lock()

        if not wait_or_abort(LOCK_SETTLE_TIME_S):
            return False

        return True

    @property
    def laser_frequency_offset_enabled(self) -> bool:
        return "laser_frequency_offset_hz" in getattr(self, '_parameters', {})

    @staticmethod
    def offset_wavelength_nm(resonance_nm: float, offset_hz: float) -> float:
        """Convert a frequency offset to wavelength without a linear approximation."""
        if not np.isfinite([resonance_nm, offset_hz]).all() or resonance_nm <= 0:
            raise ValueError('Need a finite positive resonance wavelength and a finite offset in Hz')
        target_hz = 299_792_458e9 / resonance_nm + offset_hz
        if target_hz <= 0:
            raise ValueError('Laser offset gives a nonpositive optical frequency')
        return 299_792_458e9 / target_hz

    def apply_laser_frequency_offset(self, abort) -> bool:
        """Lock relative to the last PLE reference; offsets never accumulate."""
        if abort.is_set():
            return False
        offset = float(self.current_slow_parameter_value('laser_frequency_offset_hz'))
        if self._ple_resonance_wavelength_nm is None:
            raise RuntimeError('Find the PLE resonance before applying laser_frequency_offset_hz')
        target_nm = self.offset_wavelength_nm(self._ple_resonance_wavelength_nm, offset)
        target_hz = 299_792_458e9 / target_nm
        tolerance, timeout = float(self.laser_lock_tolerance_hz), float(self.laser_lock_timeout_s)
        if not np.isfinite([tolerance, timeout]).all() or tolerance <= 0 or timeout <= 0:
            raise ValueError('Laser lock tolerance (Hz) and timeout (s) must be positive and finite')
        if self._laser_offset_applied_hz != offset:
            self.start_laser_lock(target_nm, update_tracker=False)
        deadline, consecutive = time.monotonic() + timeout, 0
        while not abort.is_set():
            measured_nm = float(self.queue.wavemeter.get_current_wavelength(kind='nm'))
            measured_hz = 299_792_458e9 / measured_nm if np.isfinite(measured_nm) and measured_nm > 0 else np.nan
            consecutive = consecutive + 1 if abs(measured_hz - target_hz) <= tolerance else 0
            if consecutive >= 3:
                self._laser_offset_applied_hz = offset
                self._laser_offset_state = dict(
                    laser_resonance_hz=299_792_458e9 / self._ple_resonance_wavelength_nm,
                    laser_lock_target_hz=target_hz, laser_lock_measured_hz=measured_hz)
                self.queue.log.info(f'Laser offset {offset:+.9e} Hz; locked at {target_nm:.9f} nm')
                return True
            if time.monotonic() >= deadline:
                raise TimeoutError(f'Laser did not settle within {tolerance:g} Hz of the requested '
                                   f'{offset:+g} Hz PLE offset within {timeout:g} s')
            abort.wait(0.1)
        return False

    def start_laser_lock(self, wavelength_nm: float | None = None, *, update_tracker=True) -> None:
        """Lock the laser to the wavemeter at the specified wavelength or current reading."""
        q = self.queue

        if wavelength_nm is None:
            wavelength_nm = q.wavemeter.get_current_wavelength(kind="nm")

        actual_voltage = q.dlc_pro_620.get_pc_voltage_act()
        q.dlc_pro_620.set_slew_rate(0.0008)
        q.dlc_pro_620.use_analog_remote_control(False)
        q.dlc_pro_620.set_pc_voltage(actual_voltage + 0.2)
        q.dlc_pro_620.set_slew_rate(10)

        time.sleep(1)
        q.wavemeter.start_lock(wavelength_nm)
        if update_tracker:
            q.tt.update_ple(wavelength_nm)
        q.log.info(f"Laser locked to wavemeter at wavelength: {wavelength_nm:.5f} nm")

    def stop_laser_lock(self):
        q = self.queue
        # implement running cw_mode again
        q.wavemeter.stop_lock()
        q.dlc_pro_620.set_slew_rate(0.0008)
        q.dlc_pro_620.set_pc_voltage(self.IDLE_LASERSCANNER_DLC_SET_VOLTAGE)
        q.dlc_pro_620.use_analog_remote_control(True)
        q.dlc_pro_620.set_slew_rate(10)
        q.log.info("Laser lock stopped")

    def update_waveform_ppg(self, abort) -> bool:
        """Update the PPG waveform parameters from the current iterator row."""

        self.queue.log.info("Cun: run measurement: Updating ppg waveform")
        kwargs = {}

        if "pulse_shape_ppg" in self.current_iterator_df.keys():
            kwargs["pulse_shape"] = self.current_iterator_df["pulse_shape_ppg"].unique()[0]
        else:
            raise ValueError(
                "'pulse_shape_ppg' needs to be in current_iterator_df for updating ppg waveform"
            )

        if "pulse_width_ppg" in self.current_iterator_df.keys():
            kwargs["pulse_width"] = self.current_iterator_df["pulse_width_ppg"].unique()[0]
        else:
            raise ValueError(
                "'pulse_length_ppg' needs to be in current_iterator_df for updating ppg waveform"
            )

        if "pulse_delay_ppg" in self.current_iterator_df.keys():
            kwargs["pulse_delay"] = self.current_iterator_df["pulse_delay_ppg"].unique()[0]
        if kwargs.get('pulse_shape') == 'two_gaussians':
            kwargs['pulse_spacing'] = (self.current_iterator_df['pulse_spacing_ppg'].unique()[0]
                if 'pulse_spacing_ppg' in self.current_iterator_df else self.setup_parameters.optical_pi_pulse.pulse_spacing_ppg)

        if "pulse_amplitude_ppg" in self.current_iterator_df.keys():
            kwargs["pulse_amplitude"] = self.current_iterator_df["pulse_amplitude"].unique()[0]

        try:
            success = self.queue.ppg.write_pulse(**kwargs)
            return success
        except BaseException as e:
            raise ValueError(e)
            return False

    # TODO: implement for Our setup and qudi
    def do_refocus_zpl(self, abort):
        """Placeholder for a future ZPL refocus routine."""

    def reinit(self) -> None:
        """Reset counters and timing markers for a fresh run."""
        super().reinit()
        self.odmr_count = 0
        self.additional_recalibration_interval_count = 0
        self.last_odmr = time.time()
        self.last_rabi_refocus = time.time()

    def get_trace(
        self,
        abort: Any,
        delay_ps_list: Sequence[float] | None = None,
        window_ps_list: Sequence[float] | None = None,
    ) -> None:
        """Prepare the active sequence and trigger gated-counter acquisition."""
        if not self.debug_mode:
            # This is only compilation of the sequence, test run for 1 s and stop..
            # In principle we can cut it.
            if getattr(self.mcas, "_initialized", False):
                self.queue.log.info(
                    f"cun: get_trace: reusing initialized RF sequence: {self.mcas.name}"
                )
            else:
                self.queue.log.info(f"cun: get_trace: initializing: {self.mcas.name}")
                self.mcas.initialize()  # FIXME might be usefull for something?

            # to keep the syntax same to keysight... (important for crossplatform)...
            self.queue.log.info("cun:get_trace:init fininished")
        self.queue.log.info("cun:get_trace:starting a longer trace")

        ## This is preparing a gated counter and running a sequence.
        self._recording_block_id = None
        self._recording_trace_reference = None
        if self.use_hist and self.histogram_per_acquisition:
            # Existing session API resets the GUI histogram without changing its settings.
            self._histogram_logic.histogram_session('start', self._histogram_owner_token)
            self._histogram_acquisition_metadata = dict(
                scope='incomplete acquisition; histogram reset after RF warmup',
                scan_rows=self.current_iterator_df.to_dict(orient='records'),
                **getattr(self, '_laser_offset_state', {}))
        shot_recording = self.start_shot_histogram()
        if shot_recording is not None:
            self._recording_block_id = shot_recording[0].stem
        count_finished = False
        try:
            self.queue.gated_counter.count(
                abort,
                ch_dict=self.mcas.ch_dict,
                mcas=self.mcas,
                start_trigger_delay_ps_list=None,  # delay_ps_list,
                window_ps_list=window_ps_list,
                two_zpl_apd=self.two_zpl_apd,
                raw_clicks_processing=self.raw_clicks_processing,
                raw_clicks_processing_channels=self.raw_clicks_processing_channels,
                progress_only=getattr(self,'progress_only_counter',False),
            )
            count_finished = True
        finally:
            self.finish_shot_histogram(shot_recording, complete=count_finished and not abort.is_set())
        if self.use_hist and self.histogram_per_acquisition and not abort.is_set():
            self.save_acquisition_histogram()
        self.queue.log.info("cun:get_trace:measurement finished")

    def setup_rf(self, current_iterator_df: pd.DataFrame, hashed: bool = False) -> None:
        """Build RF/QUA programs afresh per script run, then reuse matching rows."""

        rf_iterator_df = self.rf_sequence_iterator_df(current_iterator_df)

        rf_cache_key = "\n".join(
            [
                str(rf_iterator_df),
                str(self.queue.gated_counter.readout_duration),
                str(getattr(self, "parameter_loop_modes", {})),
                str(getattr(self, "meas_code", "")),
            ]
        )

        # create hash
        hash = base64.b64encode(
            hashlib.sha1(
                rf_cache_key.encode()
            ).digest()
        )

        self.sequence_name = f"nuclear_op_hash_{hash}"
        self._rf_sequence_reused = False

        if (
            self.sequence_name in self._rf_sequence_names_this_run
            and self.sequence_name in self.queue.awg.mcas_dict
        ):
            self.mcas = self.queue.awg.mcas_dict[self.sequence_name]
            self._rf_sequence_reused = True
            self.queue.log.info(
                "cun:setup_rf: Reusing RF sequence built during this script run."
            )
            self.performedRefocus = False
            return

        # This is usual.
        # self.queue._awg.mcas_dict.stop_awgs()
        # In the normal path the sequence is rebuilt for the current iterator
        # row and stored in the AWG/OPX dictionary under its generated name.
        self.queue.log.info("cun:setup_rf: Building fresh QUA program for this script run.")
        self.queue.awg.stop_awgs()
        self.queue.nuclear_ops_opx_utils.set_setup_parameters(self.setup_parameters)
        self.queue.nuclear_ops_opx_utils.slow_changing_parameters = (
            self.slow_changing_parameters
        )
        self.queue.nuclear_ops_opx_utils.fast_changing_parameters = (
            self.fast_changing_parameters
        )
        self.queue.nuclear_ops_opx_utils.create_fast_sweep_qua_arrays(
            current_iterator_df, scales=getattr(self, "opx_fast_sweep_scales", None)
        )
        self.mcas = self.ret_mcas(self, current_iterator_df)
        # Writing the sequence...
        # while self.mcas=='':
        # process_events() #TODO gui process events.
        # QtTest.QTest.qSleep(10)
        # self.sequence_name = self.mcas.name
        self.queue.awg.mcas_dict[self.mcas.name] = self.mcas
        self.queue.awg.mcas_dict[self.sequence_name] = self.mcas
        self._rf_sequence_names_this_run.add(self.sequence_name)
        self._last_rf_sequence_name = self.sequence_name

        self.performedRefocus = False

    def analyze(
        self,
        data: Any | None = None,
        ana_trace: Any | None = None,
        start_idx: int | None = None,
    ) -> bool | None:
        """Analyze the current trace object and write observations into ``data``."""
        if ana_trace is None:
            ana_trace = self.ana_trace
            if self.analyze_type != ana_trace.analyze_type:
                raise Exception("This was supposed to be a sanity check. The programmer made shit.")
        data = self.data if data is None else data
        if ana_trace.analyze_type is not None:
            # ACHTUNG!!!! trace analysis code.
            # df = ana_trace.analyze_fast().df # experimental still, but looks ok.
            df = ana_trace.analyze().df  ## TRY this for init? This was the code before.
            print(df)
            if (
                (df.events == 0).all()
                and not self.analyze_type == "consecutive"
                and df.at[0, "events"] != 0
            ):
                return (
                    True  # Means that runn was not succesfull, 0 events, ==> repeat measurements.
                )
            if (
                "result_num" in df.columns
            ):  # if there are multiple readouts of type "result", here step index is important
                # Why we are going here, because we have only 1 readout anyway,
                obs_r = df.pivot_table(values="result", columns="result_num", index="sm").rename(
                    columns=collections.OrderedDict(
                        [(i, f"result_{i}") for i in df.result_num.unique()]
                    )
                )
            else:
                obs_r = df.rename(columns={"result": "result_0"}).drop(
                    columns=["step", "events", "sm"]
                )
            if (
                not self.raw_clicks_processing
            ):  # Do not add result (for some reason, they are analyzed already anyway)
                data.set_observations(obs_r, start_idx=start_idx)
                # data.set_observations(df.groupby(['sm']).agg({'thresholds': lambda x: [i for i in x]}), start_idx=start_idx)

            data.set_observations(df.groupby(["sm"]).agg({"events": np.sum}), start_idx=start_idx)
            data.set_observations(
                df.groupby(["sm"]).agg({"average_counts": np.mean}), start_idx=start_idx
            )

            # logging.getLogger().info(df)
            # logging.getLogger().info(ana_trace.analyze_type)
            return False

    def reanalyze(self, do_while_run: bool = False, **kwargs: Any) -> None:
        """Re-run the stored trace analysis over existing dataframe entries."""
        if self.state == "run" and not do_while_run:
            print(
                "Measurement is running.\nReanalyzation will write to data.df and may interfere with the running measurement doing the same.\nIf you want to reanalyze anyway, pass argument do_while_run=True"
            )
            return
        from qudi.logic import Analysis

        if self.save_trace_efficient:
            seen = set()
            for position, reference in enumerate(self.data.df["trace"]):
                if not isinstance(reference, str) or reference in seen:
                    continue
                seen.add(reference)
                raw, settings = efficient_trace_store.load_trace(self.save_dir, reference)
                settings.update({key: value for key, value in kwargs.items()
                                 if key in efficient_trace_store.ANALYSIS_FIELDS})
                trace = Analysis.Trace(trace=raw, **settings)
                count = settings["number_of_simultaneous_measurements"]
                self.analyze(ana_trace=trace, start_idx=position + count - 1)
            self.pld.new_data_arrived()
            return

        ana_trace = Analysis.Trace()
        for key in [
            "analyze_type",
            "number_of_simultaneous_measurements",
            "analyze_sequence",
            "binning_factor",
            "average_results",
            "consecutive_valid_result_numbers",
        ]:
            setattr(ana_trace, key, kwargs.get(key, getattr(self.ana_trace, key)))
        for idx, _I_ in self.data.df.iterrows():
            if (idx - 1) % ana_trace.number_of_simultaneous_measurements:
                continue  ## What is it for? (seems that it doing nothings.
            if type(_I_["trace"]) != np.ndarray:
                print(
                    f"Interrupted reanalyzation at dataframe index {idx}, as trace is not a numpy array.\nMaybe, this is trace has just not been measured yet?\nTotal length of dataframe is {len(self.data.df)}"
                )
                break
            ana_trace.trace = _I_["trace"]
            self.analyze(ana_trace=ana_trace, start_idx=idx)

    def start_shot_histogram(self):
        """Start a minimal temporary stream after RF warmup, before counter acquisition."""
        if not (self.use_hist and self.save_hist_timetags and getattr(self, 'do_save', True)):
            return None
        trace = self.ana_trace
        sequence = trace.analyze_sequence_with_apd_channels
        if (self.number_of_simultaneous_measurements != 1
                or any(step[3] != 1 or step[5] != 1 for step in sequence)):
            raise ValueError('Compact shot histograms need sm=1 and one gate per step; '
                             'set save_hist_timetags=False for the live histogram only')
        settings = self._histogram_logic.histogram_session('snapshot', self._histogram_owner_token)['metadata']
        gates = self.queue.fast_counter_device._count_between_markers
        detector, reference = settings['Histogram Channel'], settings['Trigger Channel']
        begin, end = gates['begin_channel'], gates.get('end_channel')
        if end is None or len({detector, reference, begin, end}) != 4:
            raise ValueError('Compact shot histograms require a dedicated histogram trigger '
                             'and distinct detector/gate/stop channels')
        metadata = {
            'format': 'nuclearops-shot-raw',
            'analyze_sequence': sequence,
            'simultaneous_measurements': self.number_of_simultaneous_measurements,
            'detector_channel': int(detector), 'histogram_trigger_channel': int(reference),
            'gate_start_channel': int(begin), 'gate_stop_channel': int(end),
            'step_click_channels': self.queue.gated_counter._analysis_click_channels(),
            'bin_width_ps': int(round(settings['Bin Width'] * 1e12)),
            'number_of_bins': settings['Number of Bins'],
            'scan_rows': self.current_iterator_df.to_dict(orient='records'),
        }
        if getattr(self, '_laser_offset_state', None) and self.laser_frequency_offset_enabled:
            metadata.update(self._laser_offset_state)
        filename, metadata = recording_storage.new_recording(
            self.save_dir, "shot", metadata, [detector], reference, begin, end
        )
        recording_storage.start_timetags(
            self._histogram_logic.histogram_session, self._histogram_owner_token,
            filename, metadata
        )
        return filename, metadata

    def finish_shot_histogram(self, recording, complete):
        if recording is None:
            return
        from qudi.logic.shot_histogram import compact_recording
        filename, metadata = recording
        self._histogram_logic.histogram_session('tags_stop', self._histogram_owner_token)
        trace = np.asarray(self.ana_trace.trace)
        counts = trace
        if (complete and getattr(self, "save_trace_efficient", False)
                and not getattr(self, "omit_progress_trace", False)):
            reference = efficient_trace_store.write_trace(
                self.save_dir, trace,
                {key: getattr(self.ana_trace, key) for key in efficient_trace_store.ANALYSIS_FIELDS},
                block_id=filename.stem,
            )
            self._recording_trace_reference = metadata["trace_reference"] = reference
            counts = None
        recording_storage.finish_recording(
            filename, metadata, complete,
            int(trace.size // len(metadata['analyze_sequence'])), counts=counts
        )
        if getattr(self,'defer_histogram_conversion',True):
            return
        if complete:
            try:
                compact_recording(filename, trace, metadata)
            except Exception:
                self.queue.log.exception('Compact histogram conversion failed; raw stream and counts retained')
            else:
                filename.with_suffix('.counts.npy').unlink(missing_ok=True)
                filename.with_suffix('.json').unlink()

    def start_histogram_recording(self) -> None:
        """Start a fresh cumulative histogram using the TimeTagger GUI settings."""
        if not self.use_hist:
            return
        self._histogram_snapshot = None
        self._histogram_acquisition_metadata = {}
        self._histogram_logic = self.queue._counter
        self._histogram_owner_token = f'nuclearops-{id(self)}-{time.monotonic_ns()}'
        try:
            self._histogram_logic.histogram_session('start', self._histogram_owner_token)
        except Exception:
            self._histogram_logic = None
            self._histogram_owner_token = None
            raise

    def stop_histogram_recording(self) -> None:
        if self._histogram_logic is None:
            return
        try:
            self._histogram_snapshot = self._histogram_logic.histogram_session(
                'stop', self._histogram_owner_token)
        finally:
            self._histogram_logic = None
            self._histogram_owner_token = None
        self.save_histogram_data()

    def save_acquisition_histogram(self) -> None:
        """Save the separately reset GUI histogram with its scan and lock settings."""
        if not getattr(self, 'do_save', True):
            return
        from uuid import uuid4
        snapshot = self._histogram_logic.histogram_session('snapshot', self._histogram_owner_token)
        metadata = {**snapshot['metadata'],
                    'scope': 'one acquisition; histogram reset after RF warmup',
                    'scan_rows': self.current_iterator_df.to_dict(orient='records'),
                    'counted_shots': int(np.asarray(self.ana_trace.trace).size //
                                         len(self.ana_trace.analyze_sequence)),
                    **getattr(self, '_laser_offset_state', {})}
        snapshot = {**snapshot, 'metadata': metadata}
        block_id = getattr(self, "_recording_block_id", None) or uuid4().hex
        metadata["block_id"] = block_id
        self._histogram_acquisition_metadata = metadata
        prefix = recording_storage.histogram_acquisition_path(self, block_id)
        NuclearOPs._write_histogram_snapshot(snapshot, str(prefix))

    def save_histogram_data(self) -> None:
        """Save cumulative histogram data and its PNG beside the NuclearOps files."""
        if not self.use_hist or not getattr(self, 'do_save', True):
            return
        if self._histogram_logic is not None:
            self._histogram_snapshot = self._histogram_logic.histogram_session(
                'snapshot', self._histogram_owner_token)
        snapshot = self._histogram_snapshot
        if snapshot is None:
            return
        if getattr(self, 'histogram_per_acquisition', False):
            snapshot = {**snapshot, 'metadata': {**snapshot['metadata'],
                        **getattr(self, '_histogram_acquisition_metadata', {})}}
        NuclearOPs._write_histogram_snapshot(snapshot, os.path.join(self.save_dir, 'histogram'))

    @staticmethod
    def _write_histogram_snapshot(snapshot, prefix):
        """Render/export offscreen without touching the TimeTagger or its GUI."""
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        os.makedirs(os.path.dirname(prefix), exist_ok=True)
        time_s, counts = snapshot['time_s'], snapshot['counts']
        metadata = snapshot['metadata']
        metadata_json = json.dumps(metadata, default=efficient_trace_store._json_default)
        np.savez_compressed(prefix + '.npz', time_s=time_s, counts=counts, metadata_json=metadata_json)
        np.savetxt(prefix + '.dat',
                   np.column_stack((time_s, counts)), fmt=['%.12e', '%.0f'],
                   header=metadata_json + '\nTime (s)\tCounts', delimiter='\t')
        # Render offscreen: this method runs in the NuclearOps worker thread.
        fig = Figure(figsize=(8, 5), tight_layout=True)
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        ax.step(time_s * 1e9, counts, where='mid')
        ax.set(xlabel='Delay from histogram trigger (ns)', ylabel='Counts',
               title=f"Histogram: {metadata['Trigger Name']} (TT ch {metadata['Trigger Channel']})")
        if metadata.get('scan_rows') and 'laser_frequency_offset_hz' in metadata['scan_rows'][0]:
            offset = metadata['scan_rows'][0]['laser_frequency_offset_hz']
            ax.set_title(f'Optical pulse: PLE offset {offset/1e9:+g} GHz')
        ax.grid(alpha=0.2)
        fig.savefig(prefix + '.png', dpi=180)

    def save_measurement_data(self, notify: bool = False) -> None:
        if self.save_trace_efficient:
            if "trace" in self.data.df:
                raw_trace_index = next(
                    (
                        index
                        for index, trace in self.data.df["trace"].items()
                        if isinstance(trace, np.ndarray)
                    ),
                    None,
                )
                if raw_trace_index is not None:
                    raise RuntimeError(
                        "save_trace_efficient expected trace references before "
                        f"saving data.hdf, but row {raw_trace_index} still holds "
                        "a raw numpy trace array."
                    )
            efficient_trace_store.save_results(
                self.save_dir, self.data.df,
                self.data.parameter_names, self.data.observation_names,
            )
        super().save_measurement_data(notify=notify)

    def save(self) -> None:
        """Persist measurement results and supporting metadata to disk."""
        if len(self.data.df) > 0 and not (hasattr(self, "do_save") and not self.do_save):
            if self.save_trace_efficient:
                # Let disk errors propagate to the measurement loop.
                super().save(notify=False)
            else:
                Thread1 = threading.Thread(target=super().save, kwargs={"notify": False})
                Thread1.start()
                Thread1.join()
            self.setup_parameters.save(os.path.join(self.save_dir, "setup_parameters.json"))
            self.save_ssr_fidelity_calibration()
            self.save_histogram_data()
            try:
                self.save_sequence_file()
                self.queue.save_pi3diamond(destination_dir=self.save_dir)
                save_qutip_enhanced(destination_dir=self.save_dir)
            except Exception as exc:
                self.queue.log.exception(
                    "Data was saved, but saving auxiliary NuclearOps files failed: %s",
                    exc,
                )
            # TODO
            # has to switch to qudi log. logging.getLogger().info("saved nuclear to '{} ({:.3f})".format(self.save_dir, time.time() - t0))

    def save_sequence_file(self) -> None:
        """Dump the generated sequence description into ``awg-file.txt``."""
        seq_message = []
        if hasattr(self.mcas, "sequences"):
            for k in self._md[self.mcas.name].sequences.keys():
                for ch in [1, 2]:
                    try:
                        seq_message.append(self._md[self.mcas.name].sequences[k][ch].ret_info())
                        seq_message.append("\n")
                    except Exception as e:
                        print(e)

            seq_message.append(str(self._md[self.mcas.name].sequences["ps"][1]))
            awg_file_name = "awg-file.txt"
            awg_fp = os.path.join(self.save_dir, awg_file_name)

            if not os.path.exists(awg_fp):
                with open(awg_fp, "w") as fp:
                    for page in seq_message:
                        fp.write(page)
                        fp.write(
                            "\n-------------------------------------------------------------------\n"
                        )
        else:  ## quantum machine
            awg_file_name = "awg-file.txt"
            awg_fp = os.path.join(self.save_dir, awg_file_name)
            if not os.path.exists(awg_fp):
                seq_message.append(self.mcas.debug_info())
                with open(awg_fp, "w") as fp:
                    for page in seq_message:
                        fp.write(json.dumps(page))
                        fp.write(
                            "\n-------------------------------------------------------------------\n"
                        )

    def reset_settings(self) -> None:
        """Reset run-specific settings and drop transient sequence references."""
        self.apply_measurement_settings()
        self.additional_recalibration_interval = 0
        self.ret_mcas = None
        self.mcas = None
        self.refocus_interval = 2
        self.odmr_interval = 15
        self.file_notes = ""
        self.thread = None
        # get rid of old hashes
        try:
            for seq in self.mcas_dict_awg.mcas_dict:
                if seq.startswith("Nuclear"):
                    print("Deleting used Nuclear Ops Sequences")
                    del seq
        except:
            pass

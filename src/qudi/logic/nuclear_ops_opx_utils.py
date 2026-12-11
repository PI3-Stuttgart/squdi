"""QUA helper utilities for calibrated laser control on the OPX+.

This module provides a thin logic-layer wrapper around the OPX configuration
and the AOM power calibration logic. Its main purpose is to let higher-level
measurement scripts express laser powers in nW and pulse lengths in ns while
keeping the OPX-facing details in one place.

The helper methods here are intended to be called from inside a
``with qua.program():`` context. They are ordinary Python functions, but the
``play()`` and ``set_dc_offset()`` calls they contain still emit QUA
instructions into the surrounding program being constructed.
"""

from collections import OrderedDict
from dataclasses import dataclass
from numbers import Real

import numpy as np
import pandas as pd
from qm.qua import align, amp, assign, declare, fixed, for_, play, set_dc_offset, wait
from qm.qua._expressions import QuaArrayVariable, QuaVariable
from qualang_tools.units import unit
from qudi.core.connector import Connector
from qudi.core.module import LogicBase
from qudi.hardware.OPX.OPX_holder import OPX
from qudi.logic.aom_power_calibration_logic import AOMPowerCalibrationLogic
from qudi.logic.ple.ple_scanner_logic import PLEScannerLogic
from qudi.logic.transition_tracker import TransitionTracker
from qudi.logic.transition_tracker_settings import DIGITAL_DELAY_CHANNELS

u = unit(coerce_to_integer=True)


@dataclass
class FastSweepQUA:
    element: None | str
    key: str
    quantity_kind: None | str
    raw_array: np.ndarray
    qua_array: list[int | float]
    qua_type: object


class NuclearOpsOPXUtils(LogicBase):
    """Bridge logic for calibrated OPX laser helper calls.

    The module resolves logical laser names to the corresponding calibration
    channel and OPX element. It exposes small helper methods that queue logic
    and future OPX/QM helper wrappers can use to convert requested laser powers
    in nW into calibrated voltage or OPX amplitude values.

    ``TransitionTracker`` owns the setup defaults. NuclearOps supplies a detached
    snapshot for each run, shared by QUA helpers and hardware/refocus setup.

    Timing convention:
        Public helper methods in this class accept durations in physical
        nanoseconds. Conversion to the QUA/OPX internal duration unit happens
        exactly once in :meth:`duration_ns_to_qua`.
    """

    LONG_PULSE_THRESHOLD_NS: int = 1_000_000  # ns (1ms)
    LONG_PULSE_CHUNK_NS: int = 5_000  # ns
    QUA_FIXED_MIN: float = -8.0
    QUA_FIXED_MAX: float = 8.0

    power_calibration_logic: AOMPowerCalibrationLogic = Connector(
        interface="AOMPowerCalibrationLogic"
    )
    ple_scanner_logic: PLEScannerLogic = Connector(interface="PLEScannerLogic")
    transition_tracker_logic: TransitionTracker = Connector(interface="TransitionTracker")
    opx: OPX = Connector(interface="OPX")

    _power_calibration_logic: AOMPowerCalibrationLogic
    _ple_scanner_logic: PLEScannerLogic
    _transition_tracker: TransitionTracker
    _opx: OPX

    laser_elements: list[str] = ["Laser_520", "Laser_620", "Laser_620_pi", "Laser_620_freq"]
    quantity_types: list[str] = ["power", "freq"]
    SLOW_CHANGING_PARAMETERS: list[str] = [
        "sweeps",
        "B_amp",
        "B_theta",
        "B_phi",
        "MW_amp",
        "smiq_freq",
        "smiq_power_dbm",
    ]
    slow_changing_parameters: list[str] = []
    fast_changing_parameters: list[str] = []
    fast_sweeps_qua: OrderedDict[str, FastSweepQUA] = OrderedDict()
    current_iterator_df: pd.DataFrame
    current_laser_power_qua: dict = {}

    i_1: QuaVariable[int] | QuaVariable[fixed] | None = None
    i_2: QuaVariable[int] | QuaVariable[fixed] | None = None
    j: QuaVariable[int] | None = None
    times: QuaArrayVariable[int] | None = None
    crc_attempts: QuaVariable[int] | None = None
    crc_counts: QuaVariable[int] | None = None

    @property
    def effective_slow_changing_parameters(self) -> list[str]:
        """Return static slow parameters plus scan-local overrides."""
        slow_parameters = list(
            getattr(self, "slow_changing_parameters", self.SLOW_CHANGING_PARAMETERS)
        )
        for parameter_name in self.SLOW_CHANGING_PARAMETERS:
            if parameter_name not in slow_parameters:
                slow_parameters.append(parameter_name)

        for parameter_name in getattr(self, "fast_changing_parameters", []):
            if parameter_name in slow_parameters:
                slow_parameters.remove(parameter_name)

        return slow_parameters

    def on_activate(self) -> None:
        """Resolve external logic and hardware connectors on activation."""
        self._setup_parameters = None
        self._power_calibration_logic = self.power_calibration_logic()
        self._ple_scanner_logic = self.ple_scanner_logic()
        self._transition_tracker = self.transition_tracker_logic()
        self._opx = self.opx()
        self.slow_changing_parameters = list(self.SLOW_CHANGING_PARAMETERS)
        self.fast_changing_parameters = []

    def on_deactivate(self) -> None:
        """Clear cached connector references on deactivation."""
        self._power_calibration_logic = None
        self._ple_scanner_logic = None
        self._transition_tracker = None
        self._opx = None
        self._setup_parameters = None

    @property
    def setup_parameters(self):
        snapshot = getattr(self, "_setup_parameters", None)
        return snapshot if snapshot is not None else self._transition_tracker.setup_parameters

    def set_setup_parameters(self, snapshot) -> None:
        """Bind a run snapshot through the Qudi connector's public interface.

        OverloadProxy cannot create attributes by assignment. Set the private
        state on the module itself so first-run binding also works via a proxy.
        """
        self._setup_parameters = snapshot

    def apply_digital_delays(self, qm) -> None:
        """Apply the run's tracker delays before executing a userscript program."""
        delays = self.setup_parameters.digital_delays
        for name, (element, digital_input) in DIGITAL_DELAY_CHANNELS.items():
            # The QM API accepts physical ns, not QUA clock cycles.
            qm.set_digital_delay(element, digital_input, getattr(delays, name))
        # Same physical outputs/delays, independently scheduled by the pair script.
        qm.set_digital_delay('Laser_620_pi_PPG_trigger', 'trigger', delays.laser_620_pi_ppg)
        qm.set_digital_delay('Laser_620_pi_AOM_gate', 'trigger', delays.laser_620_pi_aom)

    def create_fast_sweep_qua_arrays(self, current_iterator_df: pd.DataFrame, scales=None):
        self.current_iterator_df = current_iterator_df

        self.fast_sweeps_qua = OrderedDict()
        self.sweep_keys_OPX = []

        for key in current_iterator_df.keys():
            if (
                len(current_iterator_df[key].unique()) > 1
                and key not in self.effective_slow_changing_parameters
            ):
                element = self._find_element_from_current_iterator(key)
                quantity_kind = self._find_quantity_kind_from_current_iterator(key)
                raw_array = np.asarray(current_iterator_df[key].unique())
                values = self._get_qua_array(element, quantity_kind, raw_array)
                if scales and key in scales:
                    values = values * scales[key]
                qua_array, qua_type = self._prepare_fast_sweep_qua_array(values)
                self.sweep_keys_OPX.append(key)
                self.fast_sweeps_qua[key] = FastSweepQUA(
                    element=element,
                    key=key,
                    quantity_kind=quantity_kind,
                    raw_array=raw_array,
                    qua_array=qua_array,
                    qua_type=qua_type,
                )

        if len(self.fast_sweeps_qua) > 2:
            raise (
                ValueError(
                    "Current_iterator_df has more then two axis to iterate over by the quantum machine, which is not supportet at the moment"
                )
            )

    def get_fast_sweep_qua_array(self, idx: int) -> list[int | float]:
        if idx not in (0, 1):
            raise IndexError(f"Fast sweep index must be 0 or 1, got {idx}")

        values = tuple(self.fast_sweeps_qua.values())

        if idx < len(values):
            return values[idx].qua_array
        else:
            return [0]

    def get_fast_sweep_qua_type(self, idx: int) -> object:
        if idx not in (0, 1):
            raise IndexError(f"Fast sweep index must be 0 or 1, got {idx}")

        values = tuple(self.fast_sweeps_qua.values())

        if idx < len(values):
            return values[idx].qua_type
        else:
            return int

    def _prepare_fast_sweep_qua_array(
        self, qua_array: np.ndarray
    ) -> tuple[list[int | float], object]:
        qua_array = np.asarray(qua_array)

        if np.issubdtype(qua_array.dtype, np.integer):
            return [int(value) for value in qua_array], int

        if np.issubdtype(qua_array.dtype, np.floating):
            if not np.all(np.isfinite(qua_array)):
                raise ValueError("Fast sweep QUA arrays cannot contain NaN or infinite values")

            if np.all((self.QUA_FIXED_MIN <= qua_array) & (qua_array < self.QUA_FIXED_MAX)):
                return [float(value) for value in qua_array], fixed

            return [int(value) for value in np.rint(qua_array)], int

        try:
            numeric_array = qua_array.astype(float)
        except (TypeError, ValueError) as exc:
            raise TypeError(
                f"Fast sweep QUA array must contain numeric values, got dtype {qua_array.dtype}"
            ) from exc

        return self._prepare_fast_sweep_qua_array(numeric_array)

    @staticmethod
    def _find_longest_substring_match(key: str, candidates: list[str]) -> None | str:
        matching_candidates = [candidate for candidate in candidates if candidate in key]
        if not matching_candidates:
            return None
        return max(matching_candidates, key=len)

    def _find_element_from_current_iterator(self, key: str):
        return self._find_longest_substring_match(key, self.laser_elements)

    def _get_value_from_key(self, key: str | float) -> tuple[None | Real, None | QuaVariable]:
        # if value is float or similar, it is not a key but an actuall value
        if not isinstance(key, str):
            return key, None

        if len(self.sweep_keys_OPX) > 0 and key == self.sweep_keys_OPX[0]:
            return None, self.i_1

        if len(self.sweep_keys_OPX) > 1 and key == self.sweep_keys_OPX[1]:
            return None, self.i_2

        longest_matching_sweep_key = self._find_longest_substring_match(key, self.sweep_keys_OPX)
        if (
            longest_matching_sweep_key is not None
            and longest_matching_sweep_key in self.current_iterator_df
        ):
            if (
                len(self.sweep_keys_OPX) > 0
                and longest_matching_sweep_key == self.sweep_keys_OPX[0]
            ):
                return None, self.i_1
            if (
                len(self.sweep_keys_OPX) > 1
                and longest_matching_sweep_key == self.sweep_keys_OPX[1]
            ):
                return None, self.i_2
            return self.current_iterator_df[longest_matching_sweep_key].unique()[0], None

        return self.current_iterator_df[key].unique()[0], None

    def _find_quantity_kind_from_current_iterator(self, key: str):
        return self._find_longest_substring_match(key, self.quantity_types)

    def _get_qua_array(self, element: None | str, quantity_kind: None | str, raw_array: np.ndarray):
        match quantity_kind:
            case "power":
                return np.asarray([self.laser_power_to_voltage(element, i) for i in raw_array])
            case "freq":
                return np.asarray([self.laser_frequency_to_voltage(i) for i in raw_array])
            case _:
                return raw_array

    @staticmethod
    def voltage_to_amp(voltage: float) -> float:
        """Convert an OPX analog voltage target to a QUA ``amp()`` factor.

        The OPX configuration uses the constant waveform ``cw_aom`` with a base
        sample of ``0.5``. Scaling that waveform by ``2 * voltage`` therefore
        reproduces the desired analog output voltage.
        """
        return 2 * voltage

    @staticmethod
    def power_nw_to_watts(power_nw: float) -> float:
        """Convert an optical power value from nW to W."""
        return float(power_nw) * 1e-9

    def laser_power_to_voltage(self, laser_name: str, power_nw: float) -> float:
        """Convert a requested optical power in nW to a calibrated drive voltage.

        Args:
            laser_name: Name of the calibrated OPX/AOM/Laser channel.
            power_nw: Desired optical power in nanowatts.

        Returns:
            The calibrated analog voltage in volts required to produce the
            requested optical power.
        """
        return self._power_calibration_logic.power_to_voltage(
            self.power_nw_to_watts(power_nw),
            laser_name,
        )

    def laser_power_to_amp(self, laser_name: str, power_nw: float) -> float:
        """Convert a requested optical power in nW to a QUA ``amp()`` factor."""
        return self.voltage_to_amp(self.laser_power_to_voltage(laser_name, power_nw))

    def laser_frequency_to_voltage(self, frequency_mhz: float) -> float:
        """Convert a target laser frequency in MHz to the scanner voltage in V."""
        return self._ple_scanner_logic.frequency_to_voltage(float(frequency_mhz) * 1e6)

    def set_laser_voltage(self, laser_name: str, voltage_v: float | QuaVariable[fixed]) -> None:
        """Set a static analog offset for one laser element in volts.

        This is the direct wrapper around QUA ``set_dc_offset()`` and can take
        either a Python scalar voltage or a QUA expression that already
        evaluates to a voltage inside the program.
        It automaticaly finds all "inputs" of the element.

         Args:
            laser_name: OPX element name to set_dc_offset.
            voltage_v: Voltag to be used in set_dc_offset.
        """
        element_config = self._opx.config["elements"][laser_name]
        if "singleInput" in element_config:
            set_dc_offset(laser_name, "single", voltage_v)
        elif "multipleInputs" in element_config:
            input_names = tuple(element_config["multipleInputs"]["inputs"].keys())
            for input_name in input_names:
                set_dc_offset(laser_name, input_name, voltage_v)
        else:
            raise ValueError(
                f"{laser_name} could not be found for setting a DC offset in OPX config"
            )

    @staticmethod
    def duration_ns_to_qua(duration_ns: float) -> int:
        """Convert a physical duration in ns to the QUA duration argument.

        ``qualang_tools.units.unit`` performs the ns-to-OPX clock-cycle
        conversion for literal numeric durations. This helper centralizes the
        conversion so that callers pass physical nanoseconds and the conversion
        is applied only once.
        """
        return int(duration_ns / 4)  # * u.ns

    def _get_python_number_or_qua_value(
        self, value: object, value_name: str
    ) -> tuple[Real | None, object | None]:
        """Resolve a literal/scan-key value while preserving QUA expressions."""
        if value is None:
            return None, None

        if isinstance(value, str):
            python_value, qua_value = self._get_value_from_key(value)
            if qua_value is not None:
                return None, qua_value
            if isinstance(python_value, Real):
                return python_value, None
            raise TypeError(
                f"{value_name} scan parameter '{value}' must resolve to a number, "
                f"got {python_value!r}"
            )

        if isinstance(value, Real):
            return value, None

        return None, value

    def MW_pulse(
        self,
        duration_ns: object,
        amplitude: object = 1,
        pulse: str = "x",
        element: str = "MW",
    ) -> None:
        """Play a microwave pulse with literal, scan-key, or QUA dynamic values.

        ``power`` is accepted as an alias for ``amplitude``. For microwave
        pulses this value is the QUA amplitude scale used in ``amp(...)``.
        """

        duration_ns, duration_ns_qua = self._get_python_number_or_qua_value(
            duration_ns, "MW pulse duration_ns"
        )
        amplitude, amplitude_qua = self._get_python_number_or_qua_value(
            amplitude, "MW pulse amplitude"
        )

        pulse_amplitude = amplitude if amplitude is not None else amplitude_qua
        if pulse_amplitude is None:
            raise TypeError("MW pulse amplitude must not be None")
        pulse_expression = pulse * amp(pulse_amplitude)

        if duration_ns is not None:
            if duration_ns > 16:
                play(
                    pulse_expression,
                    element,
                    duration=self.duration_ns_to_qua(duration_ns),
                )
            return

        if duration_ns_qua is None:
            raise TypeError("MW pulse duration_ns must not be None")

        play(pulse_expression, element, duration=duration_ns_qua / 4)

    def play_chunked(self, pulse: object, laser_name: str, duration_ns: float) -> None:
        """Play a single-laser pulse, splitting long durations into chunks.

        Long single ``play()`` durations can increase QUA compile cost. For
        plain Python durations above :attr:`LONG_PULSE_THRESHOLD_NS`, this
        helper emits a QUA ``for_`` loop over fixed-size chunks plus a final
        remainder pulse. Non-literal durations are passed through directly.

        Args:
            pulse: QUA pulse expression, e.g. ``"active"`` or
                ``"pulse" * amp(...)``.
            laser_name: OPX element name to play on.
            duration_ns: Total requested pulse duration in nanoseconds.
        """
        duration_ns, duration_ns_qua = self._get_python_number_or_qua_value(
            duration_ns, "pulse duration_ns"
        )

        if duration_ns is None:
            if duration_ns_qua is None:
                raise TypeError("pulse duration_ns must not be None")
            play(pulse, laser_name, duration=duration_ns_qua / 4)
            return

        if duration_ns <= self.LONG_PULSE_THRESHOLD_NS:
            play(pulse, laser_name, duration=self.duration_ns_to_qua(duration_ns))
            return

        full_chunks = int(duration_ns // self.LONG_PULSE_CHUNK_NS)
        remainder_ns = duration_ns - full_chunks * self.LONG_PULSE_CHUNK_NS

        if full_chunks:
            j = declare(int)
            # Emit a compact QUA loop instead of one very long play duration.
            with for_(j, 0, j < full_chunks, j + 1):
                play(pulse, laser_name, duration=self.duration_ns_to_qua(self.LONG_PULSE_CHUNK_NS))

        if remainder_ns:
            play(pulse, laser_name, duration=self.duration_ns_to_qua(remainder_ns))

    def laser_pulse(
        self, laser_name: str, duration_ns: float | str, power_nw: None | float | str = None
    ) -> None:
        """Play a calibrated laser pulse on one OPX element.

        Args:
            laser_name: OPX element name to play on.
            duration_ns: Pulse duration in nanoseconds.
            power_nw: Optical power in nanowatts. When ``None``, the helper
                falls back to the element's ``"active"`` operation, i.e. a
                digital-only trigger without calibrated analog amplitude.
        """

        duration_ns, duration_ns_qua = self._get_python_number_or_qua_value(
            duration_ns, "laser pulse duration_ns"
        )
        power_nw, power_v_qua = self._get_python_number_or_qua_value(
            power_nw, "laser pulse power_nw"
        )

        if power_nw is not None:
            pulse = "pulse" * amp(self.laser_power_to_amp(laser_name, power_nw))
        elif power_v_qua is not None:
            pulse = "pulse" * amp(power_v_qua * 2)
        else:
            pulse = "active"

        self.play_chunked(
            pulse, laser_name, duration_ns if duration_ns is not None else duration_ns_qua
        )

    def play_optical_pi_triggers(self, aom_gates, ppg_start_ns=0, *, excitation=True, ppg_duration_ns=16):
        """Schedule separate AOM and PPG TTLs from aligned element timelines."""
        aom = 'Laser_620_pi_AOM_gate'
        ppg = 'Laser_620_pi_PPG_trigger'
        aom_end_ns = 0
        for offset_ns, duration_ns in aom_gates:
            start_ns = ppg_start_ns + offset_ns
            if start_ns > aom_end_ns:
                wait(self.duration_ns_to_qua(start_ns - aom_end_ns), aom)
            if excitation:
                self.laser_pulse(aom, duration_ns=duration_ns)
            else:
                wait(self.duration_ns_to_qua(duration_ns), aom)
            aom_end_ns = start_ns + duration_ns
        if ppg_start_ns:
            wait(self.duration_ns_to_qua(ppg_start_ns), ppg)
        self.laser_pulse(ppg, duration_ns=ppg_duration_ns)

    def multiple_laser_pulses(
        self,
        laser_names: list[str],
        duration_ns: float | str,
        powers_nw: None | list[float | str | None] = None,
    ) -> None:
        """Play synchronized pulses on multiple laser elements.

        All elements receive the same duration. When the duration is long
        enough to require chunking, the method chunks at the shared-duration
        level so each chunk iteration plays all requested laser pulses.

        Args:
            laser_names: OPX element names to play on.
            duration_ns: Shared pulse duration in nanoseconds.
            powers_nw: Optional per-laser optical powers in nanowatts. Use
                ``None`` for a laser that should use the ``"active"``
                operation instead of a calibrated analog pulse.

        Raises:
            ValueError: If a power list is supplied with a different length than
                ``laser_names``.
        """
        pulses = []
        duration_ns, duration_ns_qua = self._get_python_number_or_qua_value(
            duration_ns, "laser pulse duration_ns"
        )

        if powers_nw is not None:
            if len(powers_nw) != len(laser_names):
                raise ValueError(
                    "I powers_ns defined it needs to be defined for all lasers, if no power should be given, use None"
                )

            for laser_name, power_nw in zip(laser_names, powers_nw):
                power_nw, power_v_qua = self._get_python_number_or_qua_value(
                    power_nw, "laser pulse power_nw"
                )

                if power_nw is not None:
                    pulse = "pulse" * amp(self.laser_power_to_amp(laser_name, power_nw))
                elif power_v_qua is not None:
                    pulse = "pulse" * amp(power_v_qua * 2)
                else:
                    pulse = "active"
                pulses.append(pulse)
        else:
            pulses = ["active"] * len(laser_names)

        duration_ns_general = duration_ns if duration_ns is not None else duration_ns_qua

        if duration_ns is None:
            if duration_ns_general is None:
                raise TypeError("laser pulse duration_ns must not be None")
            for laser_name, pulse in zip(laser_names, pulses):
                play(pulse, laser_name, duration=duration_ns_general / 4)
            return

        if duration_ns_general <= self.LONG_PULSE_THRESHOLD_NS:
            for laser_name, pulse in zip(laser_names, pulses):
                play(pulse, laser_name, duration=self.duration_ns_to_qua(duration_ns_general))
            return

        full_chunks = int(duration_ns_general // self.LONG_PULSE_CHUNK_NS)
        remainder_ns = duration_ns_general - full_chunks * self.LONG_PULSE_CHUNK_NS

        if full_chunks:
            # Chunk at the grouped-play level so all lasers stay synchronized.
            with for_(self.j, 0, self.j < full_chunks, self.j + 1):
                for laser_name, pulse in zip(laser_names, pulses):
                    play(
                        pulse,
                        laser_name,
                        duration=self.duration_ns_to_qua(self.LONG_PULSE_CHUNK_NS),
                    )

        if remainder_ns:
            for laser_name, pulse in zip(laser_names, pulses):
                play(pulse, laser_name, duration=self.duration_ns_to_qua(remainder_ns))

    def set_laser_power(
        self, laser_name: str, power_nw: float | str, pause_after: int | QuaVariable[int] = 0
    ) -> None:
        """Set a static calibrated analog output level for one laser element.

        Args:
            laser_name: OPX element name whose analog input should be offset.
            power_nw: Desired optical power in nanowatts.

        Raises:
            ValueError: If the OPX element does not expose a supported analog
                input layout.
        """

        power_nw, power_v_qua = self._get_python_number_or_qua_value(power_nw, "laser power_nw")
        self.set_laser_voltage(
            laser_name,
            self.laser_power_to_voltage(laser_name, power_nw)
            if power_nw is not None
            else power_v_qua,
        )
        if pause_after:
            align()
            self.pause(pause_after)

    def set_laser_frequency(self, laser_name: str, frequency_mhz: object) -> None:
        """Set a static laser-scanner offset using a target frequency in MHz.

        The frequency-to-voltage conversion is resolved via
        :class:`PLEScannerLogic`, so this helper is intended for fixed Python
        frequency values. When a QUA expression is passed instead, it is
        assumed to already represent the target voltage. That matches the
        fast-sweep path in ``NuclearOPs``, where ``Laser_freqs_MHz`` arrays are
        preconverted to voltages before entering the QUA loop.
        """

        frequency_mhz, frequency_v_qua = self._get_python_number_or_qua_value(
            frequency_mhz, "laser frequency_mhz"
        )

        self.set_laser_voltage(
            laser_name,
            self.laser_frequency_to_voltage(frequency_mhz)
            if frequency_mhz is not None
            else frequency_v_qua,
        )

    def gate_trigger(self) -> None:
        """Play the standard gate trigger TTL pulse."""
        play(
            pulse="trigit",
            element="Gate_Trigger",
            duration=self.duration_ns_to_qua(self.setup_parameters.general.tt_trigger_length),
        )

    def memory_trigger(self) -> None:
        """Play the standard memory trigger TTL pulse."""
        play(
            pulse="trigit",
            element="Memory_Trigger",
            duration=self.duration_ns_to_qua(self.setup_parameters.general.tt_trigger_length),
        )

    def hist_trigger(self) -> None:
            """Play the standard histogram trigger TTL pulse."""
            play(
                pulse="trigit",
                element="Hist_Trigger",
                #duration=self.duration_ns_to_qua(self.setup_parameters.general.tt_trigger_length),
                duration=self.duration_ns_to_qua(500),
            )

    def prepare_pause(self, duration_key: str) -> None:
        """Precompute a named pause's clock cycles at the current sweep point.

        Call inside the sweep loop, before preparation and strict timing.
        Subsequent ``pause(duration_key, ...)`` calls reuse this value until
        the next preparation. Call again whenever the sweep value changes.
        Literal parameters need no runtime calculation.
        """
        if not isinstance(duration_key, str):
            raise TypeError("prepare_pause expects a parameter name, e.g. 'tau'")
        duration_ns, duration_ns_qua = self._get_python_number_or_qua_value(
            duration_key, "pause duration_ns"
        )
        if duration_ns is not None:
            self._prepared_pause_cycles[duration_key] = self.duration_ns_to_qua(int(duration_ns))
            return

        if duration_key not in self._prepared_pause_cycles:
            self._prepared_pause_cycles[duration_key] = declare(int)
        assign(self._prepared_pause_cycles[duration_key], duration_ns_qua / 4)

    def pause(
        self,
        duration_ns: int | QuaVariable[int] | str,
        align_before: bool = True,
        elements: str | list[str] | None = None,
    ) -> None:
        """Wait for a duration in nanoseconds on the selected elements.

        With no elements specified, align and wait on all elements. Otherwise,
        only the selected elements participate. Each element's wait follows its
        preceding operation, including when alignment is disabled.

        Inside strict timing, use ``align_before=False, elements="MW"`` to
        avoid cross-element synchronization during the coherent sequence.
        Literal durations and sweep parameters are both converted from ns to
        OPX clock cycles exactly once. Strict-timing feasibility is checked by
        the QM compiler.

        For a swept duration in strict timing, call ``prepare_pause("tau")``
        at each sweep point before preparation. ``pause("tau", ...)`` then
        uses the precomputed cycles without arithmetic between MW pulses.
        Unprepared parameters retain the usual runtime conversion.
        """

        prepared = getattr(self, "_prepared_pause_cycles", {})
        if isinstance(duration_ns, str) and duration_ns in prepared:
            duration_cycles = prepared[duration_ns]
        else:
            _duration_ns, _duration_ns_qua = self._get_python_number_or_qua_value(
                duration_ns, "pause duration_ns"
            )
            duration_cycles = (
                self.duration_ns_to_qua(int(_duration_ns))
                if _duration_ns is not None
                else _duration_ns_qua / 4
            )
        selected_elements = (
            ()
            if elements is None
            else ((elements,) if isinstance(elements, str) else tuple(elements))
        )
        if align_before:
            align(*selected_elements)
        wait(duration_cycles, *selected_elements)

    def init_program(self) -> None:
        self._prepared_pause_cycles = {}
        self.i_1 = declare(self.get_fast_sweep_qua_type(0))
        self.i_2 = declare(self.get_fast_sweep_qua_type(1))

        self.j = declare(int)
        self.times = declare(int, size=1000)
        self.crc_attempts = declare(int)
        self.crc_counts = declare(int)

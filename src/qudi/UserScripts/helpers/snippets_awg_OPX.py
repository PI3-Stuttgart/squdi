import importlib
from enum import Enum
from typing import Any

import qudi.hardware.Keysight_AWG_M8190.pym8190a as MCAS
import qudi.UserScripts.helpers.sequence_creation_helpers as sch

# from attr import dataclass
from qm.qua import (
    align,
    assign,
    if_,
    measure,
    save,
    time_tagging,
    update_frequency,
    wait,
    while_,
)
from qudi.hardware.OPX.configuration import *
from qudi.hardware.OPX.program_container import MultiChSeq
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils

importlib.reload(MCAS)
importlib.reload(sch)


class QubitState(str, Enum):
    """Named electron-state labels used by the OPX helper routines."""

    e1 = "e1"
    e2 = "e2"


class Gate(str, Enum):
    """Named pulse labels."""

    pi = "pi"
    pi_half = "pi/2"


class QubitAxis(str, Enum):
    """Named qubit axis labels."""

    x = "x"
    y = "y"
    minus_x = "-x"
    minus_y = "-y"


# Setup defaults are owned by TransitionTracker. Helpers read the run snapshot
# from mcas.ou.setup_parameters; explicit arguments remain local overrides.


def setup_laser_powers(
    mcas: MultiChSeq,
    laser_power_A1=None,
    laser_power_B2=None,
    laser_power_repump=None,
    laser_power_repump_450=None,
) -> None:
    """Set shared powers once, after init_program and before any QUA loops.

    Explicit arguments can override the startup values for a particular scan.
    Optical-pi power is independent and is set by scripts that use that channel.
    """
    ou = mcas.ou
    settings = ou.setup_parameters
    ou.set_laser_power("Laser_620_det", settings.general.laser_power_A1 if laser_power_A1 is None else laser_power_A1)
    ou.set_laser_power("Laser_620", settings.general.laser_power_B2 if laser_power_B2 is None else laser_power_B2)
    ou.set_laser_power("Laser_520", settings.crc.laser_power_repump if laser_power_repump is None else laser_power_repump)
    if settings.crc.repump_laser == "Laser_450":
        ou.set_laser_power("Laser_450", settings.crc.laser_power_repump_450
                           if laser_power_repump_450 is None else laser_power_repump_450)
    ou.pause(settings.general.pause_after_power)


def crc(
    mcas: MultiChSeq,
    laser_power_A1: float | str | None = None,
    laser_power_B2: float | str | None = None,  # nW
    laser_power_repump: float | str | None = None,  # nW
    probe_len: int | str | None = None,  # ns
    repump_len: int | str | None = None,  # ns
    crc_threshold: int | str | None = None,  # cts
    crc_threshold_repump: int | str | None = None,  # cts
    wait_before_repump: int | str | None = None,  # ns
    wait_after_repump: int | str | None = None,  # ns
    max_attempts: int | None = None,
    counts_st: Any | None = None,
    SPCM_channel: str | None = None,
    set_laser_power: bool = False,
    laser_power_repump_450: float | str | None = None,
) -> None:
    """Run a count-rate check loop with selectable 520 or 450 nm repumping.

    The routine measures counts on ``SPCM_channel`` and keeps probing with the
    620 nm laser until the measured counts exceed ``crc_threshold``. If the
    count rate falls below ``crc_threshold_repump``, a pulse on the tracker's
    selected CRC repump laser is inserted before the next attempt.

    Powers are left unchanged by default. Call ``setup_laser_powers`` once at
    program startup, or explicitly pass ``set_laser_power=True`` for this call.

    Args:
        mcas: Sequence container that provides access to
            :class:`NuclearOpsOPXUtils`.
        laser_power_A1: Probe laser power for ``Laser_620`` in nW, or a QUA key
            resolved by the OPX helper utilities.
        laser_power_B2: Probe laser power for ``Laser_620_det`` in nW,
            or a QUA key resolved by the OPX helper utilities.
        laser_power_repump: Repump laser power for ``Laser_520`` in nW, or a QUA key
            resolved by the OPX helper utilities.
        laser_power_repump_450: Repump power for ``Laser_450`` in nW, or a QUA key.
            Power overrides are applied only with ``set_laser_power=True``.
        probe_len: Probe pulse length in ns, or a QUA key resolved by the OPX
            helper utilities.
        repump_len: Repump pulse length in ns, or a QUA key resolved by the
            OPX helper utilities.
        crc_threshold: Minimum counts required to leave the CRC loop.
        crc_threshold_repump: Count threshold below which a repump pulse is
            applied.
        wait_before_repump: Delay in ns between the probe readout and the
            repump decision.
        wait_after_repump: Delay in ns before the next CRC iteration.
        max_attempts: Reserved safeguard against infinite looping. Currently
            unused.
        counts_st: Optional QUA stream used to save counts for each CRC
            iteration.
        SPCM_channel: OPX element name used for the readout measurement.

    Returns:
        None. The function emits QUA instructions into the active program.
    """
    params = mcas.ou.setup_parameters.crc
    params.update(
        laser_power_A1=laser_power_A1,
        laser_power_B2=laser_power_B2,
        laser_power_repump=laser_power_repump,
        laser_power_repump_450=laser_power_repump_450,
        probe_len=probe_len,
        repump_len=repump_len,
        threshold=crc_threshold,
        threshold_repump=crc_threshold_repump,
        wait_before_repump=wait_before_repump,
        wait_after_repump=wait_after_repump,
        max_attempts=max_attempts,
        SPCM_channel=SPCM_channel,
    )

    ou: NuclearOpsOPXUtils = mcas.ou

    # set counts and attemopts to 0
    assign(ou.crc_counts, 0)
    assign(ou.crc_attempts, 0)

    ### Set laser powers ###
    if set_laser_power:
        ou.set_laser_power("Laser_620_det", params.laser_power_A1, mcas.ou.setup_parameters.general.pause_after_power)
        ou.set_laser_power("Laser_620", params.laser_power_B2, mcas.ou.setup_parameters.general.pause_after_power)
        repump_power = (params.laser_power_repump_450 if params.repump_laser == "Laser_450"
                        else params.laser_power_repump)
        ou.set_laser_power(params.repump_laser, repump_power, mcas.ou.setup_parameters.general.pause_after_power)

    ### Main Loop: Repeat until sufficient photon counts are detected ###
    with while_(ou.crc_counts < params.threshold):
        measure(
            "readout",
            params.SPCM_channel,
            None,
            time_tagging.analog(ou.times, params.probe_len, ou.crc_counts),
        )
        ou.multiple_laser_pulses(["Laser_620", "Laser_620_det"], params.probe_len)

        # Provide counts in Stream if provided
        if counts_st is not None:
            save(ou.crc_counts, counts_st)

        ou.pause(params.wait_before_repump)

        # Apply repump if the count rate is too low
        with if_(ou.crc_counts < params.threshold_repump):
            ou.laser_pulse(params.repump_laser, params.repump_len)

        # Potential safeguard against infinite looping (not implemented)
        assign(ou.crc_attempts, ou.crc_attempts + 1)
        with if_(ou.crc_attempts > params.max_attempts):
            assign(ou.crc_counts, params.threshold + 1)
        ou.pause(params.wait_after_repump)
    align()


def csr(
    mcas: MultiChSeq,
    duration: int | str | None = None,
    laser_power_A1: float | str | None = None,
    laser_power_B2: float | str | None = None,  # nW
    set_laser_power: bool = False,
) -> None:
    """Run a charge-state readout pulse sequence on both transitions.

    The helper issues the standard gate
    trigger, plays simultaneous red probe pulses on ``Laser_620`` and
    ``Laser_620_det``, and finally emits the memory trigger.
    Powers are only changed when ``set_laser_power=True`` is explicitly passed.

    Args:
        mcas: Sequence container that provides access to
            :class:`NuclearOpsOPXUtils`.
        duration: Shared probe duration in ns.
        laser_power_A1: Probe power for ``Laser_620`` in nW, or a QUA key.
        laser_power_B2: Probe power for ``Laser_620_det`` in nW, or a QUA key.

    Returns:
        None. The function emits QUA instructions into the active program.
    """
    params = mcas.ou.setup_parameters.csr
    params.update(duration=duration, laser_power_A1=laser_power_A1, laser_power_B2=laser_power_B2)

    ou: NuclearOpsOPXUtils = mcas.ou

    if set_laser_power:
        ou.set_laser_power(
            "Laser_620_det",
            params.laser_power_A1,
            mcas.ou.setup_parameters.general.pause_after_power,
        )
        ou.set_laser_power(
            "Laser_620",
            params.laser_power_B2,
            mcas.ou.setup_parameters.general.pause_after_power,
        )

    ou.gate_trigger()
    ou.multiple_laser_pulses(["Laser_620", "Laser_620_det"], params.duration)
    align()
    ou.memory_trigger()
    align()


def electron_init(
    mcas: MultiChSeq,
    state: QubitState | str | None = None,
    duration: int | str | None = None,
    laser_power_pump: float | str | None = None,
    set_laser_power: bool = False,
) -> None:
    """Initialize the electron spin into ``e1`` or ``e2`` with a red pump pulse.

    The selected state determines which resonant red transition is driven:
    ``e1`` maps to ``Laser_620`` and ``e2`` maps to ``Laser_620_det``. The
    helper plays the pump pulse at the already configured power. Pass
    ``set_laser_power=True`` to explicitly change power for this call.

    Args:
        mcas: Sequence container that provides access to
            :class:`NuclearOpsOPXUtils`.
        state: Target electron state label.
        duration: Pump duration in ns.
        laser_power_pump: Optional pump power override in nW, or a QUA key for
            the selected transition.

    Returns:
        None. The function emits QUA instructions into the active program.
    """

    params = mcas.ou.setup_parameters.electron_init
    params.update(state=state, duration=duration)
    ou: NuclearOpsOPXUtils = mcas.ou

    match params.state:
        case QubitState.e1:
            if set_laser_power:
                params.update(laser_power_B2=laser_power_pump)
                ou.set_laser_power(
                    laser_name="Laser_620",
                    power_nw=params.laser_power_B2,
                    pause_after=mcas.ou.setup_parameters.general.pause_after_power,
                )
            # Drive transition B2
            ou.laser_pulse("Laser_620", params.duration)

        case QubitState.e2:
            if set_laser_power:
                params.update(laser_power_A1=laser_power_pump)
                ou.set_laser_power(
                    laser_name="Laser_620_det",
                    power_nw=params.laser_power_A1,
                    pause_after=mcas.ou.setup_parameters.general.pause_after_power,
                )
            # Drive transition A1
            ou.laser_pulse("Laser_620_det", params.duration)

        case _:
            raise ValueError("Given state can not be initilized")
    align()


def ssr(
    mcas: MultiChSeq,
    state: QubitState | str | None = None,
    duration: int | str | None = None,
    laser_power_probe: float | str | None = None,
    set_laser_power=False,
    *,
    emit_markers: bool = True,
) -> None:
    """Run single-shot readout on the selected red transition.

    The helper emits the standard gate trigger,
    probes the selected optical transition, and then emits the memory trigger.
    Powers are only changed when ``set_laser_power=True`` is explicitly passed.

    Args:
        mcas: Sequence container that provides access to
            :class:`NuclearOpsOPXUtils`.
        state: Readout transition selector. ``e1`` maps to ``Laser_620_det`` and
            ``e2`` maps to ``Laser_620``.
        duration: Probe duration in ns.
        laser_power_probe: Optional probe power override in nW, or a QUA key
            for the selected transition.
        emit_markers: Emit external counter markers. False plays only the probe.

    Returns:
        None. The function emits QUA instructions into the active program.
    """

    params = mcas.ou.setup_parameters.ssr
    params.update(state=state, duration=duration)
    ou: NuclearOpsOPXUtils = mcas.ou

    match params.state:
        case QubitState.e1:
            if set_laser_power:
                params.update(laser_power_A1=laser_power_probe)
                ou.set_laser_power(
                    laser_name="Laser_620_det",
                    power_nw=params.laser_power_A1,
                    pause_after=mcas.ou.setup_parameters.general.pause_after_power,
                )
            if emit_markers:
                ou.gate_trigger()
            ou.laser_pulse("Laser_620_det", params.duration)
            align()
            if emit_markers:
                ou.memory_trigger()

        case QubitState.e2:
            if set_laser_power:
                params.update(laser_power_B2=laser_power_probe)
                ou.set_laser_power(
                    laser_name="Laser_620",
                    power_nw=params.laser_power_B2,
                    pause_after=mcas.ou.setup_parameters.general.pause_after_power,
                )
            if emit_markers:
                ou.gate_trigger()
            ou.laser_pulse("Laser_620", params.duration)
            align()
            if emit_markers:
                ou.memory_trigger()

        case _:
            raise ValueError("Given state can not be readout")
    align()


def optical_pi_pulse(
    mcas: MultiChSeq,
    couting_duration: int | None = None,  # ns
    laser_power: float | str | None = None,  # nW
    set_laser_power=False,
) -> None:
    """Trigger the PPG while opening the 620-pi AOM gate.

    pulse_duration is the OPX AOM gate length, not the PPG optical width.
    PPG shape/width/delay are loaded from the run snapshot by NuclearOps.
    Leave startup laser power unchanged unless explicitly requested.
    """
    params = mcas.ou.setup_parameters.optical_pi_pulse
    params.update(
        couting_duration=couting_duration,
        laser_power=laser_power,
    )
    ou: NuclearOpsOPXUtils = mcas.ou
    if set_laser_power:
        ou.set_laser_power(
            laser_name="Laser_620_pi", power_nw=params.laser_power, pause_after=mcas.ou.setup_parameters.general.pause_after_power
        )
    align()
    ou.gate_trigger()
    # ou.laser_pulse("Laser_620_pi", duration_ns=16)
    ou.laser_pulse("Laser_620_pi", duration_ns=params.pulse_duration)
    ou.pause(params.couting_duration, align_before=False)
    ou.memory_trigger()
    align()


### QUBIT manupulation


def electron_gate(
    mcas: MultiChSeq,
    gate: str | Gate,
    axis: str | QubitAxis = QubitAxis.x,
    electron_rabi_period: int | None = None,
    electron_rabi_opx_amp: int | None = None,
    align_elements: bool = True,
    duration_ns: int | str | None = None,
):
    """Play a gate, optionally synchronizing all elements around it.

    Defaults use independent saved pi/pi-half durations (physical ns) and amplitudes.
    An explicit duration overrides them. An explicit electron_rabi_period is
    retained only as a legacy calibration-sweep override and is quantized to 4 ns.
    Inside an MW-only strict-timing block use ``align_elements=False`` and
    synchronize outside that block, before preparation/readout boundaries.
    """
    params = mcas.ou.setup_parameters.electron
    params.update(electron_rabi_period=electron_rabi_period, electron_rabi_opx_amp=electron_rabi_opx_amp)
    ou: NuclearOpsOPXUtils = mcas.ou

    match gate:
        case Gate.pi:
            pulse_duration = params.electron_pi_duration
            gate_amplitude = params.electron_pi_opx_amp
            divisor = 2
        case Gate.pi_half:
            pulse_duration = params.electron_pi_half_duration
            gate_amplitude = params.electron_pi_half_opx_amp
            divisor = 4
        case _:
            raise ValueError(f"Unknown electron gate: {gate!r}; use 'pi' or 'pi/2'.")

    if electron_rabi_opx_amp is not None:
        gate_amplitude = electron_rabi_opx_amp
    if duration_ns is not None:
        pulse_duration = duration_ns
    elif electron_rabi_period is not None:
        pulse_duration = int(electron_rabi_period/divisor/4)*4
    if isinstance(pulse_duration,(int,float)) and (pulse_duration<20 or pulse_duration%4):
        raise ValueError("Electron gate duration must be >=20 ns on the 4 ns clock grid.")
    pulse = axis.value if isinstance(axis, QubitAxis) else axis
    
    if align_elements:
        align()
    ou.MW_pulse(duration_ns=pulse_duration, pulse=pulse, amplitude=gate_amplitude/100)
    if align_elements:
        align()


def dd(mcas, sequence: str = "HahnEcho", tau: int | str = None, *, interpulse_cycles=None):
    """Emit the DD pi-pulse list without alignment.

    Normally ``tau`` is the half-gap in ns (or a sweep parameter name).
    For strict-timing experiments, ``interpulse_cycles`` supplies the full
    free gap between pi pulses in OPX cycles, precomputed before this block.
    The caller owns the two endpoint waits and the pi/2 pulses.
    """

    match sequence:
        case "HahnEcho":
            pulses = ["x"]
        case "XY2":
            pulses = ["x", "y"]
        case "XY4":
            pulses = ["x", "y", "x", "y"]
        case "XY8":
            pulses = ["x", "y", "x", "y", "y", "x", "y", "x"]
        case "XY16":
            pulses = ["x", "y", "x", "y", "y", "x", "y", "x", "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x"]
        case "XY32":
            pulses = [
                "x", "y", "x", "y", "y", "x", "y", "x", "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x",
                "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x", "x", "y", "x", "y", "y", "x", "y", "x"
            ]
        case "XY64":
            pulses = [
                "x", "y", "x", "y", "y", "x", "y", "x", "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x",
                "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x", "x", "y", "x", "y", "y", "x", "y", "x",
                "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x", "x", "y", "x", "y", "y", "x", "y", "x",
                "x", "y", "x", "y", "y", "x", "y", "x", "-x", "-y", "-x", "-y", "-y", "-x", "-y", "-x",
            ]
        case _:
            raise ValueError(f"Unknown DD sequence: {sequence!r}; use 'HahnEcho', 'XY4', 'XY8', 'XY16', or 'XY32'")


    for i, pulse in enumerate(pulses):
        electron_gate(mcas, gate="pi", axis=pulse, align_elements=False)
        if i < len(pulses) - 1:
            if interpulse_cycles is not None:
                wait(interpulse_cycles, "MW")
            else:
                mcas.ou.pause(tau, align_before=False, elements="MW")
                mcas.ou.pause(tau, align_before=False, elements="MW")



def set_IQ_freq(mcas, IQ_freq: int | None = None):
    params = mcas.ou.setup_parameters.electron
    params.update(IQ_freq=IQ_freq)
    update_frequency("MW", params.IQ_freq)


def scan_laser_to_target(
    curr_laser_scanner_volt: float,
    target_laser_scanner_volt: float,
    volt_power_520: float = 0.0,
    volt_scan_per_sec: float = 0.05,
    scan_steps_per_volt: int = 2000,
) -> None:
    """Placeholder for a stepwise scanner-voltage sweep helper.

    The original implementation has been commented out and this function
    currently emits no QUA instructions. The arguments are kept to preserve the
    intended public interface for future reactivation.

    Args:
        curr_laser_scanner_volt: Current scanner voltage in V.
        target_laser_scanner_volt: Target scanner voltage in V.
        volt_power_520: Optional 520 nm laser amplitude to apply during scan
            steps.
        volt_scan_per_sec: Requested scan speed in V/s.
        scan_steps_per_volt: Number of discrete scan steps per volt.

    Returns:
        None.
    """
    # # Calculate the voltage difference to be scanned
    # voltage_span = abs(curr_laser_scanner_volt - target_laser_scanner_volt)

    # # Convert scan speed and resolution into a duration per step
    # time_per_step = (1 / volt_scan_per_sec) / scan_steps_per_volt * u.s

    # # Determine the total number of scan steps; use at least 2 points for linspace
    # nr_steps = max(2, int(voltage_span * scan_steps_per_volt))

    # # Generate the voltage trajectory from current value to target value
    # array_volts_scan_laser_to_target = np.linspace(
    #     curr_laser_scanner_volt,
    #     target_laser_scanner_volt,
    #     nr_steps,
    # )

    # # QUA variable holding the instantaneous scanner voltage
    # vLS = declare(fixed)

    # # Iterate through the voltage trajectory and update the scanner output
    # with for_each_(vLS, array_volts_scan_laser_to_target):
    #     set_dc_offset("LaserScanner_red", "single", vLS)

    #     # Optionally apply 520 nm light during each scan step
    #     if volt_power_520 > 0:
    #         play("pulse" * amp(volt_power_520), "Laser_520", duration=time_per_step / 4)
    #     else:
    #         wait(time_per_step * u.ns)

    #     # Synchronize all involved elements before the next step
    #     align()

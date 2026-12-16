"""DD_minimal with sweepable pi-AOM power during the full MW sequence.

Power is in nW. Zero emits no DD laser pulse. Preparation/readout retain
their existing optical pulses. Tau is in ns and remains the fast sweep.
Only Laser_620_pi_AOM_gate opens; no PPG trigger is emitted.
"""
import importlib
from collections import OrderedDict
from pathlib import Path

import numpy as np
from qudi.logic.recording_storage import MeasurementStorage
import qudi.hardware.OPX.program_container as pc
import qudi.UserScripts.helpers.sequence_creation_helpers as sch
import qudi.UserScripts.helpers.snippets_awg_OPX as sna
from qm import qua

importlib.reload(sch)
importlib.reload(sna)
importlib.reload(pc)

DD_LASER_POWERS_NW = [0.,  100., 500., 1000., 2000., 4000., 10000.]
DD_PULSE_COUNTS = {"HahnEcho": 1, **{f"XY{n}": n for n in (2, 4, 8, 16, 32, 64)}}

nuclear = sch.create_nuclear(__file__)
meas_code = Path(__file__).read_text(encoding="utf-8")


def ret_ret_mcas(pdc):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "DD minimal", awg=self.queue.awg, ou=ou)
        tau_ns = current_iterator_df["tau"].unique()
        # The minimal experiment supports only tau as an OPX sweep axis.
        if any(key != "tau" for key in ou.fast_sweeps_qua):
            raise ValueError("DD_minimal supports only tau as a fast sweep; keep other parameters slow")
        tau_array_cycles = [int(value) // 4 for value in tau_ns]
        if min(tau_array_cycles) < 4:
            raise ValueError("Every tau must be at least 16 ns")
        if len(set(tau_array_cycles)) != len(tau_array_cycles):
            raise ValueError("Tau values must remain distinct after 4 ns quantization")
        sequence = current_iterator_df["sequence"].unique()[0]
        last_pulse = current_iterator_df["last_pulse"].unique()[0]
        init_state = current_iterator_df["init_state"].unique()[0]
        SSR_state = current_iterator_df["SSR_state"].unique()[0]
        powers = current_iterator_df["DD_laser_power_nw"].unique()
        if len(powers) != 1 or not np.isfinite(powers[0]) or powers[0] < 0:
            raise ValueError("DD power must be one finite nonnegative slow-sweep value")
        dd_power = float(powers[0])
        if sequence not in DD_PULSE_COUNTS:
            raise ValueError(f"Unsupported DD sequence: {sequence!r}")
        n_pi = DD_PULSE_COUNTS[sequence]
        electron = ou.setup_parameters.electron
        pi_cycles = ou.duration_ns_to_qua(electron.electron_pi_duration)
        half_cycles = ou.duration_ns_to_qua(electron.electron_pi_half_duration)
        settle_ns = ou.setup_parameters.general.pause_after_power

        with qua.program() as myprog:
            ou.init_program()
            tau_cycles = qua.declare(int)
            two_tau_cycles = qua.declare(int)
            dd_cycles = qua.declare(int)
            sna.setup_laser_powers(mcas)
            # Set the pi-AOM analog level without playing its combined AOM/PPG
            # operation. The independent digital alias below opens only the AOM.
            if dd_power > 0:
                ou.set_laser_power("Laser_620_pi", dd_power, pause_after=settle_ns)
            sna.set_IQ_freq(mcas)
            ou.pause(10_000)
            with qua.infinite_loop_():
                with qua.for_each_(tau_cycles, tau_array_cycles):
                    qua.assign(two_tau_cycles, tau_cycles << 1)
                    qua.assign(dd_cycles, two_tau_cycles * n_pi + n_pi * pi_cycles + 2 * half_cycles)
                    sna.crc(mcas, set_laser_power=False)
                    sna.electron_init(mcas, init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(200)
                    qua.align()
                    ### DD sequence ###
                    qua.align()
                    ou.pause(1000)
                    # Parallel element timelines start together; zero power must
                    # omit play entirely so even the digital marker stays off.
                    if dd_power > 0:
                        qua.play("active", "Laser_620_pi_AOM_gate", duration=dd_cycles)
                    with qua.strict_timing_():
                        sna.electron_gate(mcas, "pi/2", axis="x", align_elements=False)
                        qua.wait(tau_cycles, "MW")
                        sna.dd(mcas, sequence=sequence, interpulse_cycles=two_tau_cycles)
                        qua.wait(tau_cycles, "MW")
                        sna.electron_gate(mcas, "pi/2", axis=last_pulse, align_elements=False)
                    
                    qua.align()
                    ou.pause(200)
                    sna.ssr(mcas, state=SSR_state, set_laser_power=False)
                    sna.csr(mcas, set_laser_power=False)
                    ou.pause("cooldown_time")
                    qua.align()
        mcas.program = myprog
        return mcas
    return ret_mcas


def settings(pdc=None):
    pdc = {} if pdc is None else pdc
    ana_seq = [["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1], ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1], ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]
    sch.settings(nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc),
                 analyze_sequence=ana_seq, pdc=pdc, meas_code=meas_code)
    
    #tau_array = np.arange(100, 2500 + 4, 4, dtype=int)
    # k_values = np.array([3, 7, 11])
    # fitted_spacing_ns = 350.165
    # pi_duration_ns = 184

    # # Resonance centers, rounded to the OPX 4 ns grid.
    # tau_centers = (
    #     4 * np.rint(
    #         ((2 * k_values + 1) * fitted_spacing_ns - pi_duration_ns) / 8
    #     )
    # ).astype(int)

    # # ±100 ns around each center, inclusive, in 4 ns steps.
    # tau_array = np.unique(
    #     (tau_centers[:, None] + np.arange(-100, 101, 4)).ravel()
    # )
    tau_array = np.unique(np.rint(np.logspace(2, 6, num=50)).astype(int))
    repetitions = 100
    nuclear.parameters = OrderedDict([
        ("sweeps", range(25)),
        ("click_channel", [2]),
        ("init_state", ["e1"]),
        ("SSR_state", ["e1"]),
        ("tau", tau_array),
        ("sequence", (["HahnEcho"], "slow")),
        ("DD_laser_power_nw", (DD_LASER_POWERS_NW, "slow")),
        ("last_pulse", (["x", "-x"], "slow")),
        ("cooldown_time", [5_000_000]),
    ])
    nuclear.number_of_simultaneous_measurements = len(tau_array)
    nuclear.queue.gated_counter.set_n_values(
        mcas=None, sm=1, n_values=len(tau_array) * repetitions * len(ana_seq))


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

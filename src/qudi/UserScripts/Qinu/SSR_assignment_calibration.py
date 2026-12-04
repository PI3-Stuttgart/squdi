"""Calibrate single-pulse binary SSR versus probe power and duration.

Each repetition has one prepared trial and three saved gates.
Edit duration/state lists in settings(); classify all raw results offline.
"""
import importlib
import os
from collections import OrderedDict

import numpy as np
import qudi.hardware.OPX.program_container as pc
import qudi.UserScripts.helpers.sequence_creation_helpers as sch
import qudi.UserScripts.helpers.shared as ush

# import qudi.UserScripts.helpers.snippets_awg as sna
import qudi.UserScripts.helpers.snippets_awg_OPX as sna
from qm import qua
from qm.qua import for_, infinite_loop_
from qualang_tools.loops import from_array
from qualang_tools.units import unit
from qudi.hardware.OPX import OPX_utils
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.logic.qudip_enhanced import *
from qudi.UserScripts.helpers import shared

importlib.reload(sch)
importlib.reload(shared)
importlib.reload(ush)
importlib.reload(sna)
importlib.reload(pc)
importlib.reload(OPX_utils)

### Setup the sequence and the measurement ###
u = unit(coerce_to_integer=True)
seq_name = os.path.basename(__file__).split(".")[0]
nuclear: NuclearOPs = sch.create_nuclear(__file__)
with open(os.path.abspath(__file__).split(".")[0] + ".py", "r", encoding="utf-8") as f:
    meas_code = f.read()


def ret_ret_mcas(pdc):
    # Freeze check/pump powers once, before compilation helpers mutate snapshots.
    fixed = nuclear.setup_parameters
    check_powers = {"e1": float(fixed.ssr.laser_power_A1),
                    "e2": float(fixed.ssr.laser_power_B2)}
    pump_powers = {"e1": float(fixed.electron_init.laser_power_B2),
                   "e2": float(fixed.electron_init.laser_power_A1)}

    def ret_mcas(self, current_iterator_df, sequence_name=None):
        """This function creates the sequence for the current itterator and returns the mcas object with the sequence programmed in it."""
        sequence_name = "init sweep" if sequence_name is None else sequence_name
        ou: NuclearOpsOPXUtils = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name, awg=self.queue.awg, ou=ou)

        qua_array_1 = ou.get_fast_sweep_qua_array(0)
        qua_array_2 = ou.get_fast_sweep_qua_array(1)

        states = {}
        for key in ("Init_state", "SSR_state"):
            values = current_iterator_df[key].unique()
            if len(values) != 1 or values[0] not in ("e1", "e2"):
                raise ValueError(f"{key} must contain one slow state: 'e1' or 'e2'")
            states[key] = values[0]
        Init_state = states["Init_state"]
        SSR_state = states["SSR_state"]

        durations = {}
        for key in ("init_check_duration_ns", "ssr_duration_ns"):
            values = current_iterator_df[key].unique()
            if len(values) != 1:
                raise ValueError(f"{key} must contain one slow duration")
            value = float(values[0])
            if not np.isfinite(value) or value < 16 or value % 4:
                raise ValueError(f"{key} must be at least 16 ns on the OPX 4 ns grid")
            durations[key] = int(value)

        values = current_iterator_df["ssr_power_nw"].unique()
        if len(values) != 1 or not np.isfinite(float(values[0])) or float(values[0]) <= 0:
            raise ValueError("ssr_power_nw must contain one positive finite slow power")
        probe_power = float(values[0])
        check_power = check_powers["e1" if Init_state == "e2" else "e2"]
        pump_power = pump_powers[Init_state]

        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            with infinite_loop_():

                ou.pause(10_000)
                with for_(*from_array(ou.i_1, qua_array_1)):
                    with for_(*from_array(ou.i_2, qua_array_2)):
                        # Explicitly restore each stage's fixed power on every repetition.
                        # Only the final SSR probe power is swept.
                        sna.crc(mcas, set_laser_power=True)
                        sna.electron_init(mcas, Init_state, laser_power_pump=pump_power,
                                          set_laser_power=True)
                        sna.ssr(mcas, "e1" if Init_state == "e2" else "e2",
                                duration=durations["init_check_duration_ns"],
                                laser_power_probe=check_power, set_laser_power=True)
                        ou.pause(300)
                        sna.ssr(mcas, SSR_state, duration=durations["ssr_duration_ns"],
                                laser_power_probe=probe_power, set_laser_power=True)
                        sna.csr(mcas, set_laser_power=True)

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc=None):
    pdc = {} if pdc is None else pdc
    # Live display is diagnostic; use all three raw counts for binary fidelity offline.
    ana_seq = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
    sch.settings(
        nuclear=nuclear,
        ret_mcas=ret_ret_mcas(pdc),
        analyze_sequence=ana_seq,
        pdc=pdc,
        meas_code=meas_code,
    )

    # Edit these lists; all powers are calibrated nW, all durations are ns.
    # Includes the previous 25 nW / 300 us setting as a reference.
    nr_repeating_intergration = 5000
    readout_times_ns = np.array([50_000, 100_000, 200_000, 300_000])
    readout_powers_nw = np.array([6, 10, 20, 40])
    init_check_times_ns = np.array([300_000])
    readout_states = ["e1", "e2"]  # add "e2" to calibrate the other addressed transition
    prepared_states = ["e1", "e2"]
    sweeps = range(10)
    nuclear.parameters = OrderedDict([
        ("sweeps", sweeps),
        ("click_channel", [2]),
        ("init_check_duration_ns", (init_check_times_ns, "slow")),
        ("SSR_state", (readout_states, "slow")),
        ("ssr_power_nw", (readout_powers_nw, "slow")),
        ("ssr_duration_ns", (readout_times_ns, "slow")),
        # Last slow axis varies fastest: acquire both preparations at every setting.
        ("Init_state", (prepared_states, "slow")),
    ])
    nuclear.save_trace_efficient = True
    nuclear.file_notes = (
        "Single-pulse binary SSR power-duration calibration. "
        "THREE raw counts per trial: opposite-state initialization check, SSR, final CSR. "
        "SSR power in calibrated nW; durations in ns. Both prepared inputs at every setting. "
        "Preparation, initialization-check and CSR powers are fixed, explicitly restored per stage. "
        "The initialization check can disturb the spin; preparation is assumed perfect offline. "
        "Analyze with SSR_power_duration_calibration.ipynb; default binary bright >= 1 photon. "
        "No SSR-brightness postselection; live result is not the balanced assignment fidelity."
    )
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(
        mcas=None,
        sm=1,
        # Three raw counts per prepared trial.
        n_values=(nuclear.number_of_simultaneous_measurements
                  * nr_repeating_intergration * sum(step[3] for step in ana_seq)),
    )


def run_fun(abort, **kwargs):
    print(1, "Nuclear started!!!")
    nuclear.queue = kwargs["queue"]
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1 * 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()
    print("run_fun started")
    nuclear.run(abort)

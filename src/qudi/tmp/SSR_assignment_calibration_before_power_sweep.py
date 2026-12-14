"""Calibrate independent single SSR and consecutive opposite-transition SSR.

Each repetition has TWO separately initialized trials and seven saved gates.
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
        SSR_state_2 = "e2" if SSR_state == "e1" else "e1"

        durations = {}
        for key in ("init_check_duration_ns", "first_ssr_duration_ns", "second_ssr_duration_ns"):
            values = current_iterator_df[key].unique()
            if len(values) != 1:
                raise ValueError(f"{key} must contain one slow duration")
            value = float(values[0])
            if not np.isfinite(value) or value < 16 or value % 4:
                raise ValueError(f"{key} must be at least 16 ns on the OPX 4 ns grid")
            durations[key] = int(value)

        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            with infinite_loop_():

                ou.pause(10_000)
                with for_(*from_array(ou.i_1, qua_array_1)):
                    with for_(*from_array(ou.i_2, qua_array_2)):
                        sna.crc(mcas, set_laser_power=False)

                        # Independent single-probe trial; raw gates 0,1,2.
                        sna.electron_init(mcas, Init_state, set_laser_power=False)
                        sna.ssr(mcas, "e1" if Init_state == "e2" else "e2",
                                duration=durations["init_check_duration_ns"], set_laser_power=False)
                        ou.pause(300)
                        sna.ssr(mcas, SSR_state, duration=durations["first_ssr_duration_ns"],
                                set_laser_power=False)
                        sna.csr(mcas, set_laser_power=False)

                        # Re-check charge and REINITIALIZE before the paired trial.
                        # Raw gates 3,4,5,6. No reset/MW between the two probes.
                        sna.crc(mcas, set_laser_power=False)
                        ### Init in e1 or e2 ###
                        sna.electron_init(mcas, Init_state, set_laser_power=False)
                        sna.ssr(mcas, "e1" if Init_state == "e2" else "e2",
                                duration=durations["init_check_duration_ns"], set_laser_power=False)
                        ou.pause(300)
                        sna.ssr(mcas, SSR_state, duration=durations["first_ssr_duration_ns"],
                                set_laser_power=False)
                        ou.pause(300)
                        sna.ssr(mcas, SSR_state_2, duration=durations["second_ssr_duration_ns"],
                                set_laser_power=False)


                        sna.csr(mcas, set_laser_power=False)

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc=None):
    pdc = {} if pdc is None else pdc
    # Live display is only a diagnostic. All seven gates are retained for offline analysis.
    ana_seq = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
    sch.settings(
        nuclear=nuclear,
        ret_mcas=ret_ret_mcas(pdc),
        analyze_sequence=ana_seq,
        pdc=pdc,
        meas_code=meas_code,
    )

    # nuclear.x_axis_title = "Freq [MHz]"

    # Edit these lists to enable sweeps; a one-value list fixes a parameter.
    # Both preparations for each fixed probe order. Add e2 to compare reverse order.
    nr_repeating_intergration: int = 1000
    first_readout_times_ns = np.array([300_000])
    init_check_times_ns = np.array([300_000])
    second_readout_times_ns = np.array([300_000])
    first_readout_states = ["e1"]
    prepared_states = ["e1", "e2"]
    sweeps = range(10)
    # Optional field scans can be enabled in nuclear.parameters below.
    # B_phi_values = np.linspace(80, 95, 10)
    # B_theta_values = np.linspace(120, 135, 10)
    # B_amp_values = [132]

    nuclear.parameters = OrderedDict(
        (
            ("sweeps", sweeps),
            # ("B_phi", (B_phi_values, "slow")),
            # ("B_theta", (B_theta_values, "slow")),
            # ("B_amp", (B_amp_values, "slow")),
            ("click_channel", [2]),
            ("init_check_duration_ns", (init_check_times_ns, "slow")),
            ("first_ssr_duration_ns", (first_readout_times_ns, "slow")),
            ("second_ssr_duration_ns", (second_readout_times_ns, "slow")),
            ("SSR_state", (first_readout_states, "slow")),
            # Last slow axis varies fastest: acquire e1/e2 preparations together.
            ("Init_state", (prepared_states, "slow")),
        )
    )
    nuclear.save_trace_efficient = True
    nuclear.file_notes = (
        "Independent single and opposite-state paired SSR trials, reinitialized separately. "
        "Seven raw counts per repetition: single init-check, single SSR, single CSR, "
        "pair init-check, pair first SSR, pair opposite SSR, pair CSR. "
        "The preparation check probes the opposite transition and can itself disturb the spin. "
        "No postselection on SSR brightness in offline calibration. "
        "All durations in ns; full integrated counts. First probe sets the state order for both trials. "
        "Default readout durations 300 us. Sweep lists are saved in meas_code.py. "
        "Use SSR_assignment_calibration.ipynb; live result is not an assignment fidelity."
    )
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(
        mcas=None,
        sm=1,
        # Seven raw counts per repetition (two separately prepared trials).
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

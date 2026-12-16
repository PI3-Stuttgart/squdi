"""Single XY8 block, following Hahn_echo_SnV_new.py.

Sweep the end gap tau in ns. Seven interior gaps are 2*tau, so total
free-evolution time is 16*tau, excluding the microwave pulse durations.
Preparation, readout, analysis, and acquisition follow the Hahn echo script.
"""

import importlib
import os
from collections import OrderedDict

import numpy as np
from qudi.logic.recording_storage import MeasurementStorage
import qudi.hardware.OPX.program_container as pc
import qudi.UserScripts.helpers.sequence_creation_helpers as sch
import qudi.UserScripts.helpers.shared as ush

# import qudi.UserScripts.helpers.snippets_awg as sna
import qudi.UserScripts.helpers.snippets_awg_OPX as sna
from qm import qua
from qm.qua import for_each_, infinite_loop_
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

        # tau = current_iterator_df["tau"].unique()[0]  # ns
        # MW_freq = current_iterator_df["MW_f"].unique()[0]
        # MW_amp = current_iterator_df["MW_amp"].unique()[0]
        last_pulse = current_iterator_df["last_pulse"].unique()[0]
        init_state = current_iterator_df["init_state"].unique()[0]
        # do_pi_half = current_iterator_df["do_pi_half"].unique()[0]
        SSR_state = current_iterator_df["SSR_state"].unique()[0]
        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)

            sna.set_IQ_freq(mcas)
            ou.pause(10_000)
            with infinite_loop_(), for_each_(ou.i_1, qua_array_1):
                with for_each_(ou.i_2, qua_array_2):
                    ### prepare qubit in charche state and e1 ###
                    sna.crc(mcas, set_laser_power=False)
                    sna.electron_init(mcas, init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(1000)
                    #### XY8 ###
                    qua.align()
                    with qua.strict_timing_():
                        sna.electron_gate(mcas, "pi/2", align_elements=False)
                        ou.pause("tau", align_before=False, elements="MW")
                        # XY8: X Y X Y Y X Y X, with 2*tau between pi pulses.
                        for pulse_index, axis in enumerate(("x", "y", "x", "y", "y", "x", "y", "x")):
                            if pulse_index > 0:
                                ou.pause("tau", align_before=False, elements="MW")
                                ou.pause("tau", align_before=False, elements="MW")
                            sna.electron_gate(mcas, "pi", axis=axis, align_elements=False)
                        ou.pause("tau", align_before=False, elements="MW")
                        sna.electron_gate(mcas, "pi/2", axis=last_pulse, align_elements=False)
                    #pause() aligns all elements before the readout delay.
                    ou.pause(1000)
                    ###
                    sna.ssr(mcas, state=SSR_state, set_laser_power=False)
                    sna.csr(mcas, set_laser_power=False)
                    ou.pause("cooldown_time")
                    qua.align()

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc={}):
    # ana_seq = [["init", "<", 1, 1, 0, 1], ["result", ">", 0, 1, 0, 1], ["init", ">", 3, 1, 0, 1]]
    ana_seq = [["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1], ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1], ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]
    # ana_seq = [["result", ">", 1, 1, 0, 1]]
    # [["init", "<", 1, 1, 0, 1], ["result", ">", 3, 1, 0, 1], ["init", ">", 20, 1, 0, 1]]
    # what does each entry do?
    # ana_seq[0]: ? 'result' or 'init', init - for postselection
    # ana_seq[1]: ? > or <
    # ana_seq[2]: "threshold"
    # ana_seq[3]: "nlp_per_point", number of laser pulses per point. N of repetitions.
    # ana_seq[4]: set to 100 --> no counts measured; set to 7 --> counts can be measured; --> delta - exclusion zone. n > threshold +delta, or n< threhold - delta.
    # ana_seq[5]: "number of results" --> ssr = cnot1 + laser1 + cnot2 + laser2, -> n=2, etc.. laser2-laser1,  histograms are centered around 0,

    sch.settings(
        nuclear=nuclear,
        ret_mcas=ret_ret_mcas(pdc),
        analyze_sequence=ana_seq,
        pdc=pdc,
        meas_code=meas_code,
    )

    # nuclear.x_axis_title = "Freq [MHz]"

    # MW_pulse_duration_array = np.arange(start=16, stop=20_200, step=200)
    tau_array = np.unique(4 * np.rint(np.logspace(2, 6, num=15) / 4).astype(int))
    nr_repeating_intergration: int = 1000
    # pi_pulse_laser_power = np.linspace(27, 400, 40) ** 2  # nW
    nuclear.parameters = OrderedDict(
        (
            # ("B_phi", [100]),
            # ("B_theta", [50]),
            # ("B_amp", [140]),
            ("sweeps", range(10)),
            ("click_channel", [2]),
            ("init_state", ["e1", "e2"]),
            ("SSR_state", ["e1"]),
            ("last_pulse", ["x", "-x"]),
            # ("do_pi_half", [False, True]),
            ("tau", tau_array),
            # ("last_phase", [-0.25, 0.25]),
            # ("MW_pulse_len", MW_pulse_duration_array),
            # ("MW_f", [202 * u.MHz]),
            ("cooldown_time", [500]),
        )
    )
    nuclear.number_of_simultaneous_measurements = len(tau_array)
    nuclear.queue.gated_counter.set_n_values(
        mcas=None,
        sm=1,
        n_values=(
            nuclear.number_of_simultaneous_measurements * nr_repeating_intergration * len(ana_seq)
            # * sum(step[3] for step in ana_seq)
            # * nr_repeating_intergration
        ),
    )


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1 * 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

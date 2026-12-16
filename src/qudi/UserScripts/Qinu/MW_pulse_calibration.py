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

        # MW_freq = current_iterator_df["MW_f"].unique()[0]
        # gate = current_iterator_df["gate"].unique()[0]
        # axis = current_iterator_df["axis"].unique()[0]
        # rabi_period = current_iterator_df["Rabi_period"].unique()[0]
        init_state = current_iterator_df["init_state"].unique()[0]
        SSR_state = current_iterator_df["SSR_state"].unique()[0]
        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            # MW_amp, MW_amp_qua = ou._get_value_from_key("MW_amp")
            # if MW_amp_qua is not None:
            #     MW_amp = MW_amp_qua

            sna.set_IQ_freq(mcas)
            ou.pause(10_000)
            with infinite_loop_():
                with for_each_(ou.i_1, qua_array_1):
                    with for_each_(ou.i_2, qua_array_2):
                        ### prepare qubit in charche state and e1 ###
                        sna.crc(mcas, set_laser_power=False)
                        sna.electron_init(mcas, init_state, set_laser_power=False)
                        sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                        ou.pause(1000)
                        #### pulse ###
                        qua.align()
                        #sna.electron_gate(mcas, gate=gate, axis=axis)
                        sna.electron_gate(mcas, "pi/2", align_elements=False)
                        ou.pause(500)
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

    # MW_amps = np.linspace(5, 60, 20)
    nr_repeating_intergration: int = 10_000
    # pi_pulse_laser_power = np.linspace(27, 400, 40) ** 2  # nW
    # Keep each slow-parameter combination fixed during the MW amplitude sweep.
    nuclear.parameters = OrderedDict(
        (
            ("sweeps", (range(10), "slow")),
            ("click_channel", ([2], "slow")),
            #("Rabi_period", ([420, 436, 452, 468, 484, 500], "fast")),
            ("init_state", (["e1", "e2"], "slow")),
            ("SSR_state", (["e1"], "slow")),
            ("gate", (["pi/2"], "slow")),
            ("axis", (["x"], "slow")),
            #("MW_amp", ([80], "fast")),
            # ("MW_f", ([202 * u.MHz], "slow")),
            ("cooldown_time", ([5_000], "slow")),
        )
    )
    nuclear.number_of_simultaneous_measurements = 1 #len(nuclear.parameters["MW_amp"])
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

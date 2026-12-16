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
from qm.qua import for_, infinite_loop_
from qualang_tools.loops import from_array
from qualang_tools.units import unit
from qudi.hardware.OPX import OPX_utils
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.logic.transition_tracker_settings import OPTICAL_REFERENCE_LEAD_NS, optical_aom_gates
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
        init_state = current_iterator_df["init_state"].unique()[0]
        aom_gates = optical_aom_gates(ou.setup_parameters.optical_pi_pulse)
        # SSR_state = current_iterator_df["SSR_state"].unique()[0]
        with qua.program() as myprog:
            i = qua.declare(int)
            qua.assign(i, 5)
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.set_laser_power("Laser_620_pi", "Laser_620_pi_power")

            ou.pause(10_000)
            with infinite_loop_():
                with for_(*from_array(ou.i_1, qua_array_1)):
                    with for_(*from_array(ou.i_2, qua_array_2)):
                        with qua.if_(i >= 5):
                            sna.crc(mcas, set_laser_power=False)
                            ### Init in e1 or e2 ###
                            qua.assign(i, 0)
                            ou.pause(200)

                        sna.electron_init(mcas=mcas, state=init_state, set_laser_power=False)
                        sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                        ou.pause(100)
                        if len(aom_gates) == 2:
                            qua.align()
                            lead_ns = OPTICAL_REFERENCE_LEAD_NS
                            gate_start_ns = lead_ns + min(0, aom_gates[0][0])
                            qua.wait(gate_start_ns // 4, 'Gate_Trigger')
                            ou.gate_trigger()
                            ou.play_optical_pi_triggers(aom_gates, lead_ns)
                            pulse_end_ns = max(16, *(start + length for start, length in aom_gates))
                            qua.wait((lead_ns + pulse_end_ns + 50) // 4, 'Memory_Trigger')
                            ou.memory_trigger()
                        else:
                            sna.optical_pi_pulse(mcas, couting_duration=50, set_laser_power=False)
                        qua.assign(i, i + 1)
                        qua.align()
                        sna.csr(mcas, set_laser_power=False)
        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc={}):
    # ana_seq = [["init", "<", 1, 1, 0, 1], ["result", ">", 0, 1, 0, 1], ["init", ">", 20, 1, 0, 1]]
    ana_seq = [["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
                               ["result", ">", 0, 1, 0, 1], 
                               ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]

    # ana_seq = [["result", ">", 0, 1, 0, 1]]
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

    nr_repeating_intergration: int = 30_000

    # B_amp = np.arange(200, 300, 5)  # mT
    pi_pulse_laser_power = np.linspace(10, 158, 50) ** 2  # nW
    # pi_pulse_laser_power = np.linspace(1000, 200_000, 30)  # nW
    nuclear.parameters = OrderedDict(
        (
            # ("B_phi", [0]),
            # ("B_theta", [0]),
            # ("B_amp", B_amp),
            ("sweeps", range(100)),
            ("click_channel", [2]),
            ("init_state", (["e1"], "slow")),
            # ("SSR_state", ["e1", "e2"]),
            ("Laser_620_pi_power", (pi_pulse_laser_power, "slow")),
            # ("wait_between_SSR", [100]),  # ns
        )
    )
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(
        mcas=None,
        sm=1,
        n_values=nuclear.number_of_simultaneous_measurements
        * nr_repeating_intergration
        * len(ana_seq),
    )



MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1 * 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

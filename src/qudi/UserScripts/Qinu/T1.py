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
        SSR_state = current_iterator_df["SSR_state"].unique()[0]
        # These are slow parameters: each compiled program has one DD setting.
        dd_values = current_iterator_df["DD_Seq"].unique()
        tau_values = current_iterator_df["DD_tau"].unique()
        if len(dd_values) != 1 or len(tau_values) != 1:
            raise ValueError("DD_Seq and DD_tau must be slow parameters")
        do_dd = bool(dd_values[0])
        dd_tau_ns = int(tau_values[0])
        if do_dd and (dd_tau_ns < 16 or dd_tau_ns % 4):
            raise ValueError("DD_tau must be at least 16 ns and a multiple of 4 ns")

        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            if do_dd:
                sna.set_IQ_freq(mcas)
            with infinite_loop_():
                with for_(*from_array(ou.i_1, qua_array_1)):
                    with for_(*from_array(ou.i_2, qua_array_2)):
                        sna.crc(mcas)
                        sna.electron_init(mcas, init_state)
                        sna.ssr(mcas, "e2" if init_state == "e1" else "e1")

                        if do_dd:
                            # Population-preserving XY16 preparation: no pi/2
                            # pulses. The helper owns the 15 interior full gaps;
                            # the caller supplies the two endpoint half-gaps.
                            qua.align()
                            with qua.strict_timing_():
                                ou.pause(dd_tau_ns, align_before=False, elements="MW")
                                sna.dd(mcas, sequence="XY16", tau=dd_tau_ns)
                                ou.pause(dd_tau_ns, align_before=False, elements="MW")

                        # pause aligns all elements; T1 starts after XY16 ends.
                        ou.pause("readout_delay")
                        sna.ssr(mcas, SSR_state)
                        # Charge state readout
                        sna.csr(mcas)
                        ou.pause(2_000_000)  # cooldown time

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc={}):
    ana_seq = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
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

    nuclear.x_axis_title = "Readout delay [ns]"

    nr_repeating_intergration: int = 500

    # 50 log-spaced delays, from 1 us to 2 s, in ns on the OPX 4 ns grid.
    readout_delay = np.unique(
        (4 * np.rint(np.geomspace(1_000, 100_000_000, num=25) / 4)).astype(np.int64)
    )
    #B_Phi = np.linspace(88, 92, 5)
    #B_Theta = np.linspace(125, 130, 5)
    nuclear.parameters = OrderedDict(
        (
            ("sweeps", range(5)),
            ("DD_Seq", ([False, True], "slow")),  # [False] for plain T1 only
            ("DD_tau", ([1_000], "slow")),  # XY16 half-gap [ns]; free duration = 32*tau
            # ("B_phi", B_Phi),
            # ("B_theta", B_Theta),
            # ("B_amp", [134]),
            ("readout_delay", readout_delay),
            ("click_channel", [2]),  # nW
            ("init_state", ["e1", "e2"]),
            ("SSR_state", ["e1"]),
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

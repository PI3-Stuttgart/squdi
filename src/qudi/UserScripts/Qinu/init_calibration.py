import importlib
import os
from collections import OrderedDict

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
        init_state = current_iterator_df["second_init_state"].unique()[0]
        SSR_state = current_iterator_df["SSR_state"].unique()[0]
        init_power_nw = float(current_iterator_df["second_init_power_nw"].unique()[0])
        # Initialization pumps the transition opposite to the target spin state.
        init_laser = "Laser_620" if init_state == "e1" else "Laser_620_det"
        general = ou.setup_parameters.general
        readout_power_nw = general.laser_power_B2 if init_state == "e1" else general.laser_power_A1

        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            with infinite_loop_():
                # ou.set_laser_power("Laser_620_pi", "Laser_620_pi_power")

                with for_each_(ou.i_1, qua_array_1), for_each_(ou.i_2, qua_array_2):
                    sna.crc(mcas, set_laser_power=False)

                    sna.electron_init(
                        mcas,
                        "e1" if init_state == "e2" else "e2",
                        duration="first_init_duration", set_laser_power=False,
                    )
                    sna.ssr(mcas, state=init_state, set_laser_power=False)
                    sna.electron_init(mcas, init_state, duration="second_init_duration",
                                      laser_power_pump=init_power_nw, set_laser_power=True)
                    # Restore the shared channel power before SSR/CSR and the next trial.
                    ou.set_laser_power(init_laser, readout_power_nw,
                                       pause_after=general.pause_after_power)

                    sna.ssr(mcas, SSR_state, set_laser_power=False)

                    # Charge state readout
                    sna.csr(mcas, set_laser_power=False)

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc={}):
    ana_seq = [["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1], ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1], ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]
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

    nr_repeating_intergration: int = 10_000

    e2_init_duration = np.linspace(1, 200, 20) * 1e3  # ns
    init_power_nw = [ 20.0, 50.0, 100.0]  # nW; second initialization only
    nuclear.parameters = OrderedDict(
        (
            ("sweeps", range(20)),
            ("first_init_duration", [3e6]),
            ("second_init_duration", e2_init_duration),
            ("second_init_power_nw", (init_power_nw, "slow")),
            ("click_channel", [2]),
            ("second_init_state", (["e2"], "slow")),
            ("SSR_state", (["e2"], "slow")),
        )
    )
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(
        mcas=None,
        sm=1,
        n_values=nuclear.number_of_simultaneous_measurements * nr_repeating_intergration,
    )


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1 * 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

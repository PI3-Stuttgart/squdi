import importlib
import os
from collections import OrderedDict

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

        init_state = current_iterator_df["init_state"].unique()[0]
        SSR_state = current_iterator_df["SSR_state"].unique()[0]

        # Fixed Python values, converted once to OPX clock cycles (4 ns).
        aom_gate_duration = ou.duration_ns_to_qua(
            ou.setup_parameters.optical_pi_pulse.pulse_duration)
        trigger = ou.duration_ns_to_qua(ou.setup_parameters.general.tt_trigger_length)
        gap = ou.duration_ns_to_qua(16)
        collection_window = ou.duration_ns_to_qua(16)
        decay_window = ou.duration_ns_to_qua(50)
        # The stop marker follows the PPG trigger pulse + collection window.
        collection_delay = max(aom_gate_duration + collection_window, trigger)
        correlation_elements = ("MW", "Laser_620_pi", "Gate_Trigger", "Memory_Trigger",
                                "TT_attodry_trigger")
        if (min(ou.setup_parameters.electron.electron_pi_half_duration, ou.setup_parameters.electron.electron_pi_duration) <= 16
                or min(aom_gate_duration, trigger) < 4):
            raise ValueError("Correlation pulses must meet the OPX minimum duration; pi/2 must exceed 16 ns")

        with qua.program() as myprog:
            i = qua.declare(int)
            qua.assign(i, 50)
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.set_laser_power("Laser_620_pi", "Laser_620_pi_power")

            sna.set_IQ_freq(mcas)
            ou.pause(10_000)
            with infinite_loop_(), for_each_(ou.i_1, qua_array_1):
                with for_each_(ou.i_2, qua_array_2):
                    ### prepare qubit in charche state and e1 ###
                    with qua.if_(i >= 50):
                        sna.crc(mcas, set_laser_power=False)
                        qua.assign(i, 0)

                    sna.electron_init(mcas, init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(200)
                    #### Spin photon correlation ###
                    qua.align()
                    # Only these elements participate in strict timing.
                    # Fixed pulse lengths let the compiler resolve these aligns.
                    with qua.strict_timing_():
                        # Start the TimeTagger histogram before the MW pi/2 pulse.
                        ou.hist_trigger()
                        # MW pi/2, followed by a 100 ns gap.
                        sna.electron_gate(mcas, "pi/2", align_elements=False)
                        qua.align(*correlation_elements)
                        qua.wait(gap, *correlation_elements)

                        # Early photon: start counting and trigger the PPG together.
                        ou.gate_trigger()
                        ou.laser_pulse("Laser_620_pi", duration_ns=4 * aom_gate_duration)
                        qua.wait(aom_gate_duration + collection_window, "Memory_Trigger")
                        ou.memory_trigger()
                        qua.align(*correlation_elements)
                        qua.wait(gap + decay_window, *correlation_elements)

                        # MW pi, followed by a 100 ns gap.
                        sna.electron_gate(mcas, "pi", axis= "y", align_elements=False)
                        qua.align(*correlation_elements)
                        qua.wait(gap, *correlation_elements)

                        # Late photon: the same counting window as for early.
                        ou.gate_trigger()
                        ou.laser_pulse("Laser_620_pi", duration_ns=4 * aom_gate_duration)
                        qua.wait(collection_delay, "Memory_Trigger")
                        ou.memory_trigger()
                        qua.align(*correlation_elements)
                        qua.wait(gap + decay_window, *correlation_elements)
                    qua.align()
                    ###
                    sna.ssr(mcas, state=SSR_state, set_laser_power=False)
                    sna.csr(mcas, set_laser_power=False)
                    ou.pause("cooldown_time")
                    qua.align()
                    qua.assign(i, i + 1)

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc={}):
    # ana_seq = [["init", "<", 1, 1, 0, 1], ["result", ">", 0, 1, 0, 1], ["init", ">", 3, 1, 0, 1]]
    ana_seq = [
                ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
                ["init", ">", 0, 1, 0, 1, 3], 
                ["init", ">", 0, 1, 0, 1, 3],
                ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1], 
                ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]
    # ana_seq = [["init", "<", 1, 1, 0, 1], ["result", ">", 2, 1, 0, 1], ["init", ">", 25, 1, 0, 1]]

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
    # tau_array = np.unique(np.rint(np.logspace(2, 6, num=15)).astype(int))
    nr_repeating_intergration: int = 500_000
    # pi_pulse_laser_power = np.linspace(27, 400, 40) ** 2  # nW
    nuclear.parameters = OrderedDict(
        (
            # ("B_phi", [100]),
            # ("B_theta", [50]),
            # ("B_amp", [140]),
            ("sweeps", range(200)),
            ("click_channel", [2]),
            # States select Python-built pulse sequences, rather than numeric QUA sweeps.
            ("init_state", (["e2"], "slow")),
            ("SSR_state", (["e2"], "slow")),
            # Freeze the tracker's calibrated optical power for this run and save it with each scan row.
            ("Laser_620_pi_power", ([nuclear.setup_parameters.optical_pi_pulse.laser_power], "slow")),
            # ("last_pulse", ["x", "-x"]),
            # ("do_pi_half", [False, True]),
            # ("tau", tau_array),
            # ("last_phase", [-0.25, 0.25]),
            # ("MW_pulse_len", MW_pulse_duration_array),
            # ("MW_f", [202 * u.MHz]),
            ("cooldown_time", [50_000]),
        )
    )
    nuclear.number_of_simultaneous_measurements = 1# len(tau_array)
    nuclear.queue.gated_counter.set_n_values(
        mcas=None,
        sm=1,
        n_values=(
            nuclear.number_of_simultaneous_measurements * nr_repeating_intergration * len(ana_seq)
            # * sum(step[3] for step in ana_seq)
            # * nr_repeating_intergration
        ),
    )
    nuclear.use_hist = True
    nuclear.save_hist_timetags = True  # All histogram-channel timestamps + shot counts; apply SSR/CSR/time cuts offline.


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

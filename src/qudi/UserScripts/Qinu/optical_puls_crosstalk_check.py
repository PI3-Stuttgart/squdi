"""Optical crosstalk check with separate histograms for each sweep/init state.

The histogram GUI supplies detector, binning, range and reference settings.
Select the reference wired to OPX Hist_Trigger (currently TT_attodry_trigger,
TT channel 8 in Qinu). The live histogram resets after warmup for each acquisition.
State-labelled NPZ, DAT and PNG exports are written to histogram_acquisitions/;
histogram_shots/ retains shot-linked timestamps and the original SSR/CSR counts.
"""
import importlib
import os
from collections import OrderedDict
from pathlib import Path
from types import MethodType
from uuid import uuid4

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
        # SSR_state = current_iterator_df["SSR_state"].unique()[0]

        aom_gate_duration = ou.duration_ns_to_qua(
        ou.setup_parameters.optical_pi_pulse.pulse_duration)

        collection_window = ou.duration_ns_to_qua(16)

        correlation_elements = ("Laser_620_pi", "Gate_Trigger", "Memory_Trigger")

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
                        with qua.if_(i >= 50):
                            sna.crc(mcas, set_laser_power=False)
                            qua.assign(i, 0)

                        sna.electron_init(mcas, init_state, set_laser_power=False)
                        sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                        ou.pause(100)
                        qua.align()
                        with qua.strict_timing_():
                            ou.hist_trigger()
                            qua.wait(50, *correlation_elements)
                            ou.gate_trigger()
                            ou.laser_pulse("Laser_620_pi", duration_ns=4 * aom_gate_duration)
                            qua.wait(aom_gate_duration + collection_window, "Memory_Trigger")
                            ou.memory_trigger()
                        qua.align()
                        sna.ssr(mcas, init_state, set_laser_power=False)
                        sna.csr(mcas)
                        qua.assign(i, i + 1)
        mcas.program = myprog
        return mcas

    return ret_mcas


def save_state_histogram(self):
    """Label each acquisition's histogram without modifying shared NuclearOps code."""
    if not getattr(self, "do_save", True):
        return
    state, = self.current_iterator_df["init_state"].unique()
    sweep, = self.current_iterator_df["sweeps"].unique()
    snapshot = self._histogram_logic.histogram_session("snapshot", self._histogram_owner_token)
    metadata = {**snapshot["metadata"],
                "scope": "one acquisition; histogram reset after RF warmup",
                "scan_rows": self.current_iterator_df.to_dict(orient="records"),
                "counted_shots": len(self.ana_trace.trace) // len(self.ana_trace.analyze_sequence)}
    self._histogram_acquisition_metadata = metadata
    prefix = Path(self.save_dir) / "histogram_acquisitions" / (
        f"sweep_{int(sweep):03d}_init_{state}_{uuid4().hex}")
    self._write_histogram_snapshot({**snapshot, "metadata": metadata}, str(prefix))


def settings(pdc={}):
    #ana_seq = [["init", "<", 1, 1, 0, 1], ["result", ">", 0, 1, 0, 1], ["init", ">", 5, 1, 0, 1]]
    # ana_seq = [["result", ">", 0, 1, 0, 1, 2], ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]

    # ana_seq = [["result", ">", 0, 1, 0, 1]]
    ana_seq = [
                ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
                ["result", ">", 0, 1, 0, 1, 3],
                ["init", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
                ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1]]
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

    nr_repeating_intergration: int = 500_000

    nuclear.parameters = OrderedDict(
        (
            # ("B_phi", [0]),
            # ("B_theta", [0]),
            # ("B_amp", B_amp),
            ("sweeps", range(50)),
            ("click_channel", [2]),
            ("init_state", (["e1", "e2"], "slow")),
            # ("SSR_state", ["e1", "e2"]),
            #("pulse_delay_ppg", [0]),  # ns
            ("Laser_620_pi_power", ([nuclear.setup_parameters.optical_pi_pulse.laser_power], "slow")),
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
    nuclear.use_hist = True
    nuclear.histogram_per_acquisition = True
    nuclear.save_hist_timetags = True
    nuclear.save_acquisition_histogram = MethodType(save_state_histogram, nuclear)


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

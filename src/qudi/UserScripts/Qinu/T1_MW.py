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
from qm.qua import declare, for_each_, infinite_loop_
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


def long_readout_pause(ou, duration_ns):
    """Schedule a slow T1 delay without overflowing a QUA integer.

    Keep ns in the saved scan, convert on the host, and emit waits of at
    most one second (250 million OPX cycles). No long ns value enters QUA.
    """
    if not np.isfinite(duration_ns) or duration_ns < 0 or int(duration_ns) != duration_ns:
        raise ValueError("readout_delay must be a finite nonnegative integer in ns")
    duration_ns = int(duration_ns)
    if duration_ns % 4 or (0 < duration_ns < 16):
        raise ValueError("readout_delay must be zero or >=16 ns on the 4 ns grid")
    chunk_ns = 1_000_000_000
    chunks, remainder = divmod(duration_ns, chunk_ns)
    # Avoid a final wait shorter than the OPX minimum of four cycles.
    if chunks and 0 < remainder < 16:
        chunks -= 1
        tail = [chunk_ns - 16, remainder + 16]
    else:
        tail = [remainder] if remainder else []
    qua.align()
    for _ in range(chunks):
        ou.pause(chunk_ns, align_before=False)
    for wait_ns in tail:
        ou.pause(wait_ns, align_before=False)


def ret_ret_mcas(pdc):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        """This function creates the sequence for the current itterator and returns the mcas object with the sequence programmed in it."""
        sequence_name = "init sweep" if sequence_name is None else sequence_name
        ou: NuclearOpsOPXUtils = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name, awg=self.queue.awg, ou=ou)

        qua_array_1 = ou.get_fast_sweep_qua_array(0)
        qua_array_2 = ou.get_fast_sweep_qua_array(1)
        init_state = current_iterator_df["init_state"].unique()[0]
        pi_bool = current_iterator_df["pi_bool"].unique()[0]
        MW_f = current_iterator_df["MW_f"].unique()[0]
        MW_amp = current_iterator_df["MW_amp"].unique()[0]
        MW_pi_len = current_iterator_df["MW_pi_len"].unique()[0]
        delays = current_iterator_df["readout_delay"].unique()
        if len(delays) != 1 or "readout_delay" in ou.fast_sweeps_qua:
            raise ValueError("readout_delay must be a slow parameter for long T1 waits")
        readout_delay_ns = delays[0]

        #
        # qua.update_frequency("NV", new_frequency=ou.setup_parameters.electron.IQ_freq)
        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            with infinite_loop_():
                qua.update_frequency("MW", MW_f)
                ou.pause(500)

                with for_each_(ou.i_1, qua_array_1), for_each_(ou.i_2, qua_array_2):
                    sna.crc(mcas)
                    sna.electron_init(
                        mcas,
                        init_state,
                    )
                    sna.ssr(mcas, state="e1" if init_state == "e2" else "e2")
                    qua.align()
                    ou.pause(1000)
                    if pi_bool == "mw_pi":
                        qua.play("x" * qua.amp(MW_amp), "MW", duration=MW_pi_len * u.ns)
                        qua.play("x" * qua.amp(MW_amp), "MW", duration=MW_pi_len * u.ns)

                    long_readout_pause(ou, readout_delay_ns)
                    sna.ssr(mcas, state=init_state)
                    sna.csr(mcas)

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

    # readout_delay = np.linspace(0, 2_000, 10) * 1e3  # ns -> us
    readout_delay = np.unique((4 * np.rint(np.logspace(2, 10, num=70) / 4)).astype(np.int64))
    nuclear.parameters = OrderedDict(
        (
            ("sweeps", range(20)),
            ("readout_delay", (readout_delay, "slow")),
            ("click_channel", [2]),  # nW
            ("init_state", ["e1"]),
            ("MW_f", [nuclear.setup_parameters.electron.IQ_freq]),
            ("MW_amp", [nuclear.setup_parameters.electron.electron_pi_opx_amp / 100]),
            ("MW_pi_len", [nuclear.setup_parameters.electron.electron_pi_duration]),
            ("pi_bool", ["mw_pi", "no_mw_pi"]),
        )
    )
    nuclear.number_of_simultaneous_measurements = 1  # len(readout_delay)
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

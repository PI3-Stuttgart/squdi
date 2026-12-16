"""Sweep XY pulse counts and delays for dynamical-decoupling coherence curves.

Based on Hahn_echo_SnV_new.py. Edit the scan controls in settings().
num_pulses counts refocusing pi pulses, excluding the two pi/2 pulses.
For N pulses the free gaps are tau, 2*tau, ..., 2*tau, tau, with
tau = total_free_evolution_ns / (2*N). Select a common total-time grid
or a direct tau grid in settings(); both axes are saved. Microwave pulse
durations are additional to the reported total free-evolution time.
"""

import importlib
import os
from collections import OrderedDict

import numpy as np
from qudi.logic.recording_storage import MeasurementStorage
import qudi.hardware.OPX.program_container as pc
import qudi.UserScripts.helpers.sequence_creation_helpers as sch
import qudi.UserScripts.helpers.shared as ush
import qudi.UserScripts.helpers.snippets_awg_OPX as sna
from qm import qua
from qm.qua import for_each_, infinite_loop_
from qudi.hardware.OPX import OPX_utils
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qudi.logic.NuclearOPs import NuclearOPs

importlib.reload(sch)
importlib.reload(ush)
importlib.reload(sna)
importlib.reload(pc)
importlib.reload(OPX_utils)

seq_name = os.path.splitext(os.path.basename(__file__))[0]
nuclear: NuclearOPs = sch.create_nuclear(__file__)
with open(__file__, "r", encoding="utf-8") as f:
    meas_code = f.read()


XY8_AXES = ("x", "y", "x", "y", "y", "x", "y", "x")
# Same XY16 phase convention as XY_n.py: XY8 followed by phase-inverted XY8.
XY_PHASE_BLOCKS = {
    "XY4": ("x", "y", "x", "y"),
    "XY8": XY8_AXES,
    "XY16": XY8_AXES + tuple("-" + axis for axis in XY8_AXES),
}


def evolution_times_ns(sequence, num_pulses, scan_mode, scan_value):
    """Return (end gap tau, total free time), both in physical ns.

    The pi pulses are additional to total free time. Validate before QUA
    converts ns to clock cycles, to avoid silently truncating delays.
    """
    if sequence not in XY_PHASE_BLOCKS:
        raise ValueError("Choose XY4, XY8, or XY16")
    if num_pulses <= 0 or int(num_pulses) != num_pulses or num_pulses % len(XY_PHASE_BLOCKS[sequence]):
        raise ValueError("Pulse count must be a positive number of complete XY blocks")
    if scan_mode == "tau":
        tau_ns = float(scan_value)
    elif scan_mode == "total_time":
        tau_ns = float(scan_value) / (2 * num_pulses)
    else:
        raise ValueError("scan_mode must be 'tau' or 'total_time'")
    if not np.isfinite(tau_ns) or tau_ns < 16 or tau_ns % 4:
        raise ValueError("Every end gap tau must be >=16 ns and a multiple of 4 ns")
    return int(tau_ns), int(2 * num_pulses * tau_ns)


def add_evolution_times_to_iterator(nuclear, scan_mode):
    """Store both timing axes in each measured row without an extra sweep."""
    if not hasattr(nuclear, "_xy8_base_set_iterator_df"):
        nuclear._xy8_base_set_iterator_df = nuclear.set_iterator_df
    base = nuclear._xy8_base_set_iterator_df

    def set_iterator_df():
        base()
        source = "tau_ns" if scan_mode == "tau" else "total_free_evolution_ns"
        timings = [evolution_times_ns(row.sequence, row.num_pulses, scan_mode, getattr(row, source))
                   for row in nuclear.iterator_df.itertuples(index=False)]
        nuclear.iterator_df["tau_ns"] = [pair[0] for pair in timings]
        nuclear.iterator_df["total_free_evolution_ns"] = [pair[1] for pair in timings]

    nuclear.set_iterator_df = set_iterator_df


def ret_ret_mcas(pdc):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        sequence_name = "XY coherence sweep" if sequence_name is None else sequence_name
        ou: NuclearOpsOPXUtils = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name, awg=self.queue.awg, ou=ou)

        # Each acquisition uses one pulse count and one total evolution time.
        sequence = current_iterator_df["sequence"].unique()[0]
        num_pulses = int(current_iterator_df["num_pulses"].unique()[0])
        total_time_ns = current_iterator_df["total_free_evolution_ns"].unique()[0]
        last_pulse = current_iterator_df["last_pulse"].unique()[0]
        init_state = current_iterator_df["init_state"].unique()[0]
        SSR_state = current_iterator_df["SSR_state"].unique()[0]

        # N refocusing pulses: tau at each end, 2*tau between pi pulses.
        # Total free-evolution time = 2*N*tau (excluding microwave pulses).
        tau_ns, _ = evolution_times_ns(sequence, num_pulses, "total_time", total_time_ns)
        phase_block = XY_PHASE_BLOCKS[sequence]
        qua_array_1 = ou.get_fast_sweep_qua_array(0)
        qua_array_2 = ou.get_fast_sweep_qua_array(1)

        with qua.program() as myprog:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            sna.set_IQ_freq(mcas)
            ou.pause(10_000)
            with infinite_loop_(), for_each_(ou.i_1, qua_array_1):
                with for_each_(ou.i_2, qua_array_2):
                    # Prepare the charge/spin state and record the initial SSR.
                    sna.crc(mcas, set_laser_power=False)
                    sna.electron_init(mcas, init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(1000)

                    # pi/2 -- tau -- pi -- 2*tau -- ... -- pi -- tau -- pi/2
                    # Keep all coherent gates and gaps on MW without realigning.
                    qua.align()
                    with qua.strict_timing_():
                        sna.electron_gate(mcas, "pi/2", align_elements=False)
                        ou.pause(tau_ns, align_before=False, elements="MW")

                        for pulse_index in range(num_pulses):
                            if pulse_index > 0:
                                ou.pause(2 * tau_ns, align_before=False, elements="MW")
                            # Repeat the chosen phase block, e.g. X Y X Y Y X Y X.
                            axis = phase_block[pulse_index % len(phase_block)]
                            sna.electron_gate(mcas, "pi", axis=axis, align_elements=False)

                        ou.pause(tau_ns, align_before=False, elements="MW")
                        sna.electron_gate(mcas, "pi/2", axis=last_pulse, align_elements=False)

                    # Read out the final spin state, then check the charge state.
                    ou.pause(1000)
                    sna.ssr(mcas, state=SSR_state, set_laser_power=False)
                    sna.csr(mcas, set_laser_power=False)
                    ou.pause("cooldown_time")
                    qua.align()

        mcas.program = myprog
        return mcas

    return ret_mcas


def settings(pdc=None):
    if pdc is None:
        pdc = {}

    # Edit these scan controls. Use pulse counts that are multiples of 4/8/16.
    sequence = "XY8"  # "XY4", "XY8", or "XY16"
    num_pulses_array = [8, 16, 32, 64, 128]  # For XY16 start at 16.
    # Figure 2(c), Waas et al., https://arxiv.org/html/2607.12002v1:
    # sweep evolution time for each N, then fit T2(N).
    scan_mode = "total_time"  # "tau" directly sweeps the end gap instead.
    # Common total-time grid for all N, quantized so each tau is exactly playable.
    time_quantum_ns = int(np.lcm.reduce(8 * np.asarray(num_pulses_array, dtype=int)))
    total_free_evolution_ns_array = np.unique(
        np.rint(np.geomspace(4096, 4_096_000, 41) / time_quantum_ns).astype(int)
        * time_quantum_ns
    )  # 4.096 us to 4.096 ms; adjust to your center's coherence.
    tau_ns_array = np.unique(4 * np.rint(np.geomspace(16, 32_000, 41) / 4).astype(int))
    # For the previous fixed-time pulse-count scan, use total_time mode and [102_400].
    # tau means end gap; pi-to-pi free gap is 2*tau; total free time is 2*N*tau.
    nr_repeating_integration = 1000

    scan_values = tau_ns_array if scan_mode == "tau" else total_free_evolution_ns_array
    for num_pulses in num_pulses_array:
        for value in scan_values:
            evolution_times_ns(sequence, num_pulses, scan_mode, value)

    ana_seq = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
    sch.settings(
        nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc), analyze_sequence=ana_seq,
        pdc=pdc, meas_code=meas_code,
    )

    nuclear.x_axis_title = "Total free-evolution time [ns]"

    # Slow sweep: build one pulse sequence for each N and evolution time.
    # The preparation/readout states and +/-X final pulses follow the Hahn script.
    nuclear.parameters = OrderedDict((
        ("sweeps", range(10)),
        ("click_channel", [2]),
        ("init_state", (["e1"], "slow")),
        ("SSR_state", (["e1"], "slow")),
        ("last_pulse", (["x", "-x"], "slow")),
        ("sequence", ([sequence], "slow")),
        ("num_pulses", (num_pulses_array, "slow")),
        ("tau_ns", (tau_ns_array if scan_mode == "tau" else [16], "slow")),
        ("total_free_evolution_ns", (total_free_evolution_ns_array if scan_mode == "total_time" else [0], "slow")),
        ("cooldown_time", [500]),
    ))
    add_evolution_times_to_iterator(nuclear, scan_mode)
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(
        mcas=None, sm=1,
        n_values=nr_repeating_integration * len(ana_seq),
    )


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1 * 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

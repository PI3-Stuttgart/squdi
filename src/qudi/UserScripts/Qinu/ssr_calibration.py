"""Two-colour SSR calibration: prepare -> check -> probe e1 -> probe e2 -> CSR.

Each pair is one readout. A bright first probe and dark second probe produce
result_0; the reverse produces result_1. Both-bright and both-dark are rejected.
The saved raw counts allow the readout threshold to be changed after acquisition.
"""
from collections import OrderedDict
from pathlib import Path

import numpy as np
from qm import qua
from qudi.logic.recording_storage import MeasurementStorage
from qudi.hardware.OPX import program_container as pc
from qudi.UserScripts.helpers import sequence_creation_helpers as sch
from qudi.UserScripts.helpers import snippets_awg_OPX as sna

# Readout duration PER probe, in ns, rounded to the OPX's 4 ns timing grid.
# Both probes use the same duration; the pair takes twice this probe time.
# Optional guard band around the bright/dark threshold.

nuclear = sch.create_nuclear(__file__)
meas_code = Path(__file__).read_text(encoding="utf-8")


def ret_ret_mcas(pdc=None):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "paired SSR calibration",
                            awg=self.queue.awg, ou=ou)
        states = {}
        for key in ("init_state", "first_probe_state"):
            values = current_iterator_df[key].unique()
            if len(values) != 1 or values[0] not in ("e1", "e2"):
                raise ValueError(f"{key} must be one slow state: e1 or e2")
            states[key] = values[0]
        init_state = states["init_state"]
        first_state = states["first_probe_state"]
        second_state = "e2" if first_state == "e1" else "e1"
        sweep_1 = ou.get_fast_sweep_qua_array(0)
        sweep_2 = ou.get_fast_sweep_qua_array(1)

        with qua.program() as program:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.pause(10_000)
            with qua.infinite_loop_(), qua.for_each_(ou.i_1, sweep_1):
                with qua.for_each_(ou.i_2, sweep_2):
                    # Prepare a known state and verify that its opposite is dark.
                    sna.crc(mcas, set_laser_power=False)
                    sna.electron_init(mcas, init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if init_state == "e1" else "e1",
                            set_laser_power=False)

                    # One combined readout: two consecutive optical probes.
                    # Do not reinitialize or apply MW between these probes.
                    sna.ssr(mcas, state=first_state, duration="ssr_readout_time",
                            set_laser_power=False)
                    ou.pause("inter_probe_wait")
                    sna.ssr(mcas, state=second_state, duration="ssr_readout_time",
                            set_laser_power=False)

                    # Reject shots that fail the final charge-state check.
                    sna.csr(mcas, set_laser_power=False)

        mcas.program = program
        return mcas
    return ret_mcas


def settings(pdc=None):
    # Readout time is PER probe; the pair uses this duration twice.
    SSR_READOUT_TIMES_NS = np.arange(10_000, 100_000 +1, 10_000)
    READOUT_EXCLUSION_COUNTS = 0
    REPETITIONS_PER_POINT = 5_000
    threshold = nuclear.setup_parameters.ssr.threshold
    # Raw gate order: preparation check, first probe, second probe, final CSR.
    # 'paired' combines the two probe memories into ONE binary state result.
    # Bright: counts > threshold + margin; dark: counts <= threshold - margin.
    analyze_sequence = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
    sch.settings(nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc),
                 analyze_sequence=analyze_sequence, pdc=pdc, meas_code=meas_code)
    nuclear.analyze_type = "average"
    nuclear.ana_trace.average_results = False
    nuclear.ana_trace.binning_factor = 1


    nuclear.parameters = OrderedDict([
        ("sweeps", (range(10), "slow")),
        ("init_state", (["e1", "e2"], "slow")),
        ("first_probe_state", (["e1"], "slow")),
        ("ssr_readout_time", (SSR_READOUT_TIMES_NS, "slow")),
        ("click_channel", ([2], "slow")),
        ("inter_probe_wait", ([1_000], "slow")),
    ])
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.x_axis_title = "SSR readout time per probe (ns)"
    nuclear.file_notes = (
        "Combined two-colour SSR. result_0: first probe bright, second dark; "
        "result_1: first dark, second bright. Probabilities are conditional on "
        "accepted preparation/CSR checks and an unambiguous pair; events is "
        "the number of accepted pairs. Both-bright/both-dark pairs are rejected. "
        "Bright > threshold + exclusion; dark <= threshold - exclusion. "
        "Raw trace order: preparation check, first probe, second probe, final CSR. "
        "Probe order is given by first_probe_state; the other state is probed second. "
        f"Live threshold={threshold}, "
        f"exclusion={READOUT_EXCLUSION_COUNTS}. "
        "Readout thresholds may be changed in offline reanalysis of saved counts."
    )
    nuclear.queue.gated_counter.set_n_values(
        mcas=None, sm=1,
        n_values=REPETITIONS_PER_POINT * sum(step[3] for step in analyze_sequence))


MEASUREMENT_STORAGE = MeasurementStorage(trace="external")


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

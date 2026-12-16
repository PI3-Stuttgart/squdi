"""DD correlation measurement: sensing block -> wait(T_wait) -> sensing block.

T_wait is swept on the OPX using preconverted 4 ns cycles. Tau is fixed
within each program, so only two strict-timing DD blocks are compiled.
Saved durations remain in ns. Preparation and readout retain postselection.
"""
import importlib
from collections import OrderedDict
from pathlib import Path

import numpy as np
from qudi.logic.recording_storage import MeasurementStorage
import qudi.hardware.OPX.program_container as pc
import qudi.UserScripts.helpers.sequence_creation_helpers as sch
import qudi.UserScripts.helpers.snippets_awg_OPX as sna
from qm import qua

importlib.reload(sch)
importlib.reload(sna)
importlib.reload(pc)

nuclear = sch.create_nuclear(__file__)
meas_code = Path(__file__).read_text(encoding="utf-8")


def ret_ret_mcas(pdc):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "DD find carbon", awg=self.queue.awg, ou=ou)
        if any(key != "T_wait" for key in ou.fast_sweeps_qua):
            raise ValueError("DD_find_carbon supports only T_wait as a fast sweep; keep tau and other parameters slow")
        tau_values = current_iterator_df["tau"].unique()
        if len(tau_values) != 1:
            raise ValueError("Use one tau per program; mark a tau scan as slow")
        tau_cycles = int(tau_values[0]) // 4
        if tau_cycles < 4:
            raise ValueError("Tau must be at least 16 ns")
        two_tau_cycles = 2 * tau_cycles
        wait_array_cycles = [int(value) // 4 for value in current_iterator_df["T_wait"].unique()]
        if min(wait_array_cycles) < 4:
            raise ValueError("Every T_wait must be at least 16 ns")
        if len(set(wait_array_cycles)) != len(wait_array_cycles):
            raise ValueError("T_wait values must remain distinct after 4 ns quantization")
        sequence = current_iterator_df["sequence"].unique()[0]
        init_state = current_iterator_df["init_state"].unique()[0]
        ssr_state = current_iterator_df["SSR_state"].unique()[0]

        def sensing_block():
            with qua.strict_timing_():
                sna.electron_gate(mcas, "pi/2", axis="x", align_elements=False)
                qua.wait(tau_cycles, "MW")
                sna.dd(mcas, sequence=sequence, interpulse_cycles=two_tau_cycles)
                qua.wait(tau_cycles, "MW")
                sna.electron_gate(mcas, "pi/2", axis="y", align_elements=False)

        with qua.program() as myprog:
            ou.init_program()
            wait_cycles = qua.declare(int)
            sna.setup_laser_powers(mcas)
            sna.set_IQ_freq(mcas)
            ou.pause(10_000)
            with qua.infinite_loop_():
                with qua.for_each_(wait_cycles, wait_array_cycles):
                    sna.crc(mcas, set_laser_power=False)
                    sna.electron_init(mcas, init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(200)
                    qua.align()
                    sensing_block()
                    # The correlation wait is outside strict timing and has
                    # no runtime ns-to-cycle arithmetic or branch dispatch.
                    qua.wait(wait_cycles, "MW")
                    sensing_block()
                    ou.pause(200)
                    sna.ssr(mcas, state=ssr_state, set_laser_power=False)
                    sna.csr(mcas, set_laser_power=False)
                    ou.pause("cooldown_time")
                    qua.align()
        mcas.program = myprog
        return mcas
    return ret_mcas


def settings(pdc=None):
    pdc = {} if pdc is None else pdc
    ana_seq = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
    sch.settings(nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc),
                 analyze_sequence=ana_seq, pdc=pdc, meas_code=meas_code)
    T_wait_array = np.arange(1_000, 2_000_250, 250, dtype=int)
    repetitions = 10
    nuclear.parameters = OrderedDict([
        ("sweeps", range(10)),
        ("click_channel", [2]),
        ("init_state", ["e1"]),
        ("SSR_state", ["e1"]),
        ("T_wait", T_wait_array),
        ("tau", ([432], "slow")),
        ("sequence", (["XY16"], "slow")),
        ("cooldown_time", [25_000_000]),
    ])

    plot_configured = False

    def configure_plot():
        nonlocal plot_configured
        pld = nuclear.pld
        if (not plot_configured and "T_wait" in pld.x_axis_parameter_list.data
                and "result_0" in pld.observation_list.data):
            pld.x_axis_parameter_list.update_selected_value("T_wait")
            pld.observation_list.update_selected_data(["result_0"])
            plot_configured = True

    nuclear.pld._custom_default_settings = configure_plot
    nuclear.number_of_simultaneous_measurements = len(T_wait_array)
    nuclear.queue.gated_counter.set_n_values(
        mcas=None, sm=1, n_values=len(T_wait_array) * repetitions * len(ana_seq))


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

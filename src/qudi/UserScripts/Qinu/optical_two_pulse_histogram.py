"""Resonant e1 preparation and two optical pi pulses without MW.

Optical power, PPG waveform and AOM timing come from the transition tracker.
Exactly one PPG trigger per shot: two_gaussians waveform, spacing from the
tracker, one extended AOM gate and one pair-count gate.
The histogram and per-shot timestamps are saved using the TimeTagger GUI settings.
"""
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


def ret_ret_mcas(pdc=None):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        """Trigger the two-Gaussian PPG waveform once per shot, without MW."""
        ou: NuclearOpsOPXUtils = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "two optical pulses, no MW", awg=self.queue.awg, ou=ou)
        init_state = current_iterator_df["init_state"].unique()[0]
        ssr_state = current_iterator_df["SSR_state"].unique()[0]
        from math import ceil
        optical = ou.setup_parameters.optical_pi_pulse
        if optical.pulse_shape_ppg != 'two_gaussians':
            raise ValueError("Select two_gaussians in Transition Tracker > Optical Pi Pulse for this script.")
        spacing_ns = optical.pulse_spacing_ppg
        # One continuous AOM gate covers both optical peaks.
        aom = ou.duration_ns_to_qua(optical.pulse_duration) + ceil(spacing_ns/4)
        ppg_ns = (float(current_iterator_df['ppg_trigger_duration_ns'].iloc[0])
                  if 'ppg_trigger_duration_ns' in current_iterator_df else 16.)
        if ppg_ns < 16 or ppg_ns % 4:
            raise ValueError('PPG trigger duration must be at least 16 ns on the 4 ns grid.')
        ppg_trigger = ou.duration_ns_to_qua(ppg_ns)
        trigger = ou.duration_ns_to_qua(ou.setup_parameters.general.tt_trigger_length)
        collection = ou.duration_ns_to_qua(16)
        reference_lead = ou.duration_ns_to_qua(320)
        stop_delay = max(aom + collection, trigger, ppg_trigger)
        if min(aom, trigger) < 4:
            raise ValueError('AOM gate and TTL markers must be at least 16 ns.')
        elements = ("Laser_620_pi_AOM_gate", "Laser_620_pi_PPG_trigger",
                    "Gate_Trigger", "Memory_Trigger", "Hist_Trigger", "TT_attodry_trigger")
        with qua.program() as program:
            i = qua.declare(int)
            qua.assign(i, 50)
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.set_laser_power("Laser_620_pi", "Laser_620_pi_power")
            ou.pause(10_000)
            with infinite_loop_(), for_each_(ou.i_1, ou.get_fast_sweep_qua_array(0)):
                with for_each_(ou.i_2, ou.get_fast_sweep_qua_array(1)):
                    # with qua.if_(i >= 50):
                    #     sna.crc(mcas, set_laser_power=False)
                    #     qua.assign(i, 0)
                    # e1 is resonant with the optical-pi transition in this setup.
                    #sna.electron_init(mcas, init_state, set_laser_power=False)
                    #sna.ssr(mcas, state="e2" if init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(200)
                    qua.align()
                    with qua.strict_timing_():
                        ou.hist_trigger()
                        qua.align(*elements)
                        qua.wait(reference_lead, *elements)
                        # One PPG trigger plays BOTH Gaussians; collect the pair in one gate.
                        # ou.gate_trigger()
                        ou.laser_pulse("Laser_620_pi_AOM_gate", duration_ns=4*aom)
                        ou.laser_pulse("Laser_620_pi_PPG_trigger", duration_ns=4*ppg_trigger)
                        # qua.wait(stop_delay, "Memory_Trigger")
                        # ou.memory_trigger()
                        qua.align(*elements)
                        qua.wait(ou.duration_ns_to_qua(100), *elements)
                    qua.align()
                    #sna.ssr(mcas, state=ssr_state, set_laser_power=False)
                    #sna.csr(mcas, set_laser_power=False)
                    ou.pause("cooldown_time")
                    qua.align()
                    qua.assign(i, i+1)
        mcas.program = program
        return mcas
    return ret_mcas


def settings(pdc=None):
    from math import ceil
    optical = nuclear.setup_parameters.optical_pi_pulse
    if optical.pulse_shape_ppg != 'two_gaussians':
        raise ValueError("Select two_gaussians in Transition Tracker > Optical Pi Pulse for this script.")
    effective_aom_ns = 4*(int(optical.pulse_duration/4) + ceil(optical.pulse_spacing_ppg/4))
    # Three memories: initial SSR, final SSR, final CSR. Optical photons are histogram-only.
    # Raw timestamps retain both optical peaks, including zero-count shots.
    ana_seq = [
        ["init", "<", nuclear.setup_parameters.ssr.init_threshold, 1, 0, 1],
        ["result", ">", nuclear.setup_parameters.ssr.threshold, 1, 0, 1],
        ["init", ">", nuclear.setup_parameters.csr.csr_threshold, 1, 0, 1],
    ]
    sch.settings(nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc), analyze_sequence=ana_seq,
                 pdc=pdc, meas_code=meas_code)
    repetitions = 500_000
    nuclear.parameters = OrderedDict([
        ("sweeps", range(200)),
        ("click_channel", [2]),
        ("init_state", (["e1"], "slow")),
        ("SSR_state", (["e1"], "slow")),
        ("effective_aom_gate_ns", ([effective_aom_ns], "slow")),
        ("ppg_trigger_duration_ns", ([16], "slow")),  # Independent short TTL, not the AOM gate length.
        ("optical_pulse_spacing_ns", ([optical.pulse_spacing_ppg], "slow")),
        ("Laser_620_pi_power", ([nuclear.setup_parameters.optical_pi_pulse.laser_power], "slow")),
        ("cooldown_time", [50]),
    ])
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(mcas=None, sm=1, n_values=repetitions*len(ana_seq))


MEASUREMENT_STORAGE = MeasurementStorage(histogram="run", raw_timetags=True)


def prepare_measurement(*, queue, **kwargs):
    nuclear.queue = queue
    nuclear.capture_setup_parameters()
    nuclear.queue.gated_counter.readout_duration = 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()

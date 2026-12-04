"""Single optical pulse and decay, on resonance and at a frequency offset.

PLE locates the resonance using the usual GUI optimization settings. The laser
then locks at resonance + laser_frequency_offset_hz (positive = higher frequency).
Choose the TimeTagger histogram detector, bins/range and reference wired to the
OPX Hist_Trigger output in the histogram GUI before starting this script.
In the current Qinu config that reference is named TT_attodry_trigger (TT ch 8).
Use a histogram range covering the peak and its tail, e.g. 1 us to start.

Each shot has one count gate, one histogram reference and one PPG optical pulse.
At offset = 0, CRC runs before every optical shot, using the usual probe/repump
settings. Detuned shots skip CRC entirely. There is no CSR, SSR or state
postselection; every optical-shot count, including zero, is retained.

histogram_acquisitions/: separate NPZ, DAT and PNG files for each sweep/offset.
histogram_shots/: detector timestamps linked to the single count per shot.
The live GUI histogram resets for each acquisition; root histogram.* is the latest.
"""
from collections import OrderedDict
from pathlib import Path

from qm import qua
from qudi.hardware.OPX import program_container as pc
from qudi.logic.transition_tracker_settings import SetupSnapshot
from qudi.UserScripts.helpers import sequence_creation_helpers as sch
from qudi.UserScripts.helpers import snippets_awg_OPX as sna

nuclear = sch.create_nuclear(__file__)
meas_code = Path(__file__).read_text(encoding='utf-8')


def ret_ret_mcas(pdc=None):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or 'single optical pulse', awg=self.queue.awg, ou=ou)
        offset_hz, = current_iterator_df['laser_frequency_offset_hz'].unique()
        do_crc = float(offset_hz) == 0.0
        pulse_ns = ou.setup_parameters.optical_pi_pulse.pulse_duration
        trigger_ns = ou.setup_parameters.general.tt_trigger_length
        lead_ns = int(current_iterator_df['reference_lead_ns'].iloc[0])
        pulse_delay_ns = int(current_iterator_df['histogram_to_pulse_ns'].iloc[0])
        decay_ns = int(current_iterator_df['decay_window_ns'].iloc[0])
        cooldown_ns = int(current_iterator_df['cooldown_time'].iloc[0])
        if min(pulse_ns, trigger_ns, lead_ns, pulse_delay_ns, decay_ns, cooldown_ns) < 16:
            raise ValueError('Optical trigger, marker, delays, decay and cooldown must be at least 16 ns')
        # Gate starts before the histogram reference, then one optical pulse.
        lead = ou.duration_ns_to_qua(lead_ns)
        pulse_delay = ou.duration_ns_to_qua(pulse_delay_ns)
        stop_delay = (ou.duration_ns_to_qua(trigger_ns) + pulse_delay
                      + ou.duration_ns_to_qua(pulse_ns) + ou.duration_ns_to_qua(decay_ns))
        with qua.program() as program:
            ou.init_program()
            if do_crc:
                sna.setup_laser_powers(mcas)
            ou.set_laser_power('Laser_620_pi', 'Laser_620_pi_power')
            ou.pause(10_000)
            with qua.infinite_loop_():
                if do_crc:
                    sna.crc(mcas, set_laser_power=False)
                qua.align()
                with qua.strict_timing_():
                    ou.gate_trigger()
                    qua.wait(lead, 'Hist_Trigger', 'Laser_620_pi', 'Memory_Trigger')
                    ou.hist_trigger()
                    qua.align('Hist_Trigger', 'Laser_620_pi')
                    qua.wait(pulse_delay, 'Laser_620_pi')
                    ou.laser_pulse('Laser_620_pi', duration_ns=pulse_ns)
                    qua.wait(stop_delay, 'Memory_Trigger')
                    ou.memory_trigger()
                qua.align()
                ou.pause(cooldown_ns)
        mcas.program = program
        return mcas
    return ret_mcas


def settings(pdc=None):
    # CRC is preparation only; average every optical shot, including zero counts.
    # Threshold -1 accepts every nonnegative count, including dark shots.
    # average_counts is the mean photons/shot; result_0 is the acceptance fraction.
    ana_seq = [['result', '>', -1, 1, 0, 1, 3]]
    sch.settings(nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc), analyze_sequence=ana_seq,
                 pdc=pdc, meas_code=meas_code)
    nuclear.parameters = OrderedDict([
        ('sweeps', range(20)),
        ('click_channel', [3]),
        ('laser_frequency_offset_hz', ([0.0, 2e9], 'slow')),  # Hz; use -2e9 for lower frequency.
        # Optical-pi power from the transition tracker's run snapshot, in nW.
        ('Laser_620_pi_power', ([nuclear.setup_parameters.optical_pi_pulse.laser_power], 'slow')),
        ('reference_lead_ns', ([16], 'slow')),  # Gate opens before the histogram reference.
        ('histogram_to_pulse_ns', ([50], 'slow')),  # Keep the peak at positive delay despite cable/TTL delays.
        ('decay_window_ns', ([50], 'slow')),
        ('cooldown_time', ([16], 'slow')),
    ])
    repetitions = 50_000
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(mcas=None, sm=1, n_values=repetitions)
    nuclear.use_hist = True
    nuclear.histogram_per_acquisition = True
    nuclear.save_hist_timetags = True


def run_fun(abort, **kwargs):
    nuclear.queue = kwargs['queue']
    nuclear.capture_setup_parameters()
    # Run-local settings: keep the saved GUI defaults unchanged.
    values = nuclear.setup_parameters.to_dict()
    values['measurement'].update(analyze_type='average', average_results=False,
                                 save_trace_efficient=True, save_smartly=False, no_trace=False)
    values['ple_refocus'].update(do_ple_refocus_A1=True, lock_laser_to_wavemeter=True)
    values['confocal_refocus'].update(do_confocal_refocus_red=False, do_confocal_refocus_green=False)
    nuclear._setup_parameters = SetupSnapshot(values)
    nuclear.queue.gated_counter.readout_duration = 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()
    nuclear.run(abort)

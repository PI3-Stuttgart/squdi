"""Self-HOM: APD2 CRC, one double-Gaussian trigger, TimeTagger channels 1/3.

Optional electron initialization and final SSR use the tracker settings.
No microwave pulses or magnet commands.
Set the fibre delay below to its measured value before acquisition.
The optical envelope is fixed across spacings; waiting for CRC remains variable.
Save online candidate pairs, optional raw clicks, or both. Closed raw blocks
remain compatible with the original raw-data analysis notebook.
"""
import json
import time
from collections import OrderedDict
from pathlib import Path
from uuid import uuid4

import numpy as np
import qudi.hardware.OPX.program_container as pc
import qudi.UserScripts.helpers.sequence_creation_helpers as sch
import qudi.UserScripts.helpers.snippets_awg_OPX as sna
from qm import qua
from qm.qua import for_each_, infinite_loop_
from qudi.logic.deferred_recordings import atomic_json
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.logic.qudip_enhanced.data_handling import PlotData
from qudi.logic.transition_tracker_settings import (
    OPTICAL_REFERENCE_LEAD_NS,
    SetupSnapshot,
    optical_aom_gates,
)

INTERFEROMETER_DELAY_NS = 56.
PULSE_SPACINGS_NS = [56.]  # Current analysis: M-M signal versus E-L reference in this same sequence.
REPETITIONS_PER_BLOCK = 10_000_000
SWEEPS = 2000
CRC_EVERY_ATTEMPTS = 100
COOLDOWN_NS = 25_000
# Use the tracker states for electron initialization and the final SSR pulse.
# The final SSR pulse runs outside the recorded HOM gate.
USE_SPIN_PREP_AND_PROBES = False
# Minimum collection envelope and continuous AOM coverage for every spacing.
# In split mode the two gates follow their Gaussians within this window.
AOM_COVER_SPACING_NS = 88.
ACQUISITION_MODE = 'signal'
# Other modes: excitation_off, off_resonant, short_arm_only, long_arm_only,
# hbt_bypass, delay_scan. Routing/detuning modes label a MANUAL optical setup;
# this script never moves blockers, switches fibres, or detunes the CRC laser.
MANUAL_CALIBRATION_CONFIRMED = False
CALIBRATION_NOTES = ''
MEASURED_PROBE_DETUNING_HZ = None  # Record actual independently set detuning.
PI_POWER_SCALES = [1.]  # Optional optical-power scan; tracker power remains the reference.
CALIBRATION_REPETITIONS = 200_000
CALIBRATION_SWEEPS = 20

# Online compact candidate pairs; raw recording can run alongside for validation.
SAVE_ONLINE_PAIRS = True
SAVE_RAW_CLICKS = False
SAVE_PROGRESS_TRACE = False # Keep summary attempt count, not millions of progress TTL values.
CONTINUE_AFTER_INVALID_PAIR_BLOCK = True # Invalid blocks remain excluded by analysis.
MAX_CONSECUTIVE_INVALID_PAIR_BLOCKS = 3 # Stop persistent failures rather than silently collecting nothing.
PAIR_MAX_ATTEMPT_OFFSET = 20  # Records BOTH signs and cross-CRC candidates.
PAIR_ARRIVAL_RANGE_NS = (3800.,4100.) # Reference moved 3 us earlier; preserve the same photon acceptance.
PAIR_HISTOGRAM_BIN_NS = .2
PAIR_MAX_CLICKS_PER_ATTEMPT = 256 # Buffer overflow invalidates block, never silently truncates.
PAIR_MAX_RECORDS_PER_BLOCK = 2_000_000


class SelfHOM(NuclearOPs):
    """Online pairs and optional raw recording with an attempt-marker summary."""
    def prepare_scheduled_pause(self):
        """Leave no custom native callback registered during long idle waits."""
        if getattr(self,'_hom_pairs_active',False):
            raise RuntimeError('Scheduled pause requested before online HOM block finished')
        logic=getattr(self,'_histogram_logic',None)
        if logic is not None and getattr(self,'_histogram_owner_token',None) is not None:
            logic.histogram_session('pairs_release',self._histogram_owner_token)

    def analyze(self,data=None,ana_trace=None,start_idx=None):
        """Summarize the progress TTL without constructing a per-attempt dataframe.

        Final photon selection and HOM estimates remain in the offline notebook.
        The queue result is the mean reference-marker count, not a photon yield.
        """
        trace=self.ana_trace if ana_trace is None else ana_trace
        if (trace.number_of_simultaneous_measurements!=1 or len(trace.analyze_sequence)!=1
                or trace.analyze_sequence[0][:6]!=['result','>',-1,1,0,1]):
            raise ValueError('Self-HOM summary requires the unfiltered progress-marker gate')
        counts=np.asarray(trace.trace)
        if counts.ndim!=1 or not counts.size:raise ValueError('No completed progress-marker trace')
        mean=float(np.mean(counts))
        target=self.data if data is None else data
        target.set_observations([OrderedDict(result_0=mean,events=int(counts.size),average_counts=mean)],start_idx=start_idx)
        return False

    def start_shot_histogram(self):
        snapshot = self._histogram_logic.histogram_session('snapshot', self._histogram_owner_token)
        gates = self.queue.fast_counter_device._count_between_markers
        detectors = [1, 3]  # Physical TimeTagger input channels, independent of APD aliases.
        reference = int(snapshot['metadata']['Trigger Channel'])
        if reference != getattr(self,'_progress_marker_channel',reference):
            raise ValueError('Histogram reference changed after configuring the progress counter; restart the run.')
        begin, end = int(gates['begin_channel']), int(gates['end_channel'])
        channels = detectors + [reference, begin, end]
        if len(set(channels)) != 5:
            raise ValueError('TimeTagger channels 1/3, histogram reference and gate markers must be distinct.')
        directory = Path(self.save_dir)/'hom_raw'
        directory.mkdir(parents=True, exist_ok=True)
        filename = directory/(uuid4().hex+'.ttbin')
        metadata = dict(status='recording', format='self-hom-raw', conversion_status='pending', detector_channels=detectors,
                        reference_channel=reference, begin_channel=begin, end_channel=end,
                        pulse_spacing_ns=float(self.current_iterator_df['pulse_spacing_ppg'].iloc[0]),
                        interferometer_delay_ns=INTERFEROMETER_DELAY_NS,
                        scan_rows=self.current_iterator_df.to_dict(orient='records'))
        metadata.update(acquisition_mode=ACQUISITION_MODE, calibration_notes=CALIBRATION_NOTES,
                        manual_calibration_confirmed=MANUAL_CALIBRATION_CONFIRMED,
                        measured_probe_detuning_hz=MEASURED_PROBE_DETUNING_HZ,
                        crc_spcm_input='SPCM1',crc_every_attempts=CRC_EVERY_ATTEMPTS,
                        progress_counter='one reference marker per optical attempt',
                        spin_preparation_and_probes=USE_SPIN_PREP_AND_PROBES,
                        aom_cover_spacing_ns=AOM_COVER_SPACING_NS,
                        aom_gates_ns=hom_aom_gates(self.setup_parameters.optical_pi_pulse,
                                                   metadata['pulse_spacing_ns']),
                        timing_snapshot=self.setup_parameters.to_dict()['digital_delays'])
        online=SAVE_ONLINE_PAIRS
        raw=SAVE_RAW_CLICKS
        if not online and not raw:raise ValueError('Enable SAVE_ONLINE_PAIRS or SAVE_RAW_CLICKS')
        self._hom_raw_active=False;self._hom_pairs_active=False
        if not hasattr(self,'_hom_invalid_streak'):self._hom_invalid_streak=0
        self._hom_pair_file=Path(self.save_dir)/'hom_pairs'/(filename.stem+'.npz')
        metadata.update(save_online_pairs=online,save_raw_clicks=raw)
        if raw:atomic_json(filename.with_suffix('.json'),metadata)
        try:
            if online:
                expected=REPETITIONS_PER_BLOCK if ACQUISITION_MODE in {'signal','delay_scan'} else CALIBRATION_REPETITIONS
                self._histogram_logic.histogram_session('pairs_start',self._histogram_owner_token,
                    options=dict(detector_channels=detectors,reference_channel=reference,
                        begin_channel=begin,end_channel=end,expected_shots=expected,
                        max_attempt_offset=PAIR_MAX_ATTEMPT_OFFSET,arrival_range_ns=PAIR_ARRIVAL_RANGE_NS,
                        histogram_bin_ns=PAIR_HISTOGRAM_BIN_NS,max_clicks_per_attempt=PAIR_MAX_CLICKS_PER_ATTEMPT,
                        max_pairs=PAIR_MAX_RECORDS_PER_BLOCK))
                self._hom_pairs_active=True
            if raw:
                self._histogram_logic.histogram_session('tags_start', self._histogram_owner_token,
                                                       filename=str(filename), channels=channels)
                self._hom_raw_active=True
        except Exception:
            if self._hom_pairs_active:
                self._histogram_logic.histogram_session('pairs_stop',self._histogram_owner_token)
                self._hom_pairs_active=False
            raise
        return filename, metadata, time.monotonic()

    def finish_shot_histogram(self, recording, complete):
        if recording is None:
            return
        filename, metadata, started = recording
        engine=None
        try:
            if getattr(self,'_hom_pairs_active',False):
                engine=self._histogram_logic.histogram_session('pairs_stop',self._histogram_owner_token)
                self._hom_pairs_active=False
        finally:
            if getattr(self,'_hom_raw_active',True):
                self._histogram_logic.histogram_session('tags_stop', self._histogram_owner_token)
                self._hom_raw_active=False
        metadata.update(status='complete' if complete else 'interrupted',
                        duration_s=time.monotonic()-started,
                        conversion_status='pending' if complete else 'not_eligible')
        if complete:
            metadata['expected_shots']=int(np.asarray(self.ana_trace.trace).size)
        # Publishing complete is the commit point: the writer is closed and all
        # information required for offline validation is saved. No raw readback.
        if metadata.get('save_raw_clicks',True):atomic_json(filename.with_suffix('.json'),metadata)
        if engine is not None:
            pair_meta=engine.finish(self._hom_pair_file,metadata,complete)
            atomic_json(self._hom_pair_file.with_suffix('.json'),pair_meta)
            if complete and pair_meta['status']!='complete':
                self._hom_invalid_streak+=1
                message=f"Online HOM block excluded ({self._hom_pair_file.name}): {pair_meta.get('error')}"
                # Keep conservative rejection: do not relabel the uncertain prefix
                # as valid or continue matching across the lost reference stream.
                recoverable=(engine.error is not None and engine.error.startswith('TimeTagger error/overflow/missed events'))
                if (CONTINUE_AFTER_INVALID_PAIR_BLOCK and recoverable
                        and self._hom_invalid_streak<MAX_CONSECUTIVE_INVALID_PAIR_BLOCKS):
                    self.queue.log.warning(message+'; starting next block with fresh attempt assignment')
                else:
                    raise RuntimeError(message)
            elif complete:
                self._hom_invalid_streak=0


nuclear = SelfHOM()
nuclear.make_save_location_params(script_path=__file__, folder='F:/Data/NuclearOps', sub_folder_kw='UserScripts')
nuclear.pld = PlotData(title='Self HOM acquisition', gui=True)
nuclear.file_notes = 'CRC APD2 (OPX SPCM1); online HOM candidate pairs on channels 1/3; optional raw clicks.'
meas_code = Path(__file__).read_text(encoding='utf-8')


def hom_aom_gates(optical, spacing_ns):
    optical.pulse_shape_ppg = 'two_gaussians'  # The HOM run always loads a pair in the PPG.
    return optical_aom_gates(optical, spacing_ns=spacing_ns, continuous_spacing_ns=AOM_COVER_SPACING_NS)


def hom_collection_end_ns(optical):
    optical.pulse_shape_ppg = 'two_gaussians'
    _, continuous_end = optical_aom_gates(optical, continuous_spacing_ns=AOM_COVER_SPACING_NS, split=False)[0]
    return max(continuous_end, *(start + length for spacing in PULSE_SPACINGS_NS
                                 for start, length in hom_aom_gates(optical, spacing)))


def ret_ret_mcas(pdc=None):
    def ret_mcas(self, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        optical = ou.setup_parameters.optical_pi_pulse
        spacing = float(current_iterator_df['pulse_spacing_ppg'].iloc[0])
        if not 0 < spacing <= AOM_COVER_SPACING_NS:
            raise ValueError('Spacing must be positive and covered by AOM_COVER_SPACING_NS.')
        aom_gates = hom_aom_gates(optical, spacing)
        collection_end = hom_collection_end_ns(optical)
        elements = ('Laser_620_pi_AOM_gate', 'Laser_620_pi_PPG_trigger',
                    'Gate_Trigger', 'Memory_Trigger', 'Hist_Trigger', 'TT_attodry_trigger')
        mcas = pc.MultiChSeq(name=sequence_name or 'Self HOM', awg=self.queue.awg, ou=ou)
        with qua.program() as program:
            i = qua.declare(int)
            qua.assign(i, CRC_EVERY_ATTEMPTS)
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.set_laser_power('Laser_620_pi', 'Laser_620_pi_power')
            ou.pause(10_000)
            with infinite_loop_(), for_each_(ou.i_1, ou.get_fast_sweep_qua_array(0)):
                with for_each_(ou.i_2, ou.get_fast_sweep_qua_array(1)):
                    with qua.if_(i >= CRC_EVERY_ATTEMPTS):
                        sna.crc(mcas, set_laser_power=False, SPCM_channel='SPCM1')
                        # The shared CRC exits after max_attempts even on failure.
                        # Such an exit must not produce a HOM attempt.
                        with qua.if_(ou.crc_attempts <= ou.setup_parameters.crc.max_attempts):
                            qua.assign(i, 0)
                    with qua.if_(i < CRC_EVERY_ATTEMPTS):
                        if USE_SPIN_PREP_AND_PROBES:
                            init_state = ou.setup_parameters.electron_init.state
                            sna.electron_init(mcas, state=init_state, set_laser_power=False)
                        qua.align()
                        with qua.strict_timing_():
                            # The progress counter and online pairing require
                            # exactly one reference INSIDE the collection gate.
                            ou.gate_trigger()
                            qua.wait(8, 'Hist_Trigger')
                            ou.hist_trigger()
                            qua.align(*elements)
                            # Keep the reference 3 us earlier relative to the
                            # photons without moving it outside the gate.
                            qua.wait(750, *elements)
                            ppg_start_ns = OPTICAL_REFERENCE_LEAD_NS
                            if len(aom_gates) == 1:
                                qua.wait(ppg_start_ns // 4, *elements)
                                ppg_start_ns = 0
                            ou.play_optical_pi_triggers(aom_gates, ppg_start_ns,
                                                        excitation=ACQUISITION_MODE != 'excitation_off')
                            qua.wait((ppg_start_ns + collection_end) // 4 + 50, 'Memory_Trigger')
                            ou.memory_trigger()
                            qua.align(*elements)
                        ou.pause('cooldown_time')
                        qua.align()
                        if USE_SPIN_PREP_AND_PROBES:
                            sna.ssr(mcas, state=ou.setup_parameters.ssr.state,
                                    set_laser_power=False, emit_markers=False)
                        qua.assign(i, i+1)
        mcas.program = program
        return mcas
    return ret_mcas


def settings(pdc=None):
    modes={'signal','excitation_off','off_resonant','short_arm_only','long_arm_only','hbt_bypass','delay_scan'}
    if ACQUISITION_MODE not in modes:
        raise ValueError('Unknown ACQUISITION_MODE.')
    manual=ACQUISITION_MODE in {'off_resonant','short_arm_only','long_arm_only','hbt_bypass'}
    if manual and (not MANUAL_CALIBRATION_CONFIRMED or not CALIBRATION_NOTES.strip()):
        raise ValueError('This mode requires the stated manual optical setup and CALIBRATION_NOTES. '
                         'Set MANUAL_CALIBRATION_CONFIRMED only after configuring it physically.')
    if ACQUISITION_MODE=='off_resonant' and (MEASURED_PROBE_DETUNING_HZ is None or
            not np.isfinite(MEASURED_PROBE_DETUNING_HZ) or MEASURED_PROBE_DETUNING_HZ==0):
        raise ValueError('Record the independently set probe detuning; CRC must remain resonant.')
    if not PI_POWER_SCALES or not np.isfinite(PI_POWER_SCALES).all() or min(PI_POWER_SCALES)<=0:
        raise ValueError('PI_POWER_SCALES must contain positive values.')
    if (not PULSE_SPACINGS_NS or not np.isfinite(PULSE_SPACINGS_NS).all() or
            not np.isfinite(AOM_COVER_SPACING_NS) or min(PULSE_SPACINGS_NS)<=0 or max(PULSE_SPACINGS_NS)>AOM_COVER_SPACING_NS):
        raise ValueError('Set AOM_COVER_SPACING_NS to cover every positive scan spacing.')
    if CRC_EVERY_ATTEMPTS<1 or int(CRC_EVERY_ATTEMPTS)!=CRC_EVERY_ATTEMPTS:
        raise ValueError('CRC_EVERY_ATTEMPTS must be a positive integer.')
    # Count the reference TTL once per optical attempt. Progress must not depend
    # on an APD detecting a photon; zero-photon trials are still completed trials.
    counter=nuclear.queue._counter
    monitor=int(counter.histogram_triggers[counter.histogram_state.get('hist_trigger',counter.default_histogram_trigger)])
    nuclear._progress_marker_channel=monitor
    sch.settings(nuclear=nuclear, ret_mcas=ret_ret_mcas(pdc),
                 analyze_sequence=[['result', '>', -1, 1, 0, 1, monitor]],
                 pdc=pdc, meas_code=meas_code)
    collection_end = hom_collection_end_ns(nuclear.setup_parameters.optical_pi_pulse)
    nuclear.analyze_type = 'average'
    nuclear.progress_only_counter = True
    nuclear.no_trace = not SAVE_PROGRESS_TRACE
    nuclear.omit_progress_trace = not SAVE_PROGRESS_TRACE
    nuclear.save_trace_efficient = True
    nuclear.parameters = OrderedDict([
        ('sweeps', (range(SWEEPS if ACQUISITION_MODE in {'signal','delay_scan'} else CALIBRATION_SWEEPS), 'slow')),
        ('pulse_spacing_ppg', (PULSE_SPACINGS_NS, 'slow')),
        ('click_channel', [monitor]),
        ('interferometer_delay_ns', ([INTERFEROMETER_DELAY_NS], 'slow')),
        ('Laser_620_pi_power', ([nuclear.setup_parameters.optical_pi_pulse.laser_power*s for s in PI_POWER_SCALES], 'slow')),
        ('acquisition_mode', ([ACQUISITION_MODE], 'slow')),
        ('common_aom_gate_ns', ([collection_end], 'slow')),
        ('cooldown_time', [COOLDOWN_NS]),
    ])
    nuclear.number_of_simultaneous_measurements = 1
    nuclear.queue.gated_counter.set_n_values(mcas=None, sm=1, n_values=REPETITIONS_PER_BLOCK if ACQUISITION_MODE in {'signal','delay_scan'} else CALIBRATION_REPETITIONS)
    nuclear.use_hist = True
    nuclear.save_hist_timetags = True
    nuclear.file_notes = (f'CRC APD2 (OPX SPCM1); HOM TimeTagger channels 1/3; '
                          f'electron initialization and final SSR={USE_SPIN_PREP_AND_PROBES}; '
                          f'online pairs={SAVE_ONLINE_PAIRS}; raw clicks={SAVE_RAW_CLICKS}.')


def run_fun(abort, **kwargs):
    nuclear.queue = kwargs['queue']
    nuclear._hom_invalid_streak=0
    snapshot = nuclear.capture_setup_parameters().to_dict()
    snapshot['optical_pi_pulse']['pulse_shape_ppg'] = 'two_gaussians'
    snapshot['optical_pi_pulse']['pulse_spacing_ppg'] = PULSE_SPACINGS_NS[0]
    snapshot['measurement'].update(analyze_type='average', average_results=False,
                                   no_trace=not SAVE_PROGRESS_TRACE, save_trace_efficient=True, save_smartly=False)
    nuclear._setup_parameters = SetupSnapshot(snapshot)  # Run-local; tracker is unchanged.
    nuclear.queue.gated_counter.readout_duration = 1e6
    nuclear.hashed = False
    nuclear.debug_mode = False
    settings()
    nuclear.run(abort)

"""Queue-owned OPX measurements for the permanent NuclearOps calibration panels."""

import json
import os
from collections import OrderedDict
from math import ceil

import numpy as np
from qm import qua
from qudi.hardware.OPX import program_container as pc
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.logic.qudip_enhanced.data_handling import PlotData
from qudi.logic.snv_calibration import (
    CalibrationRunProgress,
    fine_mw_amplitude_axis,
    fit_odmr,
    fit_optical_power_sine,
    mw_gate_duration_ns,
    mw_gate_periods,
    optical_power_axis,
    optical_power_limits,
    rabi_calibration,
    select_mw_gate_amplitudes,
    select_mw_gate_timings,
    summarize_mw_gate_amplitudes,
    summarize_mw_gate_timings,
    summarize_optical_counts,
    summarize_optical_histogram,
)
from qudi.logic.transition_tracker_settings import OPTICAL_REFERENCE_LEAD_NS, SetupSnapshot, optical_aom_gates, validate
from qudi.UserScripts.helpers import snippets_awg_OPX as sna


class SnVCalibration(NuclearOPs):
    def __init__(self, kind, script_path):
        super().__init__()
        if kind not in ("odmr", "rabi", "optical_power", "ssr", "mw_gate", "mw_gate_amplitude"):
            raise ValueError("Unknown SnV calibration.")
        self.kind, self.script_path = kind, script_path
        self._run_progress = None
        self.opx_fast_sweep_scales = {}
        self.pld = PlotData(title="SnV " + kind, gui=False)

    def emit(self, **payload):
        if "progress" in payload:
            payload["progress"]["block_rows"] = getattr(self, "number_of_simultaneous_measurements", 1)
        self.queue.snv_calibration_updated.emit(dict(kind=self.kind, **payload))

    @property
    def optical_timing_only(self):
        return self.kind == 'optical_power' and getattr(self, 'optical_readout_source', None) == 'pulse_timing'

    def start_histogram_recording(self):
        super().start_histogram_recording()
        if self.kind == 'optical_power' and self._histogram_logic is not None:
            if getattr(self,'optical_readout_source','gated')=='histogram':
                snapshot=self._histogram_logic.histogram_session('snapshot',self._histogram_owner_token)
                meta=snapshot['metadata'];span=meta['Bin Width']*meta['Number of Bins']*1e9
                self._optical_histogram_detector_channel=int(meta['Histogram Channel'])
                if self.optical_histogram_window_ns[1]>span:
                    raise ValueError(f'Histogram window exceeds the configured {span:g} ns histogram span')
            elif self.optical_timing_only:
                meta = self._histogram_logic.histogram_session('snapshot', self._histogram_owner_token)['metadata']
                span_ns = meta['Bin Width'] * meta['Number of Bins'] * 1e9
                # Keep the entire histogram window ahead of the next pulse pair.
                self.optical_timing_idle_ns = max(10_000, 4 * ceil(span_ns / 4))
            self.emit(histogram_active=True)

    def start_shot_histogram(self):
        recording=super().start_shot_histogram()
        if recording is not None and self.kind=='optical_power' and getattr(self,'optical_readout_source','gated')=='histogram':
            from qudi.logic.deferred_recordings import atomic_json
            filename,meta=recording
            meta.update(readout_source='histogram',histogram_window_ns=list(self.optical_histogram_window_ns))
            atomic_json(filename.with_suffix('.json'),meta)
            self._optical_histogram_archive=None
        return recording

    def finish_shot_histogram(self,recording,complete):
        super().finish_shot_histogram(recording,complete)
        if (recording is not None and complete and self.kind=='optical_power'
                and getattr(self,'optical_readout_source','gated')=='histogram'):
            from qudi.logic.deferred_recordings import convert_recording
            filename,_=recording
            target=filename.with_suffix('.npz')
            if not target.exists():
                # Only this optional live calibration needs its small per-point
                # conversion now. Large HOM blocks remain deferred to notebooks.
                converted=convert_recording(filename,kind='shot')
                if converted['status']=='busy':
                    raise RuntimeError('This calibration block is being converted by another analysis; raw data retained')
                if 'file' not in converted:raise RuntimeError('No completed histogram block for optical calibration')
            self._optical_histogram_archive=target

    def stop_histogram_recording(self):
        try:
            super().stop_histogram_recording()
        finally:
            if self.kind == 'optical_power':
                self.emit(histogram_active=False, histogram=getattr(self, '_histogram_snapshot', None))

    def report_data_progress(self, phase, **values):
        super().report_data_progress(phase, **values)
        if self._run_progress is not None:
            self.emit(progress=self._run_progress.update(phase, self.number_of_simultaneous_measurements))

    def _begin_run_progress(self):
        if not hasattr(self, "expected_rows") or not hasattr(self, "_progress_repetitions"):
            return
        timing_file = 'pulse_timing_duration.json' if self.optical_timing_only else 'calibration_timing.json'
        self._timing_path = os.path.join(self.queue.tt.log_folder, 'snv_calibration_runs', self.kind, timing_file)
        previous = None
        try:
            with open(self._timing_path,encoding="utf-8") as stream:
                previous = float(json.load(stream)["seconds_per_trial"])
            if not np.isfinite(previous) or previous<=0:
                previous = None
        except (OSError,ValueError,KeyError,TypeError):
            pass
        self._run_progress = CalibrationRunProgress(self.expected_rows,self._progress_repetitions,previous)

    def _save_run_timing(self):
        if self._run_progress is None:
            return
        snapshot = self._run_progress.snapshot()
        elapsed = snapshot["elapsed_seconds"]
        # Only successful complete scans replace the historical duration estimate.
        payload = dict(seconds_per_trial=elapsed/(self.expected_rows*self._progress_repetitions),
                       total_seconds=elapsed,total_rows=self.expected_rows,repetitions=self._progress_repetitions)
        try:
            os.makedirs(os.path.dirname(self._timing_path),exist_ok=True)
            with open(self._timing_path+".tmp","w",encoding="utf-8") as stream:
                json.dump(payload,stream,indent=2)
            os.replace(self._timing_path+".tmp",self._timing_path)
        except OSError:
            self.queue.log.warning("Could not save calibration duration estimate",exc_info=True)

    def start_calibration(self, abort, queue, **options):
        self.queue = queue
        try:
            self.configure(queue, **options)
            self.run(abort)
        except Exception as exc:
            self.emit(status=f"Could not start: {exc}")
            self.report_data_progress("failed", message=str(exc))
            raise

    def configure(self, queue, **options):
        self.queue = queue
        self.capture_setup_parameters()
        timing_only = self.kind == 'optical_power' and options.get('readout_source') == 'pulse_timing'
        if timing_only or "do_ple_refocus_A1" in options:
            # Override only this run's snapshot, so shared startup preserves the
            # checkbox selection and the saved run settings record it.
            values = self.setup_parameters.to_dict()
            values["ple_refocus"]["do_ple_refocus_A1"] = validate(
                "ple_refocus", "do_ple_refocus_A1", False if timing_only else options["do_ple_refocus_A1"])
            if timing_only:
                values['confocal_refocus'].update(do_confocal_refocus_red=False, do_confocal_refocus_green=False)
            self._setup_parameters = SetupSnapshot(values)
        if queue.transition_tracker.electron_spin != 0.5:
            raise ValueError("Select electron_spin: 0.5 in the transition tracker configuration.")
        self.reset_settings()
        self.debug_mode = False
        self.hashed = False
        if hasattr(self, "_dtypes"):
            del self._dtypes
        self.make_save_location_params(self.script_path, folder=os.path.join(
            queue.transition_tracker.log_folder, "snv_calibration_runs", self.kind))
        with open(self.script_path, encoding="utf-8") as stream:
            self.meas_code = stream.read()
        self.file_notes = json.dumps(options, indent=2, default=lambda value: value.tolist())
        # When enabled for this calibration, refocus at the start of each queued run
        # because the previous run stopped the laser lock.
        self.last_ple_refocus = float("-inf")
        self.start_pause_time = self.end_pause_time = 0
        self.ana_trace.analyze_sequence = [["init", "<", self.setup_parameters.ssr.init_threshold, 1, 0, 1],
                                           ["result", ">", self.setup_parameters.ssr.threshold, 1, 0, 1],
                                           ["init", ">", self.setup_parameters.csr.csr_threshold, 1, 0, 1]]
        sweeps = int(options.get("sweeps", 5))
        repetitions = int(options.get("repetitions", 200))
        self._progress_repetitions = repetitions
        self._run_progress = None
        if sweeps < 1 or repetitions < 1:
            raise ValueError("Sweeps and repetitions must be positive.")
        if self.kind == "ssr":
            self.configure_ssr(options,sweeps,repetitions)
            return
        frequency = float(options.get("frequency_mhz", queue.tt.snv_frequency_mhz))
        if not np.isfinite(frequency) or frequency <= 0:
            raise ValueError("Frequency must be positive MHz.")
        if self.kind == "mw_gate_amplitude":
            self.configure_mw_gate_amplitude(options,sweeps,repetitions,frequency)
            return
        if self.kind == "mw_gate":
            self.configure_mw_gate(options,sweeps,repetitions,frequency)
            return
        state = options.get("init_state", "e1")
        if state not in ("e1", "e2"):
            raise ValueError("Initial state must be e1 or e2.")
        params = OrderedDict([
            ("sweeps", (range(sweeps), "slow")),
            ("click_channel", ([2], "slow")),
            ("init_state", ([state], "slow")),
            ("SSR_state", (["e2" if state == "e1" else "e1"], "slow")),
            ("cooldown_time", ([500_000], "slow")),
        ])
        if self.kind == "optical_power":
            self.configure_optical(options, params, sweeps, repetitions)
            return
        if self.kind == "rabi":
            amplitudes = np.asarray(options.get("amplitudes_percent", [20, 40, 60, 80, 100]), dtype=float)
            durations = np.asarray(options.get("durations_ns", np.arange(20, 2001, 20)), dtype=float)
            self._validate_axis(amplitudes, 2)
            self._validate_axis(durations, 12)
            if np.any((amplitudes <= 0) | (amplitudes > 100)):
                raise ValueError("Rabi amplitudes must be in (0, 100]%; zero has no oscillation to fit.")
            params.update(MW_f=([round(frequency*1e6)], "slow"),
                          MW_amp=(amplitudes, "slow"),
                          MW_pulse_len=(durations.astype(int), "fast"))
            points = len(durations)
        else:
            span = float(options.get("span_mhz", 10))
            points = int(options.get("points", 81))
            if not np.isfinite(span) or span <= 0 or points < 8 or frequency-span/2 <= 0:
                raise ValueError("Choose a positive frequency window and at least 8 points.")
            frequencies = np.rint(np.linspace(frequency-span/2, frequency+span/2, points)*1e6).astype(int)
            self._validate_axis(frequencies, 8)
            durations = np.array([float(options.get("duration_ns", 512))])
            amplitude = float(options.get("amplitude_percent", 50))
            if not np.isfinite(amplitude) or not 0 < amplitude <= 100:
                raise ValueError("ODMR amplitude must be in (0, 100]%.")
            params.update(MW_pulse_len=(durations.astype(int), "slow"),
                          MW_amp=([amplitude], "slow"), MW_f=(frequencies, "fast"))
        if not np.isfinite(durations).all() or np.any(durations < 20) or np.any(durations % 4 != 0):
            raise ValueError("Pulse durations must be multiples of 4 ns, at least 20 ns.")
        self.parameters = params
        self.number_of_simultaneous_measurements = points
        self.expected_rows = int(np.prod([len(v) for v in self.parameters.values()]))
        self.ret_mcas = self.sequence
        queue.gated_counter.readout_duration = 1e6
        queue.gated_counter.set_n_values(mcas=None, sm=1,
            n_values=points*repetitions*len(self.ana_trace.analyze_sequence))

    def configure_mw_gate(self,options,sweeps,repetitions,frequency):
        self._fine_after_timing=bool(options.get('fine_after_timing',False))
        self._fine_points=int(options.get('fine_points',21))
        fine_mw_amplitude_axis(50,self._fine_points) # validate before starting the first stage
        amplitude=float(options.get('amplitude_percent',self.setup_parameters.electron.electron_rabi_opx_amp))
        if not np.isfinite(amplitude) or not 0<amplitude<=100:raise ValueError('MW amplitude must be in (0,100]%.')
        automatic=bool(options.get('use_tracker_period',True))
        estimate=self.queue.tt.estimate_snv_rabi_period(amplitude) if automatic else None
        periods=mw_gate_periods(options.get('rabi_periods_ns',[368,384,400,416,432,448,464]),automatic,estimate)
        # Keep the notebook's raw result_0 metric, with standard initialization/CSR selection.
        values=self.setup_parameters.to_dict()
        values['measurement'].update(analyze_type='average',average_results=False)
        self._setup_parameters=SetupSnapshot(values)
        self.apply_measurement_settings()
        self.parameters=OrderedDict([
            ('sweeps',(range(sweeps),'slow')),('click_channel',([2],'slow')),
            ('MW_f',([round(frequency*1e6)],'slow')),('MW_amp',([amplitude],'slow')),
            ('SSR_state',([options.get('ssr_state','e1')],'slow')),
            ('axis',([options.get('axis','x')],'slow')),('cooldown_time',([5000],'slow')),
            ('gate',(['pi/2','pi'],'slow')),('Rabi_period',(periods,'slow')),
            ('init_state',(['e1','e2'],'slow'))])
        if self.parameters['SSR_state'][0] not in ('e1','e2'):raise ValueError('SSR state must be e1 or e2.')
        if self.parameters['axis'][0] not in ('x','y','-x','-y'):raise ValueError('Choose x, y, -x or -y axis.')
        self.expected_rows=4*len(periods)*sweeps
        self.number_of_simultaneous_measurements=1
        self.ret_mcas=self.mw_gate_sequence
        self.queue.gated_counter.readout_duration=1e6
        self.queue.gated_counter.set_n_values(mcas=None,sm=1,n_values=3*repetitions)
        self.file_notes=json.dumps(dict(options,effective_periods_ns=periods.tolist(),estimated_period_ns=estimate,
            actual_timings={gate:[mw_gate_duration_ns(p,gate) for p in periods] for gate in ('pi/2','pi')},
            preparation_pairing='Both preparations for each period before advancing',
            criterion='pi/2 minimizes preparation contrast; pi maximizes it; no overshoot'),indent=2)

    def configure_mw_gate_amplitude(self,options,sweeps,repetitions,frequency):
        e=self.setup_parameters.electron
        self._fine_source_run=options.get('timing_source_run')
        self.fine_durations={'pi':int(e.electron_pi_duration),'pi/2':int(e.electron_pi_half_duration)}
        self.fine_centers={'pi':float(e.electron_pi_opx_amp),'pi/2':float(e.electron_pi_half_opx_amp)}
        expected=options.get('expected_gate_durations')
        if expected is not None and expected!=self.fine_durations:
            raise ValueError('Tracker gate durations changed since stage 1. Requeue the fine calibration.')
        expected_amplitudes=options.get('expected_gate_amplitudes')
        if expected_amplitudes is not None and expected_amplitudes!=self.fine_centers:
            raise ValueError('Tracker gate amplitudes changed since stage 1. Requeue the fine calibration.')
        points=int(options.get('fine_points',21))
        self.fine_axes={gate:fine_mw_amplitude_axis(center,points) for gate,center in self.fine_centers.items()}
        values=self.setup_parameters.to_dict();values['measurement'].update(analyze_type='average',average_results=False)
        self._setup_parameters=SetupSnapshot(values);self.apply_measurement_settings()
        ssr=options.get('ssr_state','e1');axis=options.get('axis','x')
        if ssr not in ('e1','e2') or axis not in ('x','y','-x','-y'):raise ValueError('Invalid SSR state or MW axis.')
        self.parameters=OrderedDict([
            ('sweeps',(range(sweeps),'slow')),('click_channel',([2],'slow')),
            ('MW_f',([round(frequency*1e6)],'slow')),('SSR_state',([ssr],'slow')),
            ('axis',([axis],'slow')),('cooldown_time',([5000],'slow')),
            ('gate',(['pi/2','pi'],'slow')),('MW_amp_index',(list(range(points)),'slow')),
            ('init_state',(['e1','e2'],'slow'))])
        self.expected_rows=4*points*sweeps;self.number_of_simultaneous_measurements=1
        self.ret_mcas=self.mw_gate_sequence
        self.queue.gated_counter.readout_duration=1e6
        self.queue.gated_counter.set_n_values(mcas=None,sm=1,n_values=3*repetitions)
        self.file_notes=json.dumps(dict(options,fixed_durations_ns=self.fine_durations,
            baseline_amplitudes_percent=self.fine_centers,
            effective_amplitudes_percent={k:v.tolist() for k,v in self.fine_axes.items()},
            relative_span=.1,maximum_amplitude_percent=100,
            criterion='pi/2 minimum preparation difference; pi maximum; no overshoot'),indent=2)

    def fine_gate_frame(self):
        frame=self.data.df.copy()
        frame['MW_amp']=[float(self.fine_axes[row.gate][int(row.MW_amp_index)]) for row in frame.itertuples()]
        frame['pulse_duration_ns']=[self.fine_durations[g] for g in frame.gate]
        return frame

    def queue_fine_gate_stage(self,summary):
        options=dict(sweeps=len(self.parameters['sweeps']),repetitions=self._progress_repetitions,
            fine_points=self._fine_points,frequency_mhz=summary['frequency_mhz'],
            ssr_state=self.parameters['SSR_state'][0],axis=self.parameters['axis'][0],
            do_ple_refocus_A1=self.setup_parameters.ple_refocus.do_ple_refocus_A1,
            expected_gate_durations={g:s['duration_ns'] for g,s in summary['selected'].items()},
            expected_gate_amplitudes={g:summary['amplitude_percent'] for g in ('pi','pi/2')},
            timing_source_run=self.save_dir)
        try:
            self.queue.add_snv_calibration('mw_gate_amplitude',options)
        except Exception as exc:
            self.queue.log.exception('Gate timings saved but fine-stage queueing failed')
            self.emit(status=f'Gate timings saved; fine calibration was not queued: {exc}')

    def mw_gate_sequence(self,owner,current_iterator_df,sequence_name=None):
        ou=self.queue.nuclear_ops_opx_utils
        mcas=pc.MultiChSeq(name=sequence_name or 'MW gate timing calibration',awg=self.queue.awg,ou=ou)
        row=current_iterator_df.iloc[0]
        if self.kind=='mw_gate_amplitude':
            duration=self.fine_durations[row.gate]
            amplitude=float(self.fine_axes[row.gate][int(row.MW_amp_index)])
        else:
            duration=mw_gate_duration_ns(row.Rabi_period,row.gate)
            amplitude=float(row.MW_amp)
        with qua.program() as program:
            ou.init_program();sna.setup_laser_powers(mcas)
            qua.update_frequency('MW',int(row.MW_f))
            ou.pause(10_000)
            with qua.infinite_loop_(),qua.for_each_(ou.i_1,ou.get_fast_sweep_qua_array(0)):
                with qua.for_each_(ou.i_2,ou.get_fast_sweep_qua_array(1)):
                    sna.crc(mcas,set_laser_power=False)
                    sna.electron_init(mcas,row.init_state,set_laser_power=False)
                    sna.ssr(mcas,state='e2' if row.init_state=='e1' else 'e1',set_laser_power=False)
                    ou.pause(1000);qua.align()
                    ou.MW_pulse(duration_ns=duration,pulse=row.axis,amplitude=amplitude/100)
                    ou.pause(500)
                    sna.ssr(mcas,state=row.SSR_state,set_laser_power=False)
                    sna.csr(mcas,set_laser_power=False)
                    ou.pause('cooldown_time');qua.align()
        mcas.program=program
        return mcas

    def configure_ssr(self, options, sweeps, repetitions):
        from qudi.logic.recording_storage import MeasurementStorage
        from qudi.logic.transition_tracker_settings import SetupSnapshot
        # Raw traces are required even when the tracker's normal saving mode omits them.
        values=self.setup_parameters.to_dict()
        values['measurement'].update(analyze_type='average',average_results=False)
        self._setup_parameters=SetupSnapshot(values)
        MeasurementStorage(trace="external").apply(self)
        self.apply_measurement_settings()
        self.ssr_init_cut=bool(options.get('apply_init_cut',False))
        self.ssr_csr_cut=bool(options.get('apply_csr_cut',False))
        self.parameters=OrderedDict([
            ('sweeps',(range(sweeps),'slow')),('click_channel',([2],'slow')),
            ('SSR_state',(['e1','e2'],'slow')),('init_state',(['e1','e2'],'slow'))])
        self.expected_rows=4*sweeps
        self.number_of_simultaneous_measurements=1
        self.ret_mcas=self.ssr_sequence
        self.queue.gated_counter.readout_duration=1e6
        self.queue.gated_counter.set_n_values(mcas=None,sm=1,n_values=3*repetitions)
        self.file_notes=json.dumps(dict(options,protocol='Single SSR; both preparations and probe states',
            bright_rule='counts >= saved ssr.threshold',init_rule='counts < saved ssr.init_threshold',
            csr_rule='counts > saved csr.csr_threshold',preparation_assumed_perfect=True),indent=2)

    def ssr_sequence(self, owner, current_iterator_df, sequence_name=None):
        ou=self.queue.nuclear_ops_opx_utils
        mcas=pc.MultiChSeq(name=sequence_name or 'SSR fidelity calibration',awg=self.queue.awg,ou=ou)
        row=current_iterator_df.iloc[0]
        with qua.program() as program:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.pause(10_000)
            with qua.infinite_loop_(),qua.for_each_(ou.i_1,ou.get_fast_sweep_qua_array(0)):
                with qua.for_each_(ou.i_2,ou.get_fast_sweep_qua_array(1)):
                    sna.crc(mcas,set_laser_power=True)
                    sna.electron_init(mcas,row.init_state,set_laser_power=True)
                    sna.ssr(mcas,state='e2' if row.init_state=='e1' else 'e1',set_laser_power=True)
                    ou.pause(300)
                    sna.ssr(mcas,state=row.SSR_state,set_laser_power=True)
                    sna.csr(mcas,set_laser_power=True)
        mcas.program=program
        return mcas

    def ssr_results(self):
        from qudi.logic.ssr_fidelity_calibration import summarize_ssr
        samples={}
        for row in self.data.df.itertuples(index=False):
            if not isinstance(getattr(row,'trace',None),str):continue
            raw=np.load(os.path.join(self.save_dir,row.trace),allow_pickle=False)
            if raw.ndim!=1 or not raw.size or raw.size%3:
                raise ValueError('Invalid three-count SSR calibration trace')
            samples.setdefault((row.SSR_state,row.init_state),[]).append(raw.reshape(-1,3))
        return summarize_ssr({key:np.concatenate(chunks) for key,chunks in samples.items()},
            self.setup_parameters,self.ssr_init_cut,self.ssr_csr_cut)

    def configure_optical(self, options, params, sweeps, repetitions):
        self.optical_readout_source = options.get('readout_source', 'gated')
        if self.optical_readout_source not in ('gated', 'histogram', 'pulse_timing'):
            raise ValueError('Unknown optical readout source')
        timing_only = self.optical_timing_only
        limits = optical_power_limits(self.queue.power_calibration_logic)
        skipped_first = False
        if timing_only:
            powers = np.array([float(options.get('power_start_nw', limits[0]))])
            self.optical_timing_idle_ns = 10_000
            for key in ('init_state', 'SSR_state'):
                params.pop(key)
        else:
            skipped_first = bool(options.get('use_calibrated_limits', False))
            start, stop = limits if skipped_first else (options.get('power_start_nw', 100), options.get('power_stop_nw', 25000))
            powers = optical_power_axis(start, stop, options.get('intermediate_points', 48), options.get('spacing', 'squared'))
            if skipped_first:
                powers = powers[1:]  # Avoid the sometimes unreliable calibrated minimum.
            if len(powers) < 12:
                raise ValueError('Use at least 11 intermediate points when skipping the calibrated minimum.')
        tolerance = max(1e-6, limits[1]*1e-9)
        if not np.isfinite(powers).all() or powers.min() < limits[0]-tolerance or powers.max() > limits[1]+tolerance:
            raise ValueError(f"Power scan must stay inside the calibrated range {limits[0]:g} to {limits[1]:g} nW.")
        optical = self.setup_parameters.optical_pi_pulse
        self.optical_aom_gates = optical_aom_gates(optical)
        self.optical_aom_gate_ns = sum(length for _, length in self.optical_aom_gates)
        self.optical_ppg_trigger_ns = 16
        continuous_gate = optical_aom_gates(optical, split=False)[0][1]
        self.optical_collection_end_ns = max(continuous_gate, self.optical_ppg_trigger_ns,
                                           *(start + length for start, length in self.optical_aom_gates))
        params.update(Laser_620_pi_power=(powers, "slow"))
        self.parameters = params
        self.number_of_simultaneous_measurements = 1
        self.expected_rows = sweeps*len(powers)
        self.ret_mcas = self.optical_sequence
        from qudi.logic.recording_storage import MeasurementStorage
        self.optical_histogram_window_ns=(float(options.get('histogram_start_ns',220.)),float(options.get('histogram_stop_ns',245.)))
        if (self.optical_readout_source=='histogram' and
                (not np.isfinite(self.optical_histogram_window_ns).all() or
                 not 0<=self.optical_histogram_window_ns[0]<self.optical_histogram_window_ns[1])):
            raise ValueError('Histogram window must have 0 <= start < stop (ns after trigger)')
        record_shots = self.optical_readout_source == "histogram"
        MeasurementStorage(
            trace="external", histogram="acquisition" if record_shots else "run",
            raw_timetags=record_shots,
        ).apply(self)
        self.apply_measurement_settings()
        if timing_only:
            self.ana_trace.analyze_sequence = [['result', '>', 0, 1, 0, 1]]
        else:
            self.ana_trace.analyze_sequence[1][2] = 0
        self.queue.gated_counter.readout_duration = 1e6
        self.queue.gated_counter.set_n_values(mcas=None, sm=1, n_values=repetitions * len(self.ana_trace.analyze_sequence))
        recorded = dict(options, effective_power_nw=powers.tolist(),
            calibrated_limits_nw=limits, skipped_calibrated_minimum=skipped_first,
            pulse_shape_ppg=optical.pulse_shape_ppg, pulse_width_ppg=optical.pulse_width_ppg,
            pulse_delay_ppg=optical.pulse_delay_ppg, aom_gate_duration_ns=self.optical_aom_gate_ns,
            aom_gates_ns=self.optical_aom_gates, collection_end_ns=self.optical_collection_end_ns,
            ppg_trigger_duration_ns=self.optical_ppg_trigger_ns,
            pulse_spacing_ppg=optical.pulse_spacing_ppg,
            requested_aom_gate_duration_ns=optical.pulse_duration,
            aom_ttl_delay_ns=self.setup_parameters.digital_delays.laser_620_pi_aom,
            ppg_ttl_delay_ns=self.setup_parameters.digital_delays.laser_620_pi_ppg,
            counting_duration_ns=50, histogram_reference_lead_ns=OPTICAL_REFERENCE_LEAD_NS,
            readout_source=self.optical_readout_source, histogram_window_ns=list(self.optical_histogram_window_ns),
            do_ple_refocus_A1=self.do_ple_refocus_A1)
        self.file_notes = json.dumps(recorded, indent=2)
        self.emit(optical_settings=recorded)

    def optical_sequence(self, owner, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "Optical power Rabi", awg=self.queue.awg, ou=ou)
        row = current_iterator_df.iloc[0]
        timing_only = self.optical_timing_only
        with qua.program() as program:
            ou.init_program()
            if not timing_only:
                i = qua.declare(int)
                qua.assign(i, 5)
                sna.setup_laser_powers(mcas)
            ou.set_laser_power("Laser_620_pi", float(row.Laser_620_pi_power))
            ou.pause(10_000)
            with qua.infinite_loop_(), qua.for_each_(ou.i_1, ou.get_fast_sweep_qua_array(0)):
                with qua.for_each_(ou.i_2, ou.get_fast_sweep_qua_array(1)):
                    if not timing_only:
                        with qua.if_(i >= 5):
                            sna.crc(mcas, set_laser_power=False)
                            qua.assign(i, 0)
                            ou.pause(200)
                        sna.electron_init(mcas, row.init_state, set_laser_power=False)
                        sna.ssr(mcas, state="e2" if row.init_state == "e1" else "e1", set_laser_power=False)
                        ou.pause(100)
                    # Dedicated reference ahead of the pulse; preserve optical gate timing.
                    ou.hist_trigger()
                    if len(self.optical_aom_gates) == 2:
                        ppg_start_ns = OPTICAL_REFERENCE_LEAD_NS
                        qua.align()
                        gate_start_ns = ppg_start_ns + min(0, self.optical_aom_gates[0][0])
                        qua.wait(ou.duration_ns_to_qua(gate_start_ns), 'Gate_Trigger')
                    else:
                        ppg_start_ns = 0
                        ou.pause(OPTICAL_REFERENCE_LEAD_NS)
                        qua.align()
                    ou.gate_trigger()
                    ou.play_optical_pi_triggers(self.optical_aom_gates, ppg_start_ns,
                                                ppg_duration_ns=self.optical_ppg_trigger_ns)
                    qua.wait(ou.duration_ns_to_qua(ppg_start_ns + self.optical_collection_end_ns + 50),
                             'Memory_Trigger')
                    ou.memory_trigger()
                    if timing_only:
                        ou.pause(self.optical_timing_idle_ns)
                    else:
                        qua.assign(i, i+1)
                        qua.align()
                        sna.csr(mcas, set_laser_power=False)
        mcas.program = program
        return mcas

    @staticmethod
    def _validate_axis(values, minimum):
        if (values.ndim != 1 or values.size < minimum or not np.isfinite(values).all()
                or np.any(np.diff(values) <= 0)):
            raise ValueError(f"Need at least {minimum} finite, increasing scan values.")

    def sequence(self, owner, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "SnV calibration", awg=self.queue.awg, ou=ou)
        row = current_iterator_df.iloc[0]
        with qua.program() as program:
            ou.init_program()
            sna.setup_laser_powers(mcas)
            sweep = ou.get_fast_sweep_qua_array(0)

            ou.pause(10_000)
            with qua.infinite_loop_(), qua.for_each_(ou.i_1, sweep):
                frequency, frequency_qua = ou._get_value_from_key("MW_f")
                qua.update_frequency("MW", frequency if frequency_qua is None else frequency_qua)
                sna.crc(mcas, set_laser_power=False)
                sna.electron_init(mcas, row.init_state, set_laser_power=False)
                sna.ssr(mcas, state="e2" if row.init_state == "e1" else "e1", set_laser_power=False)
                ou.pause(500)
                qua.align()
                # MW_pulse expects ns; it performs the clock conversion itself.
                ou.MW_pulse(duration_ns="MW_pulse_len", amplitude=float(row.MW_amp)/100)
                qua.align()
                ou.pause(500)
                sna.ssr(mcas, state=row.SSR_state, set_laser_power=False)
                sna.csr(mcas, set_laser_power=False)
                ou.pause("cooldown_time")
        mcas.program = program
        return mcas

    def _analyze_optical_counts(self,data=None,ana_trace=None,start_idx=None):
        trace=self.ana_trace if ana_trace is None else ana_trace
        if trace.number_of_simultaneous_measurements!=1:
            raise ValueError('Optical calibration expects one simultaneous measurement')
        if self.optical_timing_only:
            counts = np.asarray(trace.trace)
            if counts.ndim != 1 or not counts.size:
                raise ValueError('Incomplete pulse timing trace')
            values = dict(events=int(counts.size), average_counts=float(counts.mean()), result_0=float(np.mean(counts > 0)))
        elif getattr(self,'optical_readout_source','gated')=='histogram':
            archive=getattr(self,'_optical_histogram_archive',None)
            if archive is None:raise RuntimeError('No completed per-point histogram available')
            summary=summarize_optical_histogram(archive,trace.analyze_sequence,self.optical_histogram_window_ns)
            values={k:summary[k] for k in ('events','average_counts','result_0')}
        else:
            values=summarize_optical_counts(trace.trace,trace.analyze_sequence)
        target=self.data if data is None else data
        target.set_observations([OrderedDict(values)],start_idx=start_idx)
        return False

    def analyze(self, *args, **kwargs):
        repeat = (self._analyze_optical_counts(*args,**kwargs) if self.kind=='optical_power'
                  else super().analyze(*args, **kwargs))
        if self.optical_timing_only:
            return repeat
        if not repeat and self.kind == "mw_gate_amplitude":
            self.emit(status="Fine amplitude scan at fixed gate durations",gate_amplitude_curves=summarize_mw_gate_amplitudes(self.fine_gate_frame()))
            return repeat
        if not repeat and self.kind == "mw_gate":
            self.emit(status="Acquiring pi/2 and pi calibration",gate_curves=summarize_mw_gate_timings(self.data.df))
            return repeat
        if not repeat and self.kind == "ssr":
            self.emit(status="Acquiring SSR calibration",ssr_results=self.ssr_results())
            return repeat
        if not repeat:
            columns = (["Laser_620_pi_power", "average_counts", "events"] if self.kind == "optical_power"
                       else ["MW_amp", "MW_pulse_len", "MW_f", "result_0"])
            self.emit(status="Acquiring", data=self.data.df[columns].copy(deep=True))
        return repeat

    def run_measurement(self, abort, **kwargs):
        self._begin_run_progress()
        self.emit(status="Acquiring pulse timing histogram" if self.optical_timing_only else "Acquiring", clear=True,
                  **({"progress": self._run_progress.snapshot()} if self._run_progress else {}))
        try:
            super().run_measurement(abort, **kwargs)
            self.queue.awg.stop_awgs()
            if abort.is_set():
                if self._run_progress is not None:
                    self.emit(progress=self._run_progress.update("stopped",0))
                self.emit(status="Pulse timing stopped" if self.optical_timing_only else "Stopped; calibration unchanged")
                return
            if self.optical_timing_only:
                if len(self.data.df) != self.expected_rows:
                    raise ValueError('Incomplete pulse timing acquisition')
                self._save_run_timing()
                if self._run_progress is not None:
                    self._run_progress.completed = self.expected_rows
                    self.emit(progress=self._run_progress.update('complete', 0))
                self.emit(status='Pulse timing histogram complete')
                return
            self.state = "run"
            if self._run_progress is not None:
                self.emit(progress=self._run_progress.update("fitting",0))
            frame = self.data.df
            observation = "average_counts" if self.kind == "optical_power" else "result_0"
            if len(frame) != self.expected_rows or (self.kind != "ssr" and not np.isfinite(frame[observation]).all()):
                raise ValueError("Incomplete scan; calibration unchanged.")
            if self.kind != "ssr" and "events" in frame and (frame.events <= 0).any():
                raise ValueError("Scan contains points with no valid events.")
            if self.kind == "mw_gate_amplitude":
                from datetime import datetime, timezone
                frame=self.fine_gate_frame()
                curves=summarize_mw_gate_amplitudes(frame)
                selected=select_mw_gate_amplitudes(curves)
                expected_sweeps=len(self.parameters['sweeps'])
                if any(len(g)!=len(self.parameters['MW_amp_index']) or (g.paired_sweeps!=expected_sweeps).any() for g in curves.values()):
                    raise ValueError('Incomplete fine-amplitude scan; tracker unchanged.')
                summary=dict(schema_version=1,timestamp_utc=datetime.now(timezone.utc).isoformat(),
                    source_run=self.save_dir,frequency_mhz=float(frame.MW_f.iloc[0])/1e6,
                    timing_source_run=self._fine_source_run,
                    fixed_durations_ns=self.fine_durations,baseline_amplitudes_percent=self.fine_centers,
                    relative_span=.1,selected=selected,curves={g:c.to_dict(orient='records') for g,c in curves.items()},
                    definition='Raw preparation contrast at fixed duration; not full gate fidelity',
                    setup_parameters=self.setup_parameters.to_dict())
                if abort.is_set():return
                frame.to_csv(os.path.join(self.save_dir,'fine_amplitude_acquisitions.csv'),index=False)
                with open(os.path.join(self.save_dir,'mw_gate_amplitudes.json'),'w',encoding='utf-8') as stream:
                    json.dump(summary,stream,indent=2)
                pi_amp,half_amp=self.queue.tt.save_mw_gate_amplitude_calibration(summary)
                boundary=' | Optimum at scan boundary.' if any(v['boundary'] for v in selected.values()) else ''
                self.emit(status=f'Saved fine gates: pi/2 {self.fine_durations["pi/2"]} ns at {half_amp:g}%; pi {self.fine_durations["pi"]} ns at {pi_amp:g}%.'+boundary,
                    gate_amplitude_curves=curves,gate_amplitude_selected=selected)
            elif self.kind == "mw_gate":
                from datetime import datetime, timezone
                curves=summarize_mw_gate_timings(frame)
                selected=select_mw_gate_timings(curves)
                # Final complete grid: every measured period has both preparations in every sweep.
                expected_sweeps=len(self.parameters['sweeps'])
                if any((g.paired_sweeps!=expected_sweeps).any() for g in curves.values()):
                    raise ValueError('Incomplete paired sweeps; gate timings unchanged.')
                summary=dict(schema_version=1,timestamp_utc=datetime.now(timezone.utc).isoformat(),
                    source_run=self.save_dir,amplitude_percent=float(frame.MW_amp.iloc[0]),
                    frequency_mhz=float(frame.MW_f.iloc[0])/1e6,selected=selected,
                    curves={gate:g.to_dict(orient='records') for gate,g in curves.items()},
                    definition='Raw paired-preparation population contrast, not full gate fidelity',
                    setup_parameters=self.setup_parameters.to_dict())
                if abort.is_set():return
                with open(os.path.join(self.save_dir,'mw_gate_timings.json'),'w',encoding='utf-8') as stream:
                    json.dump(summary,stream,indent=2)
                pi,half=self.queue.tt.save_mw_gate_timing_calibration(summary)
                boundary=' | Optimum at scan boundary: consider extending the scan.' if any(v['boundary'] for v in selected.values()) else ''
                self.emit(status=f'Saved actual OPX times: pi/2 {half} ns, pi {pi} ns at {summary["amplitude_percent"]:g}% MW amplitude.'+boundary,
                    gate_curves=curves,gate_selected=selected)
            elif self.kind == "ssr":
                from datetime import datetime, timezone

                from qudi.logic.ssr_fidelity_calibration import (
                    effective_settings,
                    save_latest,
                )
                if ("trace" not in frame or not frame.trace.map(lambda v:isinstance(v,str)).all()
                        or frame.trace.duplicated().any()
                        or len(frame.groupby(['SSR_state','init_state']))!=4
                        or not (frame.groupby(['SSR_state','init_state']).size()==self.expected_rows//4).all()):
                    raise ValueError('Incomplete/duplicate SSR acquisitions; latest calibration unchanged')
                results=self.ssr_results()
                if not all(r['complete'] for r in results.values()):
                    raise ValueError('Both probe states require nonempty selected data for both preparations')
                summary=dict(schema_version=1,timestamp_utc=datetime.now(timezone.utc).isoformat(),
                    source_run=self.save_dir,effective_settings=effective_settings(self.setup_parameters),
                    setup_parameters=self.setup_parameters.to_dict(),results=results,
                    selection=dict(apply_init_cut=self.ssr_init_cut,apply_csr_cut=self.ssr_csr_cut,
                        init_operator='<',init_threshold=self.setup_parameters.ssr.init_threshold,
                        csr_operator='>',csr_threshold=self.setup_parameters.csr.csr_threshold),
                    decision_rule=dict(bright_operator='>=',threshold=self.setup_parameters.ssr.threshold,
                        bright_answer='probed state',dark_answer='opposite state'),
                    protocol=dict(gates=['opposite-state init check','SSR','final CSR'],
                        init_check_duration_ns=self.setup_parameters.ssr.duration,wait_after_init_check_ns=300,
                        preparation_assumed_perfect=True,repetitions=self._progress_repetitions))
                if abort.is_set():return
                # Write full run result before publishing the latest reusable calibration.
                with open(os.path.join(self.save_dir,'ssr_fidelity_result.json'),'w',encoding='utf-8') as stream:
                    json.dump(summary,stream,indent=2,allow_nan=False)
                save_latest(self.queue.tt.log_folder,summary)
                self.emit(status='SSR fidelity calibration saved for both probe states',ssr_results=results)
            elif self.kind == "optical_power":
                # Average counts are conditional on the preparation/CSR checks.
                # Weight sweep averages by the actual accepted number of trials.
                grouped = frame.assign(total=frame.average_counts*frame.events).groupby("Laser_620_pi_power")
                averaged = grouped.total.sum()/grouped.events.sum()
                fit = fit_optical_power_sine(averaged.index.to_numpy(), averaged.to_numpy())
                if abort.is_set():
                    self.emit(status="Stopped; fit not published")
                    return
                pi_power = self.queue.tt.save_optical_rabi_calibration(
                    fit, optical_power_limits(self.queue.power_calibration_logic),
                    source_run=self.save_dir, init_state=str(frame.init_state.iloc[0]),
                    pulse_shape_ppg=self.setup_parameters.optical_pi_pulse.pulse_shape_ppg,
                    pulse_width_ppg=self.setup_parameters.optical_pi_pulse.pulse_width_ppg,
                    pulse_delay_ppg=self.setup_parameters.optical_pi_pulse.pulse_delay_ppg,
                    pulse_spacing_ppg=self.setup_parameters.optical_pi_pulse.pulse_spacing_ppg,
                    aom_gate_duration_ns=self.optical_aom_gate_ns,
                    aom_gates_ns=self.optical_aom_gates,
                    ppg_trigger_duration_ns=self.optical_ppg_trigger_ns,
                    aom_ttl_delay_ns=self.setup_parameters.digital_delays.laser_620_pi_aom,
                    readout_source=getattr(self,'optical_readout_source','gated'),
                    histogram_window_ns=list(self.optical_histogram_window_ns),
                    histogram_detector_channel=getattr(self,'_optical_histogram_detector_channel',None))
                percent = self.queue.tt.setup_parameters.optical_pi_pulse.pi_power_percent
                self.emit(status=f"Decaying sine fit R²={fit.r_squared:.3f}; saved pi power {pi_power:.6g} nW ({percent:g}%)",
                          fits={"Optical power": fit})
                summary = dict(frequency_per_sqrt_nw=fit.frequency, error_per_sqrt_nw=fit.error,
                               model="offset + exp(-decay*(sqrt(P)-x_min)) * sine_with_free_phase",
                               decay_per_sqrt_nw=fit.decay_per_sqrt_nw,
                               decay_error_per_sqrt_nw=fit.decay_error_per_sqrt_nw,
                               period_sqrt_nw=1/fit.frequency, pi_power_percent=percent,
                               pi_power_nw=pi_power,
                               r_squared=fit.r_squared, sqrt_power=fit.x.tolist(),
                               average_counts=fit.y.tolist(), fit_sqrt_power=fit.fit_x.tolist(),
                               fit_counts=fit.fit_y.tolist(),
                               readout_source=getattr(self,'optical_readout_source','gated'),
                               histogram_window_ns=list(self.optical_histogram_window_ns),
                               histogram_detector_channel=getattr(self,'_optical_histogram_detector_channel',None))
            elif self.kind == "odmr":
                averaged = frame.groupby("MW_f").result_0.mean().sort_index()
                fit = fit_odmr(averaged.index.to_numpy()/1e6, averaged.to_numpy())
                if abort.is_set():
                    self.emit(status="Stopped; calibration unchanged")
                    return
                self.queue.tt.update_snv_frequency(fit.frequency)
                self.emit(status=f"Saved e1 ↔ e2: {fit.frequency:.6f} ± {fit.error:.6f} MHz",
                          fits={"e1 ↔ e2": fit})
                summary = dict(frequency_mhz=fit.frequency, error_mhz=fit.error, r_squared=fit.r_squared)
            else:
                amplitude, omega, fits = rabi_calibration(frame)
                if abort.is_set():
                    self.emit(status="Stopped; calibration unchanged")
                    return
                rp = self.queue.tt.save_snv_rabi_calibration(amplitude, omega)
                sample = np.linspace(amplitude.min(), amplitude.max(), 300)
                self.emit(status="Saved e1 ↔ e2 Rabi calibration from time sweeps", fits=fits,
                          amplitude=amplitude, omega=omega, interpolation_x=sample,
                          interpolation_y=rp.omega(amplitude=sample))
                summary = {str(a): dict(amplitude_percent=a, frequency_mhz=f.frequency,
                                        error_mhz=f.error, r_squared=f.r_squared)
                           for a, f in fits.items()}
            with open(os.path.join(self.save_dir, "calibration_fit.json"), "w", encoding="utf-8") as stream:
                json.dump(summary, stream, indent=2)
            self._save_run_timing()
            if self._run_progress is not None:
                self._run_progress.completed = self.expected_rows
                self.emit(progress=self._run_progress.update("complete",0))
            if self.kind=='mw_gate' and self._fine_after_timing and not abort.is_set():
                self.queue_fine_gate_stage(summary)
        except Exception as exc:
            self.queue.log.exception("SnV calibration failed")
            self.report_data_progress("failed", message=str(exc))
            self.emit(status=f"Failed: {exc}")
            abort.set()
        finally:
            if abort.is_set() and self._run_progress is not None and self._run_progress.phase != "failed":
                self.emit(progress=self._run_progress.update("stopped",0))
            try:
                self.queue.awg.stop_awgs()
            finally:
                self.state = "idle"

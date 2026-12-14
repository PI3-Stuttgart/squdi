from pathlib import Path
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8').replace('select_mw_gate_timings\n','select_mw_gate_timings, fine_mw_amplitude_axis, summarize_mw_gate_amplitudes, select_mw_gate_amplitudes\n',1)
s=s.replace('"ssr", "mw_gate")','"ssr", "mw_gate", "mw_gate_amplitude")',1)
s=s.replace('        if self.kind == "mw_gate":\n            self.configure_mw_gate', '''        if self.kind == "mw_gate_amplitude":
            self.configure_mw_gate_amplitude(options,sweeps,repetitions,frequency)
            return
        if self.kind == "mw_gate":
            self.configure_mw_gate''',1)
s=s.replace('    def configure_mw_gate(self,options,sweeps,repetitions,frequency):\n        amplitude=', '''    def configure_mw_gate(self,options,sweeps,repetitions,frequency):
        self._fine_after_timing=bool(options.get('fine_after_timing',False))
        self._fine_points=int(options.get('fine_points',21))
        fine_mw_amplitude_axis(50,self._fine_points) # validate before starting the first stage
        amplitude=''',1)
pos=s.index('    def mw_gate_sequence(')
s=s[:pos]+'''    def configure_mw_gate_amplitude(self,options,sweeps,repetitions,frequency):
        e=self.setup_parameters.electron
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

'''+s[pos:]
s=s.replace('        duration=mw_gate_duration_ns(row.Rabi_period,row.gate)\n        with qua.program()', '''        if self.kind=='mw_gate_amplitude':
            duration=self.fine_durations[row.gate]
            amplitude=float(self.fine_axes[row.gate][int(row.MW_amp_index)])
        else:
            duration=mw_gate_duration_ns(row.Rabi_period,row.gate)
            amplitude=float(row.MW_amp)
        with qua.program()''',1)
s=s.replace('ou.MW_pulse(duration_ns=duration,pulse=row.axis,amplitude=float(row.MW_amp)/100)','ou.MW_pulse(duration_ns=duration,pulse=row.axis,amplitude=amplitude/100)',1)
s=s.replace('        if not repeat and self.kind == "mw_gate":','''        if not repeat and self.kind == "mw_gate_amplitude":
            self.emit(status="Fine amplitude scan at fixed gate durations",gate_amplitude_curves=summarize_mw_gate_amplitudes(self.fine_gate_frame()))
            return repeat
        if not repeat and self.kind == "mw_gate":''',1)
s=s.replace('            if self.kind == "mw_gate":\n                from datetime', '''            if self.kind == "mw_gate_amplitude":
                from datetime import datetime,timezone
                frame=self.fine_gate_frame()
                curves=summarize_mw_gate_amplitudes(frame)
                selected=select_mw_gate_amplitudes(curves)
                expected_sweeps=len(self.parameters['sweeps'])
                if any(len(g)!=len(self.parameters['MW_amp_index']) or (g.paired_sweeps!=expected_sweeps).any() for g in curves.values()):
                    raise ValueError('Incomplete fine-amplitude scan; tracker unchanged.')
                summary=dict(schema_version=1,timestamp_utc=datetime.now(timezone.utc).isoformat(),
                    source_run=self.save_dir,frequency_mhz=float(frame.MW_f.iloc[0])/1e6,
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
                from datetime''',1)
s=s.replace('                self.emit(progress=self._run_progress.update("complete",0))\n        except Exception as exc:', '''                self.emit(progress=self._run_progress.update("complete",0))
            if self.kind=='mw_gate' and self._fine_after_timing and not abort.is_set():
                self.queue_fine_gate_stage(summary)
        except Exception as exc:''',1)
p.write_text(s,encoding='utf-8')
p=Path('logic/queue/queue_logic.py');s=p.read_text(encoding='utf-8').replace('"mw_gate": "SnV_MW_gate_timing_calibration"}', '"mw_gate": "SnV_MW_gate_timing_calibration", "mw_gate_amplitude": "SnV_MW_gate_amplitude_calibration"}').replace('"SnV_MW_gate_timing_calibration": "mw_gate"}', '"SnV_MW_gate_timing_calibration": "mw_gate", "SnV_MW_gate_amplitude_calibration": "mw_gate_amplitude"}');p.write_text(s,encoding='utf-8')
Path('UserScripts/Qinu/SnV_MW_gate_amplitude_calibration.py').write_text('''"""Fine MW amplitude calibration at fixed, independently saved pi/2 and pi times."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('mw_gate_amplitude',__file__)

def run_fun(abort,**kwargs):
    queue=kwargs.pop('queue')
    nuclear.start_calibration(abort,queue,**kwargs)
''',encoding='utf-8')

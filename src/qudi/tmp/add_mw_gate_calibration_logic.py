from pathlib import Path
p=Path('logic/snv_calibration.py');s=p.read_text(encoding='utf-8');s+='''

def mw_gate_duration_ns(rabi_period_ns, gate):
    """Physical played duration, including the historical OPX floor-to-4-ns conversion."""
    period=float(rabi_period_ns)
    if gate not in ('pi','pi/2') or not np.isfinite(period) or period<80:
        raise ValueError('Gate must be pi or pi/2 and full Rabi period at least 80 ns.')
    return int(period/(2 if gate=='pi' else 4)/4)*4


def mw_gate_periods(manual_periods, automatic=False, estimated_period_ns=None):
    if automatic:
        if estimated_period_ns is None or not np.isfinite(estimated_period_ns):
            raise ValueError('A finite estimated Rabi period is required for automatic centering.')
        center=int(round(float(estimated_period_ns)/16)*16)
        periods=center+16*np.arange(-3,4)
    else:
        periods=np.asarray(manual_periods,dtype=float)
    if (periods.ndim!=1 or len(periods)<3 or len(periods)>501 or not np.isfinite(periods).all()
            or np.any(periods<80) or np.any(periods%4) or np.any(np.diff(periods)<16)):
        raise ValueError('Choose 3 to 501 rising periods >=80 ns, on a 4 ns grid and at least 16 ns apart. '
                         'For an automatic scan the entire -3 to +3 range must be valid.')
    return periods.astype(int)


def summarize_mw_gate_timings(frame):
    """Event-weighted paired-preparation contrasts, with descriptive propagated SE."""
    import pandas as pd
    curves={}
    for gate in ('pi/2','pi'):
        group=frame.loc[frame.gate.eq(gate)].copy()
        valid=np.isfinite(group.result_0)&group.result_0.between(0,1)&np.isfinite(group.events)&group.events.gt(0)
        group=group.loc[valid]
        if group.duplicated(['sweeps','Rabi_period','init_state']).any():
            raise ValueError('Duplicate gate/preparation/period acquisitions.')
        if group.empty:
            curves[gate]=pd.DataFrame();continue
        paired=group.pivot(index=['sweeps','Rabi_period'],columns='init_state',values='result_0')
        if not {'e1','e2'}.issubset(paired):
            curves[gate]=pd.DataFrame();continue
        paired=paired.dropna(subset=['e1','e2'])
        group=group.loc[pd.MultiIndex.from_frame(group[['sweeps','Rabi_period']]).isin(paired.index)]
        output=[]
        for period,g in group.groupby('Rabi_period'):
            means=[];errors=[];counts=[]
            for state in ('e1','e2'):
                a=g.loc[g.init_state.eq(state)]
                n=float(a.events.sum());mean=float(np.sum(a.result_0*a.events)/n)
                sem=float(a.result_0.std(ddof=1)/np.sqrt(len(a))) if len(a)>1 else 0.
                means.append(mean);counts.append(int(n))
                errors.append(max(np.sqrt(mean*(1-mean)/n),sem))
            output.append(dict(Rabi_period=int(period),duration_ns=mw_gate_duration_ns(period,gate),
                result_e1=means[0],result_e2=means[1],difference=abs(means[0]-means[1]),
                difference_se=float(np.hypot(*errors)),e1_events=counts[0],e2_events=counts[1],
                paired_sweeps=int(g.sweeps.nunique())))
        curves[gate]=pd.DataFrame(output).sort_values('Rabi_period') if output else pd.DataFrame()
    return curves


def select_mw_gate_timings(curves):
    selected={}
    for gate in ('pi/2','pi'):
        g=curves.get(gate)
        if g is None or len(g)<3 or not np.isfinite(g[['difference','difference_se']].to_numpy()).all():
            raise ValueError('Need at least three complete paired periods for both pi and pi/2 gates.')
        g=g.sort_values('Rabi_period').reset_index(drop=True)
        if np.ptp(g.difference.to_numpy())<1e-12:
            raise ValueError(f'{gate} contrast is constant; no timing optimum is resolved.')
        index=int(g.difference.idxmin() if gate=='pi/2' else g.difference.idxmax())
        row=g.iloc[index]
        selected[gate]=dict(rabi_period_ns=int(row.Rabi_period),duration_ns=int(row.duration_ns),
            difference=float(row.difference),difference_se=float(row.difference_se),
            result_e1=float(row.result_e1),result_e2=float(row.result_e2),
            criterion='minimum preparation difference' if gate=='pi/2' else 'maximum preparation difference',
            boundary=bool(index in (0,len(g)-1)))
    return selected
''';p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8');s=s.replace('CalibrationRunProgress\n','CalibrationRunProgress, mw_gate_periods, mw_gate_duration_ns, summarize_mw_gate_timings, select_mw_gate_timings\n',1)
s=s.replace('"optical_power", "ssr")','"optical_power", "ssr", "mw_gate")',1)
s=s.replace('        state = options.get("init_state", "e1")','''        if self.kind == "mw_gate":
            self.configure_mw_gate(options,sweeps,repetitions,frequency)
            return
        state = options.get("init_state", "e1")''',1)
pos=s.index('    def configure_ssr(')
s=s[:pos]+'''    def configure_mw_gate(self,options,sweeps,repetitions,frequency):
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

    def mw_gate_sequence(self,owner,current_iterator_df,sequence_name=None):
        ou=self.queue.nuclear_ops_opx_utils
        mcas=pc.MultiChSeq(name=sequence_name or 'MW gate timing calibration',awg=self.queue.awg,ou=ou)
        row=current_iterator_df.iloc[0]
        duration=mw_gate_duration_ns(row.Rabi_period,row.gate)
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
                    ou.MW_pulse(duration_ns=duration,pulse=row.axis,amplitude=float(row.MW_amp)/100)
                    ou.pause(500)
                    sna.ssr(mcas,state=row.SSR_state,set_laser_power=False)
                    sna.csr(mcas,set_laser_power=False)
                    ou.pause('cooldown_time');qua.align()
        mcas.program=program
        return mcas

'''+s[pos:]
s=s.replace('        if not repeat and self.kind == "ssr":','''        if not repeat and self.kind == "mw_gate":
            self.emit(status="Acquiring pi/2 and pi calibration",gate_curves=summarize_mw_gate_timings(self.data.df))
            return repeat
        if not repeat and self.kind == "ssr":''',1)
s=s.replace('            if self.kind == "ssr":\n                from datetime', '''            if self.kind == "mw_gate":
                from datetime import datetime,timezone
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
                from datetime''',1)
p.write_text(s,encoding='utf-8')
Path('UserScripts/Qinu/SnV_MW_gate_timing_calibration.py').write_text('''"""Calibrate independent pi/2 and pi durations from paired preparation contrast."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('mw_gate',__file__)

def run_fun(abort,**kwargs):
    queue=kwargs.pop('queue')
    nuclear.start_calibration(abort,queue,**kwargs)
''',encoding='utf-8')
p=Path('logic/queue/queue_logic.py');s=p.read_text(encoding='utf-8').replace('"ssr": "SnV_SSR_fidelity_calibration"}', '"ssr": "SnV_SSR_fidelity_calibration", "mw_gate": "SnV_MW_gate_timing_calibration"}').replace('"SnV_SSR_fidelity_calibration": "ssr"}', '"SnV_SSR_fidelity_calibration": "ssr", "SnV_MW_gate_timing_calibration": "mw_gate"}');p.write_text(s,encoding='utf-8')

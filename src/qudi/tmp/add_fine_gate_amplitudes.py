from pathlib import Path
p=Path('logic/transition_tracker_settings.py');s=p.read_text(encoding='utf-8');s=s.replace('        "electron_pi_half_duration": ns(52),','''        "electron_pi_half_duration": ns(52),
        "electron_pi_opx_amp": Setting(100.0, "%", 0.000001, 100),
        "electron_pi_half_opx_amp": Setting(100.0, "%", 0.000001, 100),''',1)
s=s.replace('            if migrated:self.snapshot().save(self.path)','''            for name in ('electron_pi_opx_amp','electron_pi_half_opx_amp'):
                if name not in electron:
                    self._values['electron'][name]=self._values['electron']['electron_rabi_opx_amp']
                    migrated=True
            if migrated:self.snapshot().save(self.path)''',1);p.write_text(s,encoding='utf-8')
p=Path('UserScripts/helpers/snippets_awg_OPX.py');s=p.read_text(encoding='utf-8');s=s.replace('            pulse_duration = params.electron_pi_duration\n            divisor','            pulse_duration = params.electron_pi_duration\n            gate_amplitude = params.electron_pi_opx_amp\n            divisor',1).replace('            pulse_duration = params.electron_pi_half_duration\n            divisor','            pulse_duration = params.electron_pi_half_duration\n            gate_amplitude = params.electron_pi_half_opx_amp\n            divisor',1)
s=s.replace('    if duration_ns is not None:\n        pulse_duration', '    if electron_rabi_opx_amp is not None:\n        gate_amplitude = electron_rabi_opx_amp\n    if duration_ns is not None:\n        pulse_duration',1)
s=s.replace('ou.MW_pulse(duration_ns=pulse_duration, pulse=pulse, amplitude=params.electron_rabi_opx_amp/100)','ou.MW_pulse(duration_ns=pulse_duration, pulse=pulse, amplitude=gate_amplitude/100)',1)
s=s.replace('Defaults use independent saved pi/pi-half durations (physical ns).','Defaults use independent saved pi/pi-half durations (physical ns) and amplitudes.',1);p.write_text(s,encoding='utf-8')
p=Path('logic/transition_tracker.py');s=p.read_text(encoding='utf-8');s=s.replace('            "electron_rabi_opx_amp": amplitude_percent,\n            "electron_pi_duration"','            "electron_rabi_opx_amp": amplitude_percent,\n            "electron_pi_opx_amp": amplitude_percent,\n            "electron_pi_half_opx_amp": amplitude_percent,\n            "electron_pi_duration"',1)
s=s.replace('''            electron_pi_duration=pi,electron_pi_half_duration=half,
            electron_rabi_period=4*half)})''','''            electron_pi_duration=pi,electron_pi_half_duration=half,
            electron_pi_opx_amp=amplitude,electron_pi_half_opx_amp=amplitude,
            electron_rabi_period=4*half)})''',1)
s+='''

    def save_mw_gate_amplitude_calibration(self, summary):
        """Save the two independent amplitudes; hold their calibrated durations fixed."""
        from qudi.logic.transition_tracker_settings import atomic_json
        selected=summary['selected']
        if set(selected)!={'pi','pi/2'}:raise ValueError('Both gates require a completed fine calibration.')
        pi=validate('electron','electron_pi_duration',selected['pi']['duration_ns'])
        half=validate('electron','electron_pi_half_duration',selected['pi/2']['duration_ns'])
        pi_amp=validate('electron','electron_pi_opx_amp',selected['pi']['amplitude_percent'])
        half_amp=validate('electron','electron_pi_half_opx_amp',selected['pi/2']['amplitude_percent'])
        atomic_json(os.path.join(self.log_folder,'snv_mw_gate_amplitudes.json'),summary)
        self.update_setup_parameters({'electron':dict(electron_pi_duration=pi,electron_pi_half_duration=half,
            electron_pi_opx_amp=pi_amp,electron_pi_half_opx_amp=half_amp)})
        return pi_amp,half_amp
''';p.write_text(s,encoding='utf-8')
p=Path('gui/transition_tracker/setup_parameters.py');s=p.read_text(encoding='utf-8');s=s.replace('                elif key == ("electron", "electron_rabi_period"):', '''                elif key == ("electron", "electron_pi_opx_amp"):
                    label = "Pi gate MW amplitude"
                elif key == ("electron", "electron_pi_half_opx_amp"):
                    label = "Pi/2 gate MW amplitude"
                elif key == ("electron", "electron_rabi_opx_amp"):
                    label = "Coarse/calibration MW amplitude"
                elif key == ("electron", "electron_rabi_period"):''',1);p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration.py');s=p.read_text(encoding='utf-8')
s=s.replace('def summarize_mw_gate_timings(frame):','def _summarize_mw_gate_contrast(frame, axis):',1)
a=s.index('def _summarize_mw_gate_contrast(');b=s.index('\n\ndef select_mw_gate_timings(',a)
block=s[a:b].replace("['sweeps','Rabi_period','init_state']","['sweeps',axis,'init_state']").replace("['sweeps','Rabi_period']","['sweeps',axis]").replace("group.groupby('Rabi_period')","group.groupby(axis)")
block=block.replace("output.append(dict(Rabi_period=int(period),duration_ns=mw_gate_duration_ns(period,gate),", """duration=(mw_gate_duration_ns(period,gate) if axis=='Rabi_period' else int(g.pulse_duration_ns.iloc[0]))
            if axis!='Rabi_period' and g.pulse_duration_ns.nunique()!=1:
                raise ValueError('Fine calibration must hold the gate duration fixed.')
            output.append(dict(**{axis:int(period) if axis=='Rabi_period' else float(period)},duration_ns=duration,""")
block=block.replace(".sort_values('Rabi_period') if output", ".sort_values(axis) if output")
s=s[:a]+block+s[b:]
s+='''

def summarize_mw_gate_timings(frame):
    return _summarize_mw_gate_contrast(frame,'Rabi_period')


def fine_mw_amplitude_axis(center_percent, points=21, relative_span=.1):
    """Relative +/-10% by default, capped at 100%, always including the baseline."""
    center=float(center_percent);n=int(points)
    if not np.isfinite(center) or not 0<center<=100:raise ValueError('Baseline amplitude must be in (0,100]%.')
    if n!=points or not 5<=n<=101 or n%2!=1:raise ValueError('Fine amplitude points must be odd, from 5 to 101.')
    if not np.isfinite(relative_span) or not 0<relative_span<1:raise ValueError('Relative amplitude span must lie in (0,1).')
    low=center*(1-relative_span);high=min(100.,center*(1+relative_span))
    if np.isclose(high,center,rtol=0,atol=1e-12):return np.linspace(low,center,n)
    half=n//2
    return np.r_[np.linspace(low,center,half+1),np.linspace(center,high,half+1)[1:]]


def summarize_mw_gate_amplitudes(frame):
    return _summarize_mw_gate_contrast(frame,'MW_amp')


def select_mw_gate_amplitudes(curves):
    selected={}
    for gate in ('pi/2','pi'):
        g=curves.get(gate)
        if g is None or len(g)<3 or not np.isfinite(g[['difference','difference_se']].to_numpy()).all():
            raise ValueError('Both gates need complete fine-amplitude contrast curves.')
        g=g.sort_values('MW_amp').reset_index(drop=True)
        if g.duration_ns.nunique()!=1:raise ValueError('Fine scan changed the fixed gate duration.')
        if np.ptp(g.difference.to_numpy())<1e-12:raise ValueError(f'{gate} contrast is constant; amplitude optimum unresolved.')
        index=int(g.difference.idxmin() if gate=='pi/2' else g.difference.idxmax());row=g.iloc[index]
        selected[gate]=dict(amplitude_percent=float(row.MW_amp),duration_ns=int(row.duration_ns),
            difference=float(row.difference),difference_se=float(row.difference_se),
            result_e1=float(row.result_e1),result_e2=float(row.result_e2),
            boundary=bool(index in (0,len(g)-1)))
    return selected
''';p.write_text(s,encoding='utf-8')

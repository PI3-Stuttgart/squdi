from pathlib import Path
p=Path('logic/transition_tracker_settings.py');s=p.read_text(encoding='utf-8');s=s.replace('        "electron_rabi_period": ns(208, minimum=80, step=16),','''        "electron_rabi_period": ns(208, minimum=80, step=16),
        "electron_pi_duration": ns(104),
        "electron_pi_half_duration": ns(52),''',1)
s=s.replace('            self._values = self._merged(document["parameters"])','''            self._values = self._merged(document["parameters"])
            electron=document["parameters"].get("electron",{})
            migrated=False
            for name,divisor in (("electron_pi_duration",2),("electron_pi_half_duration",4)):
                if name not in electron:
                    period=self._values['electron']['electron_rabi_period']
                    self._values['electron'][name]=validate('electron',name,int(period/divisor/4)*4)
                    migrated=True
            if migrated:self.snapshot().save(self.path)''',1);p.write_text(s,encoding='utf-8')
p=Path('UserScripts/helpers/snippets_awg_OPX.py');s=p.read_text(encoding='utf-8');s=s.replace('    align_elements: bool = True,\n):\n    """Play a gate,','    align_elements: bool = True,\n    duration_ns: int | str | None = None,\n):\n    """Play a gate,',1)
s=s.replace('    Inside an MW-only strict-timing block use','''    Defaults use independent saved pi/pi-half durations (physical ns).
    An explicit duration overrides them. An explicit electron_rabi_period is
    retained only as a legacy calibration-sweep override and is quantized to 4 ns.
    Inside an MW-only strict-timing block use''',1)
s=s.replace('''        case Gate.pi:
            pulse_duration = params.electron_rabi_period / 2
        case Gate.pi_half:
            pulse_duration = params.electron_rabi_period / 4''','''        case Gate.pi:
            pulse_duration = params.electron_pi_duration
            divisor = 2
        case Gate.pi_half:
            pulse_duration = params.electron_pi_half_duration
            divisor = 4''',1)
s=s.replace('    pulse = axis.value if isinstance(axis, QubitAxis) else axis\n', '''    if duration_ns is not None:
        pulse_duration = duration_ns
    elif electron_rabi_period is not None:
        pulse_duration = int(electron_rabi_period/divisor/4)*4
    if isinstance(pulse_duration,(int,float)) and (pulse_duration<20 or pulse_duration%4):
        raise ValueError("Electron gate duration must be >=20 ns on the 4 ns clock grid.")
    pulse = axis.value if isinstance(axis, QubitAxis) else axis
''',1)
p.write_text(s,encoding='utf-8')
p=Path('UserScripts/Qinu/spin_photon_corr_MW.py');s=p.read_text(encoding='utf-8').replace('ou.setup_parameters.electron.electron_rabi_period / 4 <= 16','min(ou.setup_parameters.electron.electron_pi_half_duration, ou.setup_parameters.electron.electron_pi_duration) <= 16').replace('"pi/2", electron_rabi_period=384, align_elements=False','"pi/2", align_elements=False');p.write_text(s,encoding='utf-8')
p=Path('UserScripts/Qinu/T1_MW.py');s=p.read_text(encoding='utf-8').replace('nuclear.setup_parameters.electron.electron_rabi_period // 2','nuclear.setup_parameters.electron.electron_pi_duration');p.write_text(s,encoding='utf-8')
p=Path('logic/transition_tracker.py');s=p.read_text(encoding='utf-8');s=s.replace('''            "electron_rabi_opx_amp": amplitude_percent,
        }})
        return period''','''            "electron_rabi_opx_amp": amplitude_percent,
            "electron_pi_duration": period//2,
            "electron_pi_half_duration": period//4,
        }})
        return period''',1)
s+='''

    def estimate_snv_rabi_period(self, amplitude_percent):
        """Estimate a full period at the requested amplitude without assuming linearity."""
        amplitude_percent=float(amplitude_percent)
        if not np.isfinite(amplitude_percent) or not 0<amplitude_percent<=100:
            raise ValueError('MW amplitude must be in (0,100] percent.')
        rp=self.rabi_parameters.get('snv_e1_e2')
        if rp is None:
            if np.isclose(amplitude_percent,self.setup_parameters.electron.electron_rabi_opx_amp):
                return float(self.setup_parameters.electron.electron_rabi_period)
            raise ValueError('No measured amplitude-to-Rabi calibration. Use a manual period list or calibrate MW Rabi first.')
        data=pd.read_csv(os.path.join(self.log_folder,'snv_e1_e2_rabi.dat'),sep='\\t')
        amplitude=amplitude_percent/100
        if not data.amp0.min()<=amplitude<=data.amp0.max():
            raise ValueError('Requested MW amplitude is outside the measured Rabi calibration range.')
        frequency=float(np.asarray(rp.omega(amplitude=[amplitude])).ravel()[0])
        if not np.isfinite(frequency) or frequency<=0:raise ValueError('No positive measured Rabi frequency at this amplitude.')
        return 1000/frequency

    def save_mw_gate_timing_calibration(self, summary):
        """Publish both gates together, setting the shared amplitude and physical durations."""
        from qudi.logic.transition_tracker_settings import atomic_json
        selected=summary['selected']
        if set(selected)!={'pi','pi/2'}:raise ValueError('Both pi and pi/2 calibrations are required.')
        amplitude=validate('electron','electron_rabi_opx_amp',float(summary['amplitude_percent']))
        pi=validate('electron','electron_pi_duration',int(selected['pi']['duration_ns']))
        half=validate('electron','electron_pi_half_duration',int(selected['pi/2']['duration_ns']))
        # Preserve the full measured record; gate durations need not be in a 2:1 ratio.
        atomic_json(os.path.join(self.log_folder,'snv_mw_gate_timings.json'),summary)
        self.update_setup_parameters({'electron':dict(electron_rabi_opx_amp=amplitude,
            electron_pi_duration=pi,electron_pi_half_duration=half)})
        return pi,half
''';p.write_text(s,encoding='utf-8')
p=Path('gui/transition_tracker/setup_parameters.py');s=p.read_text(encoding='utf-8');s=s.replace('                elif key == ("ssr", "threshold"):', '''                elif key == ("electron", "electron_pi_duration"):
                    label = "Pi gate duration (actual OPX timing)"
                elif key == ("electron", "electron_pi_half_duration"):
                    label = "Pi/2 gate duration (actual OPX timing)"
                elif key == ("ssr", "threshold"):''',1)
s=s.replace('                "(16 ns and 1% steps).")','''                f"(16 ns and 1% steps). Seed gate times: pi/2={period//4} ns, pi={period//2} ns. "
                "Use the MW gate-timing calibration tab to optimize these independently.")''',1)
p.write_text(s,encoding='utf-8')

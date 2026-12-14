from pathlib import Path
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8');s=s.replace("        manual=[float(v.strip()) for v in self.periods.text().split(',') if v.strip()]\n        return mw_gate_periods", "        manual=[] if automatic else [float(v.strip()) for v in self.periods.text().split(',') if v.strip()]\n        return mw_gate_periods",1)
s=s.replace("            self.scan_periods() # validate now; automatic estimate is resolved again at run start\n            options=", "            periods=self.scan_periods() # automatic estimate is resolved again at run start\n            options=",1)
s=s.replace("                rabi_periods_ns=[float(v.strip()) for v in self.periods.text().split(',') if v.strip()],", "                rabi_periods_ns=periods.tolist(),",1)
p.write_text(s,encoding='utf-8')
p=Path('tests/test_mw_gate_timing_calibration.py');s=p.read_text(encoding='utf-8');s=s.replace("        dock.auto_period.setChecked(False);dock.periods.setText('368, 384, 400, 416, 432, 448, 464')", """        q.tt.estimate_snv_rabi_period=lambda amplitude:414
        dock.periods.setText('ignored while automatic')
        dock.auto_period.setChecked(True)
        np.testing.assert_equal(dock.scan_periods(),np.arange(368,465,16))
        dock.auto_period.setChecked(False);dock.periods.setText('368, 384, 400, 416, 432, 448, 464')""",1)
pos=s.index('    def test_tracker_estimate_requires')
s=s[:pos]+'''    def test_spin_photon_program_uses_new_independent_gate_times(self):
        import test_spin_photon_timing as timing
        snapshot=self.store.update({'electron':{'electron_pi_duration':224,'electron_pi_half_duration':108}})
        ou=NuclearOpsOPXUtils(name='correlation_gate_times',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(snapshot)
        frame=pd.DataFrame(dict(init_state=['e2'],SSR_state=['e1'],Laser_620_pi_power=[900],cooldown_time=[500]))
        ou.create_fast_sweep_qua_arrays(frame)
        owner=NS(queue=NS(nuclear_ops_opx_utils=ou,awg=NS(qm=None,qmm=None,_configuration=None)))
        with patch.object(ou,'set_laser_power'):
            sequence=timing.load_functions()['ret_ret_mcas']({})(owner,frame)
        emitted=[p for p in plays(sequence.program._program.to_dict()) if p['qe']['name']=='MW']
        self.assertEqual([int(p['duration']['literal']['value'])*4 for p in emitted],[108,224])

'''+s[pos:]
p.write_text(s,encoding='utf-8')
p=Path('UserScripts/Qinu/SnV_calibration.md');s=p.read_text(encoding='utf-8').replace('contains four permanent, tabbed docks','contains five permanent, tabbed docks');s+='''

## Independent microwave pi/2 and pi gate timings

The **MW pi/2 and pi timing calibration** queue tab always acquires both gates,
each from e1 and e2 preparations, at one chosen MW amplitude. It uses the
`MW_pulse_calibration.py` preparation, initialization check, pulse and SSR/CSR
sequence. SSR state and rotation axis can be chosen. PLE refocus, sweeps and
repetitions are local to the queued calibration.

Enter full Rabi periods manually, or check the automatic range. At run start,
the requested MW amplitude is interpolated through the measured tracker Rabi
curve (no amplitude/frequency proportionality is assumed). The estimate is
rounded to the nearest 16 ns full period, and seven periods at -48, -32, -16,
0, +16, +32, +48 ns are acquired. If there is no measured curve, the saved
tracker period is permitted only at its matching saved amplitude. Otherwise
use a manual period list or measure a Rabi amplitude calibration first.
Manual periods must be at least 80 ns, on a 4 ns grid and at least 16 ns apart.
Both prepared inputs are acquired together at each period to reduce drift bias.

The two plots display abs(event-weighted result_0 from init e1 minus that from
init e2), with descriptive standard errors. The selected pi/2 setting minimizes
that contrast; the pi setting maximizes it. Selection uses the measured setting
itself, **not the next overshoot point**. Boundary optima are flagged. This is
population-based calibration, not a complete gate-fidelity estimate; use a local
range around the expected Rabi period because absolute contrast also has maxima
at other complete rotations.

The period parameter is converted to the physical played pulse duration on the
OPX 4 ns grid: floor(period/4/4)*4 for a pi/2 scan, and floor(period/2/4)*4 for a
pi scan. For example a 436 ns period plays 108 ns (pi/2) or 216 ns (pi), rather
than 109 or 218 ns. The preview, selected-result table and saved metadata all
report these **actual** timings. No waveform or pulse-count overhead is included
in the microwave gate duration itself.

On successful completion of both gates, the tracker atomically saves:
- `electron_pi_half_duration` (ns, 4 ns grid)
- `electron_pi_duration` (ns, 4 ns grid)
- `electron_rabi_opx_amp` (the shared measured MW amplitude)

These editable fields are in the tracker's ELECTRON tab. Normal `electron_gate`
calls and DD sequences now use the independent saved durations; they need not
have a 2:1 ratio. The spin-photon script's previous hard-coded pi/2 period was
removed, and the T1 script uses the saved pi duration too. Explicit `duration_ns`
helper overrides remain supported. An explicit `electron_rabi_period` is retained
for legacy calibration sweeps only; it derives/quantizes that scan's duration.
Existing settings files without the new fields are migrated once from their
previous period, preserving the previous physical timings.

The older broad Rabi period/amplitude calibration remains a coarse calibration:
applying it seeds both gate-duration fields from its rounded period. Run the new
gate-timing tab afterward for independent optimization. Changing MW amplitude
later requires appropriate timing calibration at that amplitude.

Full results are saved with the run as `mw_gate_timings.json` and
`calibration_fit.json`, and the latest result as `snv_mw_gate_timings.json` in the
tracker log folder. Interrupted/incomplete scans do not replace gate durations.
Future runs capture the selected gate durations in `setup_parameters.json`.
''';p.write_text(s,encoding='utf-8')

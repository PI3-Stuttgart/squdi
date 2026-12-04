from pathlib import Path
p=Path('UserScripts/Qinu/T1_MW.py');s=p.read_text(encoding='utf-8').replace('nuclear.setup_parameters.electron.electron_rabi_opx_amp / 100','nuclear.setup_parameters.electron.electron_pi_opx_amp / 100');p.write_text(s,encoding='utf-8')
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8');s=s.replace("        self.fine_preview=QtWidgets.QLabel();self.fine_preview.setWordWrap(True);form.addRow(self.fine_preview)", "        self.fine_preview=QtWidgets.QLabel();self.fine_preview.setWordWrap(True);form.addRow(self.fine_preview)\n        self.fine_points.valueChanged.connect(lambda value:self.refresh_fine_preview())",1)
s=s.replace("            self.preview.setText(str(exc));self.preview.setStyleSheet('color: #b45f06;')\n\n    def refresh_fine_preview", "            self.preview.setText(str(exc));self.preview.setStyleSheet('color: #b45f06;')\n        if hasattr(self,'fine_preview'):\n            try:self.refresh_fine_preview()\n            except ValueError:pass\n\n    def refresh_fine_preview",1)
s=s.replace("        self.fine_preview.setText('Fine-only uses saved tracker gates: '+' | '.join(parts)+", "        planned=fine_mw_amplitude_axis(self.controls['amplitude_percent'].value(),self.fine_points.value())\n        self.fine_preview.setText(f'Automatic stage after timing: {planned[0]:g}-{planned[-1]:g}% MW, durations held fixed.\\nFine-only uses saved tracker gates: '+' | '.join(parts)+",1)
p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8').replace("        self.fine_durations={'pi':int(e.electron_pi_duration),'pi/2':int(e.electron_pi_half_duration)}", "        self._fine_source_run=options.get('timing_source_run')\n        self.fine_durations={'pi':int(e.electron_pi_duration),'pi/2':int(e.electron_pi_half_duration)}",1)
s=s.replace("                    fixed_durations_ns=self.fine_durations,baseline_amplitudes_percent=self.fine_centers,", "                    timing_source_run=self._fine_source_run,\n                    fixed_durations_ns=self.fine_durations,baseline_amplitudes_percent=self.fine_centers,",1);p.write_text(s,encoding='utf-8')
p=Path('UserScripts/Qinu/SnV_calibration.md');s=p.read_text(encoding='utf-8');s+='''

## Fine MW-amplitude stage with fixed durations

The gate-timing tab now offers **Automatically queue fine amplitude stage after
timing calibration** (enabled by default in the GUI). After a successful duration
scan has saved both gate timings, the next calibration is queued with those
exact durations and baseline amplitudes. The same sweep count, repetitions, SSR
projection, axis, frequency and PLE choice are used. If intervening queued work
changes either gate setting before the fine stage starts, it refuses the stale
request rather than silently refining another timing. The queue remains serial;
previously queued jobs may run between the stages. The **Queue fine amplitude
stage only** button repeats this stage using the current saved tracker gates.

The fine stage sweeps each gate's MW amplitude independently over a relative
+/-10% range while keeping its duration fixed. For example 80% becomes 72--88%;
94% becomes 84.6--100% because output amplitude is capped at 100%. The baseline
point is always included. The number of points is editable (odd, 5--101; default
21). When capped, points on either side of the baseline need not have the same
spacing. At a 100% baseline the scan is one-sided, 90--100%, without duplicate
settings.

Both preparation states are measured at each setting. The pi/2 choice is the
measured minimum preparation contrast; pi is the maximum, without overshoot.
The plots switch to MW amplitude on the x-axis and report the best amplitudes
with the fixed physical ns durations. Boundary optima are flagged. Progress and
ETA describe each stage separately.

On completion, the tracker saves `electron_pi_opx_amp` and
`electron_pi_half_opx_amp`, alongside the unchanged independent durations. These
editable percentage fields appear in ELECTRON. Normal `sna.electron_gate` calls
use the pi duration/amplitude pair or the pi/2 duration/amplitude pair. An explicit
`electron_rabi_opx_amp` call argument still overrides the per-gate amplitude for
intentional scan scripts. T1's default pi pulse uses the pi-specific amplitude too.
The older common `electron_rabi_opx_amp` is now a coarse/calibration amplitude;
manually changing it alone does not replace the two independently saved gate
amplitudes. A new coarse timing or broad Rabi calibration resets both gate
amplitudes to its shared amplitude, then fine calibration can optimize them again.

Old settings files initialize both new amplitude fields from the previously saved
common amplitude. Existing gate amplitudes are therefore preserved until the
first fine calibration or a manual change. All four gate parameters are captured
in each subsequent run's `setup_parameters.json`.

Fine scan files include `mw_gate_amplitudes.json`, `calibration_fit.json`, and
`fine_amplitude_acquisitions.csv` (with actual MW amplitudes and fixed durations).
The latest accepted result is also saved as `snv_mw_gate_amplitudes.json` in the
tracker log folder. Incomplete/aborted fine scans retain the last gate settings;
if stage 1 succeeded, those stage-1 settings remain usable.
''';p.write_text(s,encoding='utf-8')

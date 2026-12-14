from pathlib import Path
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8');needle="        self.refresh_settings()\n        try:\n            from qudi.logic.ssr_fidelity_calibration import load_latest";replacement="""        self.refresh_settings()
        self._tracker_signal=getattr(queue.tt,'setup_parameters_changed',None)
        if self._tracker_signal is not None:
            self._tracker_signal.connect(self.refresh_settings,QtCore.Qt.QueuedConnection)
        try:
            from qudi.logic.ssr_fidelity_calibration import load_latest""";assert needle in s;s=s.replace(needle,replacement,1)
s=s.replace('    def refresh_settings(self):\n        s=self.queue.tt.setup_parameters','''    def disconnect_tracker(self):
        if self._tracker_signal is not None:
            try:self._tracker_signal.disconnect(self.refresh_settings)
            except (RuntimeError,TypeError):pass

    @QtCore.Slot()
    def refresh_settings(self):
        s=self.queue.tt.setup_parameters''',1)
p.write_text(s,encoding='utf-8')
p=Path('gui/queue/Queue.py');s=p.read_text(encoding='utf-8').replace('            dock.run_progress.disconnect_queue()\n            try:', '            dock.run_progress.disconnect_queue()\n            if hasattr(dock,"disconnect_tracker"):dock.disconnect_tracker()\n            try:',1);p.write_text(s,encoding='utf-8')
p=Path('tests/test_ssr_fidelity_gui.py');s=p.read_text(encoding='utf-8');pos=s.index('    def test_capture_is_frozen')
s=s[:pos]+'''    def test_analysis_threshold_and_selection_are_compared_separately(self):
        r=record(self.settings)
        r['selection'].update(apply_init_cut=True,apply_csr_cut=True)
        seq=[['init','<',1,1,0,1],['result','>',0,1,0,1],
             ['init','>',self.settings.csr.csr_threshold,1,0,1]]
        result=run_record(r,self.settings,analysis_sequence=seq)
        self.assertTrue(result['analysis_rule_matches_calibration'])
        self.assertTrue(result['selection_matches_calibration'])
        self.assertEqual(result['applicability_status'],'settings_and_analysis_match')
        seq[1][2]=1
        result=run_record(r,self.settings,analysis_sequence=seq)
        self.assertTrue(result['matches_tracker_settings'])
        self.assertFalse(result['analysis_rule_matches_calibration'])
        self.assertEqual(result['applicability_status'],'settings_match_analysis_requires_review')
        r['selection']['apply_init_cut']=False
        self.assertFalse(run_record(r,self.settings,analysis_sequence=seq)['selection_matches_calibration'])
        changed=self.store.update({'ssr':{'duration':20000,'threshold':2}})
        self.assertFalse(run_record(r,changed)['matches_tracker_settings'])
        self.assertIsNone(load_latest(self.settings_folder.name))
        Path(self.settings_folder.name,'snv_ssr_fidelity_calibration.json').write_text('[]')
        with self.assertRaises(ValueError):load_latest(self.settings_folder.name)

'''+s[pos:];p.write_text(s,encoding='utf-8')
p=Path('UserScripts/Qinu/SnV_calibration.md');s=p.read_text(encoding='utf-8').replace('contains three permanent, tabbed docks','contains four permanent, tabbed docks');s+='''

## SSR readout fidelity tab

This queue tab calibrates **both probe transitions and both prepared inputs**
(four combinations) without power/duration sweeps. It reads SSR, initialization,
CRC and CSR parameters from a captured tracker snapshot. Both initialization and
result SSR pulses use the saved SSR duration; the initialization check probes the
opposite prepared state. The wait between check and result SSR is 300 ns. Each
stage explicitly sets its resolved group powers, respecting the general-power
and CSR-threshold links. The raw memories are init check, result SSR, final CSR.

Choose sweeps, repetitions, PLE refocus and optional initialization/CSR cuts.
The final rule is **SSR count >= ssr.threshold: answer the probed state**;
otherwise answer the opposite state. Cuts are init < ssr.init_threshold and
CSR > the effective csr.csr_threshold. Neither result brightness is discarded.
The table displays correct-assignment probability for each prepared input,
equal-weight balanced fidelity with binomial standard error, and acceptance
relative to raw trials. The matrix columns are prepared e1/e2 and rows are
reported e1/e2; each column sums to one. Histograms include zero-count SSR shots.
Preparation is assumed perfect, so these are operational assignment fidelities.

Only complete, successful acquisitions with both preparations on both transitions
publish a new calibration. The full result and settings are saved with the
calibration run as `ssr_fidelity_result.json` (also `calibration_fit.json`), and
as `snv_ssr_fidelity_calibration.json` in the tracker log folder. Failed/stopped
runs retain the previous latest calibration. The tab can display the last saved
result after reopening and indicates whether current effective tracker settings
match it. Progress/ETA works as for the other calibration tabs.

Every subsequent NuclearOps run freezes the latest calibration at startup and
writes **`ssr_fidelity_calibration.json`** alongside its data. It contains both
matrices, fidelities, counts, timestamp, source run, selected cuts, decision rule,
calibration settings and current run settings. If none exists or it is unreadable,
that status is recorded explicitly. Running experiments keep their original copy.

`matches_tracker_settings` compares resolved powers, durations and thresholds
(including preparation/CRC/CSR context). `parameter_overrides` records differences
from common SSR power/duration sweep axes; `matches_run_settings` includes those
checks. `analysis_rule_matches_calibration`, `selection_matches_calibration` and
`applicability_status` separately flag the familiar three-memory analysis. For
example, a strict `> 1` run threshold is not the calibration's `>= 1` rule.
Unrecognized analysis protocols are marked as requiring review, not assumed
compatible. Matching metadata does not verify arbitrary script-local pulse
arguments, magnetic-field settings, optical drift or sequence history. No automatic
correction is applied to the experiment results.
''';p.write_text(s,encoding='utf-8')

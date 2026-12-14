"""Offline regression checks for the compact notebook and its analysis helper."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb"
SPEC = importlib.util.spec_from_file_location("correlation_analysis_test", ROOT / "logic/correlation_analysis.py")
ANALYSIS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ANALYSIS)
WINDOWS = dict(early=(179.5, 205), late=(623.75, 649))
VIEWS = dict(early=(170, 210), late=(614, 654))
FIT_WINDOWS = dict(Early=dict(prompt=(174.5, 178.5), decay=(179.5, 205)),
                   Late=dict(prompt=(618.75, 622.75), decay=(623.75, 649)))
SETTINGS = dict(initial_max=2, ssr_threshold=2, final_min=1, photon_threshold=0, exactly_one=True)


def write_measurement(directory, centers=(176.5, 620.75)):
    """Small complete measurement with real shot-linked storage and known spectra."""
    directory = Path(directory)
    (directory / "histogram_shots").mkdir()
    (directory / "measurement.json").write_text(json.dumps(dict(format="nuclearops-efficient-traces")))
    rng, rows = np.random.default_rng(42), []
    time = np.arange(0, 700, 0.25)
    expected = np.full(len(time), 0.02)
    for center in centers:
        expected += 300*np.exp(-0.5*((time-center)/0.7)**2)
        expected += np.where(time >= center+3, 80*np.exp(-np.maximum(time-center-3, 0)/6), 0)
    for sweep, state in ((0, "e1"), (0, "e2"), (1, "e1"), (1, "e2"), (2, "e1")):
        shots = np.zeros((2500, 5), dtype=np.int64)
        shots[:, 0] = rng.poisson(0.4, len(shots))
        shots[:, 3] = rng.poisson(4, len(shots))
        shots[:, 4] = rng.poisson(8, len(shots))
        indices = rng.integers(0, len(shots), 8000)
        delays = (rng.choice(time, len(indices), p=expected/expected.sum())*1000).astype(np.int64)
        gate_windows = [(centers[0]+3, centers[0]+28.5), (centers[1]+3, centers[1]+28.25)]
        for column, limits in zip((1, 2), gate_windows):
            inside = (delays >= limits[0]*1000) & (delays < limits[1]*1000)
            shots[:, column] = np.bincount(indices[inside], minlength=len(shots))
        if sweep == 2:
            shots[:, 1:3] = 0
        stem = f"{sweep}_{state}"
        np.save(directory/f"{stem}.npy", shots.reshape(-1))
        scan = dict(sweeps=sweep, init_state="e1", SSR_state=state)
        meta = dict(format="nuclearops-shot-histogram", version=2, status="complete",
            simultaneous_measurements=1, detector_channel=3, histogram_trigger_channel=8,
            bin_width_ps=250, number_of_bins=len(time), scan_rows=[scan],
            analyze_sequence=[["init", ">", 0, 1, 0, 1]]*5)
        references = np.arange(len(shots), dtype=np.int64)*1_000_000
        np.savez_compressed(directory/"histogram_shots"/f"{stem}.npz", metadata_json=json.dumps(meta),
            shot_counts=shots, shot_index=np.r_[indices, -1],
            timestamp_ps=np.r_[references[indices]+delays, 999], reference_ps=references)
        rows.append(dict(**scan, trace=f"{stem}.npy", start_time="2026-11-04T10:00:00",
                         end_time="2026-11-04T10:00:10"))
    (directory/"results.json").write_text(json.dumps(dict(data=rows)))


class CorrelationNotebookTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        write_measurement(self.directory)

    def load(self, **kwargs):
        analysis = ANALYSIS.load_analysis(self.directory, VIEWS, WINDOWS, FIT_WINDOWS, **kwargs)
        self.addCleanup(analysis.close)
        return analysis

    def test_selection_exclusions_and_cache_reuse(self):
        first = self.load()
        self.assertEqual(first.diagnostics.included.tolist(), [True, True, True, True, False])
        self.assertEqual(len(first.sources), 4)
        self.assertEqual(first.duration_s, 40)
        self.assertEqual(sum(len(e['shot_counts']) for e in first.cache['entries']), 10_000)
        with patch.object(ANALYSIS, 'build_collection_event_cache', side_effect=AssertionError('Reopened raw events')):
            second = self.load(previous=first)
        self.assertTrue(second.cache_reused)
        self.assertIs(first.cache, second.cache)
        selected = self.load(sweep_range=(0, 1), drop_sweeps=[0])
        self.assertEqual(selected.acquisitions.sweeps.tolist(), [1, 1])
        self.assertEqual(selected.duration_s, 20)
        with self.assertRaises(ValueError):
            self.load(sweep_range=(1, 0))

    def test_single_probe_filter_uses_only_selected_acquisitions_and_binary_mode(self):
        analysis = self.load(ssr_readout_state='e1', sweep_range=(0, 1))
        self.assertEqual(set(analysis.acquisitions.SSR_state), {'e1'})
        self.assertEqual({e['state'] for e in analysis.cache['entries']}, {'e1'})
        self.assertEqual(analysis.duration_s, 20)
        with self.assertRaisesRegex(ValueError, 'single SSR probe'):
            analysis.show_widget(SETTINGS, WINDOWS, FIT_WINDOWS, VIEWS, display_ui=False)
        calibration = dict(source_run=str(self.directory/'missing_calibration_shots'),
            decision_rule=dict(threshold=3), selection=dict(apply_init_cut=True, apply_csr_cut=True,
            init_threshold=2, csr_threshold=1), results={s: dict(counts=[[80, 10], [20, 90]]) for s in ('e1','e2')})
        (self.directory/'ssr_fidelity_calibration.json').write_text(json.dumps(dict(
            status='available', matches_run_settings=True, calibration=calibration)))
        with patch('IPython.display.display'):
            editor = analysis.show_mode_selector(SETTINGS, windows_ns=WINDOWS,
                peak_windows_ns=FIT_WINDOWS, views_ns=VIEWS, display_ui=False)
        self.assertTrue(editor['state']['valid'], editor['status'].value)
        self.assertEqual(editor['mode_selector'].value, 'full_ssr')
        self.assertEqual(len(editor['mode_selector'].options), 1)
        stats = editor['state']['result']['statistics']
        self.assertEqual(stats['counts'][1].sum(), 0)
        self.assertIsNone(stats['per_probe_corrected'][1])
        self.assertGreater(stats['counts'][0, 0].sum(), 0)
        self.assertGreater(stats['counts'][0, 1].sum(), 0)
        self.assertFalse(editor['controls']['optimize_button'].disabled)
        with self.assertRaisesRegex(ValueError, 'SSR_READOUT_STATE'):
            self.load(ssr_readout_state='invalid')

    def test_attempt_rate_and_photon_yield_use_matching_denominators(self):
        import pandas as pd
        rows = pd.DataFrame(dict(recorded_attempts=[1000, 2000],
            charge_valid_shots=[500, 1500], window_photons=[10, 30]))
        rates = ANALYSIS.acquisition_rates(rows, 2)
        self.assertEqual(rates['attempts_khz'], 1.5)
        self.assertEqual(rates['photons_per_shot_percent'], 2)
        self.assertEqual(rates['recorded_attempts'], 3000)
        self.assertTrue(np.isnan(ANALYSIS.acquisition_rates(rows, float('nan'))['attempts_khz']))
        analysis = self.load(sweep_range=(0, 0))
        editor = analysis.show_widget(SETTINGS, WINDOWS, FIT_WINDOWS, VIEWS, display_ui=False)
        first = editor['state']['result']['statistics']['acquisition_rates']
        self.assertEqual(first['attempts_khz'], .25)
        self.assertIn('Photons/shot:', editor['bar_axis'].get_title())
        editor['select_window']('early', 181, 190)
        editor['apply_settings']()
        second = editor['state']['result']['statistics']['acquisition_rates']
        self.assertEqual(first['attempts_khz'], second['attempts_khz'])
        self.assertLess(second['photons_in_windows'], first['photons_in_windows'])

    def test_cached_counts_and_histogram_match_raw_shots_and_strict_cuts(self):
        analysis = self.load(sweep_range=(0, 0))
        counts, exposure, _, histogram = ANALYSIS.count_cached_collection_events(analysis.cache, WINDOWS, SETTINGS)
        expected_counts, expected_exposure = np.zeros((2, 2), dtype=int), np.zeros(2, dtype=int)
        expected_histogram = np.zeros_like(histogram['counts'])
        for source, _ in analysis.sources:
            data = ANALYSIS.shot_histogram_helper.load_shot_events(source)
            spin = ('e1', 'e2').index(data['metadata']['scan_rows'][0]['SSR_state'])
            shots = data['shot_counts']
            valid = (shots[:, 0] < 2) & (shots[:, 4] > 1)
            selected = valid & (shots[:, 3] > 2)
            expected_exposure[spin] += valid.sum()
            a, b = shots[:, 1], shots[:, 2]
            expected_counts[spin] += [np.count_nonzero(selected & (a == 1) & (b == 0)),
                                      np.count_nonzero(selected & (a == 0) & (b == 1))]
            part = ANALYSIS.shot_histogram_helper.filtered_histogram([source], {0: ('<', 2), 3: ('>', 2), 4: ('>', 1)})
            expected_histogram += part['counts']
        np.testing.assert_array_equal(counts, expected_counts)
        np.testing.assert_array_equal(exposure, expected_exposure)
        np.testing.assert_array_equal(histogram['counts'], expected_histogram)
        with patch.object(np, 'load', side_effect=AssertionError('Update opened disk')):
            _, _, _, unchanged = ANALYSIS.count_cached_collection_events(analysis.cache,
                dict(early=(181, 198), late=(625, 640)), SETTINGS)
        self.assertIs(unchanged, histogram)

    def test_ambiguous_reference_shots_are_excluded_from_every_cached_statistic(self):
        source = self.directory/'histogram_shots/0_e1.npz'
        with np.load(source) as archive:
            arrays = {key: archive[key].copy() for key in archive.files}
        valid = np.ones(len(arrays['shot_counts']), dtype=bool)
        valid[[0, 2, 100]] = False
        arrays['reference_valid'] = valid
        meta = json.loads(str(arrays['metadata_json']))
        meta.update(excluded_reference_shots=3, missing_reference_shots=1, duplicate_reference_shots=2)
        arrays['metadata_json'] = json.dumps(meta)
        np.savez_compressed(source, **arrays)
        analysis = self.load(sweep_range=(0, 0))
        entry = next(e for e in analysis.cache['entries'] if e['state'] == 'e1')
        self.assertEqual(entry['recorded_shots'], 2500)
        self.assertEqual(entry['excluded_reference_shots'], 3)
        np.testing.assert_array_equal(entry['shot_counts'], arrays['shot_counts'][valid][:, [0, 3, 4]])
        data = ANALYSIS.shot_histogram_helper.load_shot_events(source)
        np.testing.assert_array_equal(entry['shot_index'], (np.cumsum(valid)-1)[data['shot_index']])
        self.assertEqual(analysis.diagnostics.excluded_reference_shots.tolist(), [3, 0])
        counts, exposure, _, histogram = ANALYSIS.count_cached_collection_events(analysis.cache, WINDOWS, SETTINGS)
        self.assertEqual(histogram['recorded_shots'], 4997)
        shots = arrays['shot_counts'][valid]
        charge_valid = (shots[:, 0] < 2) & (shots[:, 4] > 1)
        self.assertEqual(exposure[0], charge_valid.sum())
        selected = charge_valid & (shots[:, 3] > 2)
        np.testing.assert_array_equal(counts[0], [
            np.count_nonzero(selected & (shots[:, 1] == 1) & (shots[:, 2] == 0)),
            np.count_nonzero(selected & (shots[:, 1] == 0) & (shots[:, 2] == 1))])
        self.assertEqual(analysis.duration_s, 20)  # Rate retains the full measured acquisition time.
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            analysis.describe()
        self.assertIn('3 of 2,500 shots', output.getvalue())

    def test_matching_refuses_missing_or_duplicate_complete_acquisitions(self):
        source = self.directory/'histogram_shots/0_e1.npz'
        duplicate = source.with_name('duplicate.npz')
        duplicate.write_bytes(source.read_bytes())
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            self.load()
        duplicate.unlink()
        source.unlink()
        with self.assertRaisesRegex(FileNotFoundError, 'no completed raw histogram'):
            self.load()

    def test_raw_stream_error_names_acquisition_and_preserves_originals(self):
        source = self.directory/'histogram_shots/overflow.ttbin'
        source.write_bytes(b'preserve original')
        np.save(source.with_suffix('.counts.npy'), np.zeros(5, dtype=int))
        meta = dict(scan_rows=[dict(sweeps=36, SSR_state='e2')])
        copied = []
        def reject(filename, trace, metadata, *, exclude_ambiguous_references=False):
            self.assertTrue(exclude_ambiguous_references)
            copied.append(filename)
            raise ValueError('TimeTagger reported lost/error events')
        with patch.object(ANALYSIS, 'compact_recording', side_effect=reject):
            with self.assertRaisesRegex(ValueError, r'sweep 36, SSR e2.*lost/error events.*DROP_SWEEPS'):
                with ANALYSIS.readable_raw_histogram(source, meta):
                    self.fail('Invalid raw stream was accepted')
        self.assertEqual(source.read_bytes(), b'preserve original')
        self.assertTrue(copied)
        self.assertFalse(copied[0].exists(), 'Temporary files were not cleaned up')

    def test_common_count_normalization_and_covariance(self):
        stats = ANALYSIS.summarize_window_correlations(np.array([[1, 2], [3, 4]]), [100, 1000])
        np.testing.assert_allclose(stats['probabilities'], [0.1, 0.3, 0.2, 0.4])
        self.assertAlmostEqual(stats['fidelity'], 0.5)
        self.assertAlmostEqual(stats['balance_fraction'], 0.6)
        self.assertAlmostEqual(stats['fidelity_se'], np.sqrt(0.25/10))
        np.testing.assert_allclose(stats['covariance'].sum(axis=0), 0, atol=1e-15)
        empty = ANALYSIS.summarize_window_correlations(np.zeros((2, 2)), [0, 0])
        self.assertFalse(empty['has_probabilities'])
        self.assertTrue(np.isnan(empty['fidelity']))

    def test_bars_correct_each_ssr_runs_heralds_then_sum_to_one(self):
        stats = ANALYSIS.summarize_window_correlations(np.array([[1, 2], [3, 4]]), [9000, 20000], [100, 1000])
        expected_rates = np.array([1/100, 3/1000, 2/100, 4/1000])
        expected = expected_rates/expected_rates.sum()
        np.testing.assert_allclose(stats['bar_probabilities'], expected)
        self.assertAlmostEqual(stats['bar_population_sum'], 1)
        self.assertAlmostEqual(stats['unnormalized_herald_yield_sum'], expected_rates.sum())
        self.assertAlmostEqual(stats['bar_fidelity'], expected[1]+expected[2])
        self.assertEqual(stats['bar_normalization'], 'per_ssr_photon_heralds_then_sum')
        np.testing.assert_allclose(stats['bar_covariance'].sum(axis=0), 0, atol=1e-15)
        self.assertTrue((stats['bar_probability_se'] > 0).all())
        np.testing.assert_allclose(stats['table']['bar_probability'], expected)
        np.testing.assert_allclose(stats['table']['coincidence_per_photon_herald'], expected_rates)
        # The search score and displayed raw N are preserved separately.
        np.testing.assert_array_equal(stats['counts'], [1, 3, 2, 4])
        self.assertAlmostEqual(stats['fidelity'], .5)

    def test_corrected_bars_are_invariant_to_repeating_one_ssr_setting(self):
        counts = np.array([[20, 80], [90, 10]])
        original = ANALYSIS.summarize_window_correlations(counts, [10000, 10000], [1000, 1000])
        repeated = ANALYSIS.summarize_window_correlations(counts*np.array([[1], [7]]), [10000, 70000], [1000, 7000])
        np.testing.assert_allclose(original['bar_probabilities'], repeated['bar_probabilities'])
        self.assertAlmostEqual(original['bar_fidelity'], repeated['bar_fidelity'])
        self.assertNotAlmostEqual(original['fidelity'], repeated['fidelity'])
        self.assertAlmostEqual(original['bar_probabilities'].sum(), 1)
        self.assertAlmostEqual(repeated['bar_probabilities'].sum(), 1)
        self.assertAlmostEqual(original['bar_balance_fraction'], repeated['bar_balance_fraction'])

    def test_unequal_ssr_run_sizes_do_not_make_balanced_populations_asymmetric(self):
        stats = ANALYSIS.summarize_window_correlations(np.array([[0, 90], [900, 0]]),
                                                       [1000, 10000], [100, 1000])
        np.testing.assert_allclose(stats['bar_probabilities'], [0, .5, .5, 0])
        self.assertEqual(stats['bar_balance_fraction'], .5)
        np.testing.assert_array_equal(stats['counts'], [0, 900, 90, 0])

    def test_corrected_bars_need_heralds_for_both_ssr_settings(self):
        for heralds in ([100, 0], None):
            stats = ANALYSIS.summarize_window_correlations(np.array([[2, 8], [0, 0]]), [1000, 1000], heralds)
            self.assertFalse(stats['has_bar_probabilities'])
            self.assertTrue(np.isnan(stats['bar_probabilities']).all())
            self.assertTrue(np.isnan(stats['bar_fidelity']))
            self.assertTrue(np.isnan(stats['bar_covariance']).all())
        dark = ANALYSIS.summarize_window_correlations(np.zeros((2, 2)), [1000, 1000], [100, 100])
        self.assertFalse(dark['has_bar_probabilities'])
        self.assertTrue(np.isnan(dark['bar_probabilities']).all())
        self.assertEqual(dark['unnormalized_herald_yield_sum'], 0)
        self.assertTrue(np.isnan(dark['bar_fidelity']))
        with self.assertRaisesRegex(ValueError, 'cannot exceed'):
            ANALYSIS.summarize_window_correlations(np.array([[2, 8], [1, 1]]), [100, 100], [5, 10])

    def test_herald_denominators_include_dark_ssr_trials_and_ignore_readout_threshold(self):
        analysis = self.load(sweep_range=(0, 0))
        normal_counts, exposure, normal_rows, _ = ANALYSIS.count_cached_collection_events(analysis.cache, WINDOWS, SETTINGS)
        strict_counts, _, strict_rows, _ = ANALYSIS.count_cached_collection_events(
            analysis.cache, WINDOWS, dict(SETTINGS, ssr_threshold=100))
        np.testing.assert_array_equal(normal_rows.photon_heralded_shots, strict_rows.photon_heralded_shots)
        self.assertGreater(normal_rows.photon_heralded_shots.sum(), 0)
        self.assertEqual(strict_counts.sum(), 0)
        for entry, (_, row) in zip(analysis.cache['entries'], normal_rows.iterrows()):
            shots = entry['shot_counts']
            valid = (shots[:, 0] < SETTINGS['initial_max']) & (shots[:, 2] > SETTINGS['final_min'])
            flags = []
            for name in ('early', 'late'):
                a, b = np.rint(np.asarray(WINDOWS[name])*1000).astype('int64')
                inside = (entry['delay_ps'] >= a) & (entry['delay_ps'] < b)
                flags.append(np.bincount(entry['shot_index'][inside], minlength=len(shots)))
            accepted = valid & (((flags[0] == 1) & (flags[1] == 0)) | ((flags[1] == 1) & (flags[0] == 0)))
            self.assertEqual(row.photon_heralded_shots, accepted.sum())

    def test_peak_fits_share_nonnegative_baseline_and_preserve_observed_counts(self):
        analysis = self.load()
        _, _, _, histogram = ANALYSIS.count_cached_collection_events(analysis.cache, WINDOWS, SETTINGS)
        with patch.object(plt, 'subplots', side_effect=AssertionError('Fit created a plot')):
            fitted = ANALYSIS.fit_histogram_peaks(histogram['time_ns'], histogram['counts'], FIT_WINDOWS)
        baselines = [fit['prompt']['params'][3] for fit in fitted['fits'].values()]
        self.assertEqual(baselines[0], baselines[1])
        self.assertGreaterEqual(baselines[0], 0)
        np.testing.assert_allclose(fitted['summary'].T1_ns, 6, atol=1)
        for name, row in fitted['summary'].iterrows():
            start, stop = FIT_WINDOWS[name]['decay']
            included = (histogram['time_ns'] >= start) & (histogram['time_ns'] <= stop)
            self.assertEqual(row.emission_window_counts, histogram['counts'][included].sum())

    def test_compact_notebook_runs_fresh_then_updates_and_exports_widget(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding='utf-8'))
        active_cells = [c for c in notebook['cells'] if ''.join(c['source']).strip()]
        self.assertLessEqual(len(active_cells), 8)
        code = [''.join(c['source']) for c in active_cells if c['cell_type']=='code']
        self.assertLess(sum(len(s.splitlines()) for s in code), 90)
        self.assertFalse(any('def ' in s or 'plt.show' in s for s in code))
        ns = {}
        with patch('IPython.display.display'), contextlib.redirect_stdout(io.StringIO()):
            exec(code[0], ns)
            ns.update(DATA_DIR=self.directory, OUTPUT_DIR=self.directory/'exports', PROMPT_SEARCH_RANGES_NS=None)
            exec(code[1], ns)
            self.addCleanup(ns['analysis'].close)
            with patch.object(ns['correlation'], 'fit_histogram_peaks', wraps=ns['correlation'].fit_histogram_peaks) as fit:
                exec(code[2], ns)
                editor = ns['editor']
                self.assertTrue(editor['state']['valid'], editor['status'].value)
                self.assertEqual(fit.call_count, 1)
                editor['select_window']('early', 181, 198)
                editor['apply_settings']()
                self.assertEqual(fit.call_count, 1)
                editor['controls']['values']['final_min'].value = 4
                editor['apply_settings']()
                self.assertEqual(fit.call_count, 2)
                editor['save']()
                with patch.object(np, 'load', side_effect=AssertionError('Static overview reopened raw data')):
                    exec(code[3], ns)
                self.assertEqual(fit.call_count, 2)
                self.assertGreater(len(ns['full_hist_png'].getvalue()), 1000)
        self.assertEqual(ns['analysis'].duration_s, 40)
        self.assertEqual(len(editor['check_histogram_figure'].axes), 2)
        self.assertEqual(len(plt.get_fignums()), 1)
        output = ns['OUTPUT_DIR']
        saved = json.loads((output/'window_selection.json').read_text())
        self.assertEqual(saved['count_settings']['final_min'], 4)
        self.assertEqual(saved['normalization'], 'total_counts')
        self.assertEqual(saved['bar_normalization'], 'per_ssr_photon_heralds_then_sum')
        statistics = editor['state']['result']['statistics']
        self.assertAlmostEqual(saved['bar_population_sum'], statistics['bar_population_sum'])
        np.testing.assert_allclose([bar.get_height()/100 for bar in editor['bar_axis'].patches[:4]],
                                   statistics['bar_probabilities'])
        self.assertAlmostEqual(sum(bar.get_height() for bar in editor['bar_axis'].patches[:4]), 100)
        with np.load(output/'window_state_statistics.npz') as stored:
            np.testing.assert_allclose(stored['bar_probabilities'], statistics['bar_probabilities'])
            np.testing.assert_array_equal(stored['bar_denominators'], statistics['bar_denominators'])
        self.assertEqual(saved['collection_windows_ns']['early'], [181, 198])
        for name in ('ssr_csr_count_histograms.png', 'collection_windows_zoomed.png', 'spin_photon_window_bars.pdf',
                     'photon_fit_summary.csv', 'photon_fit_parameters.json', 'acquisition_selection.csv'):
            self.assertTrue((output/name).is_file(), name)

    def test_full_histogram_overview_reuses_applied_fits_and_shows_actual_separation(self):
        analysis = self.load()
        editor = analysis.show_widget(SETTINGS, WINDOWS, FIT_WINDOWS, VIEWS, display_ui=False)
        result = editor['state']['result']
        original_counts = result['histogram']['counts'].copy()
        with patch.object(np, 'load', side_effect=AssertionError('Overview reopened data')), \
             patch.object(ANALYSIS, 'fit_histogram_peaks', side_effect=AssertionError('Overview refitted data')):
            figure, ax = ANALYSIS.plot_full_histogram(editor)
        self.addCleanup(figure.clear)
        np.testing.assert_array_equal(result['histogram']['counts'], original_counts)
        np.testing.assert_allclose(ax.get_xlim(), [result['histogram']['time_ns'][0], result['histogram']['time_ns'][-1]])
        self.assertEqual(ax.get_yscale(), 'log')
        self.assertTrue(any('Pulse separation' in t.get_text() for t in ax.texts))
        for name in ('Early', 'Late'):
            line = next(line for line in ax.lines if line.get_label().startswith(name+' decay'))
            component = result['photon_fit']['fits'][name]['decay']
            self.assertAlmostEqual(line.get_xdata()[0], component['window'][0])
            self.assertAlmostEqual(line.get_xdata()[-1], component['window'][1])
            grid = line.get_xdata()
            expected = component['model'](grid-component['window'][0], *component['params'])/original_counts.max()
            np.testing.assert_allclose(line.get_ydata(), expected)
        editor['controls']['values']['ssr_threshold'].value += 1
        with self.assertRaisesRegex(ValueError, 'Apply / update'):
            ANALYSIS.plot_full_histogram(editor)

    def test_widget_handles_empty_postselection_and_closes_previous_editor(self):
        analysis = self.load()
        first = analysis.show_widget(SETTINGS, WINDOWS, FIT_WINDOWS, VIEWS, display_ui=False)
        second = analysis.show_widget(SETTINGS, WINDOWS, FIT_WINDOWS, VIEWS, display_ui=False)
        self.assertTrue(first['state']['closed'])
        second['controls']['bounds']['ssr_threshold'][1].value = 100
        second['controls']['values']['ssr_threshold'].value = 100
        second['apply_settings']()
        self.assertTrue(second['state']['valid'])
        self.assertIn('Fits unavailable', second['fit_status'].value)
        self.assertFalse(second['state']['result']['statistics']['has_probabilities'])

    def test_optimizer_keeps_bounds_and_exports_the_applied_suggestion(self):
        analysis = self.load()
        bounds = dict(initial_max=(1, 2), ssr_threshold=(2, 3), final_min=(1, 4), photon_threshold=(0, 0))
        output = self.directory/'optimized'
        editor = analysis.show_widget(SETTINGS, WINDOWS, FIT_WINDOWS, VIEWS, output_dir=output,
            threshold_bounds=bounds, window_bounds_relative_ns=dict(early=(3.5, 15), late=(3.5, 15)),
            optimizer_target=0.3, optimizer_options=dict(max_evaluations=100, max_seconds=1,
                min_events=20, min_events_per_projection=5, validation_fraction=0), display_ui=False)
        editor['controls']['optimization_balance_tolerance'].value = 7
        with patch.object(np, 'load', side_effect=AssertionError('Optimizer reopened data')):
            editor['optimize']()
        proposal = editor['state']['optimization']
        self.assertTrue(proposal['success'], editor['status'].value)
        self.assertEqual(proposal['search_config']['threshold_bounds']['ssr_threshold'], [2, 3])
        self.assertEqual(proposal['balance_tolerance'], 0.07)
        self.assertIn('relative to their fitted zero', editor['status'].value)
        editor['apply_optimization']()
        editor['save']()
        report = json.loads((output/'optimization_report.json').read_text())
        self.assertTrue(report['applied_to_saved_selection'])
        self.assertEqual(report['search_config']['balance_tolerance'], 0.07)
        self.assertLessEqual(report['training']['balance_deviation'], 0.07+1e-12)
        self.assertTrue(report['search_config']['equal_relative_windows'])
        for name, limits in report['windows'].items():
            center = editor['centers_ns'][name]
            self.assertLessEqual(center+3.5, limits[0])
            self.assertLessEqual(limits[1], center+15)
            reference = report['search_config']['reference_centers_ns'][name]
            self.assertLessEqual(abs(center-reference), 0.0005+1e-10)
            np.testing.assert_allclose(np.asarray(limits)-reference, report['window_offsets_ns'],
                                       atol=1e-9, rtol=0)

    def test_two_gaussians_reposition_independently_shifted_pulses_and_all_windows(self):
        directory = self.directory/'shifted'
        directory.mkdir()
        write_measurement(directory, centers=(93, 417.25))
        analysis = ANALYSIS.load_analysis(directory)
        self.addCleanup(analysis.close)
        editor = analysis.show_widget(SETTINGS, collection_offsets_ns=(3, 20),
            decay_offsets_ns=(3, 28.5), view_offsets_ns=(-10, 34),
            output_dir=directory/'exports', display_ui=False)
        self.assertTrue(editor['state']['valid'], editor['status'].value)
        for name, expected in [('early', 93), ('late', 417.25)]:
            center = editor['centers_ns'][name]
            self.assertAlmostEqual(center, expected, delta=0.25)
            np.testing.assert_allclose(editor['selectors'][name].extents, [3, 20])
            self.assertAlmostEqual(editor['selectors'][name].ax.get_xlim()[0], -10)
            fitted = editor['state']['result']['photon_fit']['fits'][name.capitalize()]
            np.testing.assert_allclose(fitted['decay']['window'], [center+3, center+28.5])
            self.assertAlmostEqual(fitted['decay']['params'][1], 6, delta=1)
        early_center = editor['centers_ns']['early']
        editor['select_window']('early', early_center+5, early_center+12)
        editor['apply_settings']()
        editor['save']()
        saved = json.loads((directory/'exports/pulse_alignment.json').read_text())
        np.testing.assert_allclose(np.array(saved['initial_collection_windows_ns']['early'])-early_center, [3, 20])
        self.assertGreaterEqual(saved['shared_baseline'], 0)
        self.assertEqual(saved['gaussian_params']['early'][-1], saved['gaussian_params']['late'][-1])

    def test_prompt_search_ranges_can_disambiguate_extra_peaks_and_missing_peak_fails(self):
        time = np.arange(0, 900, 0.25)
        counts = np.full(time.shape, 2.0)
        for center, amplitude in [(93, 200), (417, 130), (700, 400)]:
            counts += amplitude*np.exp(-0.5*((time-center)/0.8)**2)
        fitted = ANALYSIS.locate_prompt_peaks(time, counts, ((60, 130), (380, 450)))
        np.testing.assert_allclose(list(fitted['centers_ns'].values()), [93, 417], atol=0.05)
        with self.assertRaisesRegex(ValueError, 'two prompt peaks'):
            ANALYSIS.locate_prompt_peaks(time, 2+200*np.exp(-0.5*((time-93)/0.8)**2))


if __name__ == '__main__':
    unittest.main()

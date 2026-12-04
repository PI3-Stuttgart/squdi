"""Native Jupyter controls avoid whole-canvas redraws and enforce bounds."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import numpy as np

SPEC = importlib.util.spec_from_file_location("native_collection_editor", Path(__file__).resolve().parents[1] / "logic/collection_editor_ui.py")
UI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UI)


class NativeCollectionEditorTests(unittest.TestCase):
    def make_editor(self, optimize=None, check_histograms=None, photon_fit=None):
        self.calls, self.saved = [], []
        self.settings = dict(initial_max=2, ssr_threshold=2, final_min=1, photon_threshold=0, exactly_one=True)
        self.windows = dict(early=(179.5, 205), late=(623.75, 649))
        time = np.arange(150, 670, 0.5)
        def refresh(windows, ax):
            self.calls.append((windows, dict(self.settings)))
            ax.clear()
            ax.bar([0, 1], [2, 3])
            return dict(count_settings=dict(self.settings), histogram=dict(time_ns=time, counts=np.ones_like(time)),
                        photon_fit=photon_fit)
        editor = UI.create_collection_editor(time, np.ones_like(time), self.windows,
            dict(early=(166.5, 210), late=(610.75, 654)), refresh,
            save=lambda figure, windows, result: self.saved.append(result),
            count_settings=self.settings, centers_ns=dict(early=176.5, late=620.75),
            optimize=optimize, display_ui=False, check_histograms=check_histograms)
        self.addCleanup(editor['close'])
        return editor

    def test_native_field_edits_do_not_redraw_or_recalculate(self):
        editor = self.make_editor()
        before = editor['bar_image'].value
        with patch.object(editor['figure'].canvas, 'draw', wraps=editor['figure'].canvas.draw) as draw:
            editor['controls']['values']['ssr_threshold'].value = 4
            editor['controls']['bounds']['ssr_threshold'][1].value = 6
            self.assertEqual(draw.call_count, 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(editor['bar_image'].value, before)
        self.assertEqual(self.settings['ssr_threshold'], 2)
        editor['apply_settings']()
        self.assertEqual(self.settings['ssr_threshold'], 4)
        self.assertEqual(len(self.calls), 2)

    def test_dragging_defaults_to_explicit_update_and_cannot_save_stale_results(self):
        editor = self.make_editor()
        self.assertFalse(editor['controls']['auto_update'].value)
        editor['select_window']('early', 180, 195)
        self.assertEqual(len(self.calls), 1)
        editor['save']()
        self.assertFalse(self.saved)
        editor['apply_settings']()
        self.assertEqual(len(self.calls), 2)
        editor['save']()
        self.assertEqual(self.saved[-1]['threshold_bounds']['ssr_threshold'], (0, 12))
        editor['controls']['auto_update'].value = True
        editor['select_window']('early', 181, 195)
        self.assertEqual(len(self.calls), 3)
        for selector in editor['selectors'].values():
            self.assertAlmostEqual(selector.ax.get_xlim()[0], -10)

    def test_native_window_slider_sends_release_only_and_stays_in_sync(self):
        editor = self.make_editor()
        slider = editor['controls']['window_sliders']['early']
        self.assertFalse(slider.continuous_update)
        slider.value = (4, 15)
        self.assertEqual(self.windows['early'], (180.5, 191.5))
        self.assertEqual(len(self.calls), 1)
        editor['select_window']('early', 181, 195)
        np.testing.assert_allclose(slider.value, [4.5, 18.5])
        editor['reset']()
        np.testing.assert_allclose(slider.value, [3, 28.5])

    def test_bounds_enforce_manual_values_and_are_passed_to_optimizer(self):
        received = []
        def optimize(windows, settings, target, bounds, window_bounds, balance_tolerance):
            received.append(bounds)
            return dict(success=True, target_fidelity=target, evaluations=10,
                windows=windows, settings=dict(settings, ssr_threshold=5),
                full=dict(fidelity=0.98, rate_hz=0.3), training=dict(lower=0.96), validation=None)
        editor = self.make_editor(optimize)
        controls = editor['controls']
        controls['bounds']['ssr_threshold'][0].value = 5
        controls['bounds']['ssr_threshold'][1].value = 6
        editor['apply_settings']()
        self.assertEqual(self.settings['ssr_threshold'], 2)
        self.assertIn('outside', editor['status'].value)
        editor['optimize']()
        self.assertEqual(received[-1]['ssr_threshold'], (5, 6))
        self.assertEqual(self.settings['ssr_threshold'], 2)
        editor['apply_optimization']()
        self.assertEqual(self.settings['ssr_threshold'], 5)
        self.assertEqual(editor['state']['applied_bounds']['ssr_threshold'], (5, 6))
        editor['save']()
        self.assertEqual(self.saved[-1]['threshold_bounds']['ssr_threshold'], (5, 6))

    def test_invalid_bounds_reject_without_changing_applied_selection(self):
        editor = self.make_editor()
        editor['controls']['bounds']['final_min'][0].value = 8
        editor['controls']['bounds']['final_min'][1].value = 3
        editor['apply_settings']()
        self.assertIn('Min &lt;= Max', editor['status'].value)
        self.assertEqual(self.settings['final_min'], 1)
        self.assertEqual(len(self.calls), 1)

    def test_equal_duration_suggestion_guard_rejects_unequal_windows(self):
        def optimize(windows, settings, target, bounds, window_bounds, balance_tolerance):
            return dict(success=True, target_fidelity=target, evaluations=10,
                windows=windows, settings=dict(settings), window_duration_ns=25.5,
                search_config=dict(equal_window_durations=True),
                full=dict(fidelity=0.98, rate_hz=0.3), training=dict(lower=0.96), validation=None)
        editor = self.make_editor(optimize)
        original = dict(self.windows)
        editor['optimize']()
        editor['apply_optimization']()
        self.assertIn('equal durations', editor['status'].value)
        self.assertEqual(self.windows, original)
        self.assertEqual(len(self.calls), 1)

    def test_relative_suggestion_guard_rejects_equal_widths_at_different_offsets(self):
        def optimize(windows, settings, target, bounds, window_bounds, balance_tolerance):
            return dict(success=True, target_fidelity=target, evaluations=10,
                windows=dict(early=(179.5, 199.5), late=(624.75, 644.75)),
                settings=dict(settings), window_duration_ns=20, window_offsets_ns=(3, 23),
                search_config=dict(equal_window_durations=True, equal_relative_windows=True,
                    reference_centers_ns=dict(early=176.5, late=620.75)),
                full=dict(fidelity=0.98, rate_hz=0.3), training=dict(lower=0.96), validation=None)
        editor = self.make_editor(optimize)
        original = dict(self.windows)
        editor['optimize']()
        editor['apply_optimization']()
        self.assertIn('identical offsets', editor['status'].value)
        self.assertEqual(self.windows, original)
        self.assertEqual(len(self.calls), 1)

    def test_detection_bounds_clip_windows_dragging_and_sliders_and_save_absolute_times(self):
        editor = self.make_editor()
        controls = editor['controls']
        with patch.object(editor['figure'].canvas, 'draw', wraps=editor['figure'].canvas.draw) as draw:
            controls['window_bounds']['early'][0].value = 5
            controls['window_bounds']['early'][1].value = 15
            self.assertEqual(draw.call_count, 0)
        self.assertEqual(len(self.calls), 1)
        editor['save']()
        self.assertFalse(self.saved)
        editor['apply_settings']()
        self.assertEqual(self.windows['early'], (181.5, 191.5))
        slider = controls['window_sliders']['early']
        self.assertEqual((slider.min, slider.max), (5, 15))
        editor['selectors']['early'].extents = (-5, 30)
        editor['select_window']('early', 170, 200)
        self.assertEqual(self.windows['early'], (181.5, 191.5))
        np.testing.assert_allclose(editor['selectors']['early'].extents, [5, 15])
        slider.value = (7, 12)
        self.assertEqual(self.windows['early'], (183.5, 188.5))
        editor['apply_settings']()
        editor['save']()
        self.assertEqual(self.saved[-1]['window_bounds_ns']['early'], (181.5, 191.5))
        self.assertAlmostEqual(editor['figure'].axes[0].get_xlim()[0], -10)
        editor['reset']()
        self.assertEqual(self.windows['early'], (179.5, 205))
        self.assertEqual((slider.min, slider.max), (-10, 33.5))

    def test_detection_bounds_reach_optimizer_even_when_current_window_is_outside(self):
        received = []
        def optimize(windows, settings, target, bounds, window_bounds, balance_tolerance):
            received.append(window_bounds)
            return dict(success=True, target_fidelity=target, evaluations=10,
                windows=window_bounds, settings=settings,
                full=dict(fidelity=0.98, rate_hz=0.3), training=dict(lower=0.96), validation=None)
        editor = self.make_editor(optimize)
        for name in ('early', 'late'):
            for control, value in zip(editor['controls']['window_bounds'][name], (4, 12)):
                control.value = value
        editor['optimize']()
        self.assertEqual(received[-1], dict(early=(180.5, 188.5), late=(624.75, 632.75)))
        self.assertEqual(self.windows['early'], (179.5, 205))
        editor['apply_optimization']()
        self.assertEqual(self.windows, received[-1])
        self.assertFalse(editor['state']['dirty'])

    def test_invalid_detection_bounds_leave_applied_results_unchanged(self):
        editor = self.make_editor()
        original = dict(self.windows)
        for limits in ((15, 5), (-11, 20), (3, 100), (float('nan'), 20)):
            for control, value in zip(editor['controls']['window_bounds']['early'], limits):
                control.value = value
            editor['apply_settings']()
            self.assertIn('detection', editor['status'].value)
            self.assertEqual(self.windows, original)
        self.assertEqual(len(self.calls), 1)

    def test_bounds_changed_during_background_search_discard_stale_suggestion(self):
        import asyncio
        import threading
        started, release = threading.Event(), threading.Event()
        def optimize(windows, settings, target, bounds, window_bounds, balance_tolerance):
            started.set()
            release.wait(timeout=3)
            return dict(success=True, target_fidelity=target, evaluations=10,
                windows=windows, settings=settings, full=dict(fidelity=0.98, rate_hz=0.4),
                training=dict(lower=0.96), validation=None)
        editor = self.make_editor(optimize)
        async def scenario():
            try:
                editor['optimize']()
                for _ in range(100):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.01)
                self.assertTrue(started.is_set())
                editor['controls']['window_bounds']['early'][0].value = 1
                release.set()
                for _ in range(100):
                    if not editor['state']['optimization_running']:
                        break
                    await asyncio.sleep(0.01)
                self.assertFalse(editor['state']['optimization_running'])
                self.assertIsNone(editor['state']['optimization'])
                self.assertIn('Inputs changed', editor['status'].value)
                self.assertTrue(editor['controls']['accept_optimization_button'].disabled)
                self.assertEqual(self.settings['ssr_threshold'], 2)
            finally:
                release.set()
        asyncio.run(scenario())

    def test_check_histograms_match_csr_selected_projections_and_unfiltered_final_csr(self):
        cache = dict(entries=[dict(state=spin, shot_counts=np.array(shots)) for spin, shots in [
            ('e1', [[0, 1, 0], [0, 1, 4], [1, 8, 4]]),
            ('e2', [[2, 0, 10], [2, 3, 10]]), ('e1', [[0, 8, 0]])]])
        settings = dict(initial_max=2, final_min=1, ssr_threshold=2)
        histograms = UI.summarize_collection_checks(cache, settings)
        np.testing.assert_array_equal(histograms['ssr_threshold']['e1']['values'], [1, 8])
        np.testing.assert_array_equal(histograms['ssr_threshold']['e1']['counts'], [1, 1])
        self.assertEqual(histograms['ssr_threshold']['e2']['counts'].sum(), 0)
        self.assertEqual(histograms['final_min']['all']['counts'].sum(), 6)
        # SSR and photon selection must not affect these distributions.
        self.assertIs(UI.summarize_collection_checks(cache, dict(settings, ssr_threshold=100)), histograms)
        changed = UI.summarize_collection_checks(cache, dict(settings, initial_max=3))
        np.testing.assert_array_equal(changed['ssr_threshold']['e2']['values'], [0, 3])
        self.assertIs(changed['final_min'], histograms['final_min'])
        strict = UI.summarize_collection_checks(cache, dict(settings, final_min=4))
        self.assertEqual(strict['ssr_threshold']['e1']['counts'].sum(), 0)
        self.assertIs(strict['final_min'], histograms['final_min'])
        editor = self.make_editor(check_histograms=histograms)
        axes = editor['check_histogram_figure'].axes
        self.assertEqual(len(axes), 2)
        self.assertEqual(axes[0].get_title(), 'SSR projections after CSR selection')
        self.assertEqual(axes[1].get_title(), 'Final charge-state readout')
        for ax in axes:
            self.assertEqual(ax.get_yscale(), 'linear')
            self.assertEqual(ax.get_ylabel(), 'Probability per shot')
        self.assertAlmostEqual(axes[0].patches[0].get_data().values.sum(), 1)
        self.assertAlmostEqual(axes[0].patches[1].get_data().values.sum(), 0)
        self.assertAlmostEqual(axes[1].patches[0].get_data().values.sum(), 1)
        image = editor['check_histogram_image'].value
        editor['controls']['values']['ssr_threshold'].value = 4
        self.assertEqual(editor['check_histogram_image'].value, image)
        np.testing.assert_allclose(editor['check_threshold_lines']['ssr_threshold'].get_xdata(), [2.5, 2.5])
        editor['apply_settings']()
        np.testing.assert_allclose(editor['check_threshold_lines']['ssr_threshold'].get_xdata(), [4.5, 4.5])
        self.assertNotEqual(editor['check_histogram_image'].value, image)
        with patch.object(editor['check_histogram_figure'], 'savefig') as render:
            editor['select_window']('early', 181, 195)
            editor['apply_settings']()
            render.assert_not_called()
        editor['save']()
        self.assertIs(self.saved[-1]['check_histograms'], histograms)

    def test_photon_fits_use_current_normalization_and_only_their_fit_regions(self):
        fits = {}
        for name, center in [('Early', 176.5), ('Late', 620.75)]:
            fits[name] = dict(
                prompt=dict(window=(center-2, center+2), params=np.array([4, center, 0.7, 0.1]),
                    model=lambda t, a, c, s, b: a*np.exp(-0.5*((t-c)/s)**2)+b),
                decay=dict(window=(center+3, center+25), params=np.array([2, 6, 0.1]),
                    covariance=np.eye(3), model=lambda t, a, tau, b: a*np.exp(-t/tau)+b))
        editor = self.make_editor(photon_fit=dict(fits=fits))
        for name in ('early', 'late'):
            prompt = editor['photon_fit_lines'][name]['prompt']
            np.testing.assert_allclose([min(prompt.get_xdata()), max(prompt.get_xdata())], [-2, 2])
            self.assertGreater(max(prompt.get_ydata()), 4)
            decay = editor['photon_fit_lines'][name]['decay']
            np.testing.assert_allclose([min(decay.get_xdata()), max(decay.get_xdata())], [3, 25])
            self.assertAlmostEqual(decay.get_ydata()[0], 2.1)
        self.assertIn('6.00 +/- 1.00 ns', editor['fit_status'].value)
        self.assertIn('Pulse separation (late - early): 444.250 ns', editor['fit_status'].value)
        self.assertIn('A_early / A_late: 1.000', editor['fit_status'].value)

        # Compare the current fitted centers and baseline-free amplitudes, not fixed view centers.
        fits['Early']['prompt']['params'] = np.array([6, 177.0, 0.7, 10])
        fits['Late']['prompt']['params'] = np.array([2, 620.0, 0.7, 10])
        editor['apply_settings']()
        self.assertIn('Pulse separation (late - early): 443.000 ns', editor['fit_status'].value)
        self.assertIn('A_early / A_late: 3.000', editor['fit_status'].value)

        fits['Late']['prompt']['params'][0] = 0
        editor['apply_settings']()
        self.assertIn('A_early / A_late: unavailable', editor['fit_status'].value)
        fits.clear()
        editor['apply_settings']()
        self.assertNotIn('Pulse separation', editor['fit_status'].value)
        self.assertNotIn('A_early / A_late', editor['fit_status'].value)

    def test_balance_tolerance_is_editable_without_redraw_and_reaches_optimizer(self):
        received = []
        def optimize(windows, settings, target, bounds, window_bounds, balance_tolerance):
            received.append(balance_tolerance)
            return dict(success=True, target_fidelity=target, balance_tolerance=balance_tolerance,
                evaluations=10, windows=windows, settings=settings,
                full=dict(fidelity=0.98, rate_hz=0.3, balance_fraction=0.5),
                training=dict(lower=0.96, balance_fraction=0.5), validation=None)
        editor = self.make_editor(optimize)
        control = editor['controls']['optimization_balance_tolerance']
        self.assertEqual(control.value, 5)
        with patch.object(editor['figure'].canvas, 'draw') as draw:
            control.value = 3
            draw.assert_not_called()
        self.assertEqual(len(self.calls), 1)
        editor['optimize']()
        self.assertEqual(received, [0.03])
        self.assertIn('50.0:50.0', editor['status'].value)
        control.value = 8
        self.assertIsNone(editor['state']['optimization'])
        self.assertTrue(editor['controls']['accept_optimization_button'].disabled)
        for value in (-1, 51, float('nan')):
            control.value = value
            editor['optimize']()
            self.assertIn('0 and 50', editor['status'].value)
        self.assertEqual(received, [0.03])


if __name__ == '__main__':
    unittest.main()

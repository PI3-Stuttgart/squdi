"""Offline optimization checks with known signal, noise, and held-out sweeps."""
import importlib.util
from pathlib import Path
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("window_optimizer_test", ROOT / "logic/collection_window_optimizer.py")
OPT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OPT)


def example_cache(flip_validation=False):
    entries = []
    for sweep in range(10):
        for state in ("e1", "e2"):
            expected_center = 620 if state == "e1" else 176
            other_center = 176 if state == "e1" else 620
            if flip_validation and sweep >= 8:
                expected_center, other_center = other_center, expected_center
            checks = np.tile([0, 5, 10], (100, 1))
            checks[30:40] = [1, 3, 5]  # Recoverable weak SSR signal.
            checks[40:50] = [3, 1, 1]  # Failed-check noise in the tail.
            indices = np.arange(50)
            delays = np.r_[np.full(20, expected_center + 4), np.full(10, other_center),
                           np.full(10, expected_center + 5), np.full(10, other_center + 14)] * 1000
            entries.append(dict(file=f"{sweep}_{state}.npz", sweep=sweep, state=state,
                shot_counts=checks, shot_index=indices, delay_ps=delays, hist_bins=delays // 1000,
                range_ps=(0, 1_000_000), version=2))
    return dict(entries=entries, time_ns=np.arange(1000), number_of_bins=1000,
                histogram_key=None, histogram=None)


def imbalanced_cache(controllable=True):
    entries = []
    for sweep in range(10):
        for state in ('e1', 'e2'):
            if state == 'e1':
                delays = np.full(100, 624_000)
            else:
                delays = np.r_[np.full(100, 180_000), np.full(200, 190_000 if controllable else 180_000)]
            entries.append(dict(file=f'{sweep}_{state}', sweep=sweep, state=state,
                shot_counts=np.tile([0, 5, 10], (len(delays), 1)),
                shot_index=np.arange(len(delays)), delay_ps=delays,
                hist_bins=delays//1000, range_ps=(0, 1_000_000), version=2))
    return dict(entries=entries)


class WindowOptimizerTests(unittest.TestCase):
    views = dict(early=(166, 210), late=(610, 654))
    windows = dict(early=(179, 205), late=(623, 649))
    settings = dict(initial_max=2, ssr_threshold=4, final_min=2, photon_threshold=0, exactly_one=True)

    def test_sparse_counts_match_cached_full_shots(self):
        spec = importlib.util.spec_from_file_location("correlation_counter_test", ROOT / "logic/correlation_analysis.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        cache = example_cache()
        problem = OPT.prepare_optimizer_data(cache, self.views)
        for exact in (True, False):
            settings = dict(self.settings, exactly_one=exact)
            expected, _, _, _ = helper.count_cached_collection_events(cache, self.windows, settings)
            full, train = OPT.optimizer_counts(problem, self.windows, settings)
            np.testing.assert_array_equal(full, expected)
            np.testing.assert_array_equal(train, expected * 8 // 10)
        self.assertEqual(problem["validation_sweeps"], [8, 9])
        self.assertFalse(problem["checks"].flags.writeable)

    def test_single_probe_keeps_independent_validation_sweeps(self):
        cache = example_cache()
        cache['entries'] = [entry for entry in cache['entries'] if entry['state'] == 'e2']
        problem = OPT.prepare_optimizer_data(cache, self.views)
        self.assertEqual(problem['validation_sweeps'], [8, 9])
        self.assertEqual(problem['training_sweeps'], list(range(8)))

    def optimize(self, problem, **overrides):
        options = dict(target_fidelity=0.95, max_evaluations=1500, max_seconds=2,
            window_step_ns=2, acquisition_time_s=100,
            threshold_values=dict(initial_max=[1, 2, 4], ssr_threshold=[0, 2, 4, 6],
                                  final_min=[0, 2, 6], photon_threshold=[0]))
        options.update(overrides)
        return OPT.optimize_collection_settings(problem, self.windows, self.settings, **options)

    def test_full_ssr_search_counts_match_binary_counter_with_optional_cuts(self):
        spec = importlib.util.spec_from_file_location('binary_counter', ROOT/'logic/correlation_full_ssr.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        cache = example_cache()
        for entry in cache['entries']:
            entry['shot_counts'][::3, 1] = 0
        problem = OPT.prepare_optimizer_data(cache, self.views)
        for init_cut in (True, False):
            for csr_cut in (True, False):
                settings = dict(self.settings, full_ssr=True, apply_init_cut=init_cut, apply_csr_cut=csr_cut)
                expected, _ = helper.count_events(cache, self.windows, settings)
                full, train = OPT.optimizer_counts(problem, self.windows, settings)
                np.testing.assert_array_equal(full, expected.sum(axis=0))
                np.testing.assert_array_equal(train, full*8//10)
        result = OPT.optimize_collection_settings(problem, self.windows, settings,
                    target_fidelity=.1, min_events=5, min_events_per_projection=1,
                    balance_tolerance=.5, max_evaluations=50, max_seconds=2)
        self.assertTrue(result['settings']['full_ssr'])
        self.assertFalse(result['settings']['apply_init_cut'])
        self.assertFalse(result['settings']['apply_csr_cut'])

    def test_improves_rate_without_weakening_fidelity_constraint(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        baseline, _ = OPT.optimizer_counts(problem, self.windows, self.settings)
        result = self.optimize(problem)
        self.assertTrue(result["success"])
        self.assertGreaterEqual(result["training"]["lower"], 0.95)
        self.assertGreater(result["full"]["events"], baseline.sum())
        self.assertAlmostEqual(result["full"]["rate_hz"], result["full"]["events"] / 100)
        self.assertLessEqual(result["evaluations"], 1500)
        self.assertEqual(result["settings"]["exactly_one"], self.settings["exactly_one"])
        for name, limits in result["windows"].items():
            self.assertLessEqual(self.views[name][0], limits[0])
            self.assertLessEqual(limits[1], self.views[name][1])
            self.assertGreaterEqual(limits[1] - limits[0], 2)

    def test_holdout_does_not_choose_the_settings(self):
        normal = self.optimize(OPT.prepare_optimizer_data(example_cache(), self.views), max_evaluations=300)
        changed = self.optimize(OPT.prepare_optimizer_data(example_cache(True), self.views), max_evaluations=300)
        self.assertEqual(normal["settings"], changed["settings"])
        self.assertEqual(normal["windows"], changed["windows"])
        self.assertEqual(normal["training"], changed["training"])
        self.assertEqual(changed["validation"]["fidelity"], 0)
        self.assertTrue(normal["validation_passed"])
        self.assertFalse(changed["validation_passed"])

    def test_unsupported_or_impossible_target_does_not_offer_success(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        result = self.optimize(problem, target_fidelity=0.99999, max_evaluations=100)
        self.assertFalse(result["success"])
        result = self.optimize(problem, min_events=10000, max_evaluations=100)
        self.assertFalse(result["success"])
        with self.assertRaises(ValueError):
            self.optimize(problem, target_fidelity=1)

    def test_hard_bounds_exclude_outside_current_values_from_every_candidate(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        bounds = dict(initial_max=(1, 1), ssr_threshold=(2, 3), final_min=(2, 2), photon_threshold=(1, 1))
        result = self.optimize(problem, threshold_bounds=bounds, max_evaluations=200)
        for row in [result["settings"], *result["trials"]]:
            for key, (low, high) in bounds.items():
                self.assertLessEqual(low, row[key])
                self.assertLessEqual(row[key], high)
        self.assertEqual(result["search_config"]["threshold_bounds"]["ssr_threshold"], [2, 3])
        with self.assertRaises(ValueError):
            self.optimize(problem, threshold_bounds=dict(ssr_threshold=(5, 2)))

    def test_bounds_grid_includes_endpoints_and_rejects_huge_or_invalid_ranges(self):
        self.assertEqual(OPT.threshold_grid_from_bounds(dict(ssr_threshold=(2.5, 4)))['ssr_threshold'], [2.5, 3.5, 4])
        self.assertEqual(OPT.threshold_grid_from_bounds(dict(final_min=(3, 3)))['final_min'], [3])
        for bounds in (dict(ssr_threshold=(5, 2)), dict(ssr_threshold=(0, 1000000)),
                       dict(ssr_threshold=(0, float('nan')))):
            with self.assertRaises(ValueError):
                OPT.threshold_grid_from_bounds(bounds)

    def test_detection_bounds_constrain_every_trial_with_current_windows_outside(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        bounds = dict(early=(179.5, 184.25), late=(623.5, 628.25))
        result = self.optimize(problem, window_bounds=bounds, max_evaluations=200)
        self.assertTrue(result['success'])
        for trial in result['trials']:
            for name, (low, high) in bounds.items():
                self.assertLessEqual(low, trial[f'{name}_start_ns'])
                self.assertLessEqual(trial[f'{name}_stop_ns'], high)
                self.assertGreaterEqual(trial[f'{name}_stop_ns'] - trial[f'{name}_start_ns'], 2)
        self.assertEqual(result['search_config']['window_bounds_ns']['early'], [179.5, 184.25])
        self.assertEqual(problem['views'], self.views)

    def test_detection_bounds_reject_invalid_ranges_and_impossible_width(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        for limits in ((180, 179), (165, 180), (180, 211), (180, 181), (180, float('nan'))):
            with self.assertRaises(ValueError):
                self.optimize(problem, window_bounds=dict(early=limits), max_evaluations=20)

    def test_every_candidate_uses_identical_relative_windows_with_fractional_fitted_centers(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        initial = dict(early=(179.1, 205.2), late=(623.4, 635.65))
        bounds = dict(early=(179.125, 190.875), late=(623.875, 630.125))
        centers = dict(early=176.137, late=620.684)  # Not inferred from the zoom origins.
        result = OPT.optimize_collection_settings(problem, initial, self.settings,
            window_bounds=bounds, window_step_ns=2, min_window_ns=2,
            max_evaluations=300, max_seconds=2, centers_ns=centers)
        self.assertTrue(result['success'])
        self.assertTrue(result['search_config']['equal_window_durations'])
        self.assertTrue(result['search_config']['equal_relative_windows'])
        self.assertEqual(result['search_config']['reference_centers_ns'], centers)
        self.assertEqual(result['search_config']['common_relative_bounds_ns'], [3.191, 9.441])
        self.assertEqual(result['search_config']['window_precision_ps'], 1)
        self.assertGreater(len({row['window_duration_ns'] for row in result['trials']}), 1)
        for row in result['trials']:
            widths = []
            offsets = []
            for name, (low, high) in bounds.items():
                start, stop = row[f'{name}_start_ns'], row[f'{name}_stop_ns']
                self.assertLessEqual(low, start)
                self.assertLessEqual(stop, high)
                widths.append(round(stop * 1000) - round(start * 1000))
                offsets.append((round(start * 1000) - round(centers[name] * 1000),
                                round(stop * 1000) - round(centers[name] * 1000)))
            self.assertEqual(widths[0], widths[1])
            self.assertEqual(offsets[0], offsets[1])
            self.assertEqual(offsets[0], (round(row['start_offset_ns'] * 1000),
                                         round(row['stop_offset_ns'] * 1000)))
            self.assertEqual(widths[0], round(row['window_duration_ns'] * 1000))
        durations = [round(b * 1000) - round(a * 1000) for a, b in result['windows'].values()]
        self.assertEqual(durations, [round(result['window_duration_ns'] * 1000)] * 2)
        for name in ('early', 'late'):
            np.testing.assert_allclose(np.asarray(result['windows'][name]) - centers[name],
                                       result['window_offsets_ns'], atol=1e-10, rtol=0)

    def test_incompatible_relative_bounds_are_rejected_even_if_each_window_fits(self):
        problem = OPT.prepare_optimizer_data(example_cache(), self.views)
        with self.assertRaisesRegex(ValueError, 'no common relative window'):
            self.optimize(problem, window_bounds=dict(early=(179, 183), late=(635, 640)))

    def test_equal_duration_is_hard_even_when_fidelity_or_balance_cannot_pass(self):
        problem = OPT.prepare_optimizer_data(imbalanced_cache(False), self.views)
        result = self.optimize(problem, target_fidelity=0.99999, max_evaluations=200)
        self.assertFalse(result['success'])
        self.assertTrue(result['trials'])
        for row in result['trials']:
            self.assertEqual(round(row['early_stop_ns'] * 1000) - round(row['early_start_ns'] * 1000),
                             round(row['late_stop_ns'] * 1000) - round(row['late_start_ns'] * 1000))

    def test_balance_constraint_can_trade_rate_for_equal_desired_outputs(self):
        problem = OPT.prepare_optimizer_data(imbalanced_cache(), self.views)
        strict = self.optimize(problem, balance_tolerance=0.05)
        loose = self.optimize(problem, balance_tolerance=0.5)
        self.assertTrue(strict['success'])
        self.assertAlmostEqual(strict['training']['balance_fraction'], 0.5)
        self.assertEqual(strict['full']['events'], 2000)
        self.assertEqual(loose['full']['events'], 4000)
        self.assertAlmostEqual(loose['full']['balance_fraction'], 0.75)
        feasible = [row for row in strict['trials'] if row['feasible']]
        self.assertTrue(feasible)
        self.assertTrue(all(abs(row['training_balance_fraction']-0.5) <= 0.05+1e-12 for row in feasible))
        self.assertEqual(strict['training']['balanced_events'], max(row['training_balanced_events'] for row in feasible))
        self.assertEqual(strict['search_config']['balance_tolerance'], 0.05)

    def test_perfect_fidelity_does_not_pass_when_balance_is_impossible(self):
        problem = OPT.prepare_optimizer_data(imbalanced_cache(False), self.views)
        result = self.optimize(problem, max_evaluations=300)
        self.assertFalse(result['success'])
        self.assertTrue(all(not row['feasible'] for row in result['trials']))
        self.assertGreater(result['training']['lower'], 0.95)
        self.assertGreater(result['training']['balance_deviation'], 0.05)
        for tolerance in (-0.01, 0.51, float('nan')):
            with self.assertRaisesRegex(ValueError, 'balance tolerance'):
                self.optimize(problem, balance_tolerance=tolerance)

    def test_heldout_balance_is_checked_but_does_not_guide_selection(self):
        cache = example_cache()
        extra = [entry for entry in cache['entries'] if entry['sweep'] >= 8 and entry['state'] == 'e2']
        changed = dict(entries=[*cache['entries'], *extra, *extra])
        normal = self.optimize(OPT.prepare_optimizer_data(cache, self.views), max_evaluations=300)
        skewed = self.optimize(OPT.prepare_optimizer_data(changed, self.views), max_evaluations=300)
        self.assertEqual(normal['settings'], skewed['settings'])
        self.assertEqual(normal['windows'], skewed['windows'])
        self.assertEqual(normal['training'], skewed['training'])
        self.assertTrue(skewed['validation_fidelity_passed'])
        self.assertFalse(skewed['validation_balance_passed'])
        self.assertFalse(skewed['validation_passed'])
        self.assertAlmostEqual(skewed['validation']['balance_fraction'], 0.75)


if __name__ == "__main__":
    unittest.main()

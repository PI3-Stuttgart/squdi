"""Binary assignment, matching cuts and calibrated correlation inference."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('full_ssr', ROOT/'logic/correlation_full_ssr.py')
FULL = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FULL)


class FullSSRTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(initial_max=2, final_min=1, ssr_threshold=0,
                             exactly_one=True, photon_threshold=0)

    def test_zero_counts_assign_opposite_state_for_both_probes(self):
        entries = []
        for state in ('e1', 'e2'):
            entries.append(dict(state=state, file=state, sweep=0, range_ps=(0, 20000),
                shot_counts=np.array([[0, 0, 2], [0, 1, 2], [0, 0, 2], [3, 0, 2], [0, 0, 0]]),
                shot_index=np.arange(5), delay_ps=np.array([1000, 11000, 11000, 1000, 1000])))
        counts, rows = FULL.count_events(dict(entries=entries), dict(early=(0, 2), late=(10, 12)), self.settings)
        np.testing.assert_array_equal(counts[0], [[0, 1], [1, 1]])
        np.testing.assert_array_equal(counts[1], [[1, 1], [0, 1]])
        self.assertEqual(rows.photon_heralded_shots.sum(), 6)
        self.assertEqual(rows.zero_ssr_shots.sum(), 4)
        self.assertEqual(rows.bright_ssr_shots.sum()+rows.dark_ssr_shots.sum(), 6)
        settings = dict(self.settings, apply_init_cut=False, apply_csr_cut=False)
        more, _ = FULL.count_events(dict(entries=entries), dict(early=(0, 2), late=(10, 12)), settings)
        self.assertEqual(more.sum(), 10)

    def test_assignment_is_recalculated_with_ssr_and_charge_cuts(self):
        samples = {}
        for probe in ('e1', 'e2'):
            for prepared in ('e1', 'e2'):
                samples[probe, prepared] = np.array([[0, 0, 2], [0, 1, 2], [0, 3, 2], [0, 4, 0]])
        cal = dict(samples=samples)
        # Add distinguishability to avoid the correctly rejected identical columns.
        samples['e1', 'e2'] = np.array([[0, 0, 2]]*4)
        samples['e2', 'e1'] = np.array([[0, 0, 2]]*4)
        matrix, counts = FULL.assignment(cal, self.settings)
        np.testing.assert_allclose(matrix[0], [[2/3, 0], [1/3, 1]])
        changed, _ = FULL.assignment(cal, dict(self.settings, ssr_threshold=2, apply_csr_cut=False))
        np.testing.assert_allclose(changed[0], [[.5, 0], [.5, 1]])
        self.assertEqual(counts[0, :, 0].sum(), 3)

    def test_joint_fit_recovers_true_population_with_unequal_probe_runs(self):
        matrices = np.array([[[.8, .02], [.2, .98]], [[.99, .2], [.01, .8]]])
        population = np.array([[.05, .45], [.4, .1]])
        counts = np.round((matrices @ population)*np.array([100000, 300000])[:, None, None]).astype(int)
        fitted = FULL.fit_population(counts, matrices)
        np.testing.assert_allclose(fitted, population, atol=2e-5)
        result = FULL.summarize(counts, matrices, np.round(matrices*5000).astype(int), bootstrap=30)
        self.assertAlmostEqual(result['corrected_fz'], .85, places=4)
        self.assertGreater(result['corrected_fz_se'], 0)
        self.assertAlmostEqual(result['corrected'].sum(), 1)

    def test_boundary_fit_is_physical(self):
        matrices = np.array([[[.8, .1], [.2, .9]]]*2)
        counts = np.array([[[0, 900], [100, 0]]]*2)
        fitted = FULL.fit_population(counts, matrices)
        self.assertTrue((fitted >= 0).all())
        self.assertAlmostEqual(fitted.sum(), 1)

    def test_plot_overlays_raw_bars_in_matching_early_major_order(self):
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        import pandas as pd
        raw = np.array([[.1, .4], [.3, .2]])
        stats = dict(raw=raw, corrected=raw, corrected_se=np.full((2, 2), .01),
                     total=100, raw_fz=.7, raw_fz_se=.02, corrected_fz=.7,
                     corrected_fz_se=.03, matrices=np.array([np.eye(2)]*2))
        figure, ax = plt.subplots()
        try:
            FULL.plot(stats, pd.DataFrame(dict(bright_ssr_shots=[60], dark_ssr_shots=[40])), 10, ax)
            corrected, observed = ax.containers[1], ax.containers[3]
            np.testing.assert_allclose([b.get_height() for b in observed], raw.T.ravel()*100)
            for a, b in zip(corrected, observed):
                self.assertEqual(a.get_x(), b.get_x())
                self.assertEqual(a.get_width(), b.get_width())
                self.assertLess(b.get_alpha(), 1)
        finally:
            plt.close(figure)

    def test_uninformative_calibration_is_rejected(self):
        samples = {(p, s): np.array([[0, 0, 2], [0, 1, 2]])
                   for p in ('e1', 'e2') for s in ('e1', 'e2')}
        with self.assertRaisesRegex(ValueError, 'cannot distinguish'):
            FULL.assignment(dict(samples=samples), self.settings)

    def test_changed_cuts_require_original_calibration_shots(self):
        cal = dict(samples={}, calibration=dict(selection=dict(apply_init_cut=False,
            apply_csr_cut=False, init_threshold=1, csr_threshold=5), decision_rule=dict(threshold=1),
            results={s: dict(counts=[[80, 2], [20, 98]]) for s in ('e1', 'e2')}))
        settings = dict(self.settings, apply_init_cut=False, apply_csr_cut=False)
        FULL.assignment(cal, settings)
        with self.assertRaisesRegex(ValueError, 'Calibration shots are needed'):
            FULL.assignment(cal, dict(settings, ssr_threshold=1))

    def test_mismatched_hardware_settings_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'ssr_fidelity_calibration.json').write_text(json.dumps(dict(
                status='available', calibration=dict(source_run='unused'), matches_run_settings=False,
                differences=[dict(setting='ssr.duration', run=300000, calibrated=100000)])))
            with self.assertRaisesRegex(ValueError, 'do not match'):
                FULL.load_calibration(directory)


if __name__ == '__main__':
    unittest.main()

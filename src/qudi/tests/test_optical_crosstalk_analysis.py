"""Unequal exposures, optical gate reconstruction, and crosstalk uncertainties."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('crosstalk_test', ROOT/'logic/optical_crosstalk_analysis.py')
CT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CT)


class CrosstalkTests(unittest.TestCase):
    def test_prompt_gaussian_recovers_fwhm_for_different_bin_widths(self):
        from types import SimpleNamespace
        from scipy.special import erf
        for width in (.25, 1.):
            edges = np.arange(190, 211+width/2, width)
            sigma = .85
            expected = 3000*sigma*np.sqrt(np.pi/2)*(
                erf((edges[1:]-200)/(np.sqrt(2)*sigma))-
                erf((edges[:-1]-200)/(np.sqrt(2)*sigma)))+20*np.diff(edges)
            analysis = SimpleNamespace(edges_ps=edges*1000, bin_width_ns=width,
                counts={'e1':np.round(expected), 'e2':np.round(expected*.7)},
                exposures={'e1':100000, 'e2':70000})
            fitted = CT.fit_prompt_gaussians(analysis, window_ns=(196,204))
            for row in fitted['summary'].itertuples():
                self.assertAlmostEqual(row.fwhm_ns, 2*np.sqrt(2*np.log(2))*sigma, delta=.02)
                self.assertGreater(row.fwhm_se_ns, 0)
                self.assertTrue(row.reliable)
            automatic = CT.fit_prompt_gaussians(analysis, search_window_ns=(195,205), half_width_ns=4)
            self.assertAlmostEqual(automatic['summary'].iloc[0].center_ns, 200, delta=.02)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        (self.path/'histogram_shots').mkdir()
        seq = [['init', '<', 1, 1, 0, 1], ['result', '>', 0, 1, 0, 1],
               ['init', '>', 1, 1, 0, 1], ['init', '>', 5, 1, 0, 1]]
        rows = []
        for state, n, ids, delays in [('e1', 2, [0, 1, 0], [205000, 220000, 196000]),
                                     ('e2', 4, [0, 2, 0], [205000, 205000, 196000])]:
            row = dict(sweeps=0, init_state=state)
            shots = np.zeros((n, 4), dtype=int)
            shots[:, 1] = np.bincount(np.array(ids)[:2], minlength=n)
            shots[:, 2] = 2
            shots[:, 3] = 6 if state == 'e1' else 0
            np.save(self.path/f'{state}.npy', shots.ravel())
            (self.path/f'{state}.json').write_text(json.dumps(dict(analyze_sequence=seq,
                number_of_simultaneous_measurements=1)))
            refs = 1_000_000 + np.arange(n)*2_000_000
            meta = dict(format='nuclearops-shot-histogram', version=2, status='complete',
                        scan_rows=[row], detector_channel=3, histogram_trigger_channel=8,
                        step_click_channels=[2, 3, 2, 2])
            np.savez_compressed(self.path/'histogram_shots'/f'{state}.npz', metadata_json=json.dumps(meta),
                shot_counts=shots, shot_index=ids, timestamp_ps=refs[ids]+delays, reference_ps=refs,
                gate_start_ps=(refs[:, None]+[-200000, 200000, 300000, 600000]).ravel(),
                gate_stop_ps=(refs[:, None]+[-100000, 260000, 500000, 800000]).ravel())
            rows.append(dict(**row, trace=f'{state}.npy', end_time='2026-11-05T12:00:00',
                             events=2, result_0=1, average_counts=1))
        (self.path/'results.json').write_text(json.dumps(dict(data=rows)))

    def test_matched_normalization_and_optical_gate_validation(self):
        data = CT.load_crosstalk(self.path, normalization_shots=10)
        windows = CT.summarize_windows(data)
        self.assertEqual(data.exposures, {'e1': 2, 'e2': 4})
        self.assertEqual(data.acquisitions.gate_photons.tolist(), [2, 2])
        np.testing.assert_allclose(data.acquisitions.gate_start_ns, 200)
        np.testing.assert_allclose(data.acquisitions.gate_stop_ns, 260)
        np.testing.assert_allclose(windows.metrics.crosstalk_ratio, 0.5)
        np.testing.assert_allclose(windows.metrics.contrast, 1/3)
        self.assertTrue((windows.metrics.ratio_ci95_low < 0.5).all())
        self.assertTrue((windows.metrics.ratio_ci95_high > 0.5).all())
        self.assertEqual(windows.totals.histogram_photons.tolist(), [2, 2])

    def test_state_checks_can_leave_zero_shots_without_inventing_a_ratio(self):
        data = CT.load_crosstalk(self.path, selection='prep_charge')
        self.assertEqual(data.exposures, {'e1': 2, 'e2': 0})
        self.assertTrue(np.isnan(data.normalized['e2']).all())
        metrics = CT.summarize_windows(data).metrics
        self.assertTrue(metrics.crosstalk_ratio.isna().all())

    def test_wrong_gate_association_is_rejected(self):
        path = self.path/'histogram_shots/e1.npz'
        with np.load(path) as archive:
            arrays = {key: archive[key].copy() for key in archive.files}
        arrays['timestamp_ps'][0] += 100_000
        np.savez_compressed(path, **arrays)
        with self.assertRaisesRegex(ValueError, 'do not reconstruct'):
            CT.load_crosstalk(self.path)

    def test_unpaired_result_is_excluded_before_looking_for_files(self):
        path = self.path/'results.json'
        payload = json.loads(path.read_text())
        payload['data'].append(dict(payload['data'][0], sweeps=1))
        path.write_text(json.dumps(payload))
        data = CT.load_crosstalk(self.path)
        self.assertEqual(data.unpaired_sweeps, [1])
        self.assertEqual(len(data.acquisitions), 2)

    def test_background_windows_must_not_overlap_signal(self):
        data = CT.load_crosstalk(self.path)
        with self.assertRaisesRegex(ValueError, 'not overlap'):
            CT.summarize_windows(data, background_windows_ns=((210, 250),))

    def test_zero_counts_use_a_statistical_limit_not_pseudocounts(self):
        point, low, high = CT.poisson_ratio(20, 0, 100, 100)
        self.assertEqual((point, low), (0, 0))
        self.assertGreater(high, 0)
        self.assertTrue(np.isnan(CT.poisson_ratio(0, 0, 100, 100)).all())


if __name__ == '__main__':
    unittest.main()

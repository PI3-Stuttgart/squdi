"""Offline two-colour SSR analysis; no Qudi imports or hardware required."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ['MPLBACKEND'] = 'Agg'
import matplotlib.pyplot as plt
import numpy as np

NOTEBOOK = Path(__file__).resolve().parents[1] / 'jupyternotebooks/Qinu_stuff/ssr_calibration_analysis.ipynb'


def definitions():
    notebook = json.loads(NOTEBOOK.read_text(encoding='utf-8'))
    scope = {'np': np}
    exec(''.join(notebook['cells'][3]['source']), scope)
    return scope


class SSRNotebookTests(unittest.TestCase):
    def test_physical_state_classification_for_both_probe_orders(self):
        classify = definitions()['classify_shots']
        shots = np.array([[0, 4, 0, 10], [0, 0, 4, 10], [0, 4, 4, 10],
                          [0, 0, 0, 10], [2, 4, 0, 10], [0, 4, 0, 0]])
        arguments = dict(thresholds={'e1': 1, 'e2': 1}, margins={'e1': 0, 'e2': 0},
                         initial_max=1, final_min=5)
        for first, counts in (('e1', shots), ('e2', shots[:, [0, 2, 1, 3]])):
            with self.subTest(first=first):
                result = classify(counts, first, **arguments)
                np.testing.assert_array_equal(result['e1'], [True, False, False, False, False, False])
                np.testing.assert_array_equal(result['e2'], [False, True, False, False, False, False])
                self.assertEqual(result['both_bright'].sum(), 1)
                self.assertEqual(result['both_dark'].sum(), 1)

    def test_guard_band_and_zero_event_intervals(self):
        scope = definitions()
        classified = scope['classify_shots'](
            np.array([[0, 4, 1, 10], [0, 3, 1, 10], [0, 4, 2, 10]]), 'e1',
            {'e1': 2, 'e2': 2}, {'e1': 1, 'e2': 1}, 1, 5)
        self.assertEqual(classified['e1'].sum(), 1)
        self.assertEqual(classified['guard'].sum(), 2)
        probability, lower, upper = scope['wilson_interval']([0, 0, 10], [0, 10, 10])
        self.assertTrue(np.isnan(probability[0]))
        self.assertGreater(upper[1], 0)
        self.assertLess(lower[2], 1)

    def test_complete_notebook_on_saved_four_gate_traces(self):
        notebook = json.loads(NOTEBOOK.read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'traces').mkdir()
            (root / 'measurement.json').write_text(json.dumps({'format': 'nuclearops-efficient-traces'}))
            setup = {'ssr': {'threshold': 1, 'init_threshold': 1},
                     'csr': {'csr_threshold': 99, 'use_crc_threshold': True}, 'crc': {'threshold': 5}}
            (root / 'setup_parameters.json').write_text(json.dumps({'parameters': setup}))
            analysis = {'number_of_simultaneous_measurements': 1, 'binning_factor': 1,
                        'analyze_sequence': [['init', '<', 1, 1, 0, 1], ['init', '>', 1, 1, 0, 1],
                                             ['result', '>', 1, 1, 0, 1], ['init', '>', 5, 1, 0, 1]]}
            base = np.array([[0, 4, 0, 10], [0, 4, 0, 10], [0, 0, 4, 10], [0, 0, 0, 10],
                             [0, 4, 4, 10], [2, 4, 0, 10], [0, 4, 0, 0], [0, 2, 0, 10]], dtype=np.int16)
            rows = []
            for time_ns in (1000, 2000):
                for state in ('e1', 'e2'):
                    relative = Path('traces', f'{time_ns}_{state}.npy')
                    values = base if state == 'e1' else base[:, [0, 2, 1, 3]]
                    np.save(root / relative, values.ravel())
                    (root / relative.with_suffix('.json')).write_text(json.dumps(analysis))
                    # Bogus live probabilities/events verify analysis uses raw counts only.
                    rows.append(dict(sweeps=0, init_state=state, first_probe_state='e1',
                                     ssr_readout_time=time_ns, trace=relative.as_posix(), result_0=0, events=0))
            (root / 'results.json').write_text(json.dumps({'data': rows}))
            namespace = {}
            with patch.object(plt, 'show'):
                for i, cell in enumerate(notebook['cells']):
                    if cell['cell_type'] == 'code':
                        exec(compile(''.join(cell['source']), f'cell_{i}', 'exec'), namespace)
                        if i == 1:
                            namespace.update(DATA_DIR=root, EXPORT_DIR=root / 'exports', display=lambda *a: None)
            summary = namespace['summary']
            np.testing.assert_allclose(summary.accuracy, 0.75)
            np.testing.assert_allclose(summary.acceptance, 4/6)
            np.testing.assert_allclose(namespace['balanced_accuracy'].balanced_accuracy, 0.75)
            self.assertEqual(summary.total_shots.sum(), 32)
            self.assertEqual(namespace['csr_threshold'], 5)
            for name in ('fig_ssr', 'fig_counts'):
                namespace[name].canvas.draw()
                plt.close(namespace[name])
            self.assertTrue((root / 'exports/probe_count_diagnostics.png').exists())


if __name__ == '__main__':
    unittest.main()

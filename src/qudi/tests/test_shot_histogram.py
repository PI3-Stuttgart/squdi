"""Synthetic shot association, postselection and compact-storage checks."""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
import numpy as np
import pandas as pd
from qudi.logic.shot_histogram import (compact_recording, filtered_histogram,
                                      load_shot_events, photon_window_correlations)


def example():
    events = []
    for shot in range(3):
        offset = shot * 10000
        for step in range(5):
            events.extend([(offset + step * 1000, 5, 0),
                           (offset + step * 1000 + 100, 4, 0)])
        events.append((offset + 500, 8, 0))
    events += [(50, 3, 0), (1030, 3, 0), (12030, 3, 0)]
    events.sort()
    counts = np.array([[0, 1, 0, 2, 8], [0, 0, 1, 0, 8], [0, 0, 0, 3, 8]])
    metadata = {'status': 'complete', 'simultaneous_measurements': 1,
        'detector_channel': 3, 'histogram_trigger_channel': 8,
        'gate_start_channel': 5, 'gate_stop_channel': 4,
        'step_click_channels': [2, 3, 3, 2, 2], 'bin_width_ps': 100,
        'number_of_bins': 30, 'scan_rows': [{'sweeps': 0, 'SSR_state': 'e1'}],
        'analyze_sequence': [['init', '<', 1, 1, 0, 1, None],
                             ['init', '>', 0, 1, 0, 1, 3],
                             ['init', '>', 0, 1, 0, 1, 3],
                             ['result', '>', 1, 1, 0, 1, None],
                             ['init', '>', 5, 1, 0, 1, None]]}
    return events, counts, metadata


def reader_for(events):
    class Reader:
        def __init__(self, filename):
            self.events = list(events)
        def hasData(self):
            return bool(self.events)
        def getData(self, n):
            # Small chunks deliberately split gates/shots across reader calls.
            chunk, self.events = self.events[:7], self.events[7:]
            a = np.array(chunk, dtype=np.int64)
            return SimpleNamespace(getTimestamps=lambda: a[:, 0],
                                   getChannels=lambda: a[:, 1], getEventTypes=lambda: a[:, 2])
    return Reader


class ShotHistogramTests(unittest.TestCase):
    def test_compaction_and_successful_zero_photon_shots(self):
        events, counts, metadata = example()
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory, 'owned.ttbin')
            raw.write_bytes(b'temporary raw stream')
            part = Path(directory, 'owned.1.ttbin')
            part.write_bytes(b'part')
            other = Path(directory, 'owned_other.ttbin')
            other.write_bytes(b'unrelated stream')
            compact = compact_recording(raw, counts.ravel(), metadata, reader_for(events))
            self.assertFalse(raw.exists())
            self.assertFalse(part.exists())
            self.assertTrue(other.exists())
            with np.load(compact, allow_pickle=False) as saved:
                np.testing.assert_array_equal(saved['timestamp_ps'], [50, 1030, 12030])
                np.testing.assert_array_equal(saved['shot_index'], [0, 0, 1])
                self.assertLess(saved['timestamp_ps'].dtype.itemsize, 8)
                self.assertLess(saved['shot_counts'].dtype.itemsize, 8)
            histogram = filtered_histogram([compact], {0: ('<', 1), 3: ('>', 1), 4: ('>', 5)})
            self.assertEqual(histogram['accepted_shots'], 2)
            self.assertEqual(histogram['recorded_shots'], 3)
            self.assertEqual(histogram['counts'].sum(), 1)
            self.assertEqual(histogram['counts_per_accepted_shot'][5], 0.5)
            # A long window still cannot collect another shot's photon.
            all_shots = filtered_histogram([compact], {}, number_of_bins=1000)
            self.assertEqual(all_shots['counts'].sum(), 2)
            no_shots = filtered_histogram([compact], {3: ('>', 999)})
            self.assertEqual(no_shots['accepted_shots'], 0)
            self.assertTrue(np.isnan(no_shots['counts_per_accepted_shot']).all())

    def test_all_events_survive_and_windows_can_be_changed_after_recording(self):
        events, counts, metadata = example()
        events += [(-10, 3, 0), (5000, 3, 0), (24500, 3, 0),
                   (30000, 5, 0), (30100, 4, 0), (30500, 8, 0), (30530, 3, 0)]
        events.sort()
        detector_times = np.array([time for time, channel, _ in events if channel == 3])
        with tempfile.TemporaryDirectory() as directory:
            target = compact_recording(Path(directory, 'all.ttbin'), counts.ravel(), metadata,
                                       reader_for(events))
            with np.load(target, allow_pickle=False) as saved:
                meta = json.loads(str(saved['metadata_json']))
                np.testing.assert_array_equal(saved['timestamp_ps'].astype(np.int64)
                                              + meta['clock_origin_ps'], detector_times)
                self.assertEqual(meta['unassigned_photons'], 2)
                self.assertEqual(meta['version'], 2)
                np.testing.assert_array_equal(saved['shot_counts'], counts)
            conditions = {0: ('<', 1), 3: ('>', 1), 4: ('>', 5)}
            selected = load_shot_events(target, conditions)
            np.testing.assert_array_equal(selected['delay_ps'], [-450, 530, 4500, 4000])
            before = filtered_histogram([target], conditions, time_window_ps=(-500, 0))
            self.assertEqual(before['counts'].sum(), 1)
            after = filtered_histogram([target], conditions, time_window_ps=(4000, 6000))
            self.assertEqual(after['counts'].sum(), 2)
            corr = photon_window_correlations([target], (500, 600), (1500, 1600), conditions)
            self.assertEqual(corr['e1']['accepted_shots'], 2)
            self.assertEqual(corr['e1']['early'], 1)
            self.assertEqual(corr['e1']['late'], 0)  # failed-SSR shot remains on disk, excluded here
            self.assertEqual(corr['e1']['neither'], 1)
            changed = photon_window_correlations([target], (500, 600), (4000, 6000), conditions)
            self.assertEqual(changed['e1']['both'], 1)
            self.assertEqual(changed['e1']['late'], 2)

    def test_loss_missing_markers_and_count_mismatch_keep_raw_files(self):
        original, counts, metadata = example()
        for failure in ('overflow', 'missing_gate', 'missing_reference', 'counts'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                events = list(original)
                trace = counts.copy()
                if failure == 'overflow':
                    events[2] = (*events[2][:2], 2)
                elif failure == 'missing_gate':
                    events = [e for e in events if e[:2] != (1000, 5)]
                elif failure == 'missing_reference':
                    events = [e for e in events if e[:2] != (10500, 8)]
                else:
                    trace[0, 1] = 2
                raw = Path(directory, 'recording.ttbin')
                raw.write_bytes(b'recovery')
                with self.assertRaises(ValueError):
                    compact_recording(raw, trace.ravel(), metadata, reader_for(events))
                self.assertTrue(raw.exists())
                self.assertFalse(raw.with_suffix('.npz').exists())

    def test_validation_error_releases_reader_while_traceback_is_still_alive(self):
        import gc
        import weakref
        events, counts, metadata = example()
        events[2] = (*events[2][:2], 2)
        references = []
        original = reader_for(events)
        def factory(filename):
            reader = original(filename)
            references.append(weakref.ref(reader))
            return reader
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory, 'overflow.ttbin')
            raw.write_bytes(b'recovery')
            try:
                compact_recording(raw, counts.ravel(), metadata, factory)
            except ValueError as error:
                self.assertIn('overflow.ttbin', str(error))
                self.assertIn('type 2: 1', str(error))
                gc.collect()
                self.assertIsNone(references[0](), 'Exception traceback retained the native reader')
            else:
                self.fail('Lost tags should reject the recording')
            self.assertTrue(raw.exists())

    def test_offline_recovery_masks_ambiguous_shots_without_losing_raw_events(self):
        events, counts, metadata = example()
        events = [event for event in events if event[:2] != (10500, 8)]
        events.append((550, 8, 0))  # Two references for shot 0, none for shot 1.
        events.sort()
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory, 'references.ttbin')
            raw.write_bytes(b'raw')
            with self.assertRaisesRegex(ValueError, '1 missing, 1 duplicated'):
                compact_recording(raw, counts.ravel(), metadata, reader_for(events))
            target = compact_recording(raw, counts.ravel(), metadata, reader_for(events),
                                       exclude_ambiguous_references=True)
            with np.load(target) as archive:
                np.testing.assert_array_equal(archive['shot_counts'], counts)
                np.testing.assert_array_equal(archive['reference_valid'], [False, False, True])
                self.assertEqual(len(archive['timestamp_ps']), 3)  # All photons retained.
                self.assertEqual(len(archive['histogram_trigger_ps']), 3)
            data = load_shot_events(target)
            np.testing.assert_array_equal(data['accepted_mask'], [False, False, True])
            self.assertEqual(len(data['shot_index']), 0)  # Remaining valid shot was dark.
            hist = filtered_histogram([target])
            self.assertEqual(hist['accepted_shots'], 1)
            self.assertEqual(hist['recorded_shots'], 3)
            self.assertEqual(hist['counts'].sum(), 0)

        # Recovery never relaxes the independent gate-count cross-check.
        counts[0, 1] += 1
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'do not match saved counts'):
                compact_recording(Path(directory, 'bad.ttbin'), counts.ravel(), metadata,
                                  reader_for(events), exclude_ambiguous_references=True)

    def test_analysis_notebook_runs_on_compact_data(self):
        os.environ['MPLBACKEND'] = 'Agg'
        import matplotlib.pyplot as plt
        events, counts, metadata = example()
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory, 'test.ttbin')
            compact = compact_recording(raw, counts.ravel(), metadata, reader_for(events))
            notebook = json.loads((ROOT / 'jupyternotebooks/Qinu_stuff/shot_histogram_analysis.ipynb').read_text())
            for cell in notebook['cells']:
                if cell['cell_type'] == 'code':
                    ast.parse(''.join(cell['source']))
            namespace = dict(np=np, pd=pd, json=json, plt=plt, FILES=[compact], DATA_DIR=Path(directory),
                             first_metadata=metadata, filtered_histogram=filtered_histogram,
                             photon_window_correlations=photon_window_correlations, display=lambda *a: None)
            with patch.object(plt, 'show'):
                exec(''.join(notebook['cells'][2]['source']), namespace)
                exec(''.join(notebook['cells'][4]['source']), namespace)
            self.assertEqual(namespace['histogram']['accepted_shots'], 2)
            self.assertTrue(Path(directory, 'histogram_postselected.png').exists())
            self.assertTrue(Path(directory, 'photon_window_correlations.png').exists())
            plt.close(namespace['fig'])
            plt.close(namespace['fig_windows'])


if __name__ == '__main__':
    unittest.main()

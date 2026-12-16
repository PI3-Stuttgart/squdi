"""Offline regression tests for the shared Time Tagger storage."""

import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from qudi.logic import deferred_recordings as reader
from qudi.logic import efficient_trace_store
from qudi.logic import recording_storage as storage
from qudi.logic.efficient_trace_store import write_trace
from qudi.logic.transition_tracker_settings import SetupParameterStore


class RecordingStorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_histogram_can_link_the_standard_trace_and_read_legacy_counts(self):
        path, meta = storage.new_recording(
            self.root, "shot", {}, [1], 8, 5, 4
        )
        session = Mock()
        storage.start_timetags(session, "run", path, meta)
        session.assert_called_once_with("tags_start", "run", filename=str(path), channels=[1, 8, 5, 4])
        self.assertEqual(reader.recording_metadata(path)["status"], "recording")

        counts = np.arange(6, dtype=np.uint32)
        meta["trace_reference"] = write_trace(self.root, counts, {}, block_id=path.stem)
        storage.finish_recording(path, meta, True, 2)
        published = reader.recording_metadata(path)
        self.assertEqual(published["block_id"], path.stem)
        self.assertEqual(published["status"], "complete")
        self.assertFalse(path.with_suffix(".counts.npy").exists())
        np.testing.assert_array_equal(reader.load_gate_counts(path, published), counts)

        legacy = path.with_name("legacy.ttbin")
        np.save(legacy.with_suffix(".counts.npy"), counts)
        reader.atomic_json(legacy.with_suffix(".json"), {"status": "complete"})
        legacy_meta = reader.recording_metadata(legacy)
        self.assertEqual(legacy_meta["block_id"], "legacy")
        np.testing.assert_array_equal(reader.load_gate_counts(legacy, legacy_meta), counts)
        with self.assertRaisesRegex(ValueError, "invalid gate count"):
            reader.load_gate_counts(path, {"trace_reference": "../external.npy"})

    def test_interrupted_hom_is_closed_before_publishing(self):
        session = Mock()
        owner = SimpleNamespace(save_dir=self.root, _histogram_logic=SimpleNamespace(histogram_session=session),
                                _histogram_owner_token="run")

        def check_status(action, *args, **kwargs):
            if action == "tags_stop":
                self.assertEqual(reader.recording_metadata(path)["status"], "recording")

        session.side_effect = check_status
        recording = storage.start_hom_recording(
            owner, {"format": "self-hom-raw"}, [1, 3], 8, 5, 4, raw=True, pairs=None
        )
        path = recording[0]
        storage.finish_hom_recording(owner, recording, False, skip_stream_errors=False, error_limit=1)
        self.assertEqual(session.call_args_list[0].kwargs["channels"], [1, 3, 8, 5, 4])
        meta = reader.recording_metadata(path)
        self.assertEqual(meta["status"], "interrupted")
        self.assertEqual(meta["conversion_status"], "not_eligible")
        self.assertNotIn("expected_shots", meta)

    def test_histogram_finish_publishes_the_same_trace_the_run_will_use(self):
        source = Path(__file__).resolve().parents[1] / "logic/NuclearOPs.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        owner_class = next(node for node in tree.body
                           if isinstance(node, ast.ClassDef) and node.name == "NuclearOPs")
        finish = next(node for node in owner_class.body
                      if isinstance(node, ast.FunctionDef) and node.name == "finish_shot_histogram")
        namespace = {"np": np, "efficient_trace_store": efficient_trace_store,
                     "recording_storage": storage}
        exec(compile(ast.Module(body=[finish], type_ignores=[]), str(source), "exec"), namespace)

        path, meta = storage.new_recording(
            self.root, "shot", {"analyze_sequence": [["init"], ["result"]]}, [1], 8, 5, 4
        )
        session = Mock()
        storage.start_timetags(session, "run", path, meta)
        counts = np.arange(6, dtype=np.uint32)
        trace = SimpleNamespace(trace=counts, **dict.fromkeys(efficient_trace_store.ANALYSIS_FIELDS))
        owner = SimpleNamespace(save_dir=self.root, _histogram_logic=SimpleNamespace(histogram_session=session),
                                _histogram_owner_token="run", save_trace_efficient=True, ana_trace=trace)
        namespace["finish_shot_histogram"](owner, (path, meta), complete=True)

        session.assert_called_with("tags_stop", "run")
        saved = reader.recording_metadata(path)
        self.assertEqual(saved["expected_shots"], 3)
        self.assertEqual(saved["trace_reference"], owner._recording_trace_reference)
        self.assertFalse(path.with_suffix(".counts.npy").exists())
        np.testing.assert_array_equal(reader.load_gate_counts(path, saved), counts)

    def test_storage_policy_changes_only_the_run_snapshot(self):
        snapshot = SetupParameterStore(self.root / "settings.json").snapshot()
        owner = SimpleNamespace(setup_parameters=snapshot)
        storage.MeasurementStorage(trace="summary", histogram="acquisition", raw_timetags=False).apply(owner)
        self.assertTrue(owner._setup_parameters.measurement.no_trace)
        self.assertTrue(owner._setup_parameters.measurement.save_trace_efficient)
        self.assertTrue(owner.omit_progress_trace)
        self.assertFalse(snapshot.measurement.no_trace)
        self.assertTrue(owner.histogram_per_acquisition)
        self.assertFalse(owner.save_hist_timetags)

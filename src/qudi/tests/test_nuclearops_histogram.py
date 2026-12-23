"""Histogram lifecycle, GUI synchronization, and export without live hardware."""
import json
import datetime
from pathlib import Path
import tempfile
import threading
import time
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_timetagger_histogram_triggers as histogram_tests
import test_snv_calibration_integration as integration
import numpy as np
import pandas as pd
from PySide2 import QtCore, QtWidgets
from qudi.gui.timetagger.timetagger import TTGui, TTWindow
from qudi.logic.NuclearOPs import NuclearOPs


class NuclearHistogramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def make_logic(self):
        logic = histogram_tests.HistogramTriggerTests().make_logic()
        logic.configure_hist({'hist': (100, 2, 3, False), 'hist_trigger': 'TT_attodry_trigger'})
        hist = Mock()
        hist.getData.return_value = np.array([2, 4, 8], dtype=np.int64)
        hist.getIndex.return_value = np.array([0, 100, 200], dtype=np.int64)
        logic._timetagger.histogram.return_value = hist
        logic._timetagger.histogram.side_effect = None
        return logic, hist

    def test_gui_settings_start_snapshot_and_stop(self):
        logic, hist = self.make_logic()
        states, live = [], []
        logic.sigHistStateChanged.connect(states.append)
        logic.sigHistDataChanged.connect(live.append)
        logic.histogram_session('start', 'run')
        logic._timetagger.histogram.assert_called_once_with(
            channel=3, trigger_channel=6, bin_width=100, number_of_bins=20000)
        self.assertTrue(states[-1]['owned'])
        snapshot = logic.histogram_session('snapshot', 'run')
        np.testing.assert_array_equal(snapshot['counts'], [2, 4, 8])
        np.testing.assert_allclose(snapshot['time_s'], [0, 1e-10, 2e-10])
        self.assertTrue(live)
        # GUI changes cannot replace a measurement's cumulative histogram.
        logic.configure_hist({'hist': (50, 10, 2, True)})
        self.assertEqual(logic._timetagger.histogram.call_count, 1)
        logic.histogram_session('stop', 'run')
        hist.stop.assert_called_once()
        self.assertFalse(states[-1]['owned'])
        self.assertFalse(states[-1]['running'])
        self.assertIsNone(logic.hist)

    def test_online_pairs_session_owner_stop_and_cleanup(self):
        logic,_=self.make_logic();logic._timetagger.tagger=Mock()
        logic.histogram_session('start','run')
        measurement=Mock();measurement.engine=object()
        with patch('qudi.logic.self_hom_online.create_pair_measurement',return_value=measurement) as create:
            logic.histogram_session('pairs_start','run',options={'expected_shots':10})
            create.assert_called_once_with(logic._timetagger.tagger,expected_shots=10)
            with self.assertRaises(RuntimeError):logic.histogram_session('pairs_start','other',options={})
            with self.assertRaises(RuntimeError):logic.histogram_session('pairs_start','run',options={})
            self.assertIs(logic.histogram_session('pairs_stop','run'),measurement.engine)
            logic._timetagger.tagger.sync.assert_called_once()
            self.assertIs(logic._hom_pair_measurement,measurement)
            self.assertFalse(logic._hom_pair_active)
            logic.histogram_session('pairs_start','run',options={'expected_shots':10})
            create.assert_called_once()
            measurement.reset_block.assert_called_once_with(expected_shots=10)
            measurement.start.assert_called_once()
            logic.histogram_session('stop','run')
            measurement.close.assert_called_once()
            self.assertIsNone(logic._hom_pair_measurement)

    def test_pause_releases_custom_recorder_and_resume_constructs_fresh_one(self):
        logic,_=self.make_logic();logic._timetagger.tagger=Mock()
        logic.histogram_session('start','run')
        first,second=Mock(),Mock()
        with patch('qudi.logic.self_hom_online.create_pair_measurement',side_effect=[first,second]) as create:
            logic.histogram_session('pairs_start','run',options={})
            with self.assertRaises(RuntimeError):logic.histogram_session('pairs_release','run')
            logic.histogram_session('pairs_stop','run')
            logic.histogram_session('pairs_release','run')
            first.close.assert_called_once();self.assertIsNone(logic._hom_pair_measurement)
            logic.histogram_session('pairs_release','run') # Idempotent while paused.
            logic.histogram_session('pairs_start','run',options={})
            self.assertIs(logic._hom_pair_measurement,second);self.assertEqual(create.call_count,2)
            logic.histogram_session('stop','run')

    def test_worker_request_executes_in_qt_thread(self):
        logic, hist = self.make_logic()
        logic.sigHistogramSessionRequest.connect(logic._handle_histogram_session,
                                                QtCore.Qt.QueuedConnection)
        threads, failures = [], []
        hist.getData.side_effect = lambda: (threads.append(QtCore.QThread.currentThread())
                                           or np.array([2, 4, 8]))
        def work():
            try:
                logic.histogram_session('start', 'worker')
                logic.histogram_session('snapshot', 'worker')
                logic.histogram_session('stop', 'worker')
            except Exception as exc:
                failures.append(exc)
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        deadline = time.monotonic() + 5
        while worker.is_alive() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.001)
        worker.join(timeout=0.1)
        self.assertFalse(worker.is_alive())
        self.assertFalse(failures)
        self.assertTrue(threads)
        self.assertTrue(all(thread == logic.thread() for thread in threads))

    def test_stop_releases_session_if_snapshot_fails(self):
        logic, hist = self.make_logic()
        logic.histogram_session('start', 'run')
        hist.getData.side_effect = RuntimeError('snapshot failed')
        with self.assertRaisesRegex(RuntimeError, 'snapshot failed'):
            logic.histogram_session('stop', 'run')
        hist.stop.assert_called_once()
        self.assertIsNone(logic._histogram_owner)
        self.assertFalse(logic.hist_toggled)

    def test_gui_reflects_measurement_control_without_feedback(self):
        logic, _ = self.make_logic()
        window = TTWindow()
        self.addCleanup(window.close)
        window.histChannelComboBox.addItems(['1', '2', '3'])
        owner = SimpleNamespace(_mw=window, _timetaggerlogic=logic, _hist_trigger=None)
        TTGui._populate_histogram_triggers(owner)
        changes = Mock()
        window.toggleHistPushButton.toggled.connect(changes)
        logic.histogram_session('start', 'run')
        TTGui.update_hist_state(owner, logic.histogram_state)
        self.assertTrue(window.toggleHistPushButton.isChecked())
        self.assertFalse(window.histTriggerComboBox.isEnabled())
        self.assertEqual(window.histChannelComboBox.currentText(), '3')
        self.assertEqual(window.histBinWidthDoubleSpinBox.value(), 100)
        changes.assert_not_called()
        logic.histogram_session('stop', 'run')
        TTGui.update_hist_state(owner, logic.histogram_state)
        self.assertFalse(window.toggleHistPushButton.isChecked())
        self.assertTrue(window.histTriggerComboBox.isEnabled())
        changes.assert_not_called()

    def test_run_cleanup_and_final_exports_on_completion_abort_and_error(self):
        for outcome in ('complete', 'abort', 'error'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                logic, hist = self.make_logic()
                abort = threading.Event()
                counter = SimpleNamespace(set_counter=Mock(), stop_timetaggers=Mock())
                if outcome == 'abort':
                    counter.set_counter.side_effect = abort.set
                if outcome == 'error':
                    counter.set_counter.side_effect = RuntimeError('acquisition failure')
                owner = SimpleNamespace(use_hist=True, _histogram_logic=None,
                    _histogram_owner_token=None, _histogram_snapshot=None, do_save=True,
                    save_dir=directory, init_run=Mock(), ensure_smiq_cw=Mock(),
                    queue=SimpleNamespace(_counter=logic, gated_counter=counter, log=Mock(),
                        confocal=SimpleNamespace(scanner_position={'x': 0, 'y': 0, 'z': 0})),
                    iterator=lambda: iter([]), mark_completed_rows_done=Mock(),
                    data=SimpleNamespace(df=pd.DataFrame()), iterator_df_done=pd.DataFrame(),
                    pld=SimpleNamespace(new_data_arrived=Mock()), update_current_str=Mock(),
                    session_meas_count=1, stop_laser_lock=Mock(), report_data_progress=Mock())
                owner.lock_laser_to_wavemeter = False
                for method in ('start_histogram_recording', 'stop_histogram_recording',
                               'save_histogram_data'):
                    setattr(owner, method, MethodType(getattr(NuclearOPs, method), owner))
                with patch('qudi.logic.NuclearOPs.data_handling.df_take_duplicate_rows',
                           side_effect=lambda data, done: data):
                    if outcome == 'error':
                        with self.assertRaisesRegex(RuntimeError, 'acquisition failure'):
                            NuclearOPs.run_measurement(owner, abort)
                    else:
                        NuclearOPs.run_measurement(owner, abort)
                self.assertFalse(logic.hist_toggled)
                self.assertIsNone(owner._histogram_logic)
                hist.stop.assert_called_once()
                for name in ('histogram.npz', 'histogram.dat', 'histogram.png'):
                    self.assertGreater(Path(directory, name).stat().st_size, 0)
                saved = np.load(Path(directory, 'histogram.npz'), allow_pickle=False)
                np.testing.assert_array_equal(saved['counts'], [2, 4, 8])
                metadata = json.loads(str(saved['metadata_json']))
                self.assertEqual(metadata['Trigger Name'], 'TT_attodry_trigger')
                self.assertEqual(metadata['Trigger Channel'], 6)
                saved.close()
                np.testing.assert_allclose(np.loadtxt(Path(directory, 'histogram.dat'))[:, 1], [2, 4, 8])

    def test_disabled_histogram_does_not_touch_tagger(self):
        owner = SimpleNamespace(use_hist=False)
        NuclearOPs.start_histogram_recording(owner)
        NuclearOPs.save_histogram_data(owner)

    def test_regular_nuclearops_save_refreshes_cumulative_histogram(self):
        logic, hist = self.make_logic()
        with tempfile.TemporaryDirectory() as directory:
            nuclear = NuclearOPs()
            nuclear.use_hist = True
            nuclear.queue = SimpleNamespace(_counter=logic, save_pi3diamond=Mock(), log=Mock(),
                                            transition_tracker=SimpleNamespace(log_folder=None))
            nuclear.pld = SimpleNamespace(data=SimpleNamespace(df=pd.DataFrame({'result': [1]})))
            nuclear.file_path, nuclear.file_name = directory, 'histogram_test'
            nuclear.start_time = datetime.datetime.now()
            nuclear.save_trace_efficient = True
            nuclear._setup_parameters = integration.SetupParameterStore(
                Path(directory, 'settings.json')).snapshot()
            nuclear.start_histogram_recording()
            with patch.object(integration.DataGeneration, 'save'), \
                 patch.object(nuclear, 'save_sequence_file'), \
                 patch('qudi.logic.NuclearOPs.save_qutip_enhanced'):
                for expected in ([2, 4, 8], [5, 9, 17]):
                    hist.getData.return_value = np.asarray(expected)
                    nuclear.save()
                    with np.load(Path(nuclear.save_dir, 'histogram.npz')) as saved:
                        np.testing.assert_array_equal(saved['counts'], expected)
                    self.assertTrue(logic.hist_toggled)
                self.assertEqual(logic._timetagger.histogram.call_count, 1)
            nuclear.stop_histogram_recording()
            hist.stop.assert_called_once()

    def test_shot_capture_records_only_histogram_detector_and_markers(self):
        from test_shot_histogram import example, reader_for
        from qudi.logic.shot_histogram import compact_recording
        events, counts, metadata = example()
        logic, _ = self.make_logic()
        logic._constraints['hist']['trigger_channels']['Dedicated'] = 8
        logic.configure_hist({'hist': (100, 2, 3, False), 'hist_trigger': 'Dedicated'})
        logic.histogram_session('start', 'run')
        writer = Mock()
        def write(filename, channels):
            Path(filename).write_bytes(b'temporary raw')
            self.assertEqual(set(channels), {3, 8, 5, 4})
            self.assertNotIn(2, channels)  # SSR/CSR APD is not streamed.
            return writer
        logic._timetagger.write_into_file = Mock(side_effect=write)
        with tempfile.TemporaryDirectory() as directory:
            owner = SimpleNamespace(use_hist=True, save_hist_timetags=True, do_save=True,
                defer_histogram_conversion=False,
                number_of_simultaneous_measurements=1, save_dir=directory,
                _histogram_logic=logic, _histogram_owner_token='run',
                current_iterator_df=pd.DataFrame(metadata['scan_rows']),
                ana_trace=SimpleNamespace(analyze_sequence_with_apd_channels=metadata['analyze_sequence'],
                                          trace=counts.ravel()),
                queue=SimpleNamespace(log=Mock(), gated_counter=SimpleNamespace(
                    _analysis_click_channels=lambda: metadata['step_click_channels']),
                    fast_counter_device=SimpleNamespace(_count_between_markers={
                        'begin_channel': 5, 'end_channel': 4})))
            recording = NuclearOPs.start_shot_histogram(owner)
            with patch('qudi.logic.shot_histogram.compact_recording', side_effect=lambda f, t, m:
                       compact_recording(f, t, m, reader_for(events))):
                NuclearOPs.finish_shot_histogram(owner, recording, complete=True)
            writer.stop.assert_called_once()
            exports = list(Path(directory, 'histogram_shots').iterdir())
            self.assertEqual(len(exports), 1)
            self.assertEqual(exports[0].suffix, '.npz')
            # The new default stops after publishing the complete raw/count pair.
            owner.defer_histogram_conversion=True
            recording=NuclearOPs.start_shot_histogram(owner)
            with patch('qudi.logic.shot_histogram.compact_recording') as convert:
                NuclearOPs.finish_shot_histogram(owner,recording,complete=True)
                convert.assert_not_called()
            self.assertTrue(recording[0].exists())
            self.assertTrue(recording[0].with_suffix('.counts.npy').exists())
            saved=json.loads(recording[0].with_suffix('.json').read_text())
            self.assertEqual(saved['status'],'complete')
            self.assertEqual(saved['conversion_status'],'pending')
            self.assertEqual(saved['expected_shots'],3)
        logic.histogram_session('stop', 'run')


if __name__ == '__main__':
    unittest.main()

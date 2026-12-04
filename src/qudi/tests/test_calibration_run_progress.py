"""Deterministic whole-calibration progress/ETA and history persistence checks."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import threading
import unittest
import test_snv_calibration_integration as integration
from qudi.logic.snv_calibration import CalibrationRunProgress
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.gui.queue.acquisition_progress import CalibrationRunProgressWidget

class ProgressTests(unittest.TestCase):
    setUpClass=classmethod(integration.IntegrationTests.setUpClass.__func__)

    def test_current_timing_previous_scaling_and_pause(self):
        now=[0.]
        p=CalibrationRunProgress(100,200,.01,clock=lambda:now[0])
        self.assertEqual(p.snapshot()['remaining_seconds'],200)
        now[0]=20
        s=p.update('data_arrived',10)
        self.assertEqual(s['completed'],10)
        self.assertEqual(s['remaining_seconds'],180)
        self.assertEqual(s['estimate_source'],'this run')
        now[0]=30;p.update('paused')
        now[0]=130
        self.assertEqual(p.snapshot()['elapsed_seconds'],30)
        p.update('preparing')
        self.assertEqual(p.snapshot()['elapsed_seconds'],30)
        now[0]=140;p.update('data_arrived',10)
        self.assertEqual(p.snapshot()['elapsed_seconds'],40)
        self.assertEqual(p.snapshot()['remaining_seconds'],160)
        p.update('failed');self.assertEqual(p.update('stopped')['phase'],'failed')
        self.assertIsNone(CalibrationRunProgress(10,2,clock=lambda:0).snapshot()['remaining_seconds'])

    def test_gui_percentage_block_fraction_timer_and_terminal(self):
        queue=integration.Signals()
        w=CalibrationRunProgressWidget(queue)
        self.addCleanup(w.disconnect_queue);self.addCleanup(w.close)
        now=[100.];w._clock=lambda:now[0]
        payload=dict(phase='preparing',completed=10,total=100,block_rows=5,elapsed_seconds=20.,remaining_seconds=180.,estimate_source='this run')
        w.update_run(payload)
        self.assertEqual(w.bar.value(),100)
        w.update_block(dict(phase='acquiring',completed=50,total=100))
        self.assertEqual(w.bar.value(),125)
        self.assertIn('12.5%',w.bar.format())
        now[0]=110;w.render()
        self.assertIn('2 min 50 s',w.timing.text())
        w.update_run(dict(payload,phase='paused',elapsed_seconds=30.))
        now[0]=210;w.render()
        self.assertIn('0 min 30 s',w.timing.text())
        w.update_run(dict(payload,phase='complete',completed=100,elapsed_seconds=200.,remaining_seconds=0.))
        self.assertFalse(w.timer.isActive());self.assertEqual(w.bar.value(),1000)
        w.update_block(dict(phase='acquiring',completed=0,total=100))
        self.assertEqual(w.bar.value(),1000)
        w.grab().save(str(integration.ROOT/'tmp/calibration_progress_preview.png'))

    def test_timing_history_reloads_and_is_only_saved_on_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue=NS(gated_counter=NS(trace=NS()),tt=NS(log_folder=tmp),snv_calibration_updated=Mock(),acquisition_progress=Mock(),log=Mock())
            n=SnVCalibration('optical_power',__file__);n.queue=queue
            n.expected_rows=100;n._progress_repetitions=200;n.number_of_simultaneous_measurements=1
            n._begin_run_progress()
            self.assertIsNone(n._run_progress.previous)
            path=Path(n._timing_path)
            n.report_data_progress('stopped')
            self.assertFalse(path.exists())
            n._run_progress=CalibrationRunProgress(100,200,clock=lambda:200.)
            n._run_progress.started=0.;n._run_progress.completed=100
            n._save_run_timing()
            self.assertEqual(json.loads(path.read_text())['seconds_per_trial'],.01)
            n._progress_repetitions=400;n._begin_run_progress()
            self.assertAlmostEqual(n._run_progress.snapshot()['remaining_seconds'],400)
            n.report_data_progress('failed');n.report_data_progress('stopped')
            self.assertEqual(n._run_progress.phase,'failed')
            self.assertEqual(json.loads(path.read_text())['seconds_per_trial'],.01)

    def test_aborted_run_stops_eta_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            q=NS(tt=NS(log_folder=tmp),gated_counter=NS(trace=NS()),
                 snv_calibration_updated=Mock(),acquisition_progress=Mock(),
                 awg=NS(stop_awgs=Mock()),log=Mock())
            n=SnVCalibration('optical_power',__file__);n.queue=q
            n.expected_rows=100;n._progress_repetitions=200;n.number_of_simultaneous_measurements=1
            abort=threading.Event();abort.set()
            with patch.object(integration.NuclearOPs,'run_measurement'):
                n.run_measurement(abort)
            self.assertEqual(n._run_progress.phase,'stopped')
            self.assertFalse(Path(n._timing_path).exists())

if __name__=='__main__':unittest.main()

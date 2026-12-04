"""Stop infinite pulse sequences before CPU processing; preserve marker counts."""
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch
import numpy as np
import test_snv_calibration_integration as integration
from qudi.logic.gated_counter_logic import GatedCounter


class StopOrderTests(unittest.TestCase):
    def counter(self):
        counter=GatedCounter(config={},name='stop_order',qudi_main_weakref=lambda:None)
        counter.trace.analyze_sequence=[['result','>',-1,1,0,1]]
        counter.trace.number_of_simultaneous_measurements=1
        counter.n_values=4
        counter.analyze_trace_during_experiment=False
        counter.gated_counter_data=np.array([1,0,1,1])
        return counter

    def test_generic_stop_precedes_trace_processing_and_plotting_once(self):
        c=self.counter();events=[];seq=Mock();seq.stop.side_effect=lambda:events.append('halt')
        c.sigAcquisitionProgress.connect(lambda p:events.append(p['phase']))
        with patch.object(c,'set_counter'),patch.object(c,'_all_counters_ready',return_value=True),\
             patch.object(c,'read_trace',side_effect=lambda:events.append('read')),\
             patch.object(c,'update_plot',side_effect=lambda:events.append('plot')),\
             patch.object(c,'stop_timetaggers') as stop_counter:
            c.count(threading.Event(),seq)
        self.assertLess(events.index('halt'),events.index('read'))
        self.assertLess(events.index('halt'),events.index('plot'))
        self.assertLess(events.index('halt'),events.index('processing'))
        seq.stop.assert_called_once();stop_counter.assert_called_once()

    def test_progress_only_skips_dataframes_and_retains_zero_counts(self):
        c=self.counter();seq=Mock()
        def read():
            self.assertTrue(seq.stop.called)
            c.gated_counter_data=np.array([1,0,1,1])
        with patch.object(c,'set_counter'),patch.object(c,'_all_counters_ready',return_value=True),\
             patch.object(c,'_read_gated_counter_data',side_effect=read),\
             patch.object(c,'update_plot_data',side_effect=AssertionError('full dataframe plot')),\
             patch('qudi.logic.gated_counter_logic.Analysis.TraceRep',side_effect=AssertionError('groupby')),\
             patch.object(c,'stop_timetaggers'):
            c.count(threading.Event(),seq,progress_only=True)
        np.testing.assert_array_equal(c.trace.trace,[1,0,1,1])
        self.assertFalse(c._progress_only_acquisition)
        seq.stop.assert_called_once()

    def test_completion_detected_in_live_update_halts_before_processing_signal(self):
        c=self.counter();seq=Mock();events=[]
        seq.stop.side_effect=lambda:events.append('halt')
        c.sigAcquisitionProgress.connect(lambda p:events.append(p['phase']))
        def live():
            c.set_progress() # Counter became ready since the loop's last check.
            events.append('live_processing')
        with patch.object(c,'set_counter'),patch.object(c,'_all_counters_ready',side_effect=[False,True,True,True]),\
             patch.object(c,'update_live_trace',side_effect=live),patch.object(c,'read_trace'),\
             patch.object(c,'update_plot'),patch.object(c,'stop_timetaggers'),\
             patch('qudi.logic.gated_counter_logic.time.sleep'):
            c.count(threading.Event(),seq)
        self.assertLess(events.index('halt'),events.index('live_processing'))
        self.assertLess(events.index('halt'),events.index('processing'))
        seq.stop.assert_called_once()

    def test_abort_and_processing_error_still_stop_and_cleanup(self):
        for aborted in (True,False):
            with self.subTest(aborted=aborted):
                c=self.counter();seq=Mock();abort=threading.Event()
                if aborted:abort.set()
                def read():
                    self.assertTrue(seq.stop.called)
                    if not aborted:raise RuntimeError('processing failed')
                with patch.object(c,'set_counter'),patch.object(c,'_all_counters_ready',return_value=True),\
                     patch.object(c,'read_trace',side_effect=read),patch.object(c,'update_plot'),\
                     patch.object(c,'stop_timetaggers') as stop_counter:
                    c.count(abort,seq)
                self.assertTrue(abort.is_set());seq.stop.assert_called_once()
                stop_counter.assert_called_once();self.assertIsNone(c._stop_completed_acquisition)

    def test_explicit_keep_running_option_is_preserved(self):
        c=self.counter();seq=Mock()
        with patch.object(c,'set_counter'),patch.object(c,'_all_counters_ready',return_value=True),\
             patch.object(c,'read_trace'),patch.object(c,'update_plot'),patch.object(c,'stop_timetaggers'):
            c.count(threading.Event(),seq,turn_off_awgs=False)
        seq.stop.assert_not_called()

    def test_progress_only_rejects_ssr_sequences(self):
        c=self.counter();seq=Mock();c.trace.analyze_sequence=[['result','>',2,1,0,1]]
        with self.assertRaisesRegex(ValueError,'Progress-only'):
            c.count(threading.Event(),seq,progress_only=True)
        seq.run.assert_not_called()

    def test_live_update_does_not_repeat_final_dataframe_analysis(self):
        c=self.counter();c.analyze_trace_during_experiment=True
        with patch.object(c,'_read_gated_counter_data'),\
             patch.object(c,'_all_counters_ready',return_value=True),\
             patch('qudi.logic.gated_counter_logic.Analysis.TraceRep',side_effect=AssertionError('duplicate final analysis')):
            c.update_live_trace()


if __name__=='__main__':unittest.main()

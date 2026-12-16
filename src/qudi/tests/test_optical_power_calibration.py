"""Optical-power calibration: numerical fit, dock controls, queued measurement and QUA."""
import ast
import json
import threading
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import unittest
import numpy as np
import pandas as pd
import test_snv_calibration_integration as integration
from qudi.logic.snv_calibration import optical_power_axis, optical_power_limits, fit_optical_power_sine, optical_pi_power, summarize_optical_counts, summarize_optical_histogram
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.gui.queue.snv_calibration import OpticalPowerCalibrationDock
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qm import generate_qua_script
from PySide2 import QtCore, QtWidgets
ROOT=integration.ROOT

def calibration():
    return NS(calibrated_channels=['Laser_620_pi'],aom_configs={'Laser_620_pi':{'fit_result':None}},
        analog_output=NS(constraints=NS(channel_limits={'Laser_620_pi':(0.,1.)})),
        _evaluate_fit_result=lambda fit,v:(100+24900*np.asarray(v)**2)*1e-9)

class OpticalPowerTests(unittest.TestCase):
    setUpClass=classmethod(integration.IntegrationTests.setUpClass.__func__)
    setUp=integration.IntegrationTests.setUp
    make_settings_tracker=integration.IntegrationTests.make_settings_tracker
    make_test_queue=integration.IntegrationTests.make_test_queue

    def test_histogram_counts_outside_gated_window_keep_dark_trials_and_preparation_cuts(self):
        import tempfile
        from qudi.logic.shot_histogram import compact_recording
        from test_shot_histogram import reader_for
        sequence=[['init','<',1,1,0,1],['result','>',0,1,0,1],['init','>',5,1,0,1]]
        counts=np.array([[0,0,10],[0,0,10],[0,0,10],[1,0,10]])
        events=[]
        for i in range(4):
            for start in (0,1000,2000):events.extend([(i*10000+start,5,0),(i*10000+start+100,4,0)])
            events.append((i*10000+500,8,0))
        events.extend([(1200,3,0),(1300,3,0),(1600,3,0),(31200,3,0)]);events.sort()
        meta=dict(status='complete',analyze_sequence=sequence,simultaneous_measurements=1,
            detector_channel=3,histogram_trigger_channel=8,gate_start_channel=5,gate_stop_channel=4,
            step_click_channels=[2,2,2],bin_width_ps=100,number_of_bins=30,scan_rows=[{}])
        with tempfile.TemporaryDirectory() as folder:
            archive=compact_recording(Path(folder)/'test.ttbin',counts.ravel(),meta,reader_for(events))
            result=summarize_optical_histogram(archive,sequence,(.7,.9))
            self.assertEqual(result['events'],3)
            self.assertEqual(result['photons'],2)
            self.assertAlmostEqual(result['average_counts'],2/3)
            self.assertAlmostEqual(result['result_0'],1/3)
            self.assertEqual(summarize_optical_counts(counts.ravel(),sequence)['average_counts'],0)
            # Exercise publication -> per-point conversion -> live calibration summary.
            from qudi.logic.deferred_recordings import convert_recording
            raw=Path(folder)/'recording.ttbin';raw.write_bytes(b'raw')
            n=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
            n.optical_readout_source='histogram';n.optical_histogram_window_ns=(.7,.9)
            trace=NS(trace=counts.ravel(),analyze_sequence=sequence,number_of_simultaneous_measurements=1)
            n.queue=NS(gated_counter=NS(trace=trace));n._histogram_owner_token='test'
            n._histogram_logic=NS(histogram_session=Mock())
            with patch('qudi.logic.deferred_recordings.convert_recording',side_effect=lambda path,kind:
                       convert_recording(path,kind=kind,reader_factory=reader_for(events))):
                n.finish_shot_histogram((raw,dict(meta)),complete=True)
            target=NS(set_observations=Mock())
            n._analyze_optical_counts(data=target,ana_trace=trace)
            self.assertAlmostEqual(target.set_observations.call_args.args[0][0]['average_counts'],2/3)
            self.assertTrue(raw.exists())
            saved=json.loads(raw.with_suffix('.json').read_text())
            self.assertEqual(saved['expected_shots'],4)

    def test_histogram_controls_and_acquisition_mode(self):
        tracker=self.make_settings_tracker()
        queue=NS(transition_tracker=tracker,tt=tracker,power_calibration_logic=calibration(),
            gated_counter=NS(trace=NS(),set_n_values=Mock()),snv_calibration_updated=Mock(),log=Mock())
        n=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        n.configure(queue,readout_source='histogram',histogram_start_ns=220,histogram_stop_ns=245,
                    intermediate_points=12,sweeps=1,repetitions=100)
        self.assertTrue(n.save_hist_timetags);self.assertTrue(n.histogram_per_acquisition)
        self.assertEqual(n.optical_histogram_window_ns,(220.,245.))
        signal_queue=integration.Signals();signal_queue.tt=tracker
        signal_queue.power_calibration_logic=calibration();signal_queue.set_stop_request=Mock()
        signal_queue.add_snv_calibration=Mock(return_value='Queued')
        window=QtWidgets.QMainWindow();self.addCleanup(window.close)
        dock=OpticalPowerCalibrationDock(signal_queue,window)
        dock.readout_source.setCurrentIndex(dock.readout_source.findData('histogram'))
        self.assertTrue(dock.controls['histogram_start_ns'].isEnabled())
        dock.histogram_region.setRegion((225.,250.));dock.histogram_region_changed()
        self.assertEqual(dock.controls['histogram_start_ns'].value(),225.)
        dock.controls['histogram_stop_ns'].setValue(255.)
        self.assertEqual(dock.histogram_region.getRegion(),(225.,255.))
        dock.start.click();options=signal_queue.add_snv_calibration.call_args.args[1]
        self.assertEqual(options['readout_source'],'histogram')
        self.assertEqual(options['histogram_start_ns'],225.)
        self.assertEqual(options['histogram_stop_ns'],255.)
        x=np.linspace(0,600,2400)
        y=100*np.exp(-.5*((x-216)/.6)**2)+np.where(x>216,15*np.exp(-np.maximum(x-216,0)/7),0)
        dock.histogram_curve.setData(x,y);dock.histogram_plot.setTitle('Window selection preview (synthetic)')
        dock.plot_tabs.setCurrentIndex(1)
        window.setCentralWidget(QtWidgets.QWidget());window.addDockWidget(QtCore.Qt.RightDockWidgetArea,dock)
        window.resize(1000,1050);window.show();self.app.processEvents()
        window.grab().save(str(ROOT/'tmp/optical_histogram_window_preview.png'))

    def test_zero_photon_shots_are_valid_optical_measurements(self):
        sequence=[['init','<',1,1,0,1],['result','>',0,1,0,1],['init','>',5,1,0,1]]
        raw=np.array([[0,0,6],[0,0,8],[0,1,10],[1,5,10],[0,5,5]])
        result=summarize_optical_counts(raw.ravel(),sequence)
        self.assertEqual(result['events'],3)
        self.assertAlmostEqual(result['average_counts'],1/3)
        zeros=summarize_optical_counts(raw[:2].ravel(),sequence)
        self.assertEqual(zeros['events'],2)
        self.assertEqual(zeros['average_counts'],0.)
        invalid=summarize_optical_counts(raw[-2:].ravel(),sequence)
        self.assertEqual(invalid['events'],0)
        self.assertTrue(np.isnan(invalid['average_counts']))
        n=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        target=NS(set_observations=Mock());trace=NS(number_of_simultaneous_measurements=1,
            analyze_sequence=sequence,trace=raw[:2].ravel())
        self.assertFalse(n._analyze_optical_counts(data=target,ana_trace=trace))
        self.assertEqual(target.set_observations.call_args.args[0][0]['events'],2)

    def test_axes_fit_and_limits(self):
        linear=optical_power_axis(100,25000,48,'linear')
        squared=optical_power_axis(100,25000,48,'squared')
        self.assertEqual(len(linear),50)
        np.testing.assert_allclose(np.diff(linear),np.diff(linear)[0])
        np.testing.assert_allclose(np.diff(np.sqrt(squared)),np.diff(np.sqrt(squared))[0])
        for power in (linear,squared):
            y=.2+.15*np.sin(2*np.pi*.025*np.sqrt(power)+.3)
            fit=fit_optical_power_sine(power,y)
            self.assertAlmostEqual(fit.frequency,.025,places=6)
            np.testing.assert_allclose(fit.x,np.sqrt(power))
            self.assertGreater(fit.r_squared,.999)
        np.testing.assert_allclose(optical_power_limits(calibration()),[100,25000])
        with self.assertRaises(ValueError):fit_optical_power_sine(squared,np.ones(50))
        with self.assertRaises(ValueError):optical_power_axis(-1,10)
        with self.assertRaises(ValueError):optical_power_axis(1,10,3)

    def test_tracker_waveform_is_shared_recorded_and_digital_delay_applied(self):
        from collections import OrderedDict
        tracker = self.make_settings_tracker()
        tracker.update_setup_parameters({'optical_pi_pulse':dict(pulse_shape_ppg='square',
            pulse_width_ppg=4., pulse_delay_ppg=6.), 'digital_delays':dict(laser_620_pi_aom=47)})
        queue=NS(transition_tracker=tracker,tt=tracker,power_calibration_logic=calibration(),
            gated_counter=NS(trace=NS(),set_n_values=Mock()),snv_calibration_updated=Mock(),
            awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()),log=Mock())
        n=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        n.configure(queue,intermediate_points=12,sweeps=1,repetitions=10)
        self.assertEqual(n.parameters['pulse_shape_ppg'], ['square'])
        self.assertEqual(n.parameters['pulse_width_ppg'], [4.])
        self.assertEqual(json.loads(n.file_notes)['pulse_width_ppg'], 4.)
        self.assertEqual(json.loads(n.file_notes)['aom_ttl_delay_ns'],47)
        # Other scripts inherit the same snapshot, even with a legacy single-point default.
        n.parameters=OrderedDict(Laser_620_pi_power=[100],pulse_width_ppg=[2])
        self.assertEqual(n.parameters['pulse_width_ppg'],[4.])
        self.assertEqual(n.parameter_loop_modes['pulse_width_ppg'],'slow')
        n.parameters=OrderedDict(Laser_620_pi_power=[100],pulse_width_ppg=([2.,4.],'slow'))
        self.assertEqual(n.parameters['pulse_width_ppg'],[2.,4.])
        ou=NuclearOpsOPXUtils(name='delay_test',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(n.setup_parameters);qm=Mock();ou.apply_digital_delays(qm)
        qm.set_digital_delay.assert_any_call('Laser_620_pi','AOM_620_pi',47)

    def test_optical_calibration_refreshes_tracker_waveform_before_each_run(self):
        tracker=self.make_settings_tracker()
        queue=NS(transition_tracker=tracker,tt=tracker,power_calibration_logic=calibration(),
            gated_counter=NS(trace=NS(),set_n_values=Mock()),snv_calibration_updated=Mock(),
            awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()),log=Mock(),ppg=Mock())
        n=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        for shape,width,spacing in [('square',4.,56.),('two_gaussians',1.2,40.)]:
            tracker.update_setup_parameters({'optical_pi_pulse':dict(pulse_shape_ppg=shape,
                pulse_width_ppg=width,pulse_delay_ppg=.6,pulse_spacing_ppg=spacing)})
            n.configure(queue,intermediate_points=12,sweeps=1,repetitions=10)
            n.current_iterator_df=pd.DataFrame({key:[n.parameters[key][0]] for key in
                ('pulse_shape_ppg','pulse_width_ppg','pulse_delay_ppg','pulse_spacing_ppg')})
            n.update_waveform_ppg(threading.Event())
            expected=dict(pulse_shape=shape,pulse_width=width,pulse_delay=.6)
            if shape=='two_gaussians':expected['pulse_spacing']=spacing
            queue.ppg.write_pulse.assert_called_with(**expected)
            self.assertEqual(n.optical_ppg_trigger_ns,16)
            self.assertEqual(n.optical_aom_gate_ns,4*int(n.setup_parameters.optical_pi_pulse.pulse_duration/4)
                             +(40 if shape=='two_gaussians' else 0))
            ou=NuclearOpsOPXUtils(name='waveform_timing',config={},qudi_main_weakref=lambda:None)
            ou.set_setup_parameters(n.setup_parameters);queue.nuclear_ops_opx_utils=ou
            n.set_iterator_df();frame=n.iterator_df.iloc[:1];ou.create_fast_sweep_qua_arrays(frame)
            with patch.object(ou,'set_laser_power'),patch.object(ou,'laser_pulse',wraps=ou.laser_pulse) as pulses:
                n.optical_sequence(n,frame)
            trigger=[c for c in pulses.call_args_list if c.args[0]=='Laser_620_pi_PPG_trigger']
            self.assertEqual(len(trigger),1)
            self.assertEqual(trigger[0].kwargs['duration_ns'],16)
            pulses.assert_any_call('Laser_620_pi_AOM_gate',duration_ns=n.optical_aom_gate_ns)
            self.assertFalse(any(c.args[0]=='Laser_620_pi' for c in pulses.call_args_list))

    def test_ppg_grid_validation_and_exact_width_samples(self):
        import ast
        tracker=self.make_settings_tracker()
        with self.assertRaisesRegex(ValueError,'0.2 ns'):
            tracker.update_setup_parameters({'optical_pi_pulse':dict(pulse_width_ppg=1.1)})
        with self.assertRaisesRegex(ValueError,'102.4 ns'):
            tracker.update_setup_parameters({'optical_pi_pulse':dict(pulse_width_ppg=50.)})
        path=ROOT/'hardware/picoquant/ppg512.py'
        tree=ast.parse(path.read_text(encoding='utf-8'))
        node=next(node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and node.name=='create_pulse')
        ns=dict(np=np)
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),ns)
        waveform=ns['create_pulse'](NS(),1.2,.6,'square')
        np.testing.assert_array_equal(np.flatnonzero(waveform),np.arange(3,9))
        from scipy.signal import find_peaks, peak_widths
        pair=ns['create_pulse'](NS(),1.2,.6,'two_gaussians',pulse_spacing=56.)
        peaks,_=find_peaks(pair, prominence=100)
        self.assertEqual(len(peaks),2)
        self.assertAlmostEqual((peaks[1]-peaks[0])*.2,56.)
        np.testing.assert_allclose(peak_widths(pair,peaks)[0]*.2,[1.2,1.2],atol=.1)
        self.assertLessEqual(pair.max(),255)
        self.assertGreaterEqual(pair.min(),0)
        with self.assertRaisesRegex(ValueError,'102.4 ns'):
            ns['create_pulse'](NS(),2.,0.,'two_gaussians',pulse_spacing=100.)
        with self.assertRaisesRegex(ValueError,'102.4 ns'):
            tracker.update_setup_parameters({'optical_pi_pulse':dict(pulse_shape_ppg='two_gaussians',
                pulse_width_ppg=2.,pulse_spacing_ppg=100.)})

    def test_two_gaussian_settings_reach_ppg_and_gui(self):
        from qudi.gui.transition_tracker.setup_parameters import SetupParametersDock
        tracker=self.make_settings_tracker()
        tracker.update_setup_parameters({'optical_pi_pulse':dict(pulse_shape_ppg='two_gaussians',
            pulse_spacing_ppg=56.,pulse_width_ppg=1.2,pulse_delay_ppg=.6)})
        queue=NS(transition_tracker=tracker,tt=tracker,power_calibration_logic=calibration(),
            gated_counter=NS(trace=NS(),set_n_values=Mock()),snv_calibration_updated=Mock(),
            awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()),log=Mock(),ppg=Mock())
        n=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        n.configure(queue,intermediate_points=12,sweeps=1,repetitions=10)
        n.current_iterator_df=pd.DataFrame(dict(pulse_shape_ppg=['two_gaussians'],pulse_width_ppg=[1.2],
            pulse_delay_ppg=[.6],pulse_spacing_ppg=[56.]))
        n.update_waveform_ppg(threading.Event())
        queue.ppg.write_pulse.assert_called_once_with(pulse_shape='two_gaussians',pulse_width=1.2,
            pulse_delay=.6,pulse_spacing=56.)
        dock=SetupParametersDock(tracker);self.addCleanup(dock.disconnect_tracker);self.addCleanup(dock.close)
        self.assertEqual(dock.editors['optical_pi_pulse','pulse_shape_ppg'].currentText(),'two_gaussians')
        self.assertTrue(dock.editors['optical_pi_pulse','pulse_spacing_ppg'].isEnabled())
        split = dock.editors['optical_pi_pulse', 'split_aom_gates']
        delay = dock.editors['optical_pi_pulse', 'aom_gate_1_delay_ns']
        self.assertTrue(split.isEnabled())
        self.assertFalse(delay.isEnabled())
        split.setChecked(True)
        self.assertTrue(delay.isEnabled())
        dock.apply()
        self.assertTrue(tracker.setup_parameters.optical_pi_pulse.split_aom_gates)
        dock.editors['optical_pi_pulse','pulse_shape_ppg'].setCurrentText('gaussian')
        self.assertFalse(dock.editors['optical_pi_pulse','pulse_spacing_ppg'].isEnabled())
        self.assertFalse(split.isEnabled())
        self.assertFalse(delay.isEnabled())

    def test_split_aom_quantization_and_calibration_sequence(self):
        tracker = self.make_settings_tracker()
        tracker.update_setup_parameters({'optical_pi_pulse': dict(pulse_shape_ppg='two_gaussians',
            pulse_width_ppg=1.2, pulse_delay_ppg=.6, pulse_spacing_ppg=56., split_aom_gates=True,
            aom_gate_1_delay_ns=-16, aom_gate_1_duration_ns=20, aom_gate_2_delay_ns=-8)})
        with self.assertRaisesRegex(ValueError, '4 ns'):
            tracker.update_setup_parameters({'optical_pi_pulse': dict(aom_gate_2_delay_ns=-9)})
        with self.assertRaisesRegex(ValueError, '16 ns of off time'):
            tracker.update_setup_parameters({'optical_pi_pulse': dict(aom_gate_1_duration_ns=56)})

        ou = NuclearOpsOPXUtils(name='split_aom', config={}, qudi_main_weakref=lambda: None)
        queue = NS(transition_tracker=tracker, tt=tracker, power_calibration_logic=calibration(),
            nuclear_ops_opx_utils=ou, gated_counter=NS(trace=NS(), set_n_values=Mock()),
            snv_calibration_updated=Mock(), awg=NS(qm=None, qmm=None, _configuration=None), log=Mock())
        n = SnVCalibration('optical_power', str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        n.configure(queue, intermediate_points=12, sweeps=1, repetitions=10)
        self.assertEqual(json.loads(n.file_notes)['aom_gates_ns'], [[-12, 20], [52, 16]])
        self.assertEqual(json.loads(n.file_notes)['collection_end_ns'], 104)
        ou.set_setup_parameters(n.setup_parameters)
        n.set_iterator_df()
        frame = n.iterator_df.iloc[:1]
        ou.create_fast_sweep_qua_arrays(frame)
        with patch.object(ou, 'set_laser_power'):
            sequence = n.optical_sequence(n, frame)
        calls = [node for node in ast.walk(ast.parse(generate_qua_script(sequence.program)))
                 if isinstance(node, ast.Call) and hasattr(node.func, 'id')]
        for element, durations, waits in [('Laser_620_pi_AOM_gate', [5, 4], [77, 11]),
                                         ('Laser_620_pi_PPG_trigger', [4], [80])]:
            self.assertEqual([ast.literal_eval(k.value) for call in calls if call.func.id == 'play'
                              and call.args[1].value == element for k in call.keywords if k.arg == 'duration'],
                             durations)
            self.assertEqual([ast.literal_eval(call.args[0]) for call in calls if call.func.id == 'wait'
                              and [arg.value for arg in call.args[1:]] == [element]], waits)

        gui_queue = integration.Signals()
        gui_queue.tt = tracker
        gui_queue.power_calibration_logic = calibration()
        gui_queue.set_stop_request = Mock()
        dock = OpticalPowerCalibrationDock(gui_queue, None)
        self.addCleanup(dock.close)
        self.assertIn('Split AOM gates -12 to +8, +52 to +68 ns', dock.optical_settings.text())

    def test_live_histogram_uses_existing_stream_and_keeps_final_snapshot(self):
        class HistogramSource(QtCore.QObject):
            sigHistDataChanged=QtCore.Signal(object)
        queue=integration.Signals();queue.tt=NS(setup_parameters=self.settings)
        queue.power_calibration_logic=calibration();queue.set_stop_request=Mock()
        queue._counter=HistogramSource()
        dock=OpticalPowerCalibrationDock(queue,None);self.addCleanup(dock.close)
        dock.update_result(dict(kind='optical_power',histogram_active=True))
        queue._counter.sigHistDataChanged.emit(dict(hist_data=(np.array([0,1e-9,2e-9]),np.array([1,4,2]))))
        self.app.processEvents()
        np.testing.assert_allclose(dock.histogram_curve.xData,[0,1,2])
        np.testing.assert_array_equal(dock.histogram_curve.yData,[1,4,2])
        dock.update_result(dict(kind='optical_power',histogram_active=False,
            histogram=dict(time_s=np.array([0,1e-9]),counts=np.array([5,8]))))
        queue._counter.sigHistDataChanged.emit(dict(hist_data=(np.array([0,1e-9]),np.array([100,100]))))
        self.app.processEvents()
        np.testing.assert_array_equal(dock.histogram_curve.yData,[5,8])
        self.assertEqual(dock.plot_tabs.count(),2)

    def test_pulse_timing_queues_one_power_and_opens_live_histogram(self):
        queue = integration.Signals()
        queue.tt = NS(setup_parameters=self.settings)
        queue.power_calibration_logic = calibration()
        queue.set_stop_request = Mock()
        queue.add_snv_calibration = Mock(return_value='Queued')
        dock = OpticalPowerCalibrationDock(queue, None)
        self.addCleanup(dock.close)
        dock.use_limits.setChecked(True)
        dock.ple_refocus.setChecked(True)
        dock.readout_source.setCurrentIndex(dock.readout_source.findData('pulse_timing'))
        self.assertIs(dock.plot_tabs.currentWidget(), dock.histogram_plot)
        self.assertFalse(dock.initial_state.isEnabled())
        self.assertFalse(dock.controls['histogram_start_ns'].isEnabled())
        self.assertFalse(dock.controls['power_stop_nw'].isEnabled())
        self.assertTrue(dock.controls['power_start_nw'].isEnabled())
        dock.controls['power_start_nw'].setValue(1200)
        dock.start.click()
        kind, options = queue.add_snv_calibration.call_args.args
        self.assertEqual(kind, 'optical_power')
        self.assertEqual(options['readout_source'], 'pulse_timing')
        self.assertEqual(options['power_start_nw'], 1200.)
        self.assertFalse(options['use_calibrated_limits'])
        self.assertFalse(options['do_ple_refocus_A1'])
        dock.readout_source.setCurrentIndex(dock.readout_source.findData('gated'))
        self.assertTrue(dock.initial_state.isEnabled())
        self.assertFalse(dock.controls['power_start_nw'].isEnabled())

    def test_pulse_timing_emits_only_optical_gates_and_preserves_calibration(self):
        tracker = self.make_settings_tracker()
        tracker.update_setup_parameters({
            'optical_pi_pulse': dict(pulse_shape_ppg='two_gaussians', split_aom_gates=True),
            'ple_refocus': dict(do_ple_refocus_A1=True),
            'confocal_refocus': dict(do_confocal_refocus_red=True, do_confocal_refocus_green=True),
        })
        ou = NuclearOpsOPXUtils(name='pulse_timing', config={}, qudi_main_weakref=lambda: None)
        queue = NS(transition_tracker=tracker, tt=tracker, power_calibration_logic=calibration(),
            nuclear_ops_opx_utils=ou, gated_counter=NS(trace=NS(), set_n_values=Mock()),
            snv_calibration_updated=Mock(), awg=NS(qm=None, qmm=None, _configuration=None, stop_awgs=Mock()), log=Mock())
        n = SnVCalibration('optical_power', str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        n.configure(queue, readout_source='pulse_timing', power_start_nw=1200, sweeps=1, repetitions=30)
        self.assertEqual(n.parameters['Laser_620_pi_power'], [1200.])
        self.assertNotIn('init_state', n.parameters)
        self.assertFalse(n.do_ple_refocus_A1)
        self.assertFalse(n.do_confocal_refocus_red or n.do_confocal_refocus_green)
        self.assertTrue(n.use_hist)
        self.assertFalse(n.save_hist_timetags or n.histogram_per_acquisition)
        self.assertEqual(len(n.ana_trace.analyze_sequence), 1)
        self.assertEqual(queue.gated_counter.set_n_values.call_args.kwargs['n_values'], 30)
        queue._counter = NS(histogram_session=Mock(return_value=dict(
            time_s=np.array([0, 1e-9]), counts=np.array([0, 0]),
            metadata={'Bin Width': 1e-9, 'Number of Bins': 20000})))
        n.start_histogram_recording()
        self.assertEqual(n.optical_timing_idle_ns, 20_000)
        with patch.object(n, 'save_histogram_data'):
            n.stop_histogram_recording()
        ou.set_setup_parameters(n.setup_parameters)
        n.set_iterator_df()
        frame = n.iterator_df.iloc[:1]
        ou.create_fast_sweep_qua_arrays(frame)
        with patch.object(ou, 'set_laser_power') as power:
            program = n.optical_sequence(n, frame).program
        power.assert_called_once_with('Laser_620_pi', 1200.)
        calls = [node for node in ast.walk(ast.parse(generate_qua_script(program))) if isinstance(node, ast.Call)]
        self.assertCountEqual([node.args[1].value for node in calls if getattr(node.func, 'id', '') == 'play'],
            ['Hist_Trigger', 'Gate_Trigger', 'Laser_620_pi_AOM_gate', 'Laser_620_pi_AOM_gate',
             'Laser_620_pi_PPG_trigger', 'Memory_Trigger'])
        self.assertFalse(any(getattr(node.func, 'id', '') == 'measure' for node in calls))
        target = NS(set_observations=Mock())
        trace = NS(number_of_simultaneous_measurements=1, trace=np.zeros(30))
        n.analyze(data=target, ana_trace=trace)
        self.assertEqual(target.set_observations.call_args.args[0][0]['events'], 30)
        n.pld = NS(data=NS(df=frame))
        n.start_time = integration.datetime.datetime.now()
        original_power = tracker.setup_parameters.optical_pi_pulse.laser_power
        abort = threading.Event()
        with patch.object(integration.NuclearOPs, 'run_measurement'), \
                patch('qudi.logic.snv_calibration_nops.fit_optical_power_sine') as fit:
            n.run_measurement(abort)
        fit.assert_not_called()
        self.assertFalse(abort.is_set())
        self.assertFalse(Path(n.save_dir, 'calibration_fit.json').exists())
        self.assertEqual(queue.snv_calibration_updated.emit.call_args.args[0]['status'], 'Pulse timing histogram complete')
        self.assertEqual(tracker.setup_parameters.optical_pi_pulse.laser_power, original_power)
        self.assertTrue(tracker.setup_parameters.ple_refocus.do_ple_refocus_A1)

    def test_dock_controls_queue_and_sqrt_plot(self):
        queue=integration.Signals()
        queue.tt=NS(setup_parameters=self.settings)
        queue.power_calibration_logic=calibration()
        queue.set_stop_request=Mock();queue.add_snv_calibration=Mock(return_value='Queued')
        window=QtWidgets.QMainWindow();self.addCleanup(window.close)
        dock=OpticalPowerCalibrationDock(queue,window)
        dock.use_limits.setChecked(True)
        self.assertFalse(dock.controls['power_start_nw'].isEnabled())
        self.assertAlmostEqual(dock.controls['power_stop_nw'].value(),25000)
        dock.initial_state.setCurrentText('e2');dock.ple_refocus.setChecked(False)
        dock.start.click()
        kind,options=queue.add_snv_calibration.call_args.args
        self.assertEqual(kind,'optical_power');self.assertEqual(options['init_state'],'e2')
        self.assertFalse(options['do_ple_refocus_A1']);self.assertEqual(options['spacing'],'squared')
        frame=pd.DataFrame(dict(Laser_620_pi_power=[100,100,400],average_counts=[1.,3.,4.],events=[1,3,2]))
        dock.update_result(dict(kind=kind,data=frame,status='Acquiring'))
        curve=dock.plot.listDataItems()[0]
        np.testing.assert_allclose(curve.xData,[10,20]);np.testing.assert_allclose(curve.yData,[2.5,4])
        frame=pd.concat([frame,pd.DataFrame(dict(Laser_620_pi_power=[900],average_counts=[0.],events=[100]))],ignore_index=True)
        dock.update_result(dict(kind=kind,data=frame,status='Acquiring'))
        np.testing.assert_allclose(dock.plot.listDataItems()[0].xData,[10,20,30])
        np.testing.assert_allclose(dock.plot.listDataItems()[0].yData,[2.5,4,0])
        fit=fit_optical_power_sine(np.linspace(10,150,50)**2,.2+.15*np.sin(2*np.pi*.025*np.linspace(10,150,50)))
        dock.update_result(dict(kind=kind,fits={'Optical':fit},status='Fit'))
        self.assertEqual(len(dock.plot.listDataItems()),2)
        # Offscreen visual QA artifact, no hardware or live GUI is opened.
        window.setCentralWidget(QtWidgets.QWidget());window.addDockWidget(integration.QtCore.Qt.RightDockWidgetArea,dock)
        window.resize(950,1000);window.show();self.app.processEvents()
        window.grab().save(str(ROOT/'tmp/optical_power_calibration_preview.png'))

    def test_configure_real_qua_and_fit(self):
        tracker=self.make_settings_tracker()
        queue=NS(transition_tracker=tracker,tt=tracker,power_calibration_logic=calibration(),
                 gated_counter=NS(trace=NS(),set_n_values=Mock()),snv_calibration_updated=Mock(),
                 awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()),log=Mock())
        nuclear=SnVCalibration('optical_power',str(ROOT/'UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py'))
        nuclear.configure(queue,use_calibrated_limits=True,intermediate_points=48,sweeps=2,repetitions=100,init_state='e2',do_ple_refocus_A1=False)
        self.assertFalse(nuclear.do_ple_refocus_A1)
        self.assertEqual(nuclear.expected_rows,98)
        self.assertTrue(json.loads(nuclear.file_notes)["skipped_calibrated_minimum"])
        self.assertEqual(queue.gated_counter.set_n_values.call_args.kwargs['n_values'],300)
        self.assertEqual(nuclear.number_of_simultaneous_measurements,1)
        self.assertEqual(nuclear.parameters['pulse_width_ppg'],[self.settings.optical_pi_pulse.pulse_width_ppg])
        self.assertTrue(nuclear.use_hist)
        self.assertFalse(nuclear.save_hist_timetags)
        fake_hist = NS(histogram_session=Mock(return_value=dict(time_s=np.array([0,1e-9]),
                                                               counts=np.array([2,5]), metadata={})))
        queue._counter = fake_hist
        nuclear.start_histogram_recording()
        self.assertEqual(queue.snv_calibration_updated.emit.call_args.args[0]['histogram_active'], True)
        with patch.object(nuclear, 'save_histogram_data'):
            nuclear.stop_histogram_recording()
        final_payload=queue.snv_calibration_updated.emit.call_args.args[0]
        self.assertFalse(final_payload['histogram_active'])
        np.testing.assert_array_equal(final_payload['histogram']['counts'],[2,5])
        ou=NuclearOpsOPXUtils(name='optical_test',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(nuclear.setup_parameters);queue.nuclear_ops_opx_utils=ou
        nuclear.set_iterator_df();frame=nuclear.iterator_df.iloc[:1]
        ou.create_fast_sweep_qua_arrays(frame)
        with patch.object(ou,'set_laser_power') as power:
            sequence=nuclear.optical_sequence(nuclear,frame)
        text=str(sequence.program._program.to_dict())
        self.assertIn('Laser_620_pi',text)
        self.assertIn('Hist_Trigger',text)
        power.assert_any_call('Laser_620_pi',float(optical_power_axis(100,25000)[1]))
        # End-to-end fit publication/save, without acquiring hardware.
        powers=optical_power_axis(100,25000)[1:]
        data=pd.DataFrame(dict(Laser_620_pi_power=np.tile(powers,2),
            average_counts=np.tile(.2+.15*np.exp(-.01*(np.sqrt(powers)-10))*np.sin(2*np.pi*.025*np.sqrt(powers)+.3),2),events=100,init_state="e2"))
        nuclear.pld=NS(data=NS(df=data))
        nuclear.start_time=integration.datetime.datetime.now()
        Path(nuclear.save_dir).mkdir(parents=True,exist_ok=True)
        with patch.object(integration.NuclearOPs,'run_measurement'):
            nuclear.run_measurement(threading.Event())
        saved=json.loads(Path(nuclear.save_dir,'calibration_fit.json').read_text())
        self.assertAlmostEqual(saved['frequency_per_sqrt_nw'],.025,places=6)
        self.assertTrue(queue.snv_calibration_updated.emit.called)
        self.assertAlmostEqual(saved['decay_per_sqrt_nw'],.01,places=6)
        self.assertAlmostEqual(tracker.setup_parameters.optical_pi_pulse.laser_power,400,places=3)
        self.assertAlmostEqual(saved['pi_power_nw'],400,places=3)
        # Manual ranges retain their starting point.
        nuclear.configure(queue,power_start_nw=100,power_stop_nw=25000,intermediate_points=48,sweeps=2)
        self.assertEqual(nuclear.expected_rows,100)
        self.assertEqual(nuclear.parameters['Laser_620_pi_power'][0],100)
        # Out-of-range manual requests are rejected before acquisition.
        with self.assertRaisesRegex(ValueError,'calibrated range'):
            nuclear.configure(queue,power_start_nw=0,power_stop_nw=1e6)

    def test_percentage_scaling_and_tracker_gui_persistence(self):
        tracker=self.make_settings_tracker()
        from qudi.gui.transition_tracker.setup_parameters import SetupParametersDock
        dock=SetupParametersDock(tracker)
        self.addCleanup(dock.disconnect_tracker);self.addCleanup(dock.close)
        field=dock.editors['optical_pi_pulse','pi_power_percent']
        self.assertEqual(field.minimum(),50);self.assertEqual(field.maximum(),100)
        power=np.linspace(5,100,60)**2
        x=np.sqrt(power)
        fit=fit_optical_power_sine(power,.2+.15*np.exp(-.02*(x-5))*np.cos(2*np.pi*.025*x))
        before=tracker.setup_parameters.optical_pi_pulse.pulse_duration
        tracker.save_optical_rabi_calibration(fit,[25,10000])
        self.app.processEvents()
        self.assertAlmostEqual(float(dock.editors['optical_pi_pulse','laser_power'].text()),400,places=3)
        field.setValue(80);dock.apply();dock.optical_rabi_button.click()
        self.assertAlmostEqual(tracker.setup_parameters.optical_pi_pulse.laser_power,256,places=3)
        self.assertEqual(tracker.setup_parameters.optical_pi_pulse.pulse_duration,before)
        self.assertAlmostEqual(optical_pi_power(.025,50),100)
        # Reload settings and saved calibration from disk, without in-memory fit state.
        reloaded=integration.SetupParameterStore(Path(self.settings_folder.name,'setup.json')).snapshot()
        self.assertEqual(reloaded.optical_pi_pulse.pi_power_percent,80)
        self.assertAlmostEqual(reloaded.optical_pi_pulse.laser_power,256,places=3)
        for percent in (49,101,float('nan')):
            with self.assertRaises(ValueError):optical_pi_power(.025,percent)
        old=tracker.setup_parameters.optical_pi_pulse.laser_power
        with self.assertRaisesRegex(ValueError,'outside'):
            tracker.save_optical_rabi_calibration(fit,[1000,10000])
        self.assertEqual(tracker.setup_parameters.optical_pi_pulse.laser_power,old)
        # Automatic publication replaces stale manual laser-power edits in the GUI.
        editor=dock.editors['optical_pi_pulse','laser_power']
        editor.setText('999');editor.textEdited.emit('999')
        tracker.update_setup_parameters({'optical_pi_pulse':{'pi_power_percent':100}})
        tracker.apply_optical_pi_power();self.app.processEvents()
        self.assertAlmostEqual(float(editor.text()),400,places=3)
        dock.resize(850,850)
        dock.tabs.setCurrentIndex(list(integration.SetupParameterStore(Path(self.settings_folder.name,'setup.json')).snapshot().to_dict()).index('optical_pi_pulse'))
        dock.show();self.app.processEvents()
        dock.grab().save(str(ROOT/'tmp/optical_pi_tracker_preview.png'))

    def test_queue_scheduler_reaches_optical_script(self):
        queue=self.make_test_queue();queue.power_calibration_logic=calibration()
        window=QtWidgets.QMainWindow();self.addCleanup(window.close)
        dock=OpticalPowerCalibrationDock(queue,window)
        dock.use_limits.setChecked(True);dock.start.click()
        self.assertEqual(queue.q.qsize(),1)
        module_name=queue.q.queue[0]['module_name']
        self.addCleanup(integration.sys.modules.pop,module_name,None)
        with patch.object(SnVCalibration, "configure") as configure, patch.object(SnVCalibration, "run") as run:
            queue.mainloop_handler()
            configure.assert_called_once()
            run.assert_called_once_with(queue.thread.stop_request)
            self.assertTrue(configure.call_args.kwargs['use_calibrated_limits'])
        queue.finish_measurement()

if __name__=='__main__':unittest.main()


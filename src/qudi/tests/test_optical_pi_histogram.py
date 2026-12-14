"""Frequency-offset locks, QUA timing and split histograms without hardware."""
import ast
from collections import OrderedDict
import itertools
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
from qm import qua, generate_qua_script
import test_snv_calibration_integration as integration
from qudi.hardware.OPX import program_container as pc
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.logic.Analysis import Trace
from qudi.logic.transition_tracker_settings import SetupSnapshot

SCRIPT = integration.ROOT/'UserScripts/Qinu/optical_pi_histogram.py'


def script_functions(**namespace):
    tree = ast.parse(SCRIPT.read_text(encoding='utf-8'))
    module = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef)], type_ignores=[])
    scope = dict(qua=qua, pc=pc, OrderedDict=OrderedDict, sna=integration.sna, **namespace)
    exec(compile(ast.fix_missing_locations(module), str(SCRIPT), 'exec'), scope)
    return scope


class OpticalHistogramTests(unittest.TestCase):
    def make_nuclear(self):
        nuclear = NuclearOPs()
        nuclear.queue = SimpleNamespace(log=Mock(), tt=SimpleNamespace(update_ple=Mock()),
            gated_counter=SimpleNamespace(trace=Trace()), wavemeter=Mock(),
            transition_tracker=SimpleNamespace(log_folder=None))
        nuclear.ana_trace.analyze_sequence = [['result', '>', -1, 1, 0, 1, 3]]
        with tempfile.TemporaryDirectory() as folder:
            nuclear._setup_parameters = integration.SetupParameterStore(Path(folder)/'settings.json').update(
                {'optical_pi_pulse': {'laser_power': 137}})
        nuclear.parameters = OrderedDict(sweeps=[0], laser_frequency_offset_hz=[0, 2e9])
        nuclear.current_iterator_df = pd.DataFrame(dict(sweeps=[0], laser_frequency_offset_hz=[2e9]))
        nuclear._ple_resonance_wavelength_nm = 620.0
        return nuclear

    def test_frequency_units_sign_and_no_linear_approximation(self):
        for offset in (0, 2e9, -2e9):
            target = NuclearOPs.offset_wavelength_nm(620, offset)
            self.assertAlmostEqual(299_792_458e9/target - 299_792_458e9/620, offset, delta=0.1)
        self.assertLess(NuclearOPs.offset_wavelength_nm(620, 2e9), 620)
        for resonance, offset in ((0, 0), (-1, 2e9), (np.nan, 0), (620, np.inf), (620, -1e15)):
            with self.subTest(resonance=resonance, offset=offset), self.assertRaises(ValueError):
                NuclearOPs.offset_wavelength_nm(resonance, offset)

    def test_parameter_is_slow_and_validated_before_hardware(self):
        nuclear = self.make_nuclear()
        self.assertIn('laser_frequency_offset_hz', nuclear.slow_changing_parameters)
        self.assertIn('laser_lock_target_hz', nuclear.observation_names)
        for values in ([], [np.nan], [np.inf], [[1, 2]]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                nuclear.parameters = OrderedDict(laser_frequency_offset_hz=values)
        with self.assertRaisesRegex(ValueError, 'slow hardware'):
            nuclear.parameters = OrderedDict(laser_frequency_offset_hz=([0, 2e9], 'fast'))
        nuclear.parameters = OrderedDict(sweeps=[0])
        self.assertFalse(nuclear.laser_frequency_offset_enabled)
        self.assertNotIn('laser_lock_target_hz', nuclear.observation_names)

    def test_switching_offsets_uses_resonance_and_preserves_tracker(self):
        nuclear = self.make_nuclear()
        current = [620.0]
        nuclear.queue.wavemeter.get_current_wavelength.side_effect = lambda **kw: current[0]
        nuclear.start_laser_lock = Mock(side_effect=lambda wavelength, **kw: current.__setitem__(0, wavelength))
        abort = Mock(is_set=lambda: False, wait=Mock())
        for offset in (2e9, -2e9, 0, 2e9):
            nuclear.current_iterator_df['laser_frequency_offset_hz'] = offset
            self.assertTrue(nuclear.apply_laser_frequency_offset(abort))
            self.assertAlmostEqual(299_792_458e9/current[0] - 299_792_458e9/620, offset, delta=0.1)
            self.assertEqual(nuclear.start_laser_lock.call_args.kwargs, dict(update_tracker=False))
        self.assertEqual(nuclear._ple_resonance_wavelength_nm, 620)
        self.assertEqual(nuclear.start_laser_lock.call_count, 4)
        self.assertTrue(nuclear.apply_laser_frequency_offset(abort))
        self.assertEqual(nuclear.start_laser_lock.call_count, 4)
        nuclear.queue.tt.update_ple.assert_not_called()

    def test_unsettled_lock_and_abort_do_not_mark_offset_applied(self):
        nuclear = self.make_nuclear()
        nuclear.start_laser_lock = Mock()
        nuclear.queue.wavemeter.get_current_wavelength.return_value = 620
        with patch('qudi.logic.NuclearOPs.time.monotonic', side_effect=[0, 31]):
            with self.assertRaises(TimeoutError):
                nuclear.apply_laser_frequency_offset(threading.Event())
        self.assertIsNone(nuclear._laser_offset_applied_hz)
        event = threading.Event()
        event.set()
        nuclear.start_laser_lock.reset_mock()
        self.assertFalse(nuclear.apply_laser_frequency_offset(event))
        nuclear.start_laser_lock.assert_not_called()
        nuclear._ple_resonance_wavelength_nm = None
        with self.assertRaisesRegex(RuntimeError, 'PLE resonance'):
            nuclear.apply_laser_frequency_offset(threading.Event())

    def test_run_requires_lock_and_forces_a_fresh_initial_ple(self):
        nuclear = self.make_nuclear()
        with tempfile.TemporaryDirectory() as folder:
            store = integration.SetupParameterStore(Path(folder)/'settings.json')
            for ple, lock in ((False, True), (True, False)):
                nuclear._setup_parameters = store.update({'ple_refocus': {
                    'do_ple_refocus_A1': ple, 'lock_laser_to_wavemeter': lock}})
                with self.assertRaisesRegex(ValueError, 'requires PLE refocus'):
                    nuclear.run(threading.Event())
            nuclear._setup_parameters = store.update({'ple_refocus': {
                'do_ple_refocus_A1': True, 'lock_laser_to_wavemeter': True}})
        nuclear.queue.nuclear_ops_opx_utils = Mock()
        nuclear.queue.awg = SimpleNamespace(qm=Mock(), mcas_dict={})
        nuclear._laser_offset_applied_hz = 2e9
        nuclear._laser_offset_state = {'old': 'state'}
        with patch('qudi.logic.NuclearOPs.threading.Thread') as thread:
            nuclear.run(threading.Event())
        thread.return_value.start.assert_called_once()
        self.assertIsNone(nuclear._ple_resonance_wavelength_nm)
        self.assertIsNone(nuclear._laser_offset_applied_hz)
        self.assertEqual(nuclear._laser_offset_state, {})
        self.assertEqual(nuclear.last_ple_refocus, float('-inf'))

    def test_ple_refocus_records_resonance_then_reapplies_offset(self):
        nuclear = self.make_nuclear()
        with tempfile.TemporaryDirectory() as folder:
            nuclear._setup_parameters = integration.SetupParameterStore(Path(folder)/'settings.json').update(
                {'ple_refocus': {'use_gui_powers': True, 'do_green_repump': False}})
        nuclear.lock_laser_to_wavemeter = True
        nuclear.queue.awg = Mock()
        nuclear.queue.ple_optimize_logic = SimpleNamespace(toggle_optimize=Mock(), optimizer_running=False,
                                                         optimal_position={'a': 0.2})
        nuclear.stop_laser_lock = Mock()
        current = [620.1]
        nuclear.queue.wavemeter.get_current_wavelength.side_effect = lambda **kw: current[0]
        nuclear.start_laser_lock = Mock(side_effect=lambda wavelength, **kw: current.__setitem__(0, wavelength))
        # Advance all settling waits without sleeping or contacting a device.
        with patch('qudi.logic.NuclearOPs.time.time', side_effect=itertools.count()), \
             patch('qudi.logic.NuclearOPs.time.sleep'), patch.object(threading.Event, 'wait'):
            self.assertTrue(nuclear._run_refocus_ple_A1_sequence(threading.Event()))
        nuclear.queue.tt.update_ple.assert_called_once_with(620.1)
        self.assertEqual(nuclear._ple_resonance_wavelength_nm, 620.1)
        self.assertAlmostEqual(299_792_458e9/current[0] - 299_792_458e9/620.1, 2e9, delta=0.1)
        nuclear.queue.ple_optimize_logic.optimal_position = {}
        with patch('qudi.logic.NuclearOPs.time.time', side_effect=itertools.count()), \
             patch('qudi.logic.NuclearOPs.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'valid fitted resonance'):
                nuclear._run_refocus_ple_A1_sequence(threading.Event())

    def test_script_accepts_dark_shots_and_emits_only_one_optical_pulse(self):
        nuclear = self.make_nuclear()
        nuclear.queue.gated_counter.set_n_values = Mock()
        def configure(**kw):
            nuclear.ana_trace.analyze_sequence = kw['analyze_sequence']
        scope = script_functions(nuclear=nuclear, sch=SimpleNamespace(settings=configure), meas_code='')
        scope['settings']()
        self.assertEqual(list(nuclear.parameters['Laser_620_pi_power']), [137])
        nuclear.ana_trace.trace = np.array([0, 0, 1, 2])
        nuclear.ana_trace.analyze_type = 'average'
        result = nuclear.ana_trace.analyze().df.iloc[0]
        self.assertEqual(result.events, 4)
        self.assertEqual(result.average_counts, 0.75)
        with tempfile.TemporaryDirectory() as folder:
            store = integration.SetupParameterStore(Path(folder)/'settings.json')
            for pulse_ns, trigger_ns in ((20, 20), (50, 20), (80, 100)):
                snapshot = store.update({'optical_pi_pulse': {'pulse_duration': pulse_ns},
                                         'general': {'tt_trigger_length': trigger_ns}})
                ou = integration.NuclearOpsOPXUtils(name='optical_hist_test', config={}, qudi_main_weakref=lambda: None)
                ou.set_setup_parameters(snapshot)
                frame = pd.DataFrame({key: [list(values)[0]] for key, values in nuclear.parameters.items()})
                ou.slow_changing_parameters = nuclear.slow_changing_parameters
                ou.create_fast_sweep_qua_arrays(frame)
                owner = SimpleNamespace(queue=SimpleNamespace(nuclear_ops_opx_utils=ou,
                    awg=SimpleNamespace(qm=None, qmm=None, _configuration=None)))
                with patch.object(ou, 'set_laser_power'):
                    sequence = scope['ret_ret_mcas']()(owner, frame)
                tree = ast.parse(generate_qua_script(sequence.program))
                strict = next(node for node in ast.walk(tree) if isinstance(node, ast.With) and
                    any(isinstance(item.context_expr, ast.Call) and
                        getattr(item.context_expr.func, 'id', '') == 'strict_timing_' for item in node.items))
                clocks = dict.fromkeys(('Gate_Trigger', 'Memory_Trigger', 'Hist_Trigger', 'Laser_620_pi'), 0)
                events = {}
                for statement in strict.body:
                    call = statement.value
                    args = [ast.literal_eval(arg) for arg in call.args]
                    if call.func.id == 'align':
                        end = max(clocks[element] for element in args)
                        for element in args:
                            clocks[element] = end
                    elif call.func.id == 'wait':
                        for element in args[1:]:
                            clocks[element] += args[0]
                    else:
                        self.assertEqual(call.func.id, 'play')
                        element = args[1]
                        duration = ast.literal_eval(next(k.value for k in call.keywords if k.arg == 'duration'))
                        events.setdefault(element, []).append((clocks[element], duration))
                        clocks[element] += duration
                self.assertEqual(set(events), set(clocks))  # No MW, resonant readout or repump pulses.
                self.assertTrue(all(len(value) == 1 for value in events.values()))
                gate, stop, reference, pulse = [events[name][0] for name in clocks]
                self.assertLess(gate[0], reference[0])
                self.assertEqual(pulse[0], sum(reference) + int(frame.histogram_to_pulse_ns.iloc[0])//4)
                self.assertGreaterEqual(stop[0] - sum(pulse), int(frame.decay_window_ns.iloc[0])//4)

    def test_histogram_exports_keep_scan_conditions_separate(self):
        nuclear = self.make_nuclear()
        nuclear.debug_mode = True
        nuclear.use_hist = nuclear.histogram_per_acquisition = True
        nuclear._histogram_owner_token = 'test'
        nuclear.start_shot_histogram = Mock(return_value=None)
        nuclear.finish_shot_histogram = Mock()
        nuclear.queue.gated_counter.count = Mock()
        nuclear.mcas = SimpleNamespace(ch_dict={})
        nuclear.ana_trace.analyze_sequence = [['result', '>', -1, 1, 0, 1, 3]]
        nuclear.ana_trace.trace = np.zeros(4)
        snapshot = dict(time_s=np.array([0, 1e-9, 2e-9]), counts=np.array([2, 4, 8]),
                        metadata={'Trigger Name': 'histogram reference', 'Trigger Channel': 8})
        session = Mock(return_value=snapshot)
        nuclear._histogram_logic = SimpleNamespace(histogram_session=session)
        with tempfile.TemporaryDirectory() as folder:
            nuclear.file_path, nuclear.file_name = folder, 'test'
            nuclear.start_time = integration.datetime.datetime.now()
            for offset, counts in ((0, [2, 4, 8]), (2e9, [1, 1, 2])):
                nuclear.current_iterator_df['laser_frequency_offset_hz'] = offset
                nuclear._laser_offset_state = dict(laser_resonance_hz=299_792_458e9/620,
                    laser_lock_target_hz=299_792_458e9/620+offset,
                    laser_lock_measured_hz=299_792_458e9/620+offset)
                snapshot['counts'] = np.array(counts)
                nuclear.get_trace(threading.Event())
            files = list(Path(nuclear.save_dir, 'histogram_acquisitions').glob('*.npz'))
            self.assertEqual(len(files), 2)
            for file in files:
                with np.load(file) as archive:
                    meta = json.loads(str(archive['metadata_json']))
                    offset = meta['scan_rows'][0]['laser_frequency_offset_hz']
                    np.testing.assert_array_equal(archive['counts'], [2, 4, 8] if offset == 0 else [1, 1, 2])
                    self.assertEqual(meta['counted_shots'], 4)
                    self.assertAlmostEqual(meta['laser_lock_target_hz'] - meta['laser_resonance_hz'], offset)
                self.assertTrue(file.with_suffix('.png').exists())
                self.assertTrue(file.with_suffix('.dat').exists())
            self.assertEqual([call.args[0] for call in session.call_args_list], ['start', 'snapshot']*2)
            nuclear.queue.gated_counter.count.side_effect=RuntimeError('counter failed')
            with self.assertRaisesRegex(RuntimeError,'counter failed'):
                nuclear.get_trace(threading.Event())
            self.assertFalse(nuclear.finish_shot_histogram.call_args.kwargs['complete'])

    def test_crc_only_on_resonance_without_extra_histogram_count_gates(self):
        with tempfile.TemporaryDirectory() as folder:
            snapshot = integration.SetupParameterStore(Path(folder)/'settings.json').snapshot()
        scope = script_functions()
        for offset in (0.0, 2e9, -2e9, 1.0):
            with self.subTest(offset_hz=offset):
                ou = integration.NuclearOpsOPXUtils(name='crc_hist_test', config={}, qudi_main_weakref=lambda: None)
                ou.set_setup_parameters(snapshot)
                frame = pd.DataFrame(dict(laser_frequency_offset_hz=[offset], Laser_620_pi_power=[1000],
                    reference_lead_ns=[1000], histogram_to_pulse_ns=[500],
                    decay_window_ns=[200], cooldown_time=[10_000]))
                ou.create_fast_sweep_qua_arrays(frame)
                owner = SimpleNamespace(queue=SimpleNamespace(nuclear_ops_opx_utils=ou,
                    awg=SimpleNamespace(qm=None, qmm=None, _configuration=None)))
                with patch.object(ou, 'set_laser_power'), \
                     patch.object(integration.sna, 'setup_laser_powers', wraps=integration.sna.setup_laser_powers) as powers, \
                     patch.object(integration.sna, 'crc', wraps=integration.sna.crc) as crc, \
                     patch.object(ou, 'gate_trigger', wraps=ou.gate_trigger) as gates, \
                     patch.object(ou, 'memory_trigger', wraps=ou.memory_trigger) as stops, \
                     patch.object(ou, 'hist_trigger', wraps=ou.hist_trigger) as hist:
                    sequence = scope['ret_ret_mcas']()(owner, frame)
                self.assertEqual(crc.call_count, int(offset == 0))
                self.assertEqual(powers.call_count, int(offset == 0))
                self.assertEqual((gates.call_count, stops.call_count, hist.call_count), (1, 1, 1))
                text = generate_qua_script(sequence.program)
                self.assertEqual('time_tagging.analog' in text, offset == 0)
                if offset == 0:
                    self.assertLess(text.index('time_tagging.analog'), text.index('strict_timing_'))

    def test_resonant_crc_program_cannot_be_reused_for_detuned_acquisition(self):
        nuclear = self.make_nuclear()
        with tempfile.TemporaryDirectory() as folder:
            nuclear._setup_parameters = integration.SetupParameterStore(Path(folder)/'settings.json').snapshot()
        ou = integration.NuclearOpsOPXUtils(name='offset_cache_test', config={}, qudi_main_weakref=lambda: None)
        nuclear.queue.nuclear_ops_opx_utils = ou
        nuclear.queue.awg = SimpleNamespace(qm=None, qmm=None, _configuration=None, mcas_dict={}, stop_awgs=Mock())
        nuclear.queue.gated_counter.readout_duration = 1e6
        nuclear.meas_code = SCRIPT.read_text(encoding='utf-8')
        nuclear.ret_mcas = Mock(wraps=script_functions()['ret_ret_mcas']())
        frame = pd.DataFrame(dict(sweeps=[0], laser_frequency_offset_hz=[0.0], Laser_620_pi_power=[1000],
            reference_lead_ns=[1000], histogram_to_pulse_ns=[500],
            decay_window_ns=[200], cooldown_time=[10_000]))
        with patch.object(ou, 'set_laser_power'):
            nuclear.setup_rf(frame)
            resonant = nuclear.mcas
            frame['laser_frequency_offset_hz'] = 2e9
            nuclear.setup_rf(frame)
            detuned = nuclear.mcas
            frame['laser_frequency_offset_hz'] = 0.0
            frame['sweeps'] = 1
            nuclear.setup_rf(frame)
        self.assertIsNot(resonant, detuned)
        self.assertIs(nuclear.mcas, resonant)
        self.assertEqual(nuclear.ret_mcas.call_count, 2)
        self.assertIn('time_tagging.analog', generate_qua_script(resonant.program))
        self.assertNotIn('time_tagging.analog', generate_qua_script(detuned.program))

    def test_run_local_settings_enable_lock_without_changing_gui_defaults(self):
        nuclear = self.make_nuclear()
        with tempfile.TemporaryDirectory() as folder:
            snapshot = integration.SetupParameterStore(Path(folder)/'settings.json').update({
                'measurement': {'analyze_type': 'consecutive'},
                'ple_refocus': {'do_ple_refocus_A1': False, 'lock_laser_to_wavemeter': False},
                'confocal_refocus': {'do_confocal_refocus_red': True}})
        nuclear.queue.transition_tracker = SimpleNamespace(setup_parameters=snapshot)
        nuclear.run = Mock()
        nuclear.queue.gated_counter.set_n_values = Mock()
        def configure(**kw):
            nuclear.reset_settings()
            nuclear.ana_trace.analyze_sequence = kw['analyze_sequence']
        scope = script_functions(nuclear=nuclear, sch=SimpleNamespace(settings=configure),
                                 SetupSnapshot=SetupSnapshot,
                                 meas_code='')
        scope['run_fun'](threading.Event(), queue=nuclear.queue)
        self.assertTrue(nuclear.do_ple_refocus_A1)
        self.assertTrue(nuclear.lock_laser_to_wavemeter)
        self.assertFalse(nuclear.do_confocal_refocus_red)
        self.assertEqual(nuclear.analyze_type, 'average')
        self.assertEqual(snapshot.measurement.analyze_type, 'consecutive')
        self.assertFalse(snapshot.ple_refocus.do_ple_refocus_A1)
        self.assertTrue(snapshot.confocal_refocus.do_confocal_refocus_red)
        nuclear.run.assert_called_once()


if __name__ == '__main__':
    unittest.main()

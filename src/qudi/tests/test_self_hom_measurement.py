"""Compile self-HOM without hardware and verify the two-detector recording hook."""
import ast
import json
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import numpy as np
import pandas as pd
import test_snv_calibration_integration as integration
from qm import qua, generate_qua_script
from qudi.hardware.OPX import program_container as pc
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qudi.logic.transition_tracker_settings import OPTICAL_REFERENCE_LEAD_NS, optical_aom_gates


class MeasurementTests(unittest.TestCase):
    def test_scheduled_pause_releases_stopped_recorder_only(self):
        scope=self.scope();owner=scope['SelfHOM']()
        owner._hom_pairs_active=False;owner._histogram_owner_token='run'
        owner._histogram_logic=NS(histogram_session=Mock())
        owner.prepare_scheduled_pause()
        owner._histogram_logic.histogram_session.assert_called_once_with('pairs_release','run')
        owner._hom_pairs_active=True
        with self.assertRaises(RuntimeError):owner.prepare_scheduled_pause()
        self.assertEqual(owner._histogram_logic.histogram_session.call_count,1)

    def test_progress_trace_omission_survives_run_settings_refresh(self):
        from qudi.logic.transition_tracker_settings import SetupSnapshot
        scope=self.scope()
        with tempfile.TemporaryDirectory() as folder:
            snapshot=integration.SetupParameterStore(Path(folder)/'setup.json').snapshot()
            owner=Mock();owner.capture_setup_parameters.return_value=snapshot
            queue=NS(gated_counter=NS())
            scope.update(nuclear=owner,settings=Mock(),SetupSnapshot=SetupSnapshot)
            scope['prepare_measurement'](queue=queue)
            owner.setup_parameters = owner._setup_parameters
            from qudi.logic.recording_storage import MeasurementStorage
            MeasurementStorage(trace="summary").apply(owner)
            self.assertTrue(owner._setup_parameters.measurement.no_trace)
            self.assertTrue(owner._setup_parameters.measurement.save_trace_efficient)
            owner.run.assert_not_called()

    def test_marker_summary_uses_numpy_and_preserves_all_attempts(self):
        scope=self.scope();owner=scope['SelfHOM']()
        owner.ana_trace=NS(number_of_simultaneous_measurements=1,
            analyze_sequence=[['result','>',-1,1,0,1]],trace=np.array([1,0,1,1]),
            analyze=Mock(side_effect=AssertionError('full trace analysis')))
        owner.data=NS(set_observations=Mock())
        self.assertFalse(owner.analyze())
        observation=owner.data.set_observations.call_args.args[0][0]
        self.assertEqual(observation['events'],4)
        self.assertEqual(observation['average_counts'],.75)
        self.assertEqual(observation['result_0'],.75)
        owner.ana_trace.analyze.assert_not_called()

    def scope(self):
        path=integration.ROOT/'UserScripts/Qinu/self_hom_two_pulse.py'
        tree=ast.parse(path.read_text())
        body=[n for n in tree.body if isinstance(n, (ast.FunctionDef,ast.ClassDef))]
        scope=dict(qua=qua,pc=pc,sna=integration.sna,NuclearOPs=object,
                   for_each_=qua.for_each_,infinite_loop_=qua.infinite_loop_,
                   OPTICAL_REFERENCE_LEAD_NS=OPTICAL_REFERENCE_LEAD_NS,optical_aom_gates=optical_aom_gates,
                   OrderedDict=OrderedDict,CRC_EVERY_ATTEMPTS=1,INTERFEROMETER_DELAY_NS=56.,
                   PULSE_SPACINGS_NS=[56.,88.],REPETITIONS_PER_BLOCK=50000,SWEEPS=200,
                   USE_SPIN_PREP_AND_PROBES=False,
                   COOLDOWN_NS=50000,Path=Path,json=json,np=np,AOM_COVER_SPACING_NS=88.,
                   ACQUISITION_MODE='signal',CALIBRATION_NOTES='',MANUAL_CALIBRATION_CONFIRMED=False,
                   MEASURED_PROBE_DETUNING_HZ=None,PI_POWER_SCALES=[1.],
                   CALIBRATION_REPETITIONS=200000,CALIBRATION_SWEEPS=20,
                   SAVE_ONLINE_PAIRS=False,SAVE_RAW_CLICKS=True,SAVE_PROGRESS_TRACE=False,
                   CONTINUE_AFTER_INVALID_PAIR_BLOCK=True,MAX_CONSECUTIVE_INVALID_PAIR_BLOCKS=3,
                   PAIR_MAX_ATTEMPT_OFFSET=20,PAIR_ARRIVAL_RANGE_NS=(0.,800.),
                   PAIR_HISTOGRAM_BIN_NS=.2,PAIR_MAX_CLICKS_PER_ATTEMPT=256,
                   PAIR_MAX_RECORDS_PER_BLOCK=2000000)
        from qudi.logic.recording_storage import finish_hom_recording, start_hom_recording
        scope.update(finish_hom_recording=finish_hom_recording,
                     start_hom_recording=start_hom_recording)
        exec(compile(ast.Module(body=body,type_ignores=[]),str(path),'exec'),scope)
        return scope

    def test_compile_crc_only_and_one_optical_trigger(self):
        scope=self.scope()
        with tempfile.TemporaryDirectory() as folder:
            snapshot=integration.SetupParameterStore(Path(folder)/'settings.json').snapshot()
            ou=NuclearOpsOPXUtils(name='hom_test',config={},qudi_main_weakref=lambda:None)
            ou.set_setup_parameters(snapshot)
            frame=pd.DataFrame(dict(pulse_spacing_ppg=[88.],cooldown_time=[50000]))
            ou.create_fast_sweep_qua_arrays(frame)
            owner=NS(queue=NS(nuclear_ops_opx_utils=ou,awg=NS(qm=None,qmm=None,_configuration=None)))
            with patch.object(ou,'set_laser_power'),patch.object(integration.sna,'electron_gate',side_effect=AssertionError('MW')),patch.object(integration.sna,'ssr',side_effect=AssertionError('SSR')),patch.object(integration.sna,'electron_init',side_effect=AssertionError('init')),patch.object(integration.sna,'csr',side_effect=AssertionError('CSR')):
                seq=scope['ret_ret_mcas']()(owner,frame)
            generated=generate_qua_script(seq.program)
            parsed=ast.parse(generated)
            strict=next(n for n in ast.walk(parsed) if isinstance(n,ast.With) and any(
                isinstance(i.context_expr,ast.Call) and getattr(i.context_expr.func,'id','')=='strict_timing_' for i in n.items))
            plays=[s.value for s in strict.body if isinstance(s,ast.Expr) and isinstance(s.value,ast.Call) and getattr(s.value.func,'id','')=='play']
            names=[ast.literal_eval(p.args[1]) for p in plays]
            # The reference must stay inside the gate: progress counting and
            # online pairing both depend on this ordering. The extra 3 us
            # belongs between the reference barrier and the optical pulses.
            self.assertLess(names.index('Gate_Trigger'), names.index('Hist_Trigger'))
            calls = [s.value for s in strict.body if isinstance(s, ast.Expr)
                     and isinstance(s.value, ast.Call)]
            lead_waits = [call for call in calls
                          if getattr(call.func, 'id', '') == 'wait'
                          and isinstance(call.args[0], ast.Constant)
                          and call.args[0].value == 750]
            self.assertEqual(len(lead_waits), 1)
            hist_call = plays[names.index('Hist_Trigger')]
            ppg_call = plays[names.index('Laser_620_pi_PPG_trigger')]
            self.assertLess(calls.index(hist_call), calls.index(lead_waits[0]))
            self.assertLess(calls.index(lead_waits[0]), calls.index(ppg_call))
            for name in ['Laser_620_pi_PPG_trigger','Laser_620_pi_AOM_gate','Gate_Trigger','Memory_Trigger','Hist_Trigger']:
                self.assertEqual(names.count(name),1)
            ppg=plays[names.index('Laser_620_pi_PPG_trigger')]
            self.assertEqual(ast.literal_eval(next(k.value for k in ppg.keywords if k.arg=='duration')),4)
            self.assertIn('SPCM1',generated)

    def test_spin_probes_preserve_one_hom_gate_and_reference(self):
        scope = self.scope()
        scope['USE_SPIN_PREP_AND_PROBES'] = True
        with tempfile.TemporaryDirectory() as folder:
            store = integration.SetupParameterStore(Path(folder) / 'settings.json')
            ou = NuclearOpsOPXUtils(name='hom_spin_test', config={}, qudi_main_weakref=lambda: None)
            ou.set_setup_parameters(store.snapshot())
            frame = pd.DataFrame(dict(pulse_spacing_ppg=[56.], cooldown_time=[16]))
            ou.create_fast_sweep_qua_arrays(frame)
            owner = NS(queue=NS(nuclear_ops_opx_utils=ou, awg=NS(qm=None, qmm=None, _configuration=None)))
            with patch.object(ou, 'set_laser_power'), \
                    patch.object(integration.sna, 'ssr', wraps=integration.sna.ssr) as ssr, \
                    patch.object(integration.sna, 'electron_init', wraps=integration.sna.electron_init) as init, \
                    patch.object(integration.sna, 'csr', side_effect=AssertionError('Unexpected CSR pulse')):
                seq = scope['ret_ret_mcas']()(owner, frame)
            init.assert_called_once()
            ssr.assert_called_once()
            self.assertEqual(ssr.call_args.kwargs['state'], 'e1')
            self.assertIs(ssr.call_args.kwargs['emit_markers'], False)
            tree = ast.parse(generate_qua_script(seq.program))
            plays = [node.args[1].value for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and getattr(node.func, 'id', '') == 'play'
                     and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)]
            for element in ('Gate_Trigger', 'Memory_Trigger', 'Hist_Trigger', 'Laser_620_pi_PPG_trigger'):
                self.assertEqual(plays.count(element), 1)

    def test_record_both_outputs_and_preserve_interrupted_raw(self):
        scope=self.scope()
        with tempfile.TemporaryDirectory() as folder:
            recorder=scope['SelfHOM']()
            recorder.save_dir=folder
            recorder.setup_parameters=integration.SetupParameterStore(Path(folder)/'settings.json').snapshot()
            recorder._histogram_owner_token='test'
            session=Mock(return_value={'metadata':{'Trigger Channel':8}})
            recorder._histogram_logic=NS(histogram_session=session)
            recorder.current_iterator_df=pd.DataFrame(dict(pulse_spacing_ppg=[88.]))
            recorder.queue=NS(fast_counter_device=NS(_count_between_markers=dict(begin_channel=5,end_channel=4)),
                              gated_counter=NS(_resolve_click_channel=lambda s:dict(APD2=2,APD3=3)[s]))
            recording=recorder.start_shot_histogram()
            self.assertEqual(session.call_args.kwargs['channels'],[1,3,8,5,4])
            recorder.finish_shot_histogram(recording,False)
            self.assertEqual(json.loads(recording[0].with_suffix('.json').read_text())['status'],'interrupted')
            self.assertFalse(recording[0].with_suffix('.npz').exists())
            recorder.ana_trace=NS(trace=np.zeros(7))
            recorder.finish_shot_histogram(recording,True)
            meta=json.loads(recording[0].with_suffix('.json').read_text())
            self.assertEqual(meta['status'],'complete')
            self.assertEqual(meta['expected_shots'],7)
            self.assertEqual(meta['conversion_status'],'pending')
            self.assertEqual(meta['aom_gates_ns'], [[0, 136]])
            self.assertFalse(recording[0].with_suffix('.npz').exists())


    def test_online_only_and_simultaneous_raw_recording_publish_compact_block(self):
        from qudi.logic.self_hom_online import PairAccumulator,TAG_DTYPE
        for raw in (False,True):
            scope=self.scope();scope.update(SAVE_ONLINE_PAIRS=True,SAVE_RAW_CLICKS=raw,REPETITIONS_PER_BLOCK=1)
            with tempfile.TemporaryDirectory() as folder:
                owner=scope['SelfHOM']();owner.save_dir=folder
                owner.setup_parameters=integration.SetupParameterStore(Path(folder)/'settings.json').snapshot()
                owner._histogram_owner_token='test'
                owner.current_iterator_df=pd.DataFrame(dict(pulse_spacing_ppg=[56.],sweeps=[0]))
                owner.ana_trace=NS(trace=np.ones(1))
                owner.queue=NS(fast_counter_device=NS(_count_between_markers=dict(begin_channel=5,end_channel=4)))
                engine=PairAccumulator([1,3],8,5,4,1)
                engine.feed(np.array([(0,5,0),(100,8,0),(12100,1,0),(15100,3,0),(20000,4,0)],dtype=TAG_DTYPE))
                session=Mock(side_effect=lambda action,*a,**k:engine if action=='pairs_stop' else {'metadata':{'Trigger Channel':8}})
                owner._histogram_logic=NS(histogram_session=session)
                recording=owner.start_shot_histogram();owner.finish_shot_histogram(recording,True)
                actions=[c.args[0] for c in session.call_args_list]
                self.assertIn('pairs_start',actions);self.assertIn('pairs_stop',actions)
                self.assertEqual('tags_start' in actions,raw);self.assertEqual('tags_stop' in actions,raw)
                with np.load(owner._hom_pair_file) as z:
                    self.assertEqual(len(z['pairs']),1)
                    self.assertEqual(json.loads(str(z['metadata_json']))['status'],'complete')
                self.assertEqual(recording[0].with_suffix('.json').exists(),raw)

    def test_isolated_stream_errors_skip_block_but_repeated_errors_stop(self):
        from qudi.logic.self_hom_online import PairAccumulator,TAG_DTYPE
        scope=self.scope();owner=scope['SelfHOM']()
        with tempfile.TemporaryDirectory() as folder:
            owner.queue=NS(log=Mock());owner.ana_trace=NS(trace=np.ones(1));owner._hom_invalid_streak=0
            for i in range(3):
                engine=PairAccumulator([1,3],8,5,4,1)
                engine.feed(np.array([(0,0,2)],dtype=TAG_DTYPE))
                owner._hom_pairs_active=True;owner._hom_raw_active=False
                owner._histogram_owner_token='run'
                owner._histogram_logic=NS(histogram_session=Mock(return_value=engine))
                owner._hom_pair_file=Path(folder)/f'block{i}.npz'
                recording=(Path(folder)/'raw.ttbin',{'save_raw_clicks':False},0.)
                if i<2:owner.finish_shot_histogram(recording,True)
                else:
                    with self.assertRaisesRegex(RuntimeError,'block excluded'):
                        owner.finish_shot_histogram(recording,True)
                with np.load(owner._hom_pair_file) as z:
                    meta=json.loads(str(z['metadata_json']))
                    self.assertEqual(meta['status'],'interrupted')
                    self.assertEqual(meta['error_details']['event_types'],{'OverflowBegin':1})
            self.assertEqual(owner.queue.log.warning.call_count,2)

    def test_equal_envelope_and_excitation_off_mode(self):
        scope=self.scope()
        with tempfile.TemporaryDirectory() as folder:
            store=integration.SetupParameterStore(Path(folder)/'settings.json')
            snapshot=store.update({'optical_pi_pulse': dict(pulse_shape_ppg='two_gaussians',
                split_aom_gates=True, aom_gate_1_delay_ns=-16, aom_gate_1_duration_ns=20,
                aom_gate_2_delay_ns=-8, aom_gate_2_duration_ns=16)})
            ou=NuclearOpsOPXUtils(name='hom_slots',config={},qudi_main_weakref=lambda:None)
            ou.set_setup_parameters(snapshot)
            owner=NS(queue=NS(nuclear_ops_opx_utils=ou,awg=NS(qm=None,qmm=None,_configuration=None)))
            blocks=[]
            for spacing,mode in [(56.,'signal'),(88.,'signal'),(56.,'excitation_off')]:
                scope['ACQUISITION_MODE']=mode
                frame=pd.DataFrame(dict(pulse_spacing_ppg=[spacing],cooldown_time=[16]))
                ou.create_fast_sweep_qua_arrays(frame)
                with patch.object(ou,'set_laser_power'):
                    seq=scope['ret_ret_mcas']()(owner,frame)
                tree=ast.parse(generate_qua_script(seq.program))
                block=next(n for n in ast.walk(tree) if isinstance(n,ast.With) and any(
                    isinstance(i.context_expr,ast.Call) and getattr(i.context_expr.func,'id','')=='strict_timing_' for i in n.items))
                clocks=dict.fromkeys(['Laser_620_pi_AOM_gate','Laser_620_pi_PPG_trigger','Gate_Trigger','Memory_Trigger','Hist_Trigger','TT_attodry_trigger'],0)
                plays={}
                for statement in block.body:
                    c=statement.value;args=[ast.literal_eval(a) for a in c.args]
                    if c.func.id=='align':
                        end=max(clocks[e] for e in args)
                        for e in args:clocks[e]=end
                    elif c.func.id=='wait':
                        self.assertGreaterEqual(args[0],4)
                        for e in args[1:]:clocks[e]+=args[0]
                    elif c.func.id=='play':
                        duration=ast.literal_eval(next(k.value for k in c.keywords if k.arg=='duration'))
                        plays.setdefault(args[1],[]).append((4*clocks[args[1]],4*duration))
                        clocks[args[1]]+=duration
                blocks.append((clocks,plays))
            self.assertEqual(blocks[0][0],blocks[1][0])
            self.assertEqual(blocks[0][0],blocks[2][0])
            for index, (_, plays) in enumerate(blocks):
                [ppg] = plays['Laser_620_pi_PPG_trigger']
                self.assertEqual(ppg[1], 16)
                self.assertEqual(plays['Memory_Trigger'][0][0] - ppg[0], 336)
                if index == 2:
                    self.assertNotIn('Laser_620_pi_AOM_gate', plays)
                else:
                    relative_gates = [(start - ppg[0], length) for start, length in plays['Laser_620_pi_AOM_gate']]
                    self.assertEqual(relative_gates, [(-16, 20), (48 if index == 0 else 80, 16)])

    def test_manual_calibration_cannot_be_mislabeled_silently(self):
        scope=self.scope();scope['ACQUISITION_MODE']='short_arm_only'
        with self.assertRaisesRegex(ValueError,'manual optical setup'):
            scope['settings']()

    def test_progress_uses_reference_markers_not_photon_counts(self):
        scope=self.scope()
        with tempfile.TemporaryDirectory() as folder:
            snapshot=integration.SetupParameterStore(Path(folder)/'settings.json').snapshot()
            counter=NS(histogram_triggers={'Attempt':8},histogram_state={'hist_trigger':'Attempt'},default_histogram_trigger='Attempt')
            nuclear=NS(setup_parameters=snapshot,queue=NS(_counter=counter,gated_counter=NS(set_n_values=Mock())))
            helper=NS(settings=Mock())
            scope.update(nuclear=nuclear,sch=helper,meas_code='test')
            scope['settings']()
            self.assertEqual(helper.settings.call_args.kwargs['analyze_sequence'][0][-1],8)
            self.assertEqual(nuclear.parameters['click_channel'],[8])
            self.assertEqual(nuclear._progress_marker_channel,8)


if __name__=='__main__': unittest.main()

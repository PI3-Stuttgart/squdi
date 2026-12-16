"""Compile the new optical pair and verify timing without connecting hardware."""
import ast
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import tempfile
import unittest
import pandas as pd
import test_snv_calibration_integration as integration
from qm import qua, generate_qua_script
from qudi.hardware.OPX import program_container as pc
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils

class OpticalPairTests(unittest.TestCase):
 def test_digital_only_trigger_elements_use_digital_only_pulses(self):
  from qudi.hardware.OPX.configuration import config
  for name in ('Laser_620_pi_AOM_gate','Laser_620_pi_PPG_trigger'):
   element=config['elements'][name]
   self.assertNotIn('singleInput',element)
   pulse=config['pulses'][element['operations']['active']]
   self.assertFalse(pulse.get('waveforms'))
   self.assertEqual(pulse['digital_marker'],'ON')

 def test_no_mw_and_exact_optical_spacing(self):
  path=integration.ROOT/'UserScripts/Qinu/optical_two_pulse_histogram.py'
  tree=ast.parse(path.read_text(encoding='utf-8'))
  functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) or
               (isinstance(n, ast.Assign) and any(
                   isinstance(target, ast.Name) and target.id == "MEASUREMENT_STORAGE"
                   for target in n.targets))]
  from qudi.logic.recording_storage import MeasurementStorage
  scope=dict(qua=qua,pc=pc,sna=integration.sna,NuclearOpsOPXUtils=NuclearOpsOPXUtils,
             for_each_=qua.for_each_,infinite_loop_=qua.infinite_loop_,OrderedDict=OrderedDict,
             MeasurementStorage=MeasurementStorage)
  exec(compile(ast.Module(body=functions,type_ignores=[]),str(path),'exec'),scope)
  with tempfile.TemporaryDirectory() as folder:
   store=integration.SetupParameterStore(Path(folder)/'settings.json')
   snapshot=store.update({'optical_pi_pulse':dict(pulse_shape_ppg='two_gaussians',pulse_spacing_ppg=56.)})
   ou=NuclearOpsOPXUtils(name='pair_test',config={},qudi_main_weakref=lambda:None)
   ou.set_setup_parameters(snapshot)
   frame=pd.DataFrame(dict(init_state=['e1'],SSR_state=['e1'],optical_pulse_spacing_ns=[100],cooldown_time=[50000]))
   ou.create_fast_sweep_qua_arrays(frame)
   owner=NS(queue=NS(nuclear_ops_opx_utils=ou,awg=NS(qm=None,qmm=None,_configuration=None)))
   with patch.object(ou,'set_laser_power'),patch.object(integration.sna,'electron_gate',side_effect=AssertionError('MW gate emitted')):
    sequence=scope['ret_ret_mcas']()(owner,frame)
   generated=ast.parse(generate_qua_script(sequence.program))
   strict=next(n for n in ast.walk(generated) if isinstance(n,ast.With) and any(
    isinstance(i.context_expr,ast.Call) and getattr(i.context_expr.func,'id','')=='strict_timing_' for i in n.items))
   clocks=dict.fromkeys(('Laser_620_pi_AOM_gate','Laser_620_pi_PPG_trigger','Gate_Trigger','Memory_Trigger','Hist_Trigger','TT_attodry_trigger'),0)
   events={}
   for statement in strict.body:
    call=statement.value;args=[ast.literal_eval(arg) for arg in call.args]
    if call.func.id=='align':
     end=max(clocks[e] for e in args)
     for e in args:clocks[e]=end
    elif call.func.id=='wait':
     for e in args[1:]:clocks[e]+=args[0]
    else:
     self.assertEqual(call.func.id,'play')
     duration=ast.literal_eval(next(k.value for k in call.keywords if k.arg=='duration'))
     events.setdefault(args[1],[]).append((clocks[args[1]],duration));clocks[args[1]]+=duration
   self.assertNotIn('MW',events)
   self.assertEqual(len(events['Laser_620_pi_AOM_gate']),1)
   self.assertEqual(4*events['Laser_620_pi_AOM_gate'][0][1],104)
   self.assertEqual(events['Laser_620_pi_PPG_trigger'],[(events['Laser_620_pi_AOM_gate'][0][0],4)])
   self.assertNotIn('Laser_620_pi',events)
   self.assertEqual(len(events['Hist_Trigger']),1)
   self.assertNotIn('Gate_Trigger',events)
   self.assertNotIn('Memory_Trigger',events)
   settings_nuclear=NS(setup_parameters=snapshot,queue=NS(gated_counter=NS(set_n_values=Mock())))
   scope.update(nuclear=settings_nuclear,sch=NS(settings=Mock()),meas_code='')
   scope['settings']()
   scope['MEASUREMENT_STORAGE'].apply(settings_nuclear)
   self.assertEqual(settings_nuclear.parameters['init_state'],(['e1'],'slow'))
   self.assertTrue(settings_nuclear.use_hist)
   self.assertTrue(settings_nuclear.save_hist_timetags)
   self.assertEqual(len(scope['sch'].settings.call_args.kwargs['analyze_sequence']),3)
   self.assertEqual(settings_nuclear.queue.gated_counter.set_n_values.call_args.kwargs['n_values'],1500000)
   self.assertEqual(settings_nuclear.parameters['optical_pulse_spacing_ns'],([56.],'slow'))
   self.assertEqual(settings_nuclear.parameters['effective_aom_gate_ns'],([104],'slow'))
   self.assertEqual(settings_nuclear.parameters['ppg_trigger_duration_ns'],([16],'slow'))
   ou.set_setup_parameters(store.update({'optical_pi_pulse':dict(pulse_shape_ppg='gaussian')}))
   with self.assertRaisesRegex(ValueError,'Select two_gaussians'):
    scope['ret_ret_mcas']()(owner,frame)

if __name__=='__main__':unittest.main()

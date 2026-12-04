"""Build and replay the emitted QUA timelines without connecting to hardware."""
import ast
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd
from qm import qua, generate_qua_script
import test_ssr_calibration_2 as harness


SCRIPT = harness.integration.ROOT / 'UserScripts/Qinu/spin_photon_corr_MW.py'


def load_functions():
    from qudi.hardware.OPX import program_container as pc
    namespace = dict(qua=qua, pc=pc, sna=harness.integration.sna,
                     for_each_=qua.for_each_, infinite_loop_=qua.infinite_loop_)
    tree = ast.parse(SCRIPT.read_text(encoding='utf-8'))
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[
        ast.alias(name='annotations')], level=0), *[
        node for node in tree.body if isinstance(node, ast.FunctionDef)]], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SCRIPT), 'exec'), namespace)
    return namespace


class SpinPhotonTimingTests(unittest.TestCase):
    def test_real_qua_timelines_and_readout_boundaries(self):
        ns = load_functions()
        with tempfile.TemporaryDirectory() as directory:
            store = harness.integration.SetupParameterStore(Path(directory) / 'setup.json')
            for optical_ns, trigger_ns in ((20, 20), (50, 20), (80, 100)):
                snapshot = store.update({'optical_pi_pulse': {'pulse_duration': optical_ns},
                                         'general': {'tt_trigger_length': trigger_ns}})
                for initial in ('e1', 'e2'):
                    for readout in ('e1', 'e2'):
                        with self.subTest(optical=optical_ns, trigger=trigger_ns,
                                          initial=initial, readout=readout):
                            ou = harness.integration.NuclearOpsOPXUtils(
                                name='strict_correlation_test', config={}, qudi_main_weakref=lambda: None)
                            ou.set_setup_parameters(snapshot)
                            frame = pd.DataFrame(dict(init_state=[initial], SSR_state=[readout],
                                Laser_620_pi_power=[900], cooldown_time=[500]))
                            ou.create_fast_sweep_qua_arrays(frame)
                            owner = SimpleNamespace(queue=SimpleNamespace(nuclear_ops_opx_utils=ou,
                                awg=SimpleNamespace(qm=None, qmm=None, _configuration=None)))
                            with patch.object(ou, 'set_laser_power'), \
                                 patch.object(ou, 'gate_trigger', wraps=ou.gate_trigger) as gates, \
                                 patch.object(ou, 'memory_trigger', wraps=ou.memory_trigger) as stops:
                                sequence = ns['ret_ret_mcas']({})(owner, frame)
                            self.assertEqual((gates.call_count, stops.call_count), (5, 5))
                            tree = ast.parse(generate_qua_script(sequence.program))
                            blocks = [node for node in ast.walk(tree) if isinstance(node, ast.With)
                                and any(isinstance(item.context_expr, ast.Call)
                                    and getattr(item.context_expr.func, 'id', '') == 'strict_timing_'
                                    for item in node.items)]
                            self.assertEqual(len(blocks), 1)
                            clocks = dict.fromkeys(('MW', 'Laser_620_pi',
                                                    'Gate_Trigger', 'Memory_Trigger',
                                                    'TT_attodry_trigger'), 0)
                            events = {}
                            for statement in blocks[0].body:
                                self.assertIsInstance(statement, ast.Expr)
                                call = statement.value
                                self.assertIn(call.func.id, ('wait', 'play', 'align'))
                                if call.func.id == 'align':
                                    elements = [ast.literal_eval(arg) for arg in call.args]
                                    self.assertEqual(set(elements), set(clocks))
                                    end = max(clocks[element] for element in elements)
                                    for element in elements:
                                        clocks[element] = end
                                    continue
                                if call.func.id == 'wait':
                                    duration = ast.literal_eval(call.args[0])
                                    self.assertGreaterEqual(duration, 4)
                                    for arg in call.args[1:]:
                                        clocks[ast.literal_eval(arg)] += duration
                                    continue
                                element = ast.literal_eval(call.args[1])
                                clocks.setdefault(element, 0)
                                duration = ast.literal_eval(next(k.value for k in call.keywords
                                                                  if k.arg == 'duration'))
                                events.setdefault(element, []).append((clocks[element], duration))
                                self.assertGreaterEqual(duration, 4)
                                clocks[element] += duration
                            self.assertEqual(len(set(clocks.values())), 1)
                            self.assertEqual(set(events), {'MW', 'Laser_620_pi',
                                                          'Gate_Trigger', 'Memory_Trigger',
                                                          'TT_attodry_trigger'})
                            mw, laser = events['MW'], events['Laser_620_pi']
                            gate, stop = events['Gate_Trigger'], events['Memory_Trigger']
                            histogram_trigger = events['TT_attodry_trigger']
                            self.assertEqual(histogram_trigger, [(0, trigger_ns // 4)])
                            self.assertEqual(mw[0][0], sum(histogram_trigger[0]))
                            self.assertTrue(all(len(events[element]) == 2 for element in
                                ('MW', 'Laser_620_pi', 'Gate_Trigger', 'Memory_Trigger')))
                            for i in range(2):
                                self.assertEqual(gate[i][0], laser[i][0])
                                self.assertGreaterEqual(stop[i][0], laser[i][0] + laser[i][1] + 4)
                            # The script's early window is pulse + collection time;
                            # the late window additionally bounds this by the gate TTL.
                            self.assertGreaterEqual(stop[1][0], gate[1][0] + gate[1][1])
                            self.assertEqual(laser[0][0] - sum(mw[0]), 25)
                            self.assertEqual(mw[1][0] - sum(stop[0]), 25)
                            self.assertEqual(laser[1][0] - sum(mw[1]), 25)
                            self.assertEqual(clocks['Memory_Trigger'] - sum(stop[1]), 25)


if __name__ == '__main__':
    unittest.main()

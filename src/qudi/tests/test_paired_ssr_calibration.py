"""Joint bright/dark SSR classification and real QUA builds without hardware."""
import ast
from collections import OrderedDict
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
from qm import qua
import test_snv_calibration_integration as integration
from qudi.hardware.OPX import program_container as pc
from qudi.logic.Analysis import Trace, TraceRep
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.logic import efficient_trace_store


SCRIPT = integration.ROOT / 'UserScripts/Qinu/ssr_calibration.py'
SEQUENCE = [['init', '<', 1, 1, 0, 1], ['result', 'paired', 2, 2, 0, 2],
            ['init', '>', 5, 1, 0, 1]]


def load_script(namespace):
    tree = ast.parse(SCRIPT.read_text(encoding='utf-8'))
    names = {'SSR_READOUT_TIMES_NS', 'PREPARED_STATES', 'FIRST_PROBE_STATE', 'SWEEPS',
             'REPETITIONS_PER_POINT', 'INTER_PROBE_WAIT_NS', 'COOLDOWN_NS', 'READOUT_EXCLUSION_COUNTS'}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
             or isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names
                                                    for t in node.targets)]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SCRIPT), 'exec'), namespace)
    return namespace


def classified_trace(shots, sequence=None):
    seq = sequence or SEQUENCE
    raw = np.asarray(shots).ravel()
    rep = TraceRep(trace=raw, analyze_sequence=seq)
    # Exercise the exact gate-to-memory grouping used by GatedCounter.
    grouped = rep.df.groupby(['run', 'sm', 'step', 'memory']).agg({'n': np.sum}).reset_index().n.to_numpy()
    return Trace(trace=grouped, analyze_sequence=seq, analyze_type='average')


class PairedSSRTests(unittest.TestCase):
    def test_joint_outcomes_reject_same_brightness_and_failed_checks(self):
        shots = [[0, 5, 0, 10], [0, 0, 5, 10], [0, 5, 5, 10], [0, 0, 0, 10],
                 [2, 5, 0, 10], [0, 5, 0, 0], [0, 2, 0, 10]]
        trace = classified_trace(shots)
        complete = trace.df_complete()
        pairs = complete.loc[complete.st == 'result']
        self.assertEqual(pairs.digital.tolist(), [0, 1, -1, -1, 0, 0, -1])
        self.assertEqual(pairs.vm.tolist(), [True, True, False, False, False, False, False])
        results = trace.analyze().df
        np.testing.assert_allclose(results.result, [0.5, 0.5])
        np.testing.assert_array_equal(results.events, [2, 2])

    def test_guard_band_and_threshold_boundary(self):
        seq = [step.copy() for step in SEQUENCE]
        seq[1][4] = 1
        trace = classified_trace([[0, 4, 1, 10], [0, 1, 4, 10], [0, 3, 1, 10],
                                  [0, 4, 2, 10]], seq)
        pairs = trace.df_complete().query("st == 'result'")
        self.assertEqual(pairs.reliable.tolist(), [True, True, False, False])
        # With no guard band, threshold itself is dark; bright is strictly > threshold.
        results = classified_trace([[0, 3, 2, 10]]).analyze().df
        np.testing.assert_allclose(results.result, [1, 0])

    def test_nuclearops_events_count_pairs_once_and_keep_undefined_probabilities(self):
        for shots, expected_events in (([[0, 5, 0, 10], [0, 0, 5, 10]], 2),
                                      ([[0, 5, 5, 10], [0, 0, 0, 10]], 0)):
            with self.subTest(events=expected_events):
                trace = classified_trace(shots)
                data = SimpleNamespace(set_observations=Mock())
                owner = SimpleNamespace(ana_trace=trace, analyze_type='average', raw_clicks_processing=False)
                NuclearOPs.analyze(owner, data=data)
                observations = data.set_observations.call_args_list
                populations = observations[0].args[0]
                event_counts = observations[1].args[0]
                self.assertEqual(event_counts.events.iloc[0], expected_events)
                if expected_events:
                    np.testing.assert_allclose(populations[['result_0', 'result_1']], [[0.5, 0.5]])
                else:
                    self.assertTrue(populations[['result_0', 'result_1']].isna().all().all())

    def test_saved_counts_and_analysis_roundtrip(self):
        trace = classified_trace([[0, 5, 0, 10], [0, 0, 5, 10]])
        with tempfile.TemporaryDirectory() as directory:
            reference = efficient_trace_store.write_trace(directory, trace.trace,
                {key: getattr(trace, key) for key in efficient_trace_store.ANALYSIS_FIELDS})
            counts, settings = efficient_trace_store.load_trace(directory, reference, mmap_mode=None)
            restored = Trace(trace=counts, **settings)
            np.testing.assert_allclose(restored.analyze().df.result, [0.5, 0.5])
            # Thresholds can be changed later; this one makes both probes dark.
            settings['analyze_sequence'][1][2] = 9
            rejected = Trace(trace=counts, **settings).analyze().df
            self.assertTrue(rejected.result.isna().all())

    def test_settings_duration_sweep_and_four_gate_counter_size(self):
        trace = Trace()
        nuclear = SimpleNamespace(setup_parameters=SimpleNamespace(
            ssr=SimpleNamespace(init_threshold=1, threshold=2),
            csr=SimpleNamespace(csr_threshold=5)), ana_trace=trace,
            queue=SimpleNamespace(gated_counter=SimpleNamespace(set_n_values=Mock())))
        def settings(**kwargs):
            trace.analyze_sequence = kwargs['analyze_sequence']
        ns = load_script(dict(np=np, OrderedDict=OrderedDict, nuclear=nuclear, meas_code='',
                              sch=SimpleNamespace(settings=settings)))
        ns['settings']()
        durations, mode = nuclear.parameters['ssr_readout_time']
        self.assertEqual(mode, 'slow')
        self.assertEqual((durations[0], durations[-1]), (1000, 500000))
        self.assertTrue(np.all(durations % 4 == 0))
        self.assertEqual(trace.number_of_results, 2)
        self.assertEqual(nuclear.queue.gated_counter.set_n_values.call_args.kwargs['n_values'], 20000)
        self.assertTrue(nuclear.save_trace_efficient)

    def test_real_qua_probes_both_lasers_with_the_same_swept_duration(self):
        ns = load_script(dict(np=np, qua=qua, pc=pc, sna=integration.sna))
        with tempfile.TemporaryDirectory() as directory:
            store = integration.SetupParameterStore(Path(directory, 'settings.json'))
            for initial in ('e1', 'e2'):
                for first in ('e1', 'e2'):
                    for duration in (1000, 500000):
                        with self.subTest(initial=initial, first=first, duration=duration):
                            ou = integration.NuclearOpsOPXUtils(
                                name='paired_ssr_test', config={}, qudi_main_weakref=lambda: None)
                            ou.set_setup_parameters(store.snapshot())
                            frame = pd.DataFrame(dict(init_state=[initial], first_probe_state=[first],
                                ssr_readout_time=[duration], inter_probe_wait=[1000], cooldown_time=[50000]))
                            ou.create_fast_sweep_qua_arrays(frame)
                            owner = SimpleNamespace(queue=SimpleNamespace(nuclear_ops_opx_utils=ou,
                                awg=SimpleNamespace(qm=None, qmm=None, _configuration=None)))
                            with patch.object(ou, 'set_laser_power'), \
                                 patch.object(integration.sna, 'ssr', wraps=integration.sna.ssr) as ssr, \
                                 patch.object(ou, 'gate_trigger', wraps=ou.gate_trigger) as gates, \
                                 patch.object(ou, 'memory_trigger', wraps=ou.memory_trigger) as memories:
                                sequence = ns['ret_ret_mcas']()(owner, frame)
                            self.assertIsNotNone(sequence.program)
                            self.assertEqual((gates.call_count, memories.call_count), (4, 4))
                            calls = ssr.call_args_list
                            self.assertEqual(len(calls), 3)
                            self.assertEqual(calls[0].kwargs['state'], 'e2' if initial == 'e1' else 'e1')
                            self.assertEqual([c.kwargs['state'] for c in calls[1:]],
                                             [first, 'e2' if first == 'e1' else 'e1'])
                            self.assertTrue(all(c.kwargs['duration'] == 'ssr_readout_time' for c in calls[1:]))


if __name__ == '__main__':
    unittest.main()

"""Exercise the timer queue handoff without importing lab hardware or Qt."""

import ast
import collections
from collections import OrderedDict
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Event
from types import SimpleNamespace
from typing import Any, Dict, List
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]


def load_functions(path, names, namespace, class_name=None):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    if class_name is not None:
        tree = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == class_name)
    functions = [node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    if "MEASUREMENT_STORAGE" in names:
        functions = [node for node in tree.body if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "MEASUREMENT_STORAGE"
                             for target in node.targets)] + functions
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), "exec"), namespace)


class QinuQueueDispatchTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / "logic/queue/queue_logic.py"
        namespace = dict(Empty=Empty, sys=sys, collections=collections,
                         Any=Any, Dict=Dict, List=List)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rows = [node for node in tree.body if isinstance(node, ast.ClassDef)
                and node.name in ("ScriptQueueStep", "ScriptQueueList")]
        exec(compile(ast.Module(body=rows, type_ignores=[]), str(path), "exec"), namespace)
        methods = {
            "mainloop_handler", "start_next_measurement", "_start_user_script",
            "finish_measurement", "_set_stop_request", "_clear_pending_queue", "on_deactivate",
        }
        load_functions(path, methods, namespace, class_name="queue_logic")
        scheduler = type("Scheduler", (), {name: namespace[name] for name in methods})
        self.abort = Event()
        self.queue = scheduler()
        self.queue._stop_event = self.abort
        self.queue._shutting_down = False
        self.queue._tick_in_progress = False
        self.queue._report_calibration_queue_status = Mock()
        self.queue.acquisition_progress = Mock()
        self.queue.log = Mock()
        self.queue.script_history = []
        self.queue.script_queue_changed = Mock()
        self.queue.q = Queue()
        self.step = namespace["ScriptQueueStep"]
        self.queue._script_queue = namespace["ScriptQueueList"](self.step, self.queue)
        self.queue.script_queue = self.queue._script_queue
        self.queue.cun = None
        self.task = self.enqueue("__script__rabi", option=3)

    def enqueue(self, name, **options):
        task = {"module_name": name, "pd": options}
        self.queue.q.put(task)
        self.queue.script_queue.append(self.step(name, options))
        return task

    def use_script(self, module):
        self.queue.reload_user_script = Mock(return_value=module)

    def test_queue_prepares_then_starts_once(self):
        calls = Mock()
        module = SimpleNamespace(prepare_measurement=calls.prepare,
                                 MEASUREMENT_STORAGE=SimpleNamespace(apply=calls.storage),
                                 nuclear=SimpleNamespace(run=calls.run),
                                 run_fun=calls.legacy)
        self.use_script(module)
        next_task = {"module_name": "__script__next", "pd": {}}
        self.queue.q.put(next_task)

        self.assertTrue(self.queue.start_next_measurement())
        self.assertFalse(self.queue.start_next_measurement())
        self.assertEqual(self.queue.current_script["module_name"], "__script__rabi")
        self.assertIs(self.queue.q.get_nowait(), next_task)
        calls.prepare.assert_called_once_with(queue=self.queue, option=3)
        calls.run.assert_called_once_with(self.abort)
        calls.storage.assert_called_once_with(module.nuclear)
        self.assertEqual([call[0] for call in calls.mock_calls], ["prepare", "storage", "run"])

    def test_preparation_failure_does_not_start_or_use_legacy_entry_point(self):
        module = SimpleNamespace(prepare_measurement=Mock(side_effect=ValueError("invalid setup")),
                                 nuclear=SimpleNamespace(run=Mock()), run_fun=Mock())
        self.use_script(module)

        with self.assertRaisesRegex(ValueError, "invalid setup"):
            self.queue.start_next_measurement()
        module.nuclear.run.assert_not_called()
        module.run_fun.assert_not_called()

    def test_legacy_entry_point_receives_original_arguments(self):
        module = SimpleNamespace(run_fun=Mock())
        self.use_script(module)

        self.assertTrue(self.queue.start_next_measurement())
        module.run_fun.assert_called_once_with(self.abort, queue=self.queue, option=3)

    def test_pending_stop_does_not_dequeue_or_clear_abort(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        self.abort.set()

        self.assertFalse(self.queue.start_next_measurement())
        self.assertTrue(self.abort.is_set())
        self.assertEqual(self.queue.q.qsize(), 1)
        self.queue.reload_user_script.assert_not_called()

    def test_stop_during_preparation_prevents_start(self):
        module = SimpleNamespace(prepare_measurement=lambda **options: self.abort.set(),
                                 nuclear=SimpleNamespace(run=Mock()))
        self.use_script(module)

        self.queue.mainloop_handler()
        module.nuclear.run.assert_not_called()
        self.queue.mainloop_handler()
        self.queue.mainloop_handler()

        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertFalse(self.abort.is_set())

    def test_idle_worker_retains_job_until_completion_and_then_finalizes_once(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        worker = Mock()
        worker.is_alive.side_effect = [True, False]
        self.queue.cun = SimpleNamespace(thread=worker, state="idle")
        next_task = self.enqueue("__script__next")

        self.queue.mainloop_handler()
        self.queue.mainloop_handler()
        self.assertIs(self.queue.current_script, self.task)
        self.assertEqual(self.queue.script_history, [])
        self.assertEqual(self.queue.q.unfinished_tasks, 2)

        self.queue.mainloop_handler()
        self.assertIs(self.queue.current_script, next_task)
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 1)

        self.queue.cun = None
        self.queue.mainloop_handler()
        self.queue.finish_measurement()
        self.assertEqual(self.queue.script_history, [self.task, next_task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)

    def test_stop_drains_waiting_jobs_but_keeps_active_worker(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        worker = Mock()
        worker.is_alive.side_effect = [True, False]
        self.queue.cun = SimpleNamespace(thread=worker, state="idle")
        self.enqueue("__script__pending")
        self.queue.mainloop_handler()
        self.queue._set_stop_request()

        self.queue.mainloop_handler()
        self.assertIs(self.queue.current_script, self.task)
        self.assertTrue(self.abort.is_set())
        self.assertEqual(self.queue.q.unfinished_tasks, 1)

        self.queue.mainloop_handler()
        self.queue.mainloop_handler()
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertEqual(len(self.queue.script_queue), 0)
        self.assertFalse(self.abort.is_set())

    def test_exited_worker_is_finalized_even_if_its_state_was_not_reset(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        worker = SimpleNamespace(is_alive=lambda: False)
        self.queue.cun = SimpleNamespace(thread=worker, state="sequence_testing")

        self.queue.mainloop_handler()
        self.queue.mainloop_handler()

        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)

    def test_worker_stop_between_tick_check_and_completion_discards_waiting_jobs(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        self.enqueue("__script__pending")
        self.queue.mainloop_handler()

        def worker_ended():
            self.abort.set()
            return False

        self.queue.cun = SimpleNamespace(thread=SimpleNamespace(is_alive=worker_ended), state="idle")
        self.queue.mainloop_handler()

        self.queue.reload_user_script.assert_called_once()
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertFalse(self.abort.is_set())

    def test_preparation_failure_finalizes_even_if_active_row_is_missing(self):
        module = SimpleNamespace(prepare_measurement=Mock(side_effect=ValueError("invalid setup")),
                                 nuclear=SimpleNamespace(run=Mock()))
        self.use_script(module)
        self.queue.script_queue.pop()
        sys.modules[self.task["module_name"]] = module
        self.addCleanup(sys.modules.pop, self.task["module_name"], None)

        self.queue.mainloop_handler()
        self.queue.finish_measurement()

        module.nuclear.run.assert_not_called()
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertNotIn(self.task["module_name"], sys.modules)
        self.queue.acquisition_progress.emit.assert_any_call(
            dict(phase="failed", message="invalid setup")
        )

    def test_shutdown_finalizes_queue_bookkeeping_and_leaves_abort_set(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        self.queue.gated_counter = Mock()
        self.queue.timer = Mock()
        self.enqueue("__script__pending")
        self.queue.mainloop_handler()

        self.queue.on_deactivate()
        self.queue.on_deactivate()
        self.queue.mainloop_handler()

        self.queue.timer.stop.assert_called_once()
        self.queue.reload_user_script.assert_called_once()
        self.assertTrue(self.abort.is_set())
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertEqual(len(self.queue.script_queue), 0)

    def test_all_qinu_scripts_prepare_and_start_through_the_queue(self):
        from qudi.logic.recording_storage import MeasurementStorage

        scripts = sorted((ROOT / "UserScripts/Qinu").glob("*.py"))
        for path in scripts:
            with self.subTest(script=path.name):
                settings = Mock()
                nuclear = Mock()
                snapshot = {"measurement": {}, "ple_refocus": {}, "confocal_refocus": {},
                            "optical_pi_pulse": {}}
                nuclear.setup_parameters.to_dict.return_value = snapshot
                nuclear.capture_setup_parameters.return_value.to_dict.return_value = snapshot
                namespace = {
                    "nuclear": nuclear, "settings": settings, "SetupSnapshot": Mock(),
                    "PULSE_SPACINGS_NS": [56], "SAVE_PROGRESS_TRACE": False,
                    "SAVE_RAW_CLICKS": False, "start_smiq_cw": Mock(),
                    "MeasurementStorage": MeasurementStorage,
                }
                load_functions(path, {"prepare_measurement", "run_fun", "MEASUREMENT_STORAGE"}, namespace)
                self.assertNotIn("run_fun", namespace)
                options = {"MW_freq_array": [1.0], "sweeps": 3}
                self.queue.current_script = {"pd": options}
                self.queue.gated_counter = SimpleNamespace()
                self.use_script(SimpleNamespace(nuclear=nuclear,
                                                prepare_measurement=namespace["prepare_measurement"],
                                                MEASUREMENT_STORAGE=namespace["MEASUREMENT_STORAGE"]))

                self.queue._start_user_script(self.abort)

                nuclear.run.assert_called_once_with(self.abort)
                if path.name.startswith("SnV_"):
                    nuclear.configure.assert_called_once_with(self.queue, **options)
                    self.assertEqual(nuclear.method_calls[0][0], "configure")
                else:
                    self.assertIs(nuclear.queue, self.queue)
                    nuclear.capture_setup_parameters.assert_called_once_with()
                    if path.name == "Ramsey_new.py":
                        settings.assert_called_once_with(MW_freq_array=options["MW_freq_array"])
                    else:
                        settings.assert_called_once_with()
                    if path.name == "ODMR_SnV_SMIQ.py":
                        namespace["start_smiq_cw"].assert_called_once_with()

    def test_rabi_hook_configures_scan_without_starting_hardware_worker(self):
        setup = SimpleNamespace(
            ssr=SimpleNamespace(init_threshold=1, threshold=2),
            csr=SimpleNamespace(csr_threshold=3),
            electron=SimpleNamespace(IQ_freq=2_800_000_000),
        )
        nuclear = SimpleNamespace(setup_parameters=setup, capture_setup_parameters=Mock(),
                                  run=Mock())
        helper = Mock()
        namespace = {"nuclear": nuclear, "sch": helper, "meas_code": "source",
                     "OrderedDict": OrderedDict, "u": SimpleNamespace(MHz=1_000_000)}
        load_functions(ROOT / "UserScripts/Qinu/Rabi_SnV.py",
                       {"prepare_measurement", "settings", "ret_ret_mcas"}, namespace)
        self.queue.gated_counter = SimpleNamespace(set_n_values=Mock())
        namespace["prepare_measurement"](queue=self.queue, option=3)

        nuclear.run.assert_not_called()
        nuclear.capture_setup_parameters.assert_called_once_with()
        self.assertIs(nuclear.queue, self.queue)
        self.assertEqual(self.queue.gated_counter.readout_duration, 1_000_000)
        self.assertEqual(nuclear.parameters["MW_freq"][1], "slow")
        self.assertEqual(list(nuclear.parameters["MW_pulse_len"]), list(range(16, 1000, 8)))
        self.queue.gated_counter.set_n_values.assert_called_once_with(
            mcas=None, sm=1, n_values=len(range(16, 1000, 8)) * 200 * 3
        )
        self.assertEqual(helper.settings.call_args.kwargs["meas_code"], "source")

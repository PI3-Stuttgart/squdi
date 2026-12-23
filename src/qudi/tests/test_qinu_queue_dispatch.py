"""Exercise the timer queue handoff without importing lab hardware or Qt."""

import ast
import collections
from collections import OrderedDict
import os
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Event, RLock, Thread, current_thread
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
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


class QinuQtQueueTests(unittest.TestCase):
    def qt_app(self):
        try:
            from PySide2 import QtCore
        except ImportError:
            self.skipTest("PySide2 is required for the Qt signal regression")
        app = QtCore.QCoreApplication.instance()
        if app is None:
            app = QtCore.QCoreApplication([])
            self.addCleanup(app.shutdown)
        return app, QtCore

    def test_operator_stop_sets_abort_while_logic_thread_is_busy(self):
        app, QtCore = self.qt_app()
        methods = {}
        load_functions(ROOT / "logic/queue/queue_logic.py",
                       {"set_stop_request", "_set_stop_request"}, methods, class_name="queue_logic")

        class Logic(QtCore.QObject):
            acquisition_progress = QtCore.Signal(object)
            set_stop_request = methods["set_stop_request"]
            _set_stop_request = methods["_set_stop_request"]

            def __init__(self):
                super().__init__()
                self._stop_event = Event()
                self.busy = Event()

            @QtCore.Slot()
            def wait_for_stop(self):
                self.busy.set()
                self._stop_event.wait(3)

        class Button(QtCore.QObject):
            clicked = QtCore.Signal(bool)

        for filename, expected_connections in (("Queue.py", 1), ("snv_calibration.py", 4)):
            path = ROOT / "gui/queue" / filename
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            connections = [
                node for node in ast.walk(tree)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect" and node.args
                and isinstance(node.args[0], ast.Attribute)
                and node.args[0].attr == "set_stop_request"
            ]
            self.assertEqual(len(connections), expected_connections)
            for connection in connections:
                with self.subTest(filename=filename, line=connection.lineno):
                    logic = Logic()
                    thread = QtCore.QThread()
                    logic.moveToThread(thread)
                    thread.started.connect(logic.wait_for_stop)
                    button = Button()
                    gui = SimpleNamespace(_mw=SimpleNamespace(set_stop_request_button=button),
                                          _queue_logic=logic)
                    eval(compile(ast.Expression(connection), str(path), "eval"),
                         dict(QtCore=QtCore, self=gui, stop=button, queue=logic))
                    thread.start()
                    try:
                        self.assertTrue(logic.busy.wait(2))
                        button.clicked.emit(False)
                        self.assertTrue(logic._stop_event.is_set())
                    finally:
                        logic._stop_event.set()
                        thread.quit()
                        self.assertTrue(thread.wait(4000))
        app.processEvents()

    def test_queue_table_updates_keep_order_across_threads(self):
        app, QtCore = self.qt_app()

        class Logic(QtCore.QObject):
            update_queue_list = QtCore.Signal(object)

        class Gui(QtCore.QObject):
            def __init__(self):
                super().__init__()
                self._queue_logic = Logic()
                self.snapshots = []

            @QtCore.Slot(object)
            def update_script_queue_table_data(self, snapshot):
                self.snapshots.append(snapshot)

        path = ROOT / "gui/queue/Queue.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        connection = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                          and ast.unparse(node.func) == "self._queue_logic.update_queue_list.connect")
        gui = Gui()
        eval(compile(ast.Expression(connection), str(path), "eval"), dict(QtCore=QtCore, self=gui))
        worker = Thread(target=gui._queue_logic.update_queue_list.emit, args=(["A"],), daemon=True)
        worker.start()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        gui._queue_logic.update_queue_list.emit(["A", "B"])
        app.processEvents()
        self.assertEqual(gui.snapshots, [["A"], ["A", "B"]])


class QinuQueueDispatchTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / "logic/queue/queue_logic.py"
        namespace = dict(Empty=Empty, os=os, sys=sys, collections=collections,
                         Any=Any, Dict=Dict, List=List, Optional=Optional, Queue=Queue,
                         current_thread=current_thread,
                         multiprocess=SimpleNamespace(Event=Event))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rows = [node for node in tree.body if isinstance(node, ast.ClassDef)
                and node.name in ("ScriptQueueStep", "ScriptQueueList")]
        exec(compile(ast.Module(body=rows, type_ignores=[]), str(path), "exec"), namespace)
        methods = {
            "mainloop_handler", "start_next_measurement", "_start_user_script",
            "finish_measurement", "_set_stop_request", "_clear_pending_queue", "on_deactivate",
            "init_run", "add_to_queue", "remove_next_script",
        }
        load_functions(path, methods, namespace, class_name="queue_logic")
        scheduler = type("Scheduler", (), {name: namespace[name] for name in methods})
        self.abort = Event()
        self.queue = scheduler()
        self.queue._stop_event = self.abort
        self.queue._retiring_worker = None
        self.queue._queue_lock = RLock()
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

    def make_nuclear_worker(self, thread_factory=Thread):
        names = {"run", "run_measurement", "run_debug_sequence", "report_data_progress"}
        namespace = dict(Any=Any, OrderedDict=OrderedDict, pd=SimpleNamespace(DataFrame=Mock()),
                         threading=SimpleNamespace(Thread=thread_factory))
        load_functions(ROOT / "logic/NuclearOPs.py", names, namespace, class_name="NuclearOPs")
        nuclear = type("NuclearWorker", (), {name: namespace[name] for name in names})()
        nuclear.queue = self.queue
        nuclear.apply_measurement_settings = Mock()
        nuclear.capture_ssr_fidelity_calibration = Mock()
        nuclear.laser_frequency_offset_enabled = False
        nuclear.setup_parameters = object()
        nuclear.init_run = Mock()
        nuclear.ensure_smiq_cw = Mock()
        nuclear.parameters = {"sweeps": [0]}
        nuclear.start_histogram_recording = Mock()
        nuclear.stop_histogram_recording = Mock()
        nuclear.stop_laser_lock = Mock()
        self.queue.awg = SimpleNamespace(qm=object(), mcas_dict={}, stop_awgs=Mock())
        self.queue.confocal = SimpleNamespace(scanner_position=dict(x=0, y=0, z=0))
        self.queue.gated_counter = Mock()
        self.queue.nuclear_ops_opx_utils = Mock()
        return nuclear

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
                                 MEASUREMENT_STORAGE=SimpleNamespace(apply=Mock()),
                                 nuclear=SimpleNamespace(run=Mock()))
        self.use_script(module)

        self.queue.mainloop_handler()
        module.nuclear.run.assert_not_called()
        module.MEASUREMENT_STORAGE.apply.assert_not_called()
        self.queue.mainloop_handler()
        self.queue.mainloop_handler()

        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertFalse(self.abort.is_set())

    def test_stop_during_storage_setup_prevents_start_and_finalizes_once(self):
        module = SimpleNamespace(prepare_measurement=Mock(),
                                 MEASUREMENT_STORAGE=SimpleNamespace(apply=lambda _: self.abort.set()),
                                 nuclear=SimpleNamespace(run=Mock()))
        self.use_script(module)
        self.enqueue("__script__pending")

        self.queue.mainloop_handler()
        self.queue.mainloop_handler()
        self.queue.mainloop_handler()

        module.nuclear.run.assert_not_called()
        self.queue.reload_user_script.assert_called_once()
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertFalse(self.abort.is_set())

    def test_stop_during_digital_delay_setup_prevents_worker_creation(self):
        thread_factory = Mock()
        nuclear = self.make_nuclear_worker(thread_factory)
        self.queue.nuclear_ops_opx_utils.apply_digital_delays.side_effect = lambda _: self.abort.set()
        self.use_script(SimpleNamespace(prepare_measurement=Mock(), nuclear=nuclear))
        self.enqueue("__script__pending")

        self.queue.mainloop_handler()
        self.queue.mainloop_handler()

        self.queue.nuclear_ops_opx_utils.apply_digital_delays.assert_called_once_with(self.queue.awg.qm)
        thread_factory.assert_not_called()
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)

    def test_stop_at_worker_entry_skips_initialization_in_both_modes(self):
        nuclear = self.make_nuclear_worker()
        self.abort.set()

        nuclear.run_measurement(self.abort)
        nuclear.run_debug_sequence(self.abort)

        nuclear.init_run.assert_not_called()
        nuclear.ensure_smiq_cw.assert_not_called()
        nuclear.start_histogram_recording.assert_not_called()

    def test_stop_during_worker_initialization_skips_hardware_setup(self):
        nuclear = self.make_nuclear_worker()
        nuclear.init_run.side_effect = self.abort.set

        nuclear.run_measurement(self.abort)

        nuclear.ensure_smiq_cw.assert_not_called()
        nuclear.start_histogram_recording.assert_not_called()
        nuclear.stop_laser_lock.assert_not_called()
        self.assertEqual(nuclear.state, "idle")
        self.queue.acquisition_progress.emit.assert_called_once_with(dict(phase="stopped"))

    def test_stop_during_counter_setup_releases_the_startup_counter(self):
        nuclear = self.make_nuclear_worker()
        nuclear.iterator = Mock()
        self.queue.gated_counter.set_counter.side_effect = self.abort.set

        nuclear.run_measurement(self.abort)

        self.queue.gated_counter.stop_timetaggers.assert_called_once()
        nuclear.stop_histogram_recording.assert_called_once()
        nuclear.iterator.assert_not_called()
        self.assertEqual(nuclear.state, "idle")

    def test_debug_initialization_failure_reports_failure_and_sets_stop(self):
        nuclear = self.make_nuclear_worker()
        nuclear.init_run.side_effect = ValueError("debug startup failed")

        with self.assertRaisesRegex(ValueError, "debug startup failed"):
            nuclear.run_debug_sequence(self.abort)

        self.assertTrue(self.abort.is_set())
        self.assertEqual(nuclear.state, "idle")
        self.queue.awg.stop_awgs.assert_not_called()
        self.queue.acquisition_progress.emit.assert_called_once_with(
            dict(phase="failed", message="debug startup failed")
        )

    def test_early_worker_exception_reports_failure_and_drops_pending_jobs(self):
        for failing_hook in ("init_run", "ensure_smiq_cw"):
            with self.subTest(failing_hook=failing_hook):
                nuclear = self.make_nuclear_worker()
                getattr(nuclear, failing_hook).side_effect = ValueError("startup failed")
                with self.assertRaisesRegex(ValueError, "startup failed"):
                    nuclear.run_measurement(self.abort)
                self.assertTrue(self.abort.is_set())
                self.assertEqual(nuclear.state, "idle")
                nuclear.start_histogram_recording.assert_not_called()
                nuclear.stop_histogram_recording.assert_not_called()
                nuclear.stop_laser_lock.assert_not_called()
                self.queue.acquisition_progress.emit.assert_any_call(
                    dict(phase="failed", message="startup failed")
                )
                self.abort.clear()
                self.queue.acquisition_progress.reset_mock()

        # Simulate the worker thread boundary and observe the scheduler's next tick.
        nuclear = self.make_nuclear_worker()
        nuclear.init_run.side_effect = OSError("worker initialization failed")
        errors = []

        def run_worker(event):
            def work():
                try:
                    nuclear.run_measurement(event)
                except OSError as exc:
                    errors.append(str(exc))

            nuclear.thread = Thread(target=work, daemon=True)
            nuclear.thread.start()
            nuclear.thread.join(timeout=2)
            self.assertFalse(nuclear.thread.is_alive())

        nuclear.run = run_worker
        self.queue.cun = nuclear
        self.use_script(SimpleNamespace(prepare_measurement=Mock(), nuclear=nuclear))
        self.enqueue("__script__pending")

        self.queue.mainloop_handler()
        self.assertEqual(errors, ["worker initialization failed"])
        self.assertTrue(self.abort.is_set())
        self.queue.mainloop_handler()

        self.queue.acquisition_progress.emit.assert_any_call(
            dict(phase="failed", message="worker initialization failed")
        )
        self.queue.reload_user_script.assert_called_once()
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)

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

    def test_reactivation_waits_for_worker_from_previous_activation(self):
        self.queue.gated_counter = Mock()
        self.queue.timer = Mock()
        release_worker = Event()
        worker = Thread(target=release_worker.wait, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(release_worker.set)
        self.queue.cun = SimpleNamespace(thread=worker, state="idle")
        self.use_script(SimpleNamespace(run_fun=Mock()))
        self.queue.mainloop_handler()
        self.queue.on_deactivate()

        self.queue._shutting_down = False
        self.queue.init_run()
        self.queue.script_queue = self.queue._script_queue
        next_task = self.enqueue("__script__after_reactivation")
        next_run = Mock()
        self.use_script(SimpleNamespace(run_fun=next_run))
        self.queue.mainloop_handler()

        self.assertTrue(worker.is_alive())
        self.assertTrue(self.abort.is_set())
        self.assertFalse(self.queue._stop_event.is_set())
        self.assertEqual(self.queue.q.qsize(), 1)
        next_run.assert_not_called()

        release_worker.set()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.queue.mainloop_handler()

        next_run.assert_called_once_with(self.queue._stop_event, queue=self.queue)
        self.assertIs(self.queue.current_script, next_task)
        self.assertEqual(self.queue.script_history, [self.task])
        self.assertIsNone(self.queue._retiring_worker)

    def test_remove_next_keeps_visible_and_executable_queue_in_sync(self):
        kept = self.enqueue("__script__kept", option=4)
        run = Mock()
        self.use_script(SimpleNamespace(run_fun=run))

        self.queue.remove_next_script()

        self.assertEqual([step.name for step in self.queue.script_queue], [kept["module_name"]])
        self.assertEqual(self.queue.q.unfinished_tasks, 1)
        self.queue.mainloop_handler()
        self.assertIs(self.queue.current_script, kept)
        run.assert_called_once_with(self.abort, queue=self.queue, option=4)

    def test_follow_up_loading_during_deactivation_cannot_enter_new_queue(self):
        self.queue.gated_counter = Mock()
        self.queue.timer = Mock()
        loading = Event()
        resume_loading = Event()
        errors = []

        def init_task(name, folder):
            loading.set()
            resume_loading.wait(3)
            return "__script__" + name

        def enqueue_follow_up():
            try:
                self.queue.add_to_queue("fine_stage", {}, "unused", raise_on_error=True)
            except RuntimeError as exc:
                errors.append(str(exc))

        self.queue.init_task = Mock(side_effect=init_task)
        self.queue.user_script_path = lambda name, folder: __file__
        self.use_script(SimpleNamespace(run_fun=Mock()))
        self.queue.mainloop_handler()
        worker = Thread(target=enqueue_follow_up, daemon=True)
        self.queue.cun = SimpleNamespace(thread=worker, state="idle")
        worker.start()
        try:
            self.assertTrue(loading.wait(2))
            self.queue.on_deactivate()
            self.queue._shutting_down = False
            self.queue.init_run()
            self.queue.script_queue = self.queue._script_queue
        finally:
            resume_loading.set()
            worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ["The queue stopped while loading the script."])
        self.assertEqual(self.queue.q.unfinished_tasks, 0)
        self.assertEqual(list(self.queue.script_queue), [])
        self.assertTrue(self.queue.add_to_queue("new_job", {}, "unused"))
        self.queue.mainloop_handler()
        self.assertEqual(self.queue.current_script["script_name"], "new_job")

    def test_remove_next_skips_the_active_row_and_handles_empty_queue(self):
        self.use_script(SimpleNamespace(run_fun=Mock()))
        self.queue.mainloop_handler()
        self.enqueue("__script__remove")
        kept = self.enqueue("__script__kept")

        self.queue.remove_next_script()
        self.assertIs(self.queue.current_script, self.task)
        self.assertEqual([step.name for step in self.queue.script_queue],
                         [self.task["module_name"], kept["module_name"]])
        self.assertEqual(self.queue.q.unfinished_tasks, 2)
        self.queue.remove_next_script()
        self.queue.remove_next_script()
        self.assertEqual([step.name for step in self.queue.script_queue], [self.task["module_name"]])
        self.assertEqual(self.queue.q.unfinished_tasks, 1)

    def test_concurrent_enqueues_publish_matching_rows_and_tasks(self):
        self.queue.remove_next_script()
        self.queue.init_task = lambda name, folder: "__script__" + name
        self.queue.user_script_path = lambda name, folder: __file__
        first_update = Event()
        resume_first = Event()
        second_started = Event()
        snapshots = []

        def capture_update():
            snapshots.append(([step.name for step in self.queue.script_queue],
                              [task["script_name"] for task in self.queue.q.queue]))
            if len(snapshots) == 1:
                first_update.set()
                resume_first.wait(3)

        def enqueue_second():
            second_started.set()
            self.queue.add_to_queue("B", {}, folder="unused", raise_on_error=True)

        self.queue.script_queue_changed = capture_update
        first = Thread(target=self.queue.add_to_queue, args=("A", {}, "unused", True), daemon=True)
        second = Thread(target=enqueue_second, daemon=True)
        first.start()
        try:
            self.assertTrue(first_update.wait(2))
            second.start()
            self.assertTrue(second_started.wait(2))
        finally:
            resume_first.set()
            first.join(timeout=2)
            if second_started.is_set():
                second.join(timeout=2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(snapshots, [(["A"], ["A"]), (["A", "B"], ["A", "B"])])
        self.queue.remove_next_script()
        self.assertEqual(snapshots[-1], (["B"], ["B"]))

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

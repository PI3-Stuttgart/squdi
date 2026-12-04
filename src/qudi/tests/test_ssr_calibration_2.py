"""Hardware-free checks of the current SSR calibration userscript and helpers."""
import ast
from collections import OrderedDict
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from qm import qua
from qualang_tools.loops import from_array

# Reuse the existing offscreen environment and real Qudi/helper imports.
import test_snv_calibration_integration as integration


SCRIPT = integration.ROOT / "UserScripts/Qinu/SSR_calibration_2.py"


def load_functions(namespace):
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), *functions], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SCRIPT), "exec"), namespace)
    return namespace


class SSRCalibrationTests(unittest.TestCase):
    def test_readout_count_and_slow_state_settings(self):
        counter = SimpleNamespace(set_n_values=Mock())
        nuclear = SimpleNamespace(
            setup_parameters=SimpleNamespace(ssr=SimpleNamespace(init_threshold=1, threshold=1),
                                             csr=SimpleNamespace(csr_threshold=10)),
            queue=SimpleNamespace(gated_counter=counter))
        ns = load_functions(dict(OrderedDict=OrderedDict, nuclear=nuclear, meas_code="",
                                 sch=SimpleNamespace(settings=Mock())))
        ns["settings"]()
        self.assertEqual(counter.set_n_values.call_args.kwargs["n_values"], 15000)
        self.assertEqual(nuclear.parameters["Init_state"], (["e1"], "slow"))
        self.assertEqual(nuclear.parameters["SSR_state"], (["e1"], "slow"))
        self.assertEqual(nuclear.parameters["B_amp"], [132, 134, 136])

    def test_real_qua_program_for_both_states_and_repump_lasers(self):
        from qudi.hardware.OPX import program_container as pc
        with tempfile.TemporaryDirectory() as directory:
            store = integration.SetupParameterStore(Path(directory) / "setup.json")
            for repump in ("Laser_520", "Laser_450"):
                snapshot = store.update({"crc": {"repump_laser": repump}})
                for initial in ("e1", "e2"):
                    for readout in ("e1", "e2"):
                        with self.subTest(repump=repump, initial=initial, readout=readout):
                            ou = integration.NuclearOpsOPXUtils(
                                name="ssr_test", config={}, qudi_main_weakref=lambda: None)
                            ou.set_setup_parameters(snapshot)
                            frame = pd.DataFrame(dict(Init_state=[initial], SSR_state=[readout]))
                            ou.create_fast_sweep_qua_arrays(frame)
                            owner = SimpleNamespace(queue=SimpleNamespace(
                                nuclear_ops_opx_utils=ou,
                                awg=SimpleNamespace(qm=None, qmm=None, _configuration=None)))
                            ns = load_functions(dict(qua=qua, pc=pc, sna=integration.sna,
                                for_=qua.for_, infinite_loop_=qua.infinite_loop_, from_array=from_array))
                            with patch.object(ou, "set_laser_power"), \
                                 patch.object(ou, "gate_trigger", wraps=ou.gate_trigger) as gates, \
                                 patch.object(ou, "memory_trigger", wraps=ou.memory_trigger) as memories:
                                sequence = ns["ret_ret_mcas"]({})(owner, frame)
                            self.assertIsNotNone(sequence.program)
                            self.assertEqual(gates.call_count, 3)
                            self.assertEqual(memories.call_count, 3)


if __name__ == "__main__":
    unittest.main()

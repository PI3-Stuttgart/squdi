"""Check T1 scan settings and optional XY16 construction without hardware."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np
import pandas as pd
from qm import qua
from qualang_tools.loops import from_array


ROOT = Path(__file__).resolve().parents[1]


def load_functions(relative_path, names, namespace):
    tree = ast.parse((ROOT / relative_path).read_text(encoding="utf-8"))
    functions = [node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), *functions], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), relative_path, "exec"), namespace)


class T1SequenceTests(unittest.TestCase):
    def build(self, enabled):
        events = []

        class Utils:
            def get_fast_sweep_qua_array(self, index):
                return np.array([0], dtype=int)

            def init_program(self):
                self.i_1 = qua.declare(int)
                self.i_2 = qua.declare(int)

            def pause(self, duration, **kwargs):
                events.append(("wait", duration))
                qua.wait(250 if isinstance(duration, str) else duration // 4, "MW")

        ou = Utils()
        sna = SimpleNamespace()
        for name in ("setup_laser_powers", "set_IQ_freq", "crc", "electron_init", "ssr", "csr"):
            setattr(sna, name, lambda *args, _name=name, **kwargs: events.append((_name,)))
        sna.electron_gate = lambda *args, **kwargs: events.append(("pi", kwargs["axis"]))
        dd_namespace = {"electron_gate": sna.electron_gate}
        load_functions("UserScripts/helpers/snippets_awg_OPX.py", {"dd"}, dd_namespace)
        sna.dd = dd_namespace["dd"]
        namespace = dict(qua=qua, infinite_loop_=qua.infinite_loop_, for_=qua.for_,
                         from_array=from_array, sna=sna,
                         pc=SimpleNamespace(MultiChSeq=lambda **kwargs: SimpleNamespace(ou=ou)))
        load_functions("UserScripts/Qinu/T1.py", {"ret_ret_mcas"}, namespace)
        rows = pd.DataFrame(dict(init_state=["e1"], SSR_state=["e1"],
                                 DD_Seq=[enabled], DD_tau=[1000]))
        measurement = SimpleNamespace(queue=SimpleNamespace(nuclear_ops_opx_utils=ou, awg=None))
        namespace["ret_ret_mcas"]({})(measurement, rows)
        return events

    def test_plain_t1_has_no_microwave_preparation(self):
        events = self.build(False)
        self.assertFalse(any(event[0] == "pi" for event in events))
        self.assertEqual([event for event in events if event[0] == "wait"],
                         [("wait", "readout_delay")])

    def test_xy16_finishes_before_relaxation_and_readout(self):
        events = self.build(True)
        self.assertEqual(sum(event[0] == "pi" for event in events), 16)
        gap_waits = [event for event in events if event == ("wait", 1000)]
        self.assertEqual(len(gap_waits), 32)
        delay_index = events.index(("wait", "readout_delay"))
        self.assertTrue(all(i < delay_index for i, event in enumerate(events) if event[0] == "pi"))
        self.assertEqual(events[delay_index + 1][0], "ssr")
        self.assertEqual(events[delay_index - 1], ("wait", 1000))

    def test_delay_grid_and_saved_dd_options(self):
        from collections import OrderedDict
        nuclear = SimpleNamespace(
            setup_parameters=SimpleNamespace(ssr=SimpleNamespace(init_threshold=1, threshold=1),
                                             csr=SimpleNamespace(csr_threshold=10)),
            queue=SimpleNamespace(gated_counter=SimpleNamespace(set_n_values=lambda **kwargs: None)))
        namespace = dict(np=np, OrderedDict=OrderedDict, nuclear=nuclear, meas_code="",
                         sch=SimpleNamespace(settings=lambda **kwargs: None),
                         ret_ret_mcas=lambda pdc: None)
        load_functions("UserScripts/Qinu/T1.py", {"settings"}, namespace)
        namespace["settings"]()
        delays = nuclear.parameters["readout_delay"]
        self.assertEqual(len(delays), 50)
        self.assertEqual((delays[0], delays[-1]), (1000, 2_000_000_000))
        self.assertTrue(np.all(np.diff(delays) > 0))
        self.assertTrue(np.all(delays % 4 == 0))
        self.assertTrue(np.allclose(np.diff(np.log(delays)), np.log(delays[-1]/delays[0])/49,
                                    atol=.003))
        self.assertEqual(nuclear.parameters["DD_Seq"], ([True, False], "slow"))


if __name__ == "__main__":
    unittest.main()

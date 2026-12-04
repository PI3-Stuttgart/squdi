"""Construct DD with the real QUA SDK, without importing userscript startup."""
import ast
from collections import OrderedDict
from enum import Enum
from numbers import Real
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np
import pandas as pd
from qm import qua, generate_qua_script


ROOT = Path(__file__).resolve().parents[1]


def load_definitions(path, names, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    definitions = [node for node in tree.body
                   if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), *definitions], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), namespace)


class DDTimingTests(unittest.TestCase):
    def test_correlation_settings_build_scan_parameters(self):
        counter_calls = []
        nuclear = SimpleNamespace(
            setup_parameters=SimpleNamespace(ssr=SimpleNamespace(init_threshold=1, threshold=1),
                                             csr=SimpleNamespace(csr_threshold=10)),
            queue=SimpleNamespace(gated_counter=SimpleNamespace(
                set_n_values=lambda **kwargs: counter_calls.append(kwargs))),
            pld=SimpleNamespace())
        namespace = dict(np=np, OrderedDict=OrderedDict, nuclear=nuclear, meas_code="",
                         sch=SimpleNamespace(settings=lambda **kwargs: None),
                         ret_ret_mcas=lambda pdc: None)
        load_definitions("UserScripts/Qinu/DD_find_carbon.py", {"settings"}, namespace)
        namespace["settings"]()
        self.assertEqual(nuclear.parameters["tau"], ([136], "slow"))
        self.assertEqual(nuclear.parameters["sequence"], (["XY16"], "slow"))
        self.assertEqual(nuclear.number_of_simultaneous_measurements,
                         len(nuclear.parameters["T_wait"]))
        self.assertEqual(counter_calls[0]["n_values"],
                         len(nuclear.parameters["T_wait"]) * 10 * 3)

    def build(self, taus, sequence="XY4", tau_index=0, script="UserScripts/Qinu/DD.py"):
        # Load just the helper methods, excluding Qudi connectors and startup.
        tree = ast.parse((ROOT / "logic/nuclear_ops_opx_utils.py").read_text(encoding="utf-8"))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                   and node.name == "NuclearOpsOPXUtils")
        names = {"duration_ns_to_qua", "_get_python_number_or_qua_value",
                 "_get_value_from_key", "_find_longest_substring_match",
                 "MW_pulse", "pause", "prepare_pause", "init_program"}
        cls.bases = []
        cls.body = [node for node in cls.body if isinstance(node, ast.FunctionDef)
                    and node.name in names]
        ns = dict(vars(qua), Real=Real)
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
            ast.alias(name="annotations")], level=0), cls], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "helpers", "exec"), ns)
        ou = ns["NuclearOpsOPXUtils"]()
        ou.current_iterator_df = pd.DataFrame(dict(tau=taus, last_pulse="x",
            init_state="e1", SSR_state="e1", sequence=sequence, cooldown_time=500))
        keys = ["tau"] if len(taus) > 1 else []
        if script.endswith("DD_find_carbon.py"):
            ou.current_iterator_df["T_wait"] = taus
            ou.current_iterator_df["tau"] = 124
            keys = ["T_wait"] if len(taus) > 1 else []
        if tau_index == 1:
            keys.insert(0, "other")
        ou.fast_sweeps_qua = dict.fromkeys(keys)
        ou.sweep_keys_OPX = keys
        ou.get_fast_sweep_qua_type = lambda index: int
        ou.get_fast_sweep_qua_array = lambda index: (
            list(map(int, taus)) if index < len(keys) and keys[index] == "tau" else [0])
        ou.setup_parameters = SimpleNamespace(electron=SimpleNamespace(
            electron_rabi_period=160, electron_rabi_opx_amp=50,
            update=lambda **kwargs: None))

        sn = dict(vars(qua), Enum=Enum)
        load_definitions("UserScripts/helpers/snippets_awg_OPX.py",
                         {"Gate", "QubitAxis", "electron_gate", "dd"}, sn)
        sna = SimpleNamespace(**{name: sn[name] for name in ("electron_gate", "dd")})
        for name in ("setup_laser_powers", "set_IQ_freq", "crc", "electron_init", "ssr", "csr"):
            setattr(sna, name, lambda *args, **kwargs: None)
        env = dict(qua=qua, infinite_loop_=qua.infinite_loop_, for_each_=qua.for_each_,
                   sna=sna, pc=SimpleNamespace(MultiChSeq=lambda **kwargs: SimpleNamespace(**kwargs)))
        load_definitions(script, {"ret_ret_mcas"}, env)
        measurement = SimpleNamespace(queue=SimpleNamespace(nuclear_ops_opx_utils=ou, awg=None))
        mcas = env["ret_ret_mcas"]({})(measurement, ou.current_iterator_df)
        script = generate_qua_script(mcas.program)
        return ast.parse(script), ou

    def check_waits(self, taus, sequence, tau_index=0):
        tree, _ = self.build(taus, sequence, tau_index)
        blocks = [node for node in ast.walk(tree) if isinstance(node, ast.With)
                  and any(isinstance(item.context_expr, ast.Call)
                          and getattr(item.context_expr.func, "id", "") == "strict_timing_"
                          for item in node.items)]
        self.assertEqual(len(blocks), len(taus))
        count = 8 if sequence == "XY4" else 16
        for block, tau in zip(blocks, taus):
            waits = [node for node in ast.walk(block) if isinstance(node, ast.Call)
                     and getattr(node.func, "id", "") == "wait"]
            self.assertEqual(len(waits), count)
            for wait in waits:
                self.assertEqual(ast.literal_eval(wait.args[0]), int(tau) // 4)
                self.assertEqual(ast.literal_eval(wait.args[1]), "MW")

    def test_xy4_sweep_has_only_literal_coherent_waits(self):
        self.check_waits([100, 193, 404], "XY4")

    def test_xy8_sweep_on_second_axis(self):
        self.check_waits([100, 193, 404], "XY8", tau_index=1)

    def test_single_tau(self):
        self.check_waits([193], "XY4")

    def test_minimal_601_point_sweep_has_one_dynamic_strict_block(self):
        tree, _ = self.build(list(range(100, 2501, 4)), "XY8",
                             script="UserScripts/Qinu/DD_minimal.py")
        blocks = [node for node in ast.walk(tree) if isinstance(node, ast.With)
                  and any(isinstance(item.context_expr, ast.Call)
                          and getattr(item.context_expr.func, "id", "") == "strict_timing_"
                          for item in node.items)]
        self.assertEqual(len(blocks), 1)
        calls = [node for node in ast.walk(blocks[0]) if isinstance(node, ast.Call)]
        waits = [node for node in calls if getattr(node.func, "id", "") == "wait"]
        self.assertEqual(len(waits), 9)  # endpoints plus one full gap per pulse pair
        self.assertTrue(all(isinstance(node.args[0], ast.Name) for node in waits))
        self.assertFalse(any(getattr(node.func, "id", "") == "assign" for node in calls))

    def test_correlation_sweep_has_two_fixed_DD_blocks(self):
        tree, _ = self.build(list(range(1000, 1000250, 250)), "XY8",
                             script="UserScripts/Qinu/DD_find_carbon.py")
        blocks = [node for node in ast.walk(tree) if isinstance(node, ast.With)
                  and any(isinstance(item.context_expr, ast.Call)
                          and getattr(item.context_expr.func, "id", "") == "strict_timing_"
                          for item in node.items)]
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            waits = [node for node in ast.walk(block) if isinstance(node, ast.Call)
                     and getattr(node.func, "id", "") == "wait"]
            self.assertEqual([ast.literal_eval(node.args[0]) for node in waits],
                             [31, *([62] * 7), 31])
        loops = [node for node in ast.walk(tree) if isinstance(node, ast.With)
                 and any(isinstance(item.context_expr, ast.Call)
                         and getattr(item.context_expr.func, "id", "") == "for_each_"
                         for item in node.items)]
        self.assertEqual(len(loops), 1)
        direct = [node for node in loops[0].body if isinstance(node, ast.Expr)
                  and isinstance(node.value, ast.Call)
                  and getattr(node.value.func, "id", "") == "wait"
                  and isinstance(node.value.args[0], ast.Name)]
        self.assertEqual(len(direct), 1)
        self.assertIsInstance(direct[0].value.args[0], ast.Name)


if __name__ == "__main__":
    unittest.main()

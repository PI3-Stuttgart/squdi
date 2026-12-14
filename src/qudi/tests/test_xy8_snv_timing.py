"""Timing-grid checks without loading Qudi, Qt, or live hardware."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np
import pandas as pd

PATH = Path(__file__).resolve().parents[1] / "UserScripts/Qinu/XY8_SnV.py"
tree = ast.parse(PATH.read_text(encoding="utf-8"))
nodes = [node for node in tree.body if
         isinstance(node, ast.FunctionDef) and node.name in
         ("evolution_times_ns", "add_evolution_times_to_iterator") or
         isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and
         t.id in ("XY8_AXES", "XY_PHASE_BLOCKS") for t in node.targets)]
scope = {"np": np}
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(PATH), "exec"), scope)
timing = scope["evolution_times_ns"]


class TimingTests(unittest.TestCase):
    def test_direct_tau_sweep_and_total_time(self):
        self.assertEqual(timing("XY8", 16, "tau", 100), (100, 3200))
        self.assertEqual(timing("XY8", 128, "total_time", 102400), (400, 102400))

    def test_default_grid_preserves_exact_free_time(self):
        counts = [8, 16, 32, 64, 128]
        quantum = np.lcm.reduce(8*np.asarray(counts))
        grid = np.unique(np.rint(np.geomspace(4096, 4096000, 41)/quantum).astype(int)*quantum)
        for count in counts:
            for total in grid:
                tau, actual = timing("XY8", count, "total_time", total)
                self.assertEqual(actual, total)
                self.assertEqual(2*tau+(count-1)*2*tau, total)
                self.assertEqual(tau % 4, 0)

    def test_invalid_timing_and_partial_blocks(self):
        for args in [("XY8", 7, "tau", 20), ("XY8", 8, "tau", 18),
                     ("XY8", 8, "tau", 12), ("XY8", 8, "tau", np.nan),
                     ("XY16", 8, "tau", 20), ("XY8", 8, "total_time", 1000)]:
            with self.assertRaises(ValueError):
                timing(*args)

    def test_iterator_has_both_axes_and_does_not_wrap_twice(self):
        nuclear = SimpleNamespace()
        def base():
            nuclear.iterator_df = pd.DataFrame({"sequence": ["XY8", "XY8"],
                "num_pulses": [8, 16], "tau_ns": [100, 200],
                "total_free_evolution_ns": [0, 0]})
        nuclear.set_iterator_df = base
        scope["add_evolution_times_to_iterator"](nuclear, "tau")
        scope["add_evolution_times_to_iterator"](nuclear, "tau")
        nuclear.set_iterator_df()
        self.assertEqual(list(nuclear.iterator_df.total_free_evolution_ns), [1600, 6400])
        scope["add_evolution_times_to_iterator"](nuclear, "total_time")
        nuclear._xy8_base_set_iterator_df = lambda: setattr(nuclear, "iterator_df",
            pd.DataFrame({"sequence": ["XY8"], "num_pulses": [8],
                "tau_ns": [16], "total_free_evolution_ns": [3200]}))
        scope["add_evolution_times_to_iterator"](nuclear, "total_time")
        nuclear.set_iterator_df()
        self.assertEqual(nuclear.iterator_df.tau_ns.iloc[0], 200)


if __name__ == "__main__":
    unittest.main()

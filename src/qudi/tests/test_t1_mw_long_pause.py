"""Check long T1 waits without importing measurement startup or hardware."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np
from qm import qua, generate_qua_script


ROOT = Path(__file__).resolve().parents[1]


class LongT1PauseTests(unittest.TestCase):
    def setUp(self):
        source = (ROOT / "UserScripts/Qinu/T1_MW.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == "long_readout_pause")
        namespace = dict(np=np, qua=qua)
        exec(compile(ast.Module(body=[node], type_ignores=[]), "pause", "exec"), namespace)
        self.pause = namespace["long_readout_pause"]

    def test_waits_preserve_duration_and_compile_with_real_qua(self):
        # Include the 10-second endpoint and a sub-minimum chunk remainder.
        for duration in (0, 100, 1_000_000_000, 1_000_000_004, 10_000_000_000):
            with self.subTest(duration=duration):
                waits = []

                def pause(ns, align_before):
                    self.assertFalse(align_before)
                    waits.append(ns)
                    qua.wait(ns // 4, "MW")

                with qua.program() as program:
                    self.pause(SimpleNamespace(pause=pause), duration)
                self.assertEqual(sum(waits), duration)
                self.assertTrue(all(16 <= ns <= 1_000_000_000 and ns % 4 == 0
                                    for ns in waits))
                generated = generate_qua_script(program)
                self.assertIn("wait(", generated) if duration else None

    def test_invalid_delays_are_rejected(self):
        for duration in (-4, 4, 15, 101, 100.5, np.inf, np.nan):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.pause(None, duration)


if __name__ == "__main__":
    unittest.main()

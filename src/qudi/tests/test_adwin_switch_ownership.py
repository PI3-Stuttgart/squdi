"""Exercise switch activation without connecting to or booting an ADwin."""
import ast
from pathlib import Path
from types import SimpleNamespace
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SwitchOwnershipTests(unittest.TestCase):
    def activate(self, ports, ready=(1,), clock=None):
        tree = ast.parse((ROOT / "hardware/jaeger_computer_technik/digital_switch_adwin.py")
                         .read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef))
        node = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                    and n.name == "on_activate")
        status = SimpleNamespace(EXECUTED=0)
        namespace = dict(AdwinStatus=status, SCAN_CLOCK_PAR=25,
                         scan_clock_port=lambda value: value, time=time)
        exec(compile(ast.Module(body=[node], type_ignores=[]), "activation", "exec"), namespace)
        calls = []
        states = iter(ready)

        def write(index, value):
            calls.append(("write", index, value))
            return 0

        def read(index):
            value = next(states)
            calls.append(("read", index, value))
            return value, 0

        device = SimpleNamespace(
            _scan_clock=clock, switches={str(p): {"port": p} for p in ports},
            boot_adwin=lambda: calls.append(("boot",)), write_par=write, read_par=read,
            start_adwin_processes=lambda files: calls.append(("start",)),
            _init_pulsed_output_switches=lambda: calls.append(("pulsed",)))
        namespace["on_activate"](device)
        return calls

    def test_only_configured_ports_are_claimed_after_init(self):
        calls = self.activate([2, 1, 5], ready=(0, 1))
        claims = [c for c in calls if c[0] == "write" and 1 <= c[1] <= 8]
        self.assertEqual(claims, [("write", 2, 0), ("write", 1, 0), ("write", 5, 0)])
        self.assertLess(calls.index(("read", 27, 1)), calls.index(claims[0]))

    def test_port_zero_maps_to_par_eight_and_clock_is_reserved(self):
        calls = self.activate([0], clock=3)
        self.assertIn(("write", 8, 0), calls)
        self.assertIn(("write", 25, 4), calls)

    def test_clock_collision_is_rejected_before_hardware_access(self):
        with self.assertRaises(ValueError):
            self.activate([3], clock=3)


if __name__ == "__main__":
    unittest.main()

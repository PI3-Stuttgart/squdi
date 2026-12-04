"""Offline checks of the optical implementation of PRX 14, 041008 statistics."""
import ast
import json
import os
os.environ.setdefault("MPLBACKEND", "Agg")
from collections import OrderedDict
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "jupyternotebooks/Qinu_stuff/ssr_calibration_2_histograms.ipynb"

def paper_source():
    notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    return next("".join(c["source"]) for c in notebook["cells"]
                if c["cell_type"] == "code" and "def paper_transition_statistics" in "".join(c["source"]))

class PaperProtocolTests(unittest.TestCase):
    def tearDown(self):
        plt.close("all")

    def test_measurement_sweep_axes_and_four_count_trace_size(self):
        source = (ROOT / "UserScripts/Qinu/SSR_calibration_2.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        settings = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "settings")
        counter = Mock()
        nuclear = NS(setup_parameters=NS(ssr=NS(init_threshold=1, threshold=1),
            csr=NS(csr_threshold=5)), queue=NS(gated_counter=counter))
        ns = dict(np=np, OrderedDict=OrderedDict, nuclear=nuclear, meas_code="",
            sch=NS(settings=Mock()), ret_ret_mcas=lambda pdc: None)
        exec(compile(ast.Module(body=[settings], type_ignores=[]), "<settings>", "exec"), ns)
        ns["settings"]()
        params = nuclear.parameters
        # Durations are intentionally user-editable; validate their timing rather than a historical default.
        for key in ("init_check_duration_ns", "first_ssr_duration_ns", "second_ssr_duration_ns"):
            values, mode = params[key]
            self.assertEqual(mode, "slow")
            self.assertGreater(len(values), 0)
            self.assertTrue(np.all(np.isfinite(values) & (values >= 16) & (values % 4 == 0)))
        self.assertEqual(params["SSR_state"][0], ["e1"])
        self.assertEqual(params["SSR_state_2"][0], ["e1", "e2"])
        self.assertEqual(params["Init_state"][0], ["e1", "e2"])
        self.assertEqual(list(params)[-1], "Init_state")
        self.assertEqual(counter.set_n_values.call_args.kwargs["n_values"], 4000)

    def test_conditional_probabilities_are_not_joint_count_ratios(self):
        node = next(n for n in ast.parse(paper_source()).body if isinstance(n, ast.FunctionDef))
        ns = dict(np=np)
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<stats>", "exec"), ns)
        f = ns["paper_transition_statistics"]
        stats = f(3, 1, 80, 16)
        self.assertAlmostEqual(stats["p01"], 1/4)
        self.assertAlmostEqual(stats["p10"], 80/96)
        self.assertAlmostEqual(stats["F_c_pct"], 100*(80/96)/(1/4+80/96))
        self.assertNotAlmostEqual(stats["F_c_pct"], 100*80/81)
        self.assertTrue(np.isnan(f(0,0,5,5)["F_c_pct"]))

    def test_standalone_comparison_notebook_uses_equal_waveform_weights(self):
        notebook = json.loads((ROOT / "jupyternotebooks/Qinu_stuff/ssr_calibration_2_paper_comparison.ipynb").read_text(encoding="utf-8"))
        source = next("".join(c["source"]) for c in notebook["cells"] if c["cell_type"] == "code" and "def summarize_waveforms" in "".join(c["source"]))
        functions = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)]
        ns = dict(np=np, pd=pd)
        exec(compile(ast.Module(body=functions, type_ignores=[]), "<standalone stats>", "exec"), ns)
        def values(counts):
            return np.concatenate([np.tile(pair, (count, 1)) for pair,count in zip([(1,1),(1,0),(0,1),(0,0)],counts)])
        samples = {"A": values([3,1,80,16]), "B": values([32,160,2,6])}
        table, fr = ns["summarize_waveforms"](samples, {"A":102,"B":204}, 1)
        self.assertAlmostEqual(fr["F_r_first_pct"], 96)
        self.assertAlmostEqual(fr["F_r_second_pct"], 83)
        self.assertEqual(table.condition_n0.tolist(), [4,192])
        self.assertEqual(table.condition_n1.tolist(), [96,8])
        self.assertAlmostEqual(table.F_c_literal_pct.iloc[0], 100*(80/96)/(1/4+80/96))
        self.assertAlmostEqual(table.opposite_pattern_fidelity_pct.iloc[0], 100*80/81)
        self.assertAlmostEqual(table.both_dark_pct.iloc[0], 16)
        self.assertNotAlmostEqual(table.F_c_literal_pct.iloc[0], table.opposite_pattern_fidelity_pct.iloc[0])
        _, missing = ns["summarize_waveforms"]({"A":samples["A"]},{"A":102},1)
        self.assertFalse(missing["complete"])
        self.assertTrue(np.isnan(missing["F_r_first_pct"]))

    def test_both_waveforms_and_postselection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"setup_parameters.json").write_text(json.dumps({"parameters": {
                "ssr": {"init_threshold": 1}, "csr": {"csr_threshold": 5}}}))
            rows = []
            for wave, initial, second, counts in [("A","e2","e2",[3,1,80,16]),
                                                  ("B","e1","e1",[16,80,1,3])]:
                shots = []
                for (bright1,bright2), n in zip([(1,1),(1,0),(0,1),(0,0)], counts):
                    shots.extend([[0,2*bright1,2*bright2,6]]*n)
                # Failed initialization/CSR shots do not enter readout statistics.
                shots.extend([[1,2,2,6],[0,2,2,5]])
                np.save(root/f"{wave}.npy", np.asarray(shots).ravel())
                rows.append(dict(trace=f"{wave}.npy", sweeps=0, Init_state=initial,
                    SSR_state="e1", SSR_state_2=second, init_check_duration_ns=400000,
                    first_ssr_duration_ns=300000, second_ssr_duration_ns=300000))
            (root/"results.json").write_text(json.dumps({"data":rows}))
            ns = dict(np=np, pd=pd, plt=plt, json=json, DATA_DIR=root,
                DURATION_COLUMNS=["init_check_duration_ns","first_ssr_duration_ns","second_ssr_duration_ns"],
                PAPER_REQUIRED_PHOTONS=1, SWEEP_RANGE=None, DROP_SWEEPS=[], FIXED_SETTINGS={},
                INITIAL_MAX=None, FINAL_MIN=None, APPLY_INIT_CUT=True, APPLY_CSR_CUT=True,
                SAVE_OUTPUTS=False, figures=[], display=lambda table: None)
            exec(paper_source(),ns)
            result = ns["paper_readout_fidelity"].iloc[0]
            self.assertAlmostEqual(result.F_r_first_pct, 96)
            self.assertAlmostEqual(result.F_r_second_pct, 83)
            self.assertEqual(ns["paper_summary"].selected_shots.tolist(), [100,100])
            self.assertEqual(len(ns["figures"]), 1)

if __name__ == "__main__":
    unittest.main()

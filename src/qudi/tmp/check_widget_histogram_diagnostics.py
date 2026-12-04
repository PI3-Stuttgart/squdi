"""Offline integration check of the actual notebook editor, using synthetic data."""
import ast
import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock, patch
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
notebook = json.loads((ROOT / "jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb").read_text(encoding="utf-8"))
destination = ROOT / "tmp/correlation_widget_synthetic_check"
destination.mkdir(exist_ok=True)
rng = np.random.default_rng(42)
times = np.arange(0, 700, 0.25)
expected = np.full(times.shape, 0.03)
for center in (176.5, 620.75):
    expected += 1000 * np.exp(-0.5 * ((times - center) / 0.7)**2)
    start = center + 3
    expected += np.where(times >= start, 200*np.exp(-np.maximum(times-start, 0)/6), 0)
entries = []
for state in ("e1", "e2"):
    shots = np.column_stack([rng.poisson(mean, 40_000) for mean in (0.4, 4, 10)])
    indices = rng.integers(0, len(shots), 80_000)
    bins = rng.choice(len(times), len(indices), p=expected/expected.sum())
    entries.append(dict(file=f"synthetic_{state}.npz", sweep=0, state=state,
        shot_counts=shots, shot_index=indices, delay_ps=(times[bins]*1000).astype(np.int64),
        hist_bins=bins, range_ps=(0, 700_000), version=2))
cache = dict(entries=entries, time_ns=times, number_of_bins=len(times), histogram_key=None,
    histogram=None, memory_bytes=sum(v.nbytes for e in entries for v in e.values() if isinstance(v, np.ndarray)))
ns = dict(np=np, pd=pd, plt=plt, Path=Path, json=json, display=lambda *a: None,
    DATA_DIR=destination, helper_file=ROOT/"logic/shot_histogram.py", raw_hist_sources=[],
    INITIAL_CSR_MAX=2, SSR_BRIGHT_THRESHOLD=2, FINAL_CSR_MIN=1, PHOTON_THRESHOLD=0,
    REQUIRE_EXACTLY_ONE_CLICK=True, accepted_acquisition_time_s=100, RAW_HIST_BIN_WIDTH_PS=250)
for i in (14, 24, 25, 26):
    tree = ast.parse("".join(notebook["cells"][i]["source"]))
    definitions = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef))]
    exec(compile(ast.Module(body=definitions, type_ignores=[]), f"notebook_cell_{i}", "exec"), ns)
exec("".join(notebook["cells"][20]["source"]), ns)
settings = dict(initial_max=2, ssr_threshold=2, final_min=1, photon_threshold=0, exactly_one=True)
_, _, _, histogram = ns["count_cached_collection_events"](cache, ns["COLLECTION_WINDOWS_NS"], settings)
ns.update(raw_hist_time_ns=times, raw_hist_counts=histogram["counts"], editor_event_cache=cache)
ns["raw_peak_analysis"] = ns["fit_and_plot_histogram_peaks"](
    times, histogram["counts"], ns["RAW_PEAK_FIT_WINDOWS_NS"], None, render=False)
views = {name.lower(): (fit["prompt"]["params"][1]-10, ns["COLLECTION_ZOOM_VIEWS_NS"][name.lower()][1])
         for name, fit in ns["raw_peak_analysis"]["fits"].items()}
ns["editor_cache_signature"] = ((), tuple(sorted(views.items())), 250)
ns["fit_and_plot_histogram_peaks"] = Mock(wraps=ns["fit_and_plot_histogram_peaks"])
with patch("IPython.display.display"):
    exec("".join(notebook["cells"][31]["source"]), ns)
editor = ns["collection_window_editor"]
assert editor["state"]["valid"], editor["status"].value
assert not editor["state"]["result"]["photon_fit"]["error"]
assert ns["fit_and_plot_histogram_peaks"].call_count == 0  # Original fit reused.
old_image = editor["check_histogram_image"].value
editor["controls"]["values"]["ssr_threshold"].value = 4
assert editor["check_histogram_image"].value == old_image
editor["apply_settings"]()
assert ns["fit_and_plot_histogram_peaks"].call_count == 1
assert not editor["state"]["result"]["photon_fit"]["error"]
assert editor["check_histogram_image"].value != old_image
editor["select_window"]("early", 181, 198)
editor["apply_settings"]()
assert ns["fit_and_plot_histogram_peaks"].call_count == 1  # Window move reuses fits.
initial_check_histograms = editor['state']['check_histograms']
editor['controls']['values']['final_min'].value = 10
editor['apply_settings']()
assert editor['state']['check_histograms'] is not initial_check_histograms
assert editor['state']['check_histograms']['final_min'] is initial_check_histograms['final_min']
editor["save"]()
saved = destination/"histogram_postselected/interactive"
parameters = json.loads((saved/"photon_fit_parameters.json").read_text())
assert parameters["error"] is None
assert parameters["fits"]["Early"]["prompt"]["params"][3] == parameters["fits"]["Late"]["prompt"]["params"][3]
assert parameters["fits"]["Early"]["prompt"]["params"][3] >= 0
assert len(pd.read_csv(saved/"photon_fit_summary.csv")) == 2
distribution = pd.read_csv(saved/"ssr_csr_count_histograms.csv")
assert distribution.loc[distribution.check=='final_min', 'shots'].sum() == 80_000
for entry in entries:
    shots=entry['shot_counts']
    valid=(shots[:,0]<2)&(shots[:,2]>10)
    observed=distribution.loc[(distribution.check=='ssr_threshold') & (distribution.projection==entry['state'])]
    expected_values,expected_counts=np.unique(shots[valid,1],return_counts=True)
    np.testing.assert_array_equal(observed.counts,expected_values)
    np.testing.assert_array_equal(observed.shots,expected_counts)
for filename in ("ssr_csr_count_histograms.png", "ssr_csr_count_histograms.pdf", "collection_windows_zoomed.png"):
    assert (saved/filename).is_file()
editor["controls"]["bounds"]["ssr_threshold"][1].value = 100
editor["controls"]["values"]["ssr_threshold"].value = 100
editor["apply_settings"]()
assert editor["state"]["valid"]
assert "Fits unavailable" in editor["fit_status"].value
assert len(editor["photon_fit_lines"]["early"]["prompt"].get_xdata()) == 0
editor["close"]()
print("Notebook integration passed: histograms, threshold markers, refits/cache, fit failure, and exports.")
print(saved)

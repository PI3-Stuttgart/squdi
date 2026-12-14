from pathlib import Path
import nbformat

root = Path(r'C:/Users/yy3/git/squdi/src/qudi/jupyternotebooks/SnV')
path = root / 'ramsey_frequency_sweep_analysis.ipynb'
cells = []
def md(s): cells.append(nbformat.v4.new_markdown_cell(s))
def code(s): cells.append(nbformat.v4.new_code_cell(s))

md('''# Ramsey frequency sweep — measured data only

Newest frequency-swept Ramsey run found: **20261008-h23m32s18_Ramsey_new**.
Only **init_e1 / SSR e1 / final +X** was measured. These plots show saved readout
probabilities, not phase-cycled contrast or calibrated state fidelity.
**No fits, smoothing, interpolation of missing data, or signal-based outlier rejection.**

The saved acquisition script passes `MW_freq` (Hz) to `set_IQ_freq`. We therefore
label the axis **programmed MW IQ frequency (MHz)**. The recorded LO is 4200 MHz;
we do not infer an absolute carrier frequency without confirming the sideband.
Delay is requested tau, not a verified pulse-center separation.''')
code('''from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
from IPython.display import display

DATA_DIR = Path(r"F:\\Data\\NuclearOps\\Qinu\\Ramsey_new\\20261008-h23m32s18_Ramsey_new")
OUTPUT_DIR = Path.cwd() / "ramsey_frequency_exports" / DATA_DIR.name
# Quality cut on accepted events, never on oscillation amplitude.
# Failed acquisitions here have 0-1 events; healthy acquisitions have 158-181.
MIN_EVENTS = 20
DROP_ACQUISITIONS = []  # Optional trace paths, with manual reasons recorded separately.
raw = pd.DataFrame(json.loads((DATA_DIR / "results.json").read_text(encoding="utf-8"))["data"])
required = {"MW_freq", "tau", "result_0", "events", "sweeps", "trace"}
assert required.issubset(raw), required - set(raw)
assert raw.MW_freq.nunique() > 1, "This is not a frequency sweep"
for name in ("init_state", "SSR_state", "last_pulse", "click_channel", "local_oscillator_freq"):
    if raw[name].nunique(dropna=False) != 1:
        raise ValueError(f"Select one {name} before combining data")
print(f"{len(raw):,} rows; {raw.MW_freq.nunique()} frequencies; {raw.tau.nunique()} delays")
display(raw[["init_state", "SSR_state", "last_pulse", "local_oscillator_freq"]].drop_duplicates())
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.labelsize": 12, "axes.titlesize": 14, "figure.dpi": 110,
    "savefig.dpi": 220, "svg.fonttype": "none"})
figures = {}
''')
md('''## Quality filtering and audit

Exclude nonfinite frequency, delay, signal or event count; negative delay;
probabilities outside [0,1]; and points with fewer than `MIN_EVENTS` accepted events.
Zero signal **with adequate events is valid** and remains in the data.
The threshold is deliberately placed in the large gap between failed and healthy
acquisitions. No whole sweep is discarded merely because its acquisition was interrupted.
Every removed row and its reason are exported. Unmeasured frequencies in sweep 2
remain missing, rather than becoming zero-valued measurements.''')
code('''numeric = ["MW_freq", "tau", "result_0", "events"]
finite = np.isfinite(raw[numeric]).all(axis=1)
reason = pd.Series("", index=raw.index, dtype=object)
def flag(mask, text):
    reason.loc[mask] = reason.loc[mask] + text + "; "
flag(~finite, "nonfinite value")
flag(raw.tau.lt(0), "negative delay")
flag(raw.result_0.lt(0) | raw.result_0.gt(1), "probability outside [0,1]")
flag(raw.events.lt(MIN_EVENTS), f"fewer than {MIN_EVENTS} accepted events")
flag(raw.trace.isin(DROP_ACQUISITIONS), "manual acquisition exclusion")
audit = raw.assign(exclusion_reason=reason.str.rstrip("; "), retained=reason.eq(""))
clean = audit.loc[audit.retained].copy()
if clean.empty:
    raise ValueError("No data survive the quality criteria")
keys = ["sweeps", "MW_freq", "tau"]
if clean.duplicated(keys).any():
    raise ValueError("Duplicate sweep/frequency/delay rows: inspect before averaging")
acquisition_audit = audit.groupby(["sweeps", "MW_freq", "trace"]).agg(
    rows=("retained", "size"), kept=("retained", "sum"),
    min_events=("events", "min"), max_events=("events", "max"),
    reasons=("exclusion_reason", lambda x: "; ".join(sorted(set(x)-{""}))))
print(f"Retained {len(clean):,}/{len(raw):,} rows; removed {len(raw)-len(clean):,} rows")
display(acquisition_audit.loc[acquisition_audit.kept < acquisition_audit.rows])
frequencies = np.sort(raw.MW_freq.unique()) / 1e6
delays = np.sort(raw.tau.unique()) / 1000
sweeps = np.sort(raw.sweeps.unique())
clean["frequency_mhz"] = clean.MW_freq / 1e6
clean["delay_us"] = clean.tau / 1000
summary = clean.groupby(["frequency_mhz", "delay_us"]).agg(
    mean=("result_0", "mean"), sem=("result_0", "sem"),
    n_sweeps=("sweeps", "nunique"), accepted_events=("events", "sum"))
mean_map = summary["mean"].unstack("delay_us").reindex(index=frequencies, columns=delays)
coverage_map = summary["n_sweeps"].unstack("delay_us").reindex(index=frequencies, columns=delays)
print("Retained events range:", clean.events.min(), clean.events.max())
print("Independent sweeps per plotted point:", sorted(summary.n_sweeps.unique()))
''')
md('''## Frequency–delay map

Each pixel is the **equal-weight mean across retained sweeps**. The adjacent coverage
map records the number of contributing sweeps. Error bars in the trace panels below
are SEM across sweeps; with only 2–3 repeats these estimates are imprecise.
The data are not normalized separately at each frequency.''')
code('''def edges(values):
    values = np.asarray(values)
    mid = (values[:-1] + values[1:]) / 2
    return np.r_[values[0] - (mid[0]-values[0]), mid, values[-1] + (values[-1]-mid[-1])]
def plot_map(ax, values, **kwargs):
    return ax.pcolormesh(edges(delays), edges(frequencies),
                         np.ma.masked_invalid(values), shading="flat", **kwargs)
cmap = plt.get_cmap("viridis").copy()
cmap.set_bad("#eeeeee")
map_fig, axes = plt.subplots(1, 2, figsize=(12, 5.3), layout="constrained",
                             gridspec_kw={"width_ratios": [1.5, 1]})
mesh = plot_map(axes[0], mean_map.to_numpy(), cmap=cmap, vmin=0, vmax=1)
map_fig.colorbar(mesh, ax=axes[0], label="Mean readout probability", format=PercentFormatter(1))
axes[0].set_title("Ramsey fringes | init_e1, final +X")
mesh = plot_map(axes[1], coverage_map.to_numpy(), cmap="Blues", vmin=0, vmax=len(sweeps))
map_fig.colorbar(mesh, ax=axes[1], label="Retained sweeps", ticks=range(len(sweeps)+1))
axes[1].set_title("Measurement coverage")
for ax in axes:
    ax.set(xlabel=r"Requested delay $\\tau$ ($\\mu$s)", ylabel="Programmed MW IQ frequency (MHz)")
figures["ramsey_frequency_map"] = map_fig
plt.show()
''')
md('''## All frequency traces

Light lines show individual retained sweeps; dark points and SEM bars show their
mean. Shared axes allow direct comparison. Lines only connect measured points;
they are not model curves.''')
code('''trace_fig, axes = plt.subplots(int(np.ceil(len(frequencies)/4)), 4,
                               figsize=(15, 11), sharex=True, sharey=True, layout="constrained")
for ax, frequency in zip(axes.flat, frequencies):
    rows = clean.loc[clean.frequency_mhz == frequency]
    for sweep, part in rows.groupby("sweeps"):
        part = part.sort_values("delay_us")
        ax.plot(part.delay_us, part.result_0, color="#8CC8CE", lw=0.8, alpha=0.5)
    s = summary.loc[frequency]
    ax.errorbar(s.index, s["mean"], yerr=s["sem"], fmt=".-", ms=3, lw=0.8,
                elinewidth=0.7, color="#087F8C")
    ax.set_title(f"{frequency:.3f} MHz | n={int(s.n_sweeps.min())}-{int(s.n_sweeps.max())}", fontsize=10)
    ax.set_ylim(-0.03, 1.03)
    ax.grid(alpha=0.16)
for ax in list(axes.flat)[len(frequencies):]:
    ax.set_visible(False)
trace_fig.supxlabel(r"Requested delay $\\tau$ ($\\mu$s)")
trace_fig.supylabel("Measured readout probability")
trace_fig.suptitle("init_e1 | frequency-resolved Ramsey traces | mean +/- SEM", fontsize=17)
figures["ramsey_frequency_traces"] = trace_fig
plt.show()
''')
md('''## Repeatability and excluded acquisitions

The individual sweep maps use the same 0–1 color scale as the mean map. Grey is
missing or excluded data. The event-count panel includes failed acquisitions in red,
so the quality cut can be checked independently of the Ramsey signal.''')
code('''quality_fig, axes = plt.subplots(1, len(sweeps)+1, figsize=(15, 4.5), layout="constrained")
for ax, sweep in zip(axes, sweeps):
    z = clean.loc[clean.sweeps == sweep].pivot(index="frequency_mhz", columns="delay_us", values="result_0")
    z = z.reindex(index=frequencies, columns=delays)
    plot_map(ax, z.to_numpy(), cmap=cmap, vmin=0, vmax=1)
    ax.set(title=f"Sweep {sweep}", xlabel="Delay (us)", ylabel="MW IQ frequency (MHz)")
qa = acquisition_audit.reset_index()
colors = np.where(qa.kept.eq(qa.rows), "#087F8C", "#D1495B")
axes[-1].scatter(np.arange(len(qa)), qa.min_events, c=colors, s=22)
axes[-1].axhline(MIN_EVENTS, ls="--", color="#D1495B", label=f"Cut: {MIN_EVENTS}")
axes[-1].set(title="Acquisition quality", xlabel="Acquisition order", ylabel="Minimum accepted events per point")
axes[-1].legend(frameon=False)
figures["ramsey_frequency_quality"] = quality_fig
plt.show()
''')
code('''OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
for stem, fig in figures.items():
    for extension in ("png", "svg"):
        fig.savefig(OUTPUT_DIR / f"{stem}.{extension}", bbox_inches="tight")
summary.to_csv(OUTPUT_DIR / "filtered_frequency_delay_summary.csv")
acquisition_audit.to_csv(OUTPUT_DIR / "acquisition_quality.csv")
audit.loc[~audit.retained].to_csv(OUTPUT_DIR / "excluded_rows.csv", index=False)
(OUTPUT_DIR / "analysis_notes.json").write_text(json.dumps({
    "source": str(DATA_DIR), "minimum_accepted_events": MIN_EVENTS,
    "input_rows": len(raw), "retained_rows": len(clean),
    "manual_exclusions": DROP_ACQUISITIONS,
    "aggregation": "equal-weight mean; SEM across retained sweeps",
    "frequency_axis": "programmed MW IQ frequency in MHz",
    "fitting": False, "phase_cycling": False}, indent=2), encoding="utf-8")
print(f"Plots and filtering audit saved to {OUTPUT_DIR}")
''')
nb = nbformat.v4.new_notebook(cells=cells, metadata={"kernelspec": {"display_name":"qudi", "language":"python", "name":"qudi"}})
nbformat.validate(nb)
nbformat.write(nb, path)
print(path)

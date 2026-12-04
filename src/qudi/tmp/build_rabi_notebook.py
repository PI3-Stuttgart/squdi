from pathlib import Path
import nbformat as nbf

cells = []
def md(s): cells.append(nbf.v4.new_markdown_cell(s))
def code(s): cells.append(nbf.v4.new_code_cell(s))
md(r'''# SnV · automated Rabi calibration
Refit the saved duration sweeps at every OPX amplitude, inspect the maximum-amplitude trace, and fit Rabi frequency versus relative microwave power.

The default run is **20261002-h18m45s08**, the latest run with an accepted `calibration_fit.json` and the source of the active calibration table. A newer run can be selected below, including incomplete runs; the notebook displays coverage and fit failures.

Files in each run: `results.json` contains the analyzed measured sweeps, `data.hdf` is the saved measurement table, and `traces/*.npy` contains the underlying acquisition arrays. This notebook refits `result_0`; it does not reapply postselection to the acquisition traces. The accepted per-amplitude summaries are in `calibration_fit.json`. The active table `snv_e1_e2_rabi.dat` contains fitted frequencies, not raw sweeps.

The refit enforces zero signal at zero pulse duration with no phase shift: $p(t)=A\sin^2(\pi\nu_R t)$. Frequencies are cycles/µs (MHz), not angular frequencies. A π duration is inferred as $1/(2\nu_R)$, assuming resonant driving. The OPX amplitude percentage is not a calibrated microwave power in watts. The original automated fit allowed an offset and phase, so its results can differ.''')
code(r'''from pathlib import Path
import json
import importlib.util
import sys
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.optimize import curve_fit
from types import SimpleNamespace
from IPython.display import display

# Find the Qudi source root whether started from this folder or the repository root.
ROOT = next(p for p in [Path.cwd(), *Path.cwd().parents]
            if (p / "logic/snv_calibration.py").exists())
RUNS_DIR = ROOT / "log/transition_tracker_log/snv_calibration_runs/rabi"
RUN_NAME = "20261002-h18m45s08_SnV_Rabi_calibration"
DATA_DIR = RUNS_DIR / RUN_NAME
OUTPUT_DIR = ROOT / "jupyternotebooks/SnV/rabi_calibration_exports" / RUN_NAME
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Load only the numerical fitting module; no hardware or GUI initialization.
spec = importlib.util.spec_from_file_location("snv_numerical_fit", ROOT / "logic/snv_calibration.py")
numerical = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = numerical
spec.loader.exec_module(numerical)
fit_time_sine = numerical.fit_time_sine
def zero_phase_model(time_us, amplitude, frequency_mhz):
    return amplitude*np.sin(np.pi*frequency_mhz*np.asarray(time_us))**2

def fit_time_sine(duration_ns, signal):
    time = np.asarray(duration_ns, dtype=float)/1000
    signal = np.asarray(signal, dtype=float)
    if len(time) < 12 or np.ptp(signal) <= 1e-12:
        raise ValueError("Need at least 12 points with varying signal")
    lower, upper = 0.5/np.ptp(time), 0.45/np.max(np.diff(time))
    if upper <= lower:
        raise ValueError("Duration grid cannot resolve oscillations")
    grid = np.linspace(lower, upper, max(600, 12*len(time)))
    candidates = []
    for frequency in grid:
        shape = np.sin(np.pi*frequency*time)**2
        amplitude = np.clip(np.dot(shape, signal)/np.dot(shape, shape), 0, 1)
        candidates.append(np.sum((signal-amplitude*shape)**2))
    seeds = np.argsort(candidates)[:12]
    solutions = []
    for index in seeds:
        params, covariance = curve_fit(zero_phase_model, time, signal,
            p0=[np.clip(signal.max(), 0.01, 0.99), grid[index]],
            bounds=([0, lower], [1, upper]), maxfev=20000)
        sse = np.sum((signal-zero_phase_model(time, *params))**2)
        solutions.append((sse, params, covariance))
    sse, params, covariance = min(solutions, key=lambda solution: solution[0])
    r2 = 1-sse/np.sum((signal-signal.mean())**2)
    error = float(np.sqrt(max(covariance[1, 1], 0)))
    if r2 < 0.7 or not np.isfinite(error):
        raise ValueError(f"Zero-phase fit rejected: R²={r2:.3f}")
    fine = np.linspace(0, time.max(), 2000)
    return SimpleNamespace(frequency=params[1], error=error, r_squared=r2,
        amplitude=params[0], fit_x=fine, fit_y=zero_phase_model(fine, *params))
available = pd.DataFrame([{"run": p.name, "accepted_fit": (p/"calibration_fit.json").exists()}
                         for p in sorted(RUNS_DIR.iterdir()) if (p/"results.json").exists()])
display(available.tail(10))
''')
code(r'''with (DATA_DIR / "results.json").open(encoding="utf-8") as stream:
    saved = json.load(stream)
raw = pd.DataFrame(saved["data"])
required = {"MW_amp", "MW_pulse_len", "result_0", "sweeps"}
if not required.issubset(raw):
    raise ValueError(f"Missing fields: {required - set(raw.columns)}")
data = raw.loc[np.isfinite(raw["MW_amp"]) & np.isfinite(raw["MW_pulse_len"])
               & np.isfinite(raw["result_0"])].copy()
if "events" in data:
    data = data.loc[data.events.gt(0)]
for column in ["MW_f", "Init_state", "init_state", "click_channel"]:
    if column in data and data[column].nunique() > 1:
        raise ValueError(f"Multiple {column} settings; select one before fitting")
print(f"Selected run: {DATA_DIR}\nRows: {len(raw)} total; {len(data)} valid")
coverage = data.groupby("MW_amp").agg(rows=("result_0", "size"),
    durations=("MW_pulse_len", "nunique"), sweeps=("sweeps", "nunique"))
display(coverage)
if "local_oscillator_freq" in data and "MW_f" in data:
    print("Microwave frequencies (MHz), LO + IF:",
          np.unique(data.local_oscillator_freq + data.MW_f/1e6))
''')
md(r'''## Refit every measured amplitude
Fit $y(t)=A\sin^2(\pi\nu_R t)$, with $t$ in µs and $0\le A\le1$. Both phase and baseline are fixed at zero. Sweep means are equally weighted. Error bars show the standard error across sweeps. Fit covariance uncertainties do not include drift or model error. Fits below $R^2=0.7$ are reported as failures rather than plotted as calibration points. No synthetic zero-duration datum is added.''')
code(r'''fits, spectra, records, failures = {}, {}, [], []
for amplitude, rows in data.groupby("MW_amp", sort=True):
    pivot = rows.groupby(["MW_pulse_len", "sweeps"])["result_0"].mean().unstack()
    spectrum = pd.DataFrame({"mean": pivot.mean(axis=1), "sem": pivot.sem(axis=1),
                             "n_sweeps": pivot.count(axis=1)}).sort_index()
    spectra[amplitude] = spectrum
    try:
        fit = fit_time_sine(spectrum.index.to_numpy(), spectrum["mean"].to_numpy())
        fits[amplitude] = fit
        records.append({"amplitude_percent": amplitude,
            "relative_power": (amplitude/100)**2,
            "rabi_mhz": fit.frequency, "rabi_error_mhz": fit.error,
            "pi_ns": 500/fit.frequency, "pi_error_ns": 500*fit.error/fit.frequency**2,
            "r_squared": fit.r_squared})
    except ValueError as exc:
        failures.append({"amplitude_percent": amplitude, "reason": str(exc)})
if not records:
    raise RuntimeError(f"No accepted fits: {failures}")
fit_table = pd.DataFrame(records).set_index("amplitude_percent").sort_index()
if (DATA_DIR / "calibration_fit.json").exists():
    accepted = json.loads((DATA_DIR / "calibration_fit.json").read_text())
    fit_table["automated_rabi_mhz"] = [accepted.get(str(float(a)), {}).get("frequency_mhz", np.nan)
                                       for a in fit_table.index]
    fit_table["difference_mhz"] = fit_table.rabi_mhz - fit_table.automated_rabi_mhz
display(fit_table)
if failures:
    display(pd.DataFrame(failures))
fit_table.to_csv(OUTPUT_DIR / "refitted_rabi_parameters.csv")
''')
md('## Duration sweeps and maximum-amplitude fit\nThe separate maximum-amplitude figure uses the highest setting actually measured. It is exported only when that fit passes the quality criterion.')
code(r'''plt.rcParams.update({"font.family": "sans-serif",
    "font.sans-serif": ["Segoe UI", "DejaVu Sans", "Arial"], "font.size": 12,
    "axes.labelsize": 14, "axes.titlesize": 18, "axes.spines.top": False,
    "axes.spines.right": False, "axes.edgecolor": "#CBD5E1",
    "text.color": "#243247", "axes.labelcolor": "#243247",
    "xtick.color": "#64748B", "ytick.color": "#64748B",
    "svg.fonttype": "none", "pdf.fonttype": 42, "savefig.dpi": 300})
TEAL, CORAL = "#087F8C", "#F07167"
def draw_trace(ax, amplitude):
    spectrum = spectra[amplitude]
    ax.errorbar(spectrum.index, spectrum["mean"], yerr=spectrum["sem"].fillna(0),
        fmt="o", ms=3.5, color=TEAL, ecolor="#8CC8CE", elinewidth=0.8,
        label="Measured · sweep mean")
    if amplitude in fits:
        fit = fits[amplitude]
        plot_ns = np.linspace(0, spectrum.index.max(), 2000)
        plot_y = zero_phase_model(plot_ns/1000, fit.amplitude, fit.frequency)
        ax.plot(plot_ns, plot_y, color=CORAL, lw=2.2, label="Rabi fit")
        pi_ns = fit_table.loc[amplitude, "pi_ns"]
        pi_error = fit_table.loc[amplitude, "pi_error_ns"]
        ax.axvline(pi_ns, color="#7567B1", ls="--", lw=1, alpha=0.7)
        ax.set_title(f"{amplitude:g}% amplitude · {fit.frequency:.3f} MHz\n"
                     f"π pulse: {pi_ns:.2f} ± {pi_error:.2f} ns", loc="left")
    else:
        ax.set_title(f"{amplitude:g}% amplitude · fit rejected", loc="left")
    ax.set(xlabel="Microwave pulse duration (ns)", ylabel="Readout probability")
    ax.set_xlim(0, spectrum.index.max()*1.02)
    ax.grid(axis="y", color="#E8EEF3")
def export(fig, stem):
    for extension in ("png", "svg", "pdf"):
        fig.savefig(OUTPUT_DIR / f"{stem}.{extension}", bbox_inches="tight")

amplitudes = list(spectra)
nrows = int(np.ceil(len(amplitudes)/2))
all_fig, axes = plt.subplots(nrows, 2, figsize=(13, 3.5*nrows),
                            squeeze=False, layout="constrained")
for ax, amplitude in zip(axes.flat, amplitudes):
    draw_trace(ax, amplitude)
for ax in list(axes.flat)[len(amplitudes):]:
    ax.set_visible(False)
export(all_fig, "rabi_all_amplitudes")
plt.show()

max_amplitude = max(spectra)
if max_amplitude in fits:
    max_fig, max_ax = plt.subplots(figsize=(11.5, 6.5), layout="constrained")
    draw_trace(max_ax, max_amplitude)
    max_ax.legend(frameon=False)
    export(max_fig, "rabi_max_amplitude")
    plt.show()
    maximum = fit_table.loc[max_amplitude]
    print(f"Maximum measured amplitude: {max_amplitude:g}%\n"
          f"Rabi frequency: {maximum.rabi_mhz:.4f} ± {maximum.rabi_error_mhz:.4f} MHz\n"
          f"π duration: {maximum.pi_ns:.2f} ± {maximum.pi_error_ns:.2f} ns")
else:
    print("Maximum-amplitude fit rejected; inspect its trace above.")
''')
md(r'''## Microwave setting versus Rabi frequency
At fixed impedance and linear gain, relative power is $P/P_{100}=(A/100)^2$ and ideal Rabi frequency scales with $\sqrt P$. Here the response saturates, so fit the empirical curve
$$\nu_R(P)=\nu_\infty[1-\exp(-\sqrt{P/P_{100}}/a_s)].$$
This is a descriptive calibration fit, not a measurement of absolute power or a microscopic saturation mechanism. It is shown only over the measured range. The inferred π durations assume the time sweeps were resonant; off-resonant oscillations give a generalized Rabi frequency.''')
code(r'''def power_response(relative_power, limiting_mhz, amplitude_scale):
    return limiting_mhz * (1-np.exp(-np.sqrt(relative_power)/amplitude_scale))
if len(fit_table) < 3:
    raise ValueError("At least three accepted amplitude fits are needed for the power curve")
power = fit_table.relative_power.to_numpy()
frequency = fit_table.rabi_mhz.to_numpy()
uncertainty = fit_table.rabi_error_mhz.to_numpy()
if not np.all(np.isfinite(uncertainty) & (uncertainty > 0)):
    raise ValueError("Nonpositive or nonfinite frequency uncertainty")
power_params, power_cov = curve_fit(power_response, power, frequency,
    sigma=uncertainty, absolute_sigma=True, p0=[frequency.max()*1.1, 0.5],
    bounds=([0, 0.001], [100*frequency.max(), 100]), maxfev=20000)
power_errors = np.sqrt(np.diag(power_cov))
power_residual = frequency-power_response(power, *power_params)
power_r2 = 1-np.sum(power_residual**2)/np.sum((frequency-frequency.mean())**2)
reduced_chi2 = np.sum((power_residual/uncertainty)**2)/(len(power)-len(power_params))
power_fig, (pax, aax) = plt.subplots(1, 2, figsize=(13, 5.8), layout="constrained")
grid = np.linspace(power.min(), power.max(), 500)
for ax, measured_x, fine_x, xlabel in [
    (pax, power, grid, "Relative microwave power (P/P₁₀₀)"),
    (aax, fit_table.index.to_numpy(), 100*np.sqrt(grid), "OPX microwave amplitude (%)")]:
    ax.errorbar(measured_x, frequency, yerr=uncertainty, fmt="o", ms=7,
                capsize=4, color=TEAL, label="Refitted Rabi frequency")
    ax.plot(fine_x, power_response(grid, *power_params), color=CORAL, lw=2.5,
            label="Empirical saturation fit")
    for px, fy, pi_ns in zip(measured_x, frequency, fit_table.pi_ns):
        ax.annotate(f"π: {pi_ns:.1f} ns", (px, fy), xytext=(0, -20),
                    textcoords="offset points", ha="center", fontsize=9, color="#64748B")
    ax.set(xlabel=xlabel, ylabel="Rabi frequency, Ω/2π (MHz)")
    ax.grid(axis="y", color="#E8EEF3")
    ax.legend(frameon=False, fontsize=10)
power_fig.suptitle("SnV · microwave drive calibration", fontsize=22)
export(power_fig, "rabi_power_calibration")
plt.show()
print(f"Power curve R² = {power_r2:.4f}; reduced χ² = {reduced_chi2:.2f}")
if reduced_chi2 > 2:
    print("The empirical curve's deviations exceed the statistical error bars; do not interpret its parameter errors as total calibration uncertainty.")
display(pd.DataFrame({"value": power_params, "standard_error": power_errors},
                     index=["limiting_frequency_mhz", "amplitude_scale"]))
summary = {"source_run": str(DATA_DIR), "model": "A sin²(pi frequency_MHz time_us); zero phase and baseline",
    "power_model": "nu_inf * (1 - exp(-sqrt(relative_power)/amplitude_scale))",
    "power_parameters": power_params.tolist(), "power_errors": power_errors.tolist(),
    "power_r_squared": float(power_r2), "power_reduced_chi_squared": float(reduced_chi2),
    "failed_time_fits": failures}
(OUTPUT_DIR / "fit_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
print(f"Figures and tables saved in {OUTPUT_DIR}")
''')
nb = nbf.v4.new_notebook(cells=cells, metadata={"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}})
nbf.validate(nb)
nbf.write(nb, 'jupyternotebooks/SnV/automated_rabi_refit.ipynb')

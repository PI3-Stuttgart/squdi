import nbformat as nbf
cells=[]
def md(s): cells.append(nbf.v4.new_markdown_cell(s))
def code(s): cells.append(nbf.v4.new_code_cell(s))
md(r'''# SnV · Ramsey coherence analysis
Measurement: **20261008-h20m26s45_Ramsey_new**.

The sequence is π/2 → variable delay τ → ±X π/2 → spin readout. Analyze each initial state separately. Subtract the paired ±X readouts to suppress their common baseline; do not treat this uncorrected readout contrast as state fidelity.

Fit $C(\tau)=b+A\exp[-(\tau/T_2^*)^n]\cos(2\pi f_R\tau+\phi)$, comparing **n = 1** (exponential) and **n = 2** (Gaussian). Select the model using AICc, then inspect residuals and parameter bounds. A free phase is appropriate here: finite pulses and timing offsets can shift Ramsey phase. This does not impose the earlier zero-phase Rabi constraint.

Extractable quantities: Ramsey dephasing time T₂*, oscillation frequency, initial contrast, baseline and phase. The oscillation frequency can represent the magnitude of drive detuning for a single isolated transition without an imposed phase ramp. Its sign is not determined by these cosine traces, and spin coupling can also produce oscillations/beating. Ramsey measures T₂*, not echo T₂ or T₁. [Ramsey characterization](https://qiskit-community.github.io/qiskit-experiments/dev/manuals/characterization/t2ramsey.html); [microwave SnV coherence study](https://doi.org/10.1103/PhysRevX.13.041037).

`results.json` contains the measured analyzed signal; acquisition arrays remain in `traces/`. This notebook does not change postselection or the source files. The saved program uses `align_before=True` and finite-duration gates; τ is the requested delay, not a verified pulse-center separation. Gaussian noise width or linewidth interpretations require the corresponding noise assumptions.''')
code(r'''from pathlib import Path
import json
import warnings
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.optimize import curve_fit
from scipy.signal import lombscargle
from IPython.display import display

DATA_DIR = Path(r"F:\Data\NuclearOps\Qinu\Ramsey_new\20261008-h20m26s45_Ramsey_new")
OUTPUT_DIR = Path.cwd() / "ramsey_analysis_exports" / DATA_DIR.name
BOOTSTRAP_REPEATS = 100
RNG = np.random.default_rng(20261008)
with (DATA_DIR / "results.json").open(encoding="utf-8") as stream:
    raw = pd.DataFrame(json.load(stream)["data"])
required = {"tau", "result_0", "init_state", "last_pulse", "sweeps"}
if not required.issubset(raw.columns):
    raise ValueError(f"Missing columns: {required-set(raw.columns)}")
valid = np.isfinite(raw.tau) & np.isfinite(raw.result_0)
if "events" in raw:
    valid &= raw.events.gt(0)
data = raw.loc[valid].copy()
for name in ("SSR_state", "click_channel", "MW_f"):
    if name in data and data[name].nunique() > 1:
        raise ValueError(f"Select one {name} setting before combining rows")
coverage = data.groupby(["init_state", "last_pulse"]).agg(
    rows=("tau", "size"), delays=("tau", "nunique"), sweeps=("sweeps", "nunique"))
display(coverage)
print(f"Loaded {len(raw)} rows; retained {len(data)} finite rows with valid events")
print(f"Delay range: {data.tau.min()/1000:g}–{data.tau.max()/1000:g} µs")
if "local_oscillator_freq" in data:
    print("Recorded local oscillator (MHz):", data.local_oscillator_freq.unique())
display(data[[c for c in ["mw_mixing_frequency", "local_oscillator_freq"] if c in data]].drop_duplicates())
print((DATA_DIR / "meas_code.py").read_text(encoding="utf-8").split("#### Ramsey ###")[1].split("###")[0])
''')
md('## Phase-cycle and sweep diagnostics\nFor each state and sweep form C = p(+X) − p(−X) at the same τ. Only matched pairs are retained. States are fitted independently, preserving their opposite signs. Error bars are the standard error across sweeps; with few sweeps they are imprecise. Equal weighting is used for model comparison.')
code(r'''paired, spectra = {}, {}
for state, rows in data.groupby("init_state"):
    values = rows.groupby(["sweeps", "tau", "last_pulse"]).result_0.mean().unstack("last_pulse")
    if not {"x", "-x"}.issubset(values.columns):
        raise ValueError(f"State {state} lacks both ±X readouts")
    matched = values[["x", "-x"]].dropna()
    contrast = (matched["x"]-matched["-x"]).unstack("sweeps").sort_index()
    paired[state] = contrast
    spectra[state] = pd.DataFrame({"mean": contrast.mean(axis=1),
        "sem": contrast.sem(axis=1), "n_sweeps": contrast.count(axis=1)})
    print(f"{state}: {len(matched)} paired points; {contrast.shape[1]} sweeps; "
          f"{len(values)-len(matched)} unmatched rows removed")
    if contrast.shape[1] < 5:
        print("Few independent sweeps: bootstrap intervals describe limited repeatability, not all systematic errors.")
''')
md(r'''## Compare decay models
Use multiple frequency and coherence-time starting guesses. AICc compares equally weighted fits to the same data with five parameters each. ΔAICc < 2 gives little evidence for a preferred envelope. T₂* is the 1/e time of the fitted envelope. Reject interpretation when the fit reaches a search bound, the scan does not show enough decay, or residuals retain oscillations.''')
code(r'''def model_for(exponent):
    def model(t, baseline, amplitude, t2_us, frequency_mhz, phase):
        return baseline+amplitude*np.exp(-(np.asarray(t)/t2_us)**exponent)*np.cos(2*np.pi*frequency_mhz*np.asarray(t)+phase)
    return model

results = {}
comparison = []
for state, spectrum in spectra.items():
    t = spectrum.index.to_numpy(dtype=float)/1000
    y = spectrum["mean"].to_numpy()
    if len(t) < 12 or np.ptp(y) < 1e-8:
        raise ValueError(f"Insufficient varying signal for {state}")
    span, step = np.ptp(t), np.min(np.diff(t))
    # Conservative frequency search below the limit set by the largest gap.
    low_f, high_f = 0.01/span, 0.45/np.max(np.diff(t))
    frequencies = np.linspace(low_f, high_f, 1600)
    power = lombscargle(t-t.min(), y-y.mean(), 2*np.pi*frequencies)
    peak_indices = np.argsort(power)[-10:]
    bounds = ([-1, 0, step/4, low_f, -2*np.pi], [1, 2, 100*span, high_f, 2*np.pi])
    for exponent in (1, 2):
        model = model_for(exponent)
        candidates = []
        for f in frequencies[peak_indices]:
            for t2_guess in (span/4, span, 4*span):
                for phase in (0, np.pi):
                    try:
                        p, cov = curve_fit(model, t, y,
                            p0=[np.mean(y), np.ptp(y)/2, t2_guess, f, phase],
                            bounds=bounds, maxfev=15000)
                        sse = np.sum((y-model(t, *p))**2)
                        candidates.append((sse, p, cov))
                    except (RuntimeError, ValueError):
                        pass
        if not candidates:
            raise RuntimeError(f"No converged model for {state}, n={exponent}")
        sse, p, cov = min(candidates, key=lambda item: item[0])
        n, k = len(y), len(p)
        aicc = n*np.log(max(sse/n, np.finfo(float).tiny))+2*k+2*k*(k+1)/(n-k-1)
        r2 = 1-sse/np.sum((y-y.mean())**2)
        results[state, exponent] = dict(params=p, covariance=cov, aicc=aicc,
            r2=r2, bounds=bounds, t=t, y=y, model=model)
        comparison.append(dict(state=state, exponent=exponent, T2star_us=p[2],
            ramsey_mhz=p[3], r_squared=r2, AICc=aicc))
comparison = pd.DataFrame(comparison)
comparison["delta_AICc"] = comparison.AICc-comparison.groupby("state").AICc.transform("min")
display(comparison)
selected = {state: min((1,2), key=lambda exponent: results[state, exponent]["aicc"]) for state in spectra}
''')
md('## Parameter uncertainty and identifiability\nReport local fit errors and resample whole paired sweeps to preserve correlations between delays. Bootstrap intervals use the selected envelope, and do not include model-choice uncertainty, pulse calibration errors, or unmeasured drift. Repeated copies of the same sweep can occur in a bootstrap sample. The frequency sign remains undetermined.')
code(r'''parameter_rows, diagnostic_messages = [], []
bootstrap_draws = {}
for state, exponent in selected.items():
    result = results[state, exponent]
    p, model, bounds = result["params"], result["model"], result["bounds"]
    error = np.sqrt(np.maximum(np.diag(result["covariance"]), 0))
    pivot = paired[state]
    samples = []
    for _ in range(BOOTSTRAP_REPEATS):
        indices = RNG.integers(0, pivot.shape[1], pivot.shape[1])
        mean = pivot.iloc[:, indices].mean(axis=1).to_numpy()
        try:
            bp, _ = curve_fit(model, result["t"], mean, p0=p, bounds=bounds, maxfev=6000)
            samples.append(bp)
        except (RuntimeError, ValueError):
            pass
    samples = np.asarray(samples)
    bootstrap_draws[state] = samples
    intervals = np.percentile(samples, [2.5,97.5], axis=0) if len(samples) >= 20 else np.full((2,5), np.nan)
    for i, (name, unit) in enumerate(zip(["baseline", "amplitude", "T2star", "Ramsey_frequency", "phase"],
                                        ["contrast", "contrast", "µs", "MHz", "rad"])):
        parameter_rows.append(dict(state=state, model="Gaussian" if exponent==2 else "exponential",
            parameter=name, value=p[i], local_error=error[i],
            bootstrap_lower=intervals[0,i], bootstrap_upper=intervals[1,i], unit=unit))
    messages = []
    if np.any(np.isclose(p, bounds[0], atol=1e-4)) or np.any(np.isclose(p, bounds[1], atol=1e-4)):
        messages.append("Parameter reaches a search bound")
    if p[2] > result["t"].max() or error[2] > 0.5*p[2]:
        messages.append("T2* is weakly constrained: extend the delay range")
    if p[3]*np.ptp(result["t"]) < 1:
        messages.append("Less than one oscillation: frequency and envelope may be confounded")
    if result["r2"] < 0.7:
        messages.append("Poor single-frequency fit: inspect beating, drift and residuals")
    if abs(results[state,1]["aicc"]-results[state,2]["aicc"]) < 2:
        messages.append("Envelope choice is inconclusive (ΔAICc < 2)")
    diagnostic_messages.append(dict(state=state, messages=messages))
    print(f"{state}: selected n={exponent}; T₂*={p[2]:.4g} ± {error[2]:.2g} µs; "
          f"|f_R|={p[3]:.4g} ± {error[3]:.2g} MHz; R²={result['r2']:.3f}")
    for message in messages:
        print("  "+message)
parameters = pd.DataFrame(parameter_rows)
display(parameters)
''')
md('## Presentation plots and residual checks\nRaw readouts are shown before phase cycling. Fitted curves extend to zero delay without adding invented zero-delay measurements. The dashed curves show the fitted envelope around its baseline. Sweep overlays help identify drift that averaging can hide.')
code(r'''plt.rcParams.update({"font.family":"sans-serif", "font.sans-serif":["Segoe UI","DejaVu Sans","Arial"],
    "font.size":12, "axes.labelsize":14, "axes.titlesize":18,
    "axes.spines.top":False, "axes.spines.right":False, "axes.edgecolor":"#CBD5E1",
    "text.color":"#243247", "axes.labelcolor":"#243247", "xtick.color":"#64748B", "ytick.color":"#64748B",
    "svg.fonttype":"none", "pdf.fonttype":42, "savefig.dpi":300})
TEAL, CORAL = "#087F8C", "#F07167"
states = list(spectra)
raw_fig, raw_axes = plt.subplots(1,len(states),figsize=(6.5*len(states),4.5),squeeze=False,layout="constrained")
for ax, state in zip(raw_axes.flat, states):
    for pulse,color in [("x",TEAL),("-x",CORAL)]:
        rows = data.loc[(data.init_state==state)&(data.last_pulse==pulse)]
        trace = rows.groupby("tau").result_0.agg(["mean","sem"])
        ax.errorbar(trace.index/1000,trace["mean"],yerr=trace["sem"].fillna(0),fmt="o-",ms=3,
            lw=1,color=color,label=f"Final {pulse.upper()}")
    ax.set(title=f"Initial {state} · measured readouts",xlabel="Ramsey delay τ (µs)",ylabel="Readout probability")
    ax.legend(frameon=False)
    ax.grid(axis="y",color="#E8EEF3")
plt.show()

fit_fig, axes = plt.subplots(2,len(states),figsize=(6.5*len(states),8),squeeze=False,
                            gridspec_kw={"height_ratios":[3,1]},layout="constrained")
for column,state in enumerate(states):
    exponent=selected[state]
    result=results[state,exponent]
    p=result["params"]
    t=result["t"]
    ax,dax=axes[:,column]
    ax.errorbar(t,spectra[state]["mean"],yerr=spectra[state]["sem"].fillna(0),fmt="o",ms=4,
        color=TEAL,ecolor="#8CC8CE",label="Phase-cycled data")
    fine=np.linspace(0,t.max(),2000)
    ax.plot(fine,result["model"](fine,*p),color=CORAL,lw=2.5,label="Gaussian fit" if exponent==2 else "Exponential fit")
    envelope=p[1]*np.exp(-(fine/p[2])**exponent)
    ax.plot(fine,p[0]+envelope,"--",color="#94A3B8",lw=1)
    ax.plot(fine,p[0]-envelope,"--",color="#94A3B8",lw=1)
    ax.set(title=f"Initial {state} · T₂* = {p[2]:.3g} µs\nRamsey frequency = {p[3]:.3g} MHz",
           ylabel="Phase-cycled readout contrast")
    ax.legend(frameon=False,fontsize=10)
    ax.grid(axis="y",color="#E8EEF3")
    ax.set_xlim(0,t.max())
    dax.axhline(0,color="#94A3B8",lw=1)
    dax.plot(t,result["y"]-result["model"](t,*p),"o",ms=3,color=TEAL)
    dax.set(xlabel="Ramsey delay τ (µs)",ylabel="Residual")
    dax.grid(axis="y",color="#E8EEF3")
plt.show()

sweep_fig,sweep_axes=plt.subplots(1,len(states),figsize=(6.5*len(states),4.5),squeeze=False,layout="constrained")
for ax,state in zip(sweep_axes.flat,states):
    for sweep in paired[state]:
        ax.plot(paired[state].index/1000,paired[state][sweep],lw=1,alpha=0.65,label=f"Sweep {sweep}")
    ax.set(title=f"Initial {state} · repeatability",xlabel="Ramsey delay τ (µs)",ylabel="Phase-cycled contrast")
    ax.legend(frameon=False,fontsize=9)
plt.show()
''')
code(r'''OUTPUT_DIR.mkdir(parents=True,exist_ok=True)
for fig,stem in [(raw_fig,"ramsey_raw_readouts"),(fit_fig,"ramsey_coherence_fit"),(sweep_fig,"ramsey_sweep_repeatability")]:
    for extension in ("png","svg","pdf"):
        fig.savefig(OUTPUT_DIR/f"{stem}.{extension}",bbox_inches="tight")
comparison.to_csv(OUTPUT_DIR/"model_comparison.csv",index=False)
parameters.to_csv(OUTPUT_DIR/"fit_parameters.csv",index=False)
for state,spectrum in spectra.items():
    spectrum.to_csv(OUTPUT_DIR/f"phase_cycled_{state}.csv",index_label="tau_ns")
summary={"source_run":str(DATA_DIR),"selected_exponents":selected,
         "uncertainty_method":"local covariance and whole-sweep bootstrap",
         "bootstrap_repeats":BOOTSTRAP_REPEATS,"diagnostics":diagnostic_messages,
         "notes":"Ramsey frequency sign is undetermined; timing uses requested tau; no readout correction"}
(OUTPUT_DIR/"analysis_summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
print(f"Exports saved to {OUTPUT_DIR.resolve()}")
''')
nb=nbf.v4.new_notebook(cells=cells,metadata={"kernelspec":{"display_name":"Python 3","language":"python","name":"python3"}})
nbf.validate(nb)
nbf.write(nb,'jupyternotebooks/SnV/ramsey_coherence_analysis.ipynb')

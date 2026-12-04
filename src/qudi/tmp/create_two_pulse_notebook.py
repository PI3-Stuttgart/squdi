from pathlib import Path
import json
cells=[]
def md(s):cells.append(dict(cell_type='markdown',metadata={},source=s.splitlines(True)))
def code(s):cells.append(dict(cell_type='code',metadata={},source=s.splitlines(True),outputs=[],execution_count=None))
md('''# Two optical pulses: histogram, Gaussian widths and fluorescence lifetimes

Load the cumulative TimeTagger histogram from the selected run. Fit each prompt with a **bin-integrated Gaussian + constant**, and each post-prompt fluorescence tail with a **bin-integrated exponential + constant**, using Poisson likelihood (including zero bins).

Both histogram plots use a **logarithmic x axis** in ns from the saved histogram reference. Zero time is omitted from plotting, not from the loaded data. Fits are performed on the original linear-time bins. Widths include detector/timing response; these are not deconvolved optical pulse widths. Fits use separate windows and are not one combined physical pulse-response model. This cumulative histogram is not SSR/CSR postselected and may include preparation/warm-up counts.
''')
code(r'''from pathlib import Path

DATA_DIR = Path(r"F:\Data\NuclearOps\Qinu\optical_two_pulse_histogram\20261125-h10m06s24_optical_two_pulse_histogram")
HISTOGRAM_FILE = DATA_DIR / "histogram.npz"
PROMPT_SEARCH_WINDOWS_NS = ((338.0, 347.0), (394.0, 403.0))  # None: strongest two peaks.
PROMPT_FIT_HALF_WIDTH_NS = 2.0
DECAY_OFFSETS_NS = (3.0, 30.0)  # Relative to each fitted Gaussian center.
# Optional absolute overrides, in pulse order; None uses automatic windows.
GAUSSIAN_FIT_WINDOWS_NS = None
DECAY_FIT_WINDOWS_NS = None
OVERVIEW_XLIM_NS = (1.0, 600.0)
ZOOM_XLIM_NS = (330.0, 440.0)
LOG_Y = False  # X is logarithmic regardless of this setting.
SAVE_OUTPUT = True
OUTPUT_DIR = Path.cwd() / "optical_two_pulse_histogram_analysis" / DATA_DIR.name
''')
code('''import json
import warnings
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import least_squares
from scipy.signal import find_peaks
from scipy.special import erf, xlogy
from matplotlib.ticker import ScalarFormatter
from IPython.display import display

with np.load(HISTOGRAM_FILE, allow_pickle=False) as saved:
    time_ns = np.asarray(saved["time_s"], dtype=float)*1e9
    counts = np.asarray(saved["counts"], dtype=float)
    metadata = json.loads(str(saved["metadata_json"]))
if time_ns.ndim != 1 or counts.shape != time_ns.shape or len(time_ns) < 10:
    raise ValueError("Expected a one-dimensional saved histogram.")
if not np.isfinite(time_ns).all() or not np.isfinite(counts).all() or (counts < 0).any():
    raise ValueError("Histogram values must be finite, with nonnegative counts.")
bin_ns = float(np.median(np.diff(time_ns)))
if bin_ns <= 0 or not np.allclose(np.diff(time_ns), bin_ns):
    raise ValueError("Expected uniformly spaced histogram bins.")
left_edges, right_edges = time_ns-bin_ns/2, time_ns+bin_ns/2
print(f"{DATA_DIR.name}: {int(counts.sum()):,} histogram photons; bin width {bin_ns:g} ns.")
print(f"Detector {metadata.get('Histogram Channel')}; reference {metadata.get('Trigger Channel')} "
      f"({metadata.get('Trigger Name', 'unknown')}); elapsed {metadata.get('Elapsed Time (s)', float('nan')):.1f} s.")

smooth = gaussian_filter1d(counts, max(.3/bin_ns, .5))
if PROMPT_SEARCH_WINDOWS_NS is None:
    peaks, properties = find_peaks(smooth, distance=max(1, round(20/bin_ns)),
        prominence=max(1., .02*smooth.max()))
    if len(peaks) < 2:
        raise ValueError("Set PROMPT_SEARCH_WINDOWS_NS to the two prompt regions.")
    seeds = sorted(time_ns[peaks[np.argsort(properties['prominences'])[-2:]]])
else:
    seeds = []
    for lo, hi in PROMPT_SEARCH_WINDOWS_NS:
        indices = np.flatnonzero((time_ns >= lo) & (time_ns <= hi))
        if not len(indices) or counts[indices].sum() == 0:
            raise ValueError(f"No prompt counts in {lo, hi} ns.")
        seeds.append(float(time_ns[indices[np.argmax(smooth[indices])]]))
    if seeds[0] >= seeds[1]:
        raise ValueError("Prompt search windows must be in pulse order.")
print("Initial prompt locations (ns):", seeds)
''')
code('''FWHM_FACTOR = 2*np.sqrt(2*np.log(2))

def fit_component(kind, window):
    lo, hi = map(float, window)
    if not np.isfinite([lo, hi]).all() or not time_ns[0] <= lo < hi <= time_ns[-1]:
        raise ValueError(f"Invalid {kind} fit window: {window}")
    keep = (time_ns >= lo) & (time_ns <= hi)
    x, y = time_ns[keep], counts[keep]
    lower_edges, upper_edges = left_edges[keep], right_edges[keep]
    if len(y) < 8 or y.sum() < 20:
        raise ValueError(f"Too few bins/photons in {kind} window {window}; widen the window or acquire more data.")
    span = hi-lo
    baseline0 = max(float(np.percentile(y, 15))/bin_ns, .001)
    amplitude0 = max(float(y.max())/bin_ns-baseline0, 1.)
    if kind == "Gaussian":
        initial = [amplitude0, x[np.argmax(y)], min(.6, span/4), baseline0]
        bounds = ([0, lo, bin_ns/10, 0], [np.inf, hi, span/2, np.inf])
        def integral(p):
            amplitude, center, sigma, baseline = p
            return amplitude*sigma*np.sqrt(np.pi/2)*(erf((upper_edges-center)/(np.sqrt(2)*sigma))-
                erf((lower_edges-center)/(np.sqrt(2)*sigma))) + baseline*(upper_edges-lower_edges)
        def density(t, p):
            amplitude, center, sigma, baseline = p
            return amplitude*np.exp(-.5*((np.asarray(t)-center)/sigma)**2)+baseline
        width_index = 2
    else:
        initial = [amplitude0, min(7., span/2), baseline0]
        bounds = ([0, bin_ns/10, 0], [np.inf, 10*span, np.inf])
        def integral(p):
            amplitude, lifetime, baseline = p
            return amplitude*lifetime*(np.exp(-(lower_edges-lo)/lifetime)-
                np.exp(-(upper_edges-lo)/lifetime)) + baseline*(upper_edges-lower_edges)
        def density(t, p):
            amplitude, lifetime, baseline = p
            return amplitude*np.exp(-(np.asarray(t)-lo)/lifetime)+baseline
        width_index = 1
    def residual(p):
        expected = np.maximum(integral(p), 1e-12)
        return np.sign(y-expected)*np.sqrt(np.maximum(2*(xlogy(y, y/expected)-y+expected), 0))
    result = least_squares(residual, initial, bounds=bounds, max_nfev=10000)
    covariance = np.linalg.pinv(result.jac.T @ result.jac)
    se = np.sqrt(np.maximum(np.diag(covariance), 0))
    width = result.x[width_index]
    reliable = bool(result.success and np.linalg.matrix_rank(result.jac) == len(result.x)
        and width > bounds[0][width_index]*1.01 and width < bounds[1][width_index]*.99)
    if not reliable:
        warnings.warn(f"{kind} fit in {window} is poorly constrained.")
    return dict(kind=kind, window_ns=(lo, hi), params=result.x, covariance=covariance, se=se,
        density=density, reliable=reliable,
        deviance_reduced=float(np.sum(result.fun**2)/(len(y)-len(result.x))))

fits, rows = {}, []
for index, seed in enumerate(seeds):
    name = f"Pulse {index+1}"
    gaussian_window = (GAUSSIAN_FIT_WINDOWS_NS[index] if GAUSSIAN_FIT_WINDOWS_NS is not None
                       else (seed-PROMPT_FIT_HALF_WIDTH_NS, seed+PROMPT_FIT_HALF_WIDTH_NS))
    gaussian = fit_component("Gaussian", gaussian_window)
    center = gaussian['params'][1]
    decay_window = (DECAY_FIT_WINDOWS_NS[index] if DECAY_FIT_WINDOWS_NS is not None
                    else tuple(center+offset for offset in DECAY_OFFSETS_NS))
    if index == 0 and decay_window[1] >= seeds[1]-PROMPT_FIT_HALF_WIDTH_NS:
        raise ValueError("First decay-fit window overlaps the second prompt; shorten its end offset.")
    decay = fit_component("Exponential", decay_window)
    fits[name] = dict(gaussian=gaussian, decay=decay)
    rows.append(dict(pulse=name, center_ns=center, center_se_ns=gaussian['se'][1],
        fwhm_ns=FWHM_FACTOR*gaussian['params'][2], fwhm_se_ns=FWHM_FACTOR*gaussian['se'][2],
        lifetime_ns=decay['params'][1], lifetime_se_ns=decay['se'][1],
        gaussian_deviance_reduced=gaussian['deviance_reduced'], decay_deviance_reduced=decay['deviance_reduced'],
        gaussian_reliable=gaussian['reliable'], decay_reliable=decay['reliable']))
summary = pd.DataFrame(rows).set_index('pulse')
separation_ns = float(summary.center_ns.iloc[1]-summary.center_ns.iloc[0])
separation_se_ns = float(np.hypot(*summary.center_se_ns))
display(summary.round(4))
print(f"Peak separation: {separation_ns:.3f} +/- {separation_se_ns:.3f} ns (local 1 SE).")
print("FWHM and lifetime errors are local fit uncertainties; timing response and model bias are not included.")
''')
code('''fig, axes = plt.subplots(2, 1, figsize=(12, 9), constrained_layout=True)
positive = time_ns > 0
colors = ("#4477AA", "#EE7733")
for ax, limits, title in zip(axes, (OVERVIEW_XLIM_NS, ZOOM_XLIM_NS),
                            ("Full histogram", "Two-pulse zoom")):
    if limits[0] <= 0 or limits[1] <= limits[0]:
        raise ValueError("Logarithmic x-axis limits must be positive and increasing.")
    ax.step(time_ns[positive], counts[positive], where='mid', color='0.4', linewidth=1., label='Histogram counts')
    for color, (name, components) in zip(colors, fits.items()):
        row = summary.loc[name]
        for key, linestyle in [('gaussian', '--'), ('decay', '-')]:
            fit = components[key]
            grid = np.linspace(*fit['window_ns'], 500)
            note = (f"{name} Gaussian: FWHM {row.fwhm_ns:.2f} +/- {row.fwhm_se_ns:.2f} ns"
                if key == 'gaussian' else f"{name} decay: tau {row.lifetime_ns:.2f} +/- {row.lifetime_se_ns:.2f} ns")
            if not fit['reliable']:
                note += ' [poorly constrained]'
            ax.plot(grid, fit['density'](grid, fit['params'])*bin_ns, color=color, linestyle=linestyle,
                    linewidth=2, label=note)
            ax.axvspan(*fit['window_ns'], color=color, alpha=.05)
    ax.set_xscale('log')
    ax.set(xlim=limits, xlabel='Delay from histogram reference (ns, logarithmic axis)',
           ylabel=f'Counts per {bin_ns:g} ns bin', title=title)
    if LOG_Y:
        ax.set_yscale('log')
        ax.set_ylim(bottom=.3)
    else:
        ax.set_ylim(bottom=0)
    ax.xaxis.set_major_formatter(ScalarFormatter())
    ax.xaxis.set_minor_formatter(ScalarFormatter())
    ax.grid(alpha=.2, which='both')
    ax.legend(fontsize=8, loc='upper right')
fig.suptitle(f"Two optical pulses: {DATA_DIR.name}\\nPeak separation {separation_ns:.2f} +/- {separation_se_ns:.2f} ns", fontsize=12)
display(fig)
plt.close(fig)

if SAVE_OUTPUT:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    summary.to_csv(OUTPUT_DIR/'gaussian_and_decay_fits.csv')
    pd.DataFrame(dict(time_ns=time_ns, counts=counts)).to_csv(OUTPUT_DIR/'histogram_counts.csv', index=False)
    report = dict(data_dir=str(DATA_DIR), histogram_file=str(HISTOGRAM_FILE), histogram_metadata=metadata,
        bin_width_ns=bin_ns, separation_ns=separation_ns, separation_se_ns=separation_se_ns,
        fits={name:{key:{field:(value.tolist() if isinstance(value, np.ndarray) else value)
            for field,value in fit.items() if field != 'density'} for key,fit in components.items()}
            for name,components in fits.items()})
    (OUTPUT_DIR/'fit_parameters.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    for extension in ('png', 'pdf'):
        fig.savefig(OUTPUT_DIR/f'two_pulse_histogram_log_x.{extension}', dpi=200)
    print('Saved figures and fit tables to', OUTPUT_DIR.resolve())
''')
nb=dict(cells=cells,metadata=dict(kernelspec=dict(display_name='Python 3',language='python',name='python3'),language_info=dict(name='python',version='3.12')),nbformat=4,nbformat_minor=5)
p=Path('jupyternotebooks/Qinu_stuff/optical_two_pulse_histogram_analysis.ipynb');p.write_text(json.dumps(nb,ensure_ascii=False,indent=1)+'\n',encoding='utf-8')
print('Created',p)

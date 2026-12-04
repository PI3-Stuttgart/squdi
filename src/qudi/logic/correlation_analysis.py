"""Offline spin-photon analysis backing the compact correlation notebook.

No Qudi installation or hardware connection is needed. Only completed, uniquely
matched shot-linked acquisitions are analyzed; raw measurement files are read-only.
"""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile

import numpy as np
import pandas as pd
from matplotlib.ticker import PercentFormatter
from scipy.optimize import least_squares
from scipy.special import xlogy
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks


def _load_helper(name):
    path = Path(__file__).with_name(name + ".py")
    spec = importlib.util.spec_from_file_location("correlation_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shot_histogram_helper = _load_helper("shot_histogram")
compact_recording = shot_histogram_helper.compact_recording
deferred_recordings = _load_helper("deferred_recordings")



def selected_raw_histogram_sources(data_dir, acquisitions):
    directory = Path(data_dir) / "histogram_shots"
    sources = []
    matched_traces = set()
    candidates = sorted(directory.glob("*.npz"))
    # A completed stream can still be present if automatic compact export failed.
    candidates += [p.with_suffix(".ttbin") for p in sorted(directory.glob("*.json"))
                   if not p.with_suffix(".npz").exists()
                   and p.with_suffix(".ttbin").exists()]
    for source in candidates:
        if source.suffix == ".npz":
            with np.load(source, allow_pickle=False) as archive:
                meta = json.loads(str(archive["metadata_json"]))
        else:
            meta = json.loads(source.with_suffix(".json").read_text(encoding="utf-8"))
        if meta.get("status") != "complete":
            continue
        scan_rows = meta.get("scan_rows", [])
        if len(scan_rows) != 1:
            raise ValueError(f"{source.name}: expected exactly one scan row per acquisition")
        scan = scan_rows[0]
        if not {"sweeps", "init_state", "SSR_state"}.issubset(scan):
            raise ValueError(f"{source.name}: missing sweep/preparation/SSR labels")
        matching = np.ones(len(acquisitions), dtype=bool)
        for key, value in scan.items():
            if key in acquisitions:
                matching &= acquisitions[key].eq(value).to_numpy()
        if not matching.any():
            continue
        if matching.sum() != 1:
            raise ValueError(f"{source.name}: cannot uniquely match a retained acquisition")
        if (meta.get("simultaneous_measurements") != 1
                or len(meta.get("analyze_sequence", [])) != 5
                or any(step[3] != 1 or step[5] != 1 for step in meta["analyze_sequence"])):
            raise ValueError(f"{source.name}: expected five single-gate counts per shot")
        matched_trace = str(acquisitions.loc[matching, "trace"].iloc[0])
        if matched_trace in matched_traces:
            raise ValueError(f"Duplicate raw histograms for acquisition {matched_trace}")
        matched_traces.add(matched_trace)
        sources.append((source, meta))
    if not sources:
        raise FileNotFoundError(
            f"No completed shot-linked histograms match the retained acquisitions in {directory}. "
            "Set DATA_DIR at the top to the run with raw histogram_shots data, then rerun. "
            "An accumulated histogram.dat/.npz cannot be SSR/CSR-filtered.")
    missing = set(acquisitions.trace.astype(str)) - matched_traces
    if missing:
        raise FileNotFoundError(
            f"{len(missing)} retained acquisition(s) have no completed raw histogram. "
            "Wait for saving to finish or select sweeps with complete raw data. "
            f"Missing traces: {sorted(missing)}")
    return sources


@contextmanager
def readable_raw_histogram(source, meta):
    if source.suffix == ".npz":
        yield source
        return
    if meta.get('conversion_status')=='pending':
        converted=deferred_recordings.convert_recording(source,meta,kind='shot',
            exclude_ambiguous_references=True)
        if converted['status']=='busy':
            raise RuntimeError(f"{source.name} is being converted by another notebook; rerun after it finishes")
        if 'file' not in converted:
            raise ValueError(f"{source.name} is not a completed recording")
        yield Path(converted['file'])
        return
    counts_path = source.with_suffix(".counts.npy")
    if not counts_path.exists():
        raise FileNotFoundError(f"Missing per-shot counts: {counts_path}")
    # compact_recording deletes its input stream after verification. Work only
    # on temporary copies, so it never changes the original measurement files.
    with tempfile.TemporaryDirectory(prefix="correlation_hist_") as directory:
        copied = Path(directory) / source.name
        for part in source.parent.glob(source.stem + "*.ttbin"):
            suffix = part.name[len(source.stem):-len(".ttbin")]
            if suffix == "" or (suffix.startswith(".") and suffix[1:].isdigit()):
                shutil.copy2(part, Path(directory) / part.name)
        trace = np.load(counts_path, allow_pickle=False)
        try:
            archive = compact_recording(copied, trace, meta, exclude_ambiguous_references=True)
        except ValueError as error:
            scan = meta.get("scan_rows", [{}])[0]
            sweep, projection = scan.get("sweeps", "?"), scan.get("SSR_state", "?")
            raise ValueError(
                f"Cannot reconstruct {source.name} (sweep {sweep}, SSR {projection}): {error}. "
                f"Raw data was preserved. To analyze other sweeps, add {sweep} to DROP_SWEEPS "
                "and rerun the data-loading cell; do not ignore missing synchronization events.") from error
        yield archive


def build_collection_event_cache(sources, views_ns, bin_width_ps=None):
    entries, geometry = [], None
    for source, meta in sources:
        with readable_raw_histogram(source, meta) as archive:
            data = shot_histogram_helper.load_shot_events(archive)
        recorded_meta = data["metadata"]
        width = int(bin_width_ps if bin_width_ps is not None else recorded_meta["bin_width_ps"])
        bins = int(recorded_meta["number_of_bins"])
        if width <= 0 or bins <= 0:
            raise ValueError("Histogram bin width and number of bins must be positive")
        current = (width, bins, recorded_meta["detector_channel"], recorded_meta["histogram_trigger_channel"])
        if geometry is not None and current != geometry:
            raise ValueError("Histogram binning/channels differ between acquisitions")
        geometry = current
        low = min(0, *(int(round(view[0] * 1000)) for view in views_ns.values()))
        high = max(width * bins, *(int(round(view[1] * 1000)) for view in views_ns.values()))
        # Retain every shot's three count values, but only photons that can enter
        # the GUI histogram or the allowed drag ranges. No threshold cuts here.
        keep = (data["delay_ps"] >= low) & (data["delay_ps"] < high)
        reference_valid = data["reference_valid"]
        # Exclude ambiguous shots from photons, SSR/CSR histograms, denominators
        # and optimization alike, preserving zero-photon shots with valid timing.
        shot_counts = np.ascontiguousarray(data["shot_counts"][reference_valid][:, [0, 3, 4]])
        remap = np.cumsum(reference_valid, dtype=np.int64) - 1
        index_type = np.int32 if len(shot_counts) <= np.iinfo(np.int32).max else np.int64
        indices = remap[data["shot_index"][keep]].astype(index_type, copy=True)
        delays = data["delay_ps"][keep].astype(np.int64, copy=True)
        hist_bins = np.full(len(delays), -1, dtype=np.int64)
        in_histogram = (delays >= 0) & (delays < width * bins)
        hist_bins[in_histogram] = delays[in_histogram] // width
        for values in (shot_counts, indices, delays, hist_bins):
            values.setflags(write=False)
        scan = recorded_meta["scan_rows"][0]
        if scan["SSR_state"] not in ("e1", "e2"):
            raise ValueError("Unknown SSR projection in cached acquisition")
        entries.append(dict(file=source.name, sweep=scan["sweeps"], state=scan["SSR_state"],
            recorded_shots=len(reference_valid), excluded_reference_shots=int((~reference_valid).sum()),
            missing_reference_shots=recorded_meta.get("missing_reference_shots", 0),
            duplicate_reference_shots=recorded_meta.get("duplicate_reference_shots", 0),
            shot_counts=shot_counts, shot_index=indices, delay_ps=delays,
            hist_bins=hist_bins, range_ps=(low, high), version=recorded_meta["version"]))
    if not entries:
        raise ValueError("No completed raw acquisitions to cache")
    memory_bytes = sum(entry[key].nbytes for entry in entries
                       for key in ("shot_counts", "shot_index", "delay_ps", "hist_bins"))
    return dict(entries=entries, time_ns=np.arange(geometry[1]) * geometry[0] / 1000,
                number_of_bins=geometry[1], histogram_key=None, histogram=None,
                memory_bytes=memory_bytes)


def cached_photon_histogram(cache, settings):
    """SSR/CSR-selected histogram, independent of the photon collection windows."""
    thresholds = tuple(float(settings[name]) for name in ("initial_max", "ssr_threshold", "final_min"))
    key = thresholds + (settings.get('full_ssr', False), settings.get('apply_init_cut', True),
                        settings.get('apply_csr_cut', True))
    if not np.isfinite(thresholds).all() or min(thresholds) < 0:
        raise ValueError("Count thresholds must be finite and nonnegative")
    if cache["histogram_key"] == key:
        return cache["histogram"]
    histogram = dict(time_ns=cache["time_ns"], counts=np.zeros(cache["number_of_bins"], dtype=np.int64),
                     accepted_shots=0, recorded_shots=0)
    for entry in cache["entries"]:
        shots, indices, bins = entry["shot_counts"], entry["shot_index"], entry["hist_bins"]
        selected = np.ones(len(shots), dtype=bool)
        if key[4]:
            selected &= shots[:, 0] < key[0]
        if key[5]:
            selected &= shots[:, 2] > key[2]
        if not key[3]:
            selected &= shots[:, 1] > key[1]
        keep = selected[indices] & (bins >= 0)
        histogram["counts"] += np.bincount(bins[keep], minlength=cache["number_of_bins"])
        histogram["accepted_shots"] += int(selected.sum())
        histogram["recorded_shots"] += len(shots)
    cache.update(histogram_key=key, histogram=histogram)
    return histogram


def count_cached_collection_events(cache, windows_ns, settings):
    if set(windows_ns) != {"early", "late"}:
        raise ValueError("Provide early and late collection windows")
    windows_ps = {}
    for name in ("early", "late"):
        limits = np.asarray(windows_ns[name], dtype=float)
        if limits.shape != (2,) or not np.isfinite(limits).all():
            raise ValueError("Collection windows need two finite limits")
        start, stop = (int(round(value * 1000)) for value in limits)
        if start >= stop:
            raise ValueError("Collection windows must have start < stop")
        windows_ps[name] = (start, stop)
    if windows_ps["early"][1] > windows_ps["late"][0]:
        raise ValueError("Collection windows must be ordered and non-overlapping")
    for key in ("initial_max", "final_min", "ssr_threshold", "photon_threshold"):
        if not np.isfinite(settings[key]) or settings[key] < 0:
            raise ValueError("Thresholds must be finite and nonnegative")
    histogram = cached_photon_histogram(cache, settings)
    counts, exposure, rows = np.zeros((2, 2), dtype=np.int64), np.zeros(2, dtype=np.int64), []
    for entry in cache["entries"]:
        low, high = entry["range_ps"]
        if windows_ps["early"][0] < low or windows_ps["late"][1] > high:
            raise ValueError("Window leaves cached range; rerun the editor with wider zoom views")
        if entry["version"] == 1 and windows_ps["early"][0] < 0:
            raise ValueError("Version 1 did not record pre-trigger photons")
        shots, indices, delays = entry["shot_counts"], entry["shot_index"], entry["delay_ps"]
        valid = np.ones(len(shots), dtype=bool)
        if settings.get('apply_init_cut', True):
            valid &= shots[:, 0] < settings['initial_max']
        if settings.get('apply_csr_cut', True):
            valid &= shots[:, 2] > settings['final_min']
        bright = shots[:, 1] > settings["ssr_threshold"]
        window_counts = []
        for name in ("early", "late"):
            start, stop = windows_ps[name]
            inside = (delays >= start) & (delays < stop)
            window_counts.append(np.bincount(indices[inside], minlength=len(shots)))
        early_counts, late_counts = window_counts
        if settings["exactly_one"]:
            early = (early_counts == 1) & (late_counts == 0)
            late = (early_counts == 0) & (late_counts == 1)
        else:
            early_detected = early_counts > settings["photon_threshold"]
            late_detected = late_counts > settings["photon_threshold"]
            early, late = early_detected & ~late_detected, late_detected & ~early_detected
        selected = valid & bright
        observed = [int(np.count_nonzero(selected & mask)) for mask in (early, late)]
        spin = ("e1", "e2").index(entry["state"])
        counts[spin] += observed
        exposure[spin] += int(valid.sum())
        rows.append(dict(file=entry["file"], sweep=entry["sweep"], SSR_state=entry["state"],
            recorded_attempts=int(entry.get('recorded_shots', len(shots))),
            window_photons=int((early_counts[valid]+late_counts[valid]).sum()),
            charge_valid_shots=int(valid.sum()), bright_ssr_shots=int(selected.sum()),
            photon_heralded_shots=int(np.count_nonzero(valid & (early | late))),
            early=observed[0], late=observed[1]))
    return counts, exposure, pd.DataFrame(rows), histogram


def acquisition_rates(acquisitions, duration_s):
    """Attempt throughput and photon yield before final SSR/photon multiplicity cuts."""
    attempts = int(acquisitions.recorded_attempts.sum())
    accepted = int(acquisitions.charge_valid_shots.sum())
    photons = int(acquisitions.window_photons.sum())
    khz = attempts/duration_s/1000 if np.isfinite(duration_s) and duration_s > 0 else float('nan')
    percent = photons/accepted*100 if accepted else float('nan')
    return dict(recorded_attempts=attempts, init_csr_accepted_shots=accepted,
                photons_in_windows=photons, attempts_khz=khz, photons_per_shot_percent=percent,
                definition='Window photon counts / init-CSR accepted shots, before final SSR and photon multiplicity cuts')


def locate_prompt_peaks(time_ns, counts, search_ranges_ns=None, fit_half_width_ns=2.0):
    """Discover two prompt peaks, then jointly fit two Gaussians and one baseline.

    Smoothing only seeds the search. Poisson fits use the original bin counts;
    fitting is restricted to the prompt regions to avoid bias from the long tails.
    """
    time, counts = np.asarray(time_ns, dtype=float), np.asarray(counts, dtype=float)
    if (time.ndim != 1 or time.shape != counts.shape or len(time) < 10
            or not np.isfinite(time).all() or not np.isfinite(counts).all() or (counts < 0).any()
            or counts.max() <= 0 or not np.isfinite(fit_half_width_ns) or fit_half_width_ns <= 0):
        raise ValueError("Two-Gaussian alignment needs a nonempty histogram and a positive fit width")
    step = float(np.median(np.diff(time)))
    if step <= 0 or not np.allclose(np.diff(time), step):
        raise ValueError("Histogram times must be increasing and uniformly spaced")
    smooth = gaussian_filter1d(counts, max(0.35/step, 0.5))
    distance = max(1, int(np.ceil(4*fit_half_width_ns/step)))
    prominence = (max(float(smooth.max())*0.01, 4*np.sqrt(max(float(np.median(counts)), 1)))
                  if search_ranges_ns is None else 0.1)
    peaks, properties = find_peaks(smooth, distance=distance, prominence=prominence)
    if search_ranges_ns is None:
        if len(peaks) < 2:
            raise ValueError("Could not find two prompt peaks; set PROMPT_SEARCH_RANGES_NS to two search intervals")
        chosen = peaks[np.argsort(properties["prominences"])[-2:]]
    else:
        if len(search_ranges_ns) != 2:
            raise ValueError("PROMPT_SEARCH_RANGES_NS needs two ordered, non-overlapping intervals")
        ranges = np.asarray(search_ranges_ns, dtype=float)
        if (ranges.shape != (2, 2) or not np.isfinite(ranges).all()
                or not time[0] <= ranges[0, 0] < ranges[0, 1] <= ranges[1, 0] < ranges[1, 1] <= time[-1]):
            raise ValueError("Prompt search intervals must be ordered and inside the histogram")
        chosen = []
        for low, high in ranges:
            selected = np.flatnonzero((time[peaks] >= low) & (time[peaks] <= high))
            if not len(selected):
                raise ValueError(f"No prompt peak in search interval [{low:g}, {high:g}] ns")
            chosen.append(peaks[selected[np.argmax(properties["prominences"][selected])]])
    seeds = np.sort(time[chosen])
    if seeds[1]-seeds[0] <= 2*fit_half_width_ns:
        raise ValueError("Prompt peaks overlap; narrow PROMPT_FIT_HALF_WIDTH_NS")
    samples, intervals, initial, lower, upper = [], [], [], [], []
    for index, seed in enumerate(seeds):
        low, high = max(time[0], seed-fit_half_width_ns), min(time[-1], seed+fit_half_width_ns)
        if search_ranges_ns is not None:
            low, high = max(low, ranges[index, 0]), min(high, ranges[index, 1])
        mask = (time >= low) & (time <= high)
        x, y = time[mask], counts[mask]
        if len(x) < 5 or y.sum() <= 0:
            raise ValueError("Each Gaussian fit region needs at least five bins and nonzero counts")
        background = max(float(np.min(y)), 0.1)
        samples.append((x, y))
        intervals.append((float(low), float(high)))
        initial.extend([max(float(y.max())-background, 1), seed, min(0.8, (high-low)/4)])
        lower.extend([0, low, step/10])
        upper.extend([np.inf, high, high-low])
    initial.append(max(0.1, float(np.mean([y.min() for _, y in samples]))))
    lower.append(0)
    upper.append(np.inf)

    def model(t, amplitude, center, sigma, baseline):
        return amplitude*np.exp(-0.5*((t-center)/sigma)**2)+baseline

    def residual(parameters):
        chunks = []
        for i, (x, y) in enumerate(samples):
            expected = np.maximum(model(x, *parameters[3*i:3*i+3], parameters[-1]), 1e-12)
            deviance = 2*(xlogy(y, y/expected)-y+expected)
            chunks.append(np.sign(expected-y)*np.sqrt(np.maximum(deviance, 0)))
        return np.concatenate(chunks)

    fitted = least_squares(residual, initial, bounds=(lower, upper), x_scale="jac", max_nfev=1000)
    if not fitted.success or np.any(fitted.active_mask[[1, 2, 4, 5]]):
        raise ValueError("Two-Gaussian alignment did not resolve both centers/widths; adjust the prompt search ranges or fit width")
    centers = fitted.x[[1, 4]]
    if centers[0] >= centers[1]:
        raise ValueError("Fitted early and late peaks must be ordered")
    return dict(centers_ns=dict(zip(("early", "late"), map(float, centers))),
        gaussian_params={name: [*map(float, fitted.x[3*i:3*i+3]), float(fitted.x[-1])]
                         for i, name in enumerate(("early", "late"))},
        fit_windows_ns=dict(zip(("early", "late"), intervals)), shared_baseline=float(fitted.x[-1]),
        search_ranges_ns=None if search_ranges_ns is None else ranges.tolist(),
        fit_half_width_ns=float(fit_half_width_ns))


def plot_window_correlation_chart(statistics, windows_ns, acquisition_time_s, ax):
    """Correct SSR run sizes using heralds, then normalize the four bars to one."""
    ax.clear()
    counts = statistics["counts"]
    percentages = 100 * statistics["bar_probabilities"]
    errors = 100 * statistics["bar_probability_se"]
    valid = statistics["has_bar_probabilities"]
    positions, ideal = np.arange(4), np.array([0, 50, 50, 0])
    ax.bar(positions, percentages, width=0.72, color="#4477AA", label="Measured",
           yerr=errors if valid else None, capsize=4, zorder=3)
    ax.bar(positions, ideal, width=0.82, fill=False, edgecolor="0.2", linestyle="--",
           linewidth=1.5, label="Ideal (0, 50, 50, 0%)", zorder=4)
    if valid:
        for i, (value, error, count) in enumerate(zip(percentages, errors, counts)):
            ax.annotate(f"{value:.1f} +/- {error:.1f}%\nN={count:,}",
                (i, max(value+error, ideal[i])), xytext=(0, 6), textcoords="offset points",
                ha="center", fontsize=10)
    else:
        message = ("Need photon-heralded trials for both SSR settings" if np.any(statistics["bar_denominators"] <= 0)
                   else "No accepted coincidences")
        ax.text(0.5, 0.5, message, transform=ax.transAxes, ha="center")
    fidelity = (f"F_Z (run-normalized) = {100*statistics['bar_fidelity']:.2f} +/- {100*statistics['bar_fidelity_se']:.2f}%"
                if np.isfinite(statistics["bar_fidelity"]) else "Renormalized F_Z unavailable")
    if statistics["has_probabilities"]:
        fidelity += f" | count-based F_Z = {100*statistics['fidelity']:.2f}%"
    fraction = statistics["bar_balance_fraction"]
    if np.isfinite(fraction):
        fidelity += f" | corrected e2:l1 = {100*fraction:.1f}:{100*(1-fraction):.1f}"
    rate = (f"{counts.sum()/acquisition_time_s:.3f} Hz"
            if np.isfinite(acquisition_time_s) and acquisition_time_s > 0 else "rate unavailable")
    ax.set_title(f"Spin-photon correlations | {counts.sum():,} events | {rate}\n{fidelity}\n"
                 f"Early [{windows_ns['early'][0]:.3f}, {windows_ns['early'][1]:.3f}) ns; "
                 f"late [{windows_ns['late'][0]:.3f}, {windows_ns['late'][1]:.3f}) ns", pad=14, fontsize=10)
    if 'acquisition_rates' in statistics:
        metrics = statistics['acquisition_rates']
        text = (f"Attempts: {metrics['attempts_khz']:.3f} kHz | "
                f"Photons/shot: {metrics['photons_per_shot_percent']:.3f}% "
                '(init/CSR accepted; before SSR)')
        ax.set_title(text + '\n' + ax.get_title(), pad=14, fontsize=9)
    ax.set_xticks(positions, [r"$|\mathrm{e},1\rangle$", r"$|\mathrm{e},2\rangle$",
                             r"$|\mathrm{l},1\rangle$", r"$|\mathrm{l},2\rangle$"], fontsize=18)
    m1, m2 = statistics["bar_denominators"][:2]
    ax.set(xlabel=f"e: early, l: late; 1: e1, 2: e2\nPhoton-heralded trials: SSR e1 = {m1:,}; SSR e2 = {m2:,}",
           ylabel="SSR-run-corrected probability (total = 100%)",
           ylim=(0, max(50, float(np.max(percentages+errors)))+25 if valid else 80))
    ax.yaxis.set_major_formatter(PercentFormatter(xmax=100))
    ax.legend(loc="upper center", ncol=2, frameon=False)
    ax.grid(axis="y", alpha=0.2, zorder=0)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)



def plot_full_histogram(editor, xlim_ns=None, log_y=True, normalize=True, title=None):
    """Static continuous-axis overview of the currently applied histogram/fits.

    Reuse the editor's applied result, without reading files, changing controls,
    or refitting. An Agg Figure keeps this separate from the interactive widget.
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    state = editor.get("state", {})
    if (state.get("closed") or not state.get("valid") or state.get("dirty")
            or state.get("pending_windows") or state.get("result") is None):
        raise ValueError("Apply / update the widget before plotting the full histogram")
    result = state["result"]
    histogram = result["histogram"]
    time = np.asarray(histogram["time_ns"], dtype=float)
    counts = np.asarray(histogram["counts"], dtype=float)
    if (time.ndim != 1 or time.shape != counts.shape or not len(time)
            or not np.isfinite(time).all() or not np.isfinite(counts).all()
            or (counts < 0).any() or counts.max() <= 0):
        raise ValueError("Need a nonempty applied photon histogram")
    fits = (result.get("photon_fit") or {}).get("fits", {})
    if any(kind not in fits.get(name, {}) for name in ("Early", "Late") for kind in ("prompt", "decay")):
        raise ValueError("Both prompt and decay fits are required; check the widget fit status and count cuts")
    limits = (float(time[0]), float(time[-1])) if xlim_ns is None else tuple(map(float, xlim_ns))
    if len(limits) != 2 or not np.isfinite(limits).all() or limits[0] >= limits[1]:
        raise ValueError("xlim_ns needs two increasing finite times")
    scale = float(counts.max()) if normalize else 1.0
    centers = {name: float(fits[name]["prompt"]["params"][1]) for name in ("Early", "Late")}
    separation = centers["Late"] - centers["Early"]
    figure = Figure(figsize=(11.5, 5.3), dpi=120, constrained_layout=True)
    FigureCanvasAgg(figure)
    ax = figure.add_subplot(111)
    # Connect recorded positive bins on a log axis; zero counts cannot be logged.
    visible = counts > 0 if log_y else np.ones(len(counts), dtype=bool)
    ax.plot(time[visible], counts[visible]/scale, color="#364958", linewidth=1,
            alpha=0.85, label="SSR/CSR-selected photon histogram", zorder=2)
    colors = {"Early": "#D76D16", "Late": "#7B4EAB"}
    windows = state.get("data_windows", {})
    for name in ("Early", "Late"):
        color, fit = colors[name], fits[name]
        for kind, style in (("prompt", "--"), ("decay", "-")):
            component = fit[kind]
            low, high = component["window"]
            grid = np.linspace(low, high, 500)
            model_time = grid if kind == "prompt" else grid-low
            curve = np.asarray(component["model"](model_time, *component["params"])) / scale
            if kind == "decay":
                lifetime = float(component["params"][1])
                variance = float(component["covariance"][1, 1])
                error = f" +/- {np.sqrt(variance):.2f}" if np.isfinite(variance) and variance >= 0 else ""
                warning = " (at bound)" if component.get("at_bound") else ""
                label = f"{name} decay: lifetime {lifetime:.2f}{error} ns{warning}"
            else:
                label = f"{name} Gaussian"
            ax.plot(grid, curve, color=color, linestyle=style,
                    linewidth=2.4 if kind == "decay" else 1.6, label=label, zorder=4)
        if name.lower() in windows:
            ax.axvspan(*windows[name.lower()], color=color, alpha=0.07, zorder=0)
        ax.axvline(centers[name], color=color, linestyle=":", linewidth=1, alpha=0.8)
    transform = ax.get_xaxis_transform()
    ax.annotate("", xy=(centers["Late"], 0.86), xytext=(centers["Early"], 0.86),
                xycoords=transform, arrowprops=dict(arrowstyle="<->", color="#263445", linewidth=1.5))
    ax.text(np.mean(list(centers.values())), 0.88, f"Pulse separation = {separation:.3f} ns",
            transform=transform, ha="center", va="bottom", fontsize=11,
            bbox=dict(facecolor="white", edgecolor="none", alpha=0.85, pad=3))
    for name, align in (("Early", "left"), ("Late", "right")):
        ax.text(centers[name], 0.80, f"{name}: {centers[name]:.3f} ns", transform=transform,
                ha=align, va="top", fontsize=9, color=colors[name],
                bbox=dict(facecolor="white", edgecolor="none", alpha=0.85, pad=2))
    early, late = (fits[name]["prompt"]["params"] for name in ("Early", "Late"))
    ratio = f"{early[0]/late[0]:.3f}" if late[0] > 0 else "unavailable"
    fwhm = [2*np.sqrt(2*np.log(2))*p[2] for p in (early, late)]
    ax.text(0.02, 0.035, f"Gaussian FWHM: early {fwhm[0]:.2f} ns; late {fwhm[1]:.2f} ns\n"
            f"Gaussian amplitude ratio early/late: {ratio}", transform=ax.transAxes, fontsize=9,
            va="bottom", bbox=dict(facecolor="white", edgecolor="#D7DEE3", alpha=0.9, pad=5))
    if log_y:
        ax.set_yscale("log")
        ax.set_ylim(0.5/scale, counts.max()/scale*2.5)
    else:
        ax.set_ylim(0, counts.max()/scale*1.3)
    ax.set(xlim=limits, xlabel="Delay from histogram trigger (ns)",
           ylabel="Counts / maximum bin count" if normalize else "Photon counts per bin",
           title=title or "Full photon histogram and fitted early/late decays")
    top = ax.secondary_xaxis("top", functions=(lambda x: x-centers["Early"], lambda x: x+centers["Early"]))
    top.set_xlabel("Time from fitted early Gaussian center (ns)")
    ax.grid(alpha=0.17, which="both")
    ax.legend(loc="upper center", bbox_to_anchor=(np.mean(list(centers.values())), 0.72),
              bbox_transform=transform, fontsize=8, framealpha=0.92)
    cuts = result["count_settings"]
    figure.supxlabel(f"Applied cuts: initial SSR < {cuts['initial_max']:g}; readout SSR > {cuts['ssr_threshold']:g}; "
                     f"CSR > {cuts['final_min']:g}. Fits shown only in their fitted regions; errors are 1 SE.", fontsize=9)
    return figure, ax


def fit_histogram_peaks(histogram_time_ns, histogram_counts, peak_windows_ns, max_nfev=1000):
    """Poisson prompt/tail fits with one shared nonnegative Gaussian baseline."""
    hist_fit_time_ns = np.asarray(histogram_time_ns, dtype=float)
    hist_fit_counts = np.asarray(histogram_counts, dtype=float)
    if (hist_fit_time_ns.ndim != 1 or hist_fit_counts.shape != hist_fit_time_ns.shape
            or len(hist_fit_counts) < 5 or not np.isfinite(hist_fit_time_ns).all()
            or not np.isfinite(hist_fit_counts).all() or np.any(hist_fit_counts < 0)):
        raise ValueError("Need matching finite histogram arrays and nonnegative counts")
    hist_fit_scale = float(hist_fit_counts.max())
    if hist_fit_scale <= 0 or len(hist_fit_time_ns) < 5:
        raise ValueError("Load a nonempty histogram with positive counts first")
    hist_bin_ns = float(np.median(np.diff(hist_fit_time_ns)))
    if hist_bin_ns <= 0 or not np.allclose(np.diff(hist_fit_time_ns), hist_bin_ns):
        raise ValueError("Histogram times must be increasing and uniformly spaced")


    def hist_prompt_model(t, amplitude, center, sigma, offset):
        return amplitude * np.exp(-0.5 * ((t - center) / sigma)**2) + offset


    def hist_decay_model(t, amplitude, lifetime, offset):
        return amplitude * np.exp(-t / lifetime) + offset


    def fit_histogram_component(kind, window):
        start, stop = window
        if (not np.isfinite(window).all() or not hist_fit_time_ns[0] <= start < stop <= hist_fit_time_ns[-1]):
            raise ValueError(f"Invalid {kind} fit window: {window}")
        mask = (hist_fit_time_ns >= start) & (hist_fit_time_ns <= stop)
        x, y = hist_fit_time_ns[mask], hist_fit_counts[mask]
        n_params = 4 if kind == "prompt" else 3
        if len(y) <= n_params or y.sum() <= 0:
            raise ValueError(f"{kind} window {window} needs more bins and nonzero counts")
        span = stop - start
        if kind == "prompt":
            model = hist_prompt_model
            background = max(float(y.min()), 0.1)
            initial = [max(float(y.max()) - background, 1), float(x[y.argmax()]), span / 6, background]
            bounds = ([0, start, hist_bin_ns / 10, 0], [np.inf, stop, span, np.inf])
        else:
            model = hist_decay_model
            x = x - start  # amplitude is defined at the selected decay-window start
            background = max(float(np.mean(y[-max(3, len(y) // 10):])), 0.1)
            initial = [max(float(y.max()) - background, 1), span / 5, background]
            bounds = ([0, 1e-6, 0], [np.inf, np.inf, np.inf])

        def residual(parameters):
            expected = np.maximum(model(x, *parameters), 1e-12)
            deviance = 2 * (xlogy(y, y / expected) - y + expected)
            return np.sign(expected - y) * np.sqrt(np.maximum(deviance, 0))

        result = least_squares(residual, initial, bounds=bounds, x_scale="jac", max_nfev=max_nfev)
        if not result.success:
            raise RuntimeError(f"{kind} fit {window} failed: {result.message}")
        params = result.x
        expected = np.maximum(model(x, *params), 1e-12)
        if kind == "prompt":
            a, center, sigma, _ = params
            signal = np.exp(-0.5 * ((x - center) / sigma)**2)
            jacobian = np.column_stack((signal, a * signal * (x - center) / sigma**2,
                                        a * signal * (x - center)**2 / sigma**3, np.ones_like(x)))
        else:
            a, lifetime, _ = params
            signal = np.exp(-x / lifetime)
            jacobian = np.column_stack((signal, a * signal * x / lifetime**2, np.ones_like(x)))
        fisher = jacobian.T @ (jacobian / expected[:, None])
        covariance = (np.linalg.inv(fisher) if np.linalg.matrix_rank(fisher) == n_params
                      else np.full((n_params, n_params), np.nan))
        return {"params": params, "covariance": covariance, "window": tuple(window),
                "deviance_reduced": float(np.sum(result.fun**2) / (len(y) - n_params)),
                "at_bound": bool(np.any(result.active_mask)), "model": model}


    hist_peak_fits = {}
    for name, windows in peak_windows_ns.items():
        if windows["prompt"][1] > windows["decay"][0]:
            raise ValueError(f"{name}: prompt and decay fit windows must not overlap")
        prompt = fit_histogram_component("prompt", windows["prompt"])
        decay = fit_histogram_component("decay", windows["decay"])
        hist_peak_fits[name] = {"prompt": prompt, "decay": decay}
    # Refit the prompt peaks jointly: separate amplitudes/centers/widths,
    # but ONE shared constant baseline, explicitly bounded to baseline >= 0.
    # Decay-tail backgrounds remain independent of this prompt-window model.
    prompt_names = list(hist_peak_fits)
    prompt_data, joint_initial, joint_lower, joint_upper = [], [], [], []
    for name in prompt_names:
        prompt = hist_peak_fits[name]["prompt"]
        start, stop = prompt["window"]
        selected = (hist_fit_time_ns >= start) & (hist_fit_time_ns <= stop)
        prompt_data.append((hist_fit_time_ns[selected], hist_fit_counts[selected]))
        joint_initial.extend(prompt["params"][:3])
        joint_lower.extend([0, start, hist_bin_ns / 10])
        joint_upper.extend([np.inf, stop, stop - start])
    joint_initial.append(max(0.1, float(np.mean([
        hist_peak_fits[name]["prompt"]["params"][3] for name in prompt_names]))))
    joint_lower.append(0.0)
    joint_upper.append(np.inf)


    def shared_prompt_residual(parameters):
        residuals = []
        baseline = parameters[-1]
        for i, (x, y) in enumerate(prompt_data):
            expected = np.maximum(hist_prompt_model(x, *parameters[3*i:3*i+3], baseline), 1e-12)
            deviance = 2 * (xlogy(y, y / expected) - y + expected)
            residuals.append(np.sign(expected - y) * np.sqrt(np.maximum(deviance, 0)))
        return np.concatenate(residuals)


    shared_prompt_result = least_squares(shared_prompt_residual, joint_initial,
        bounds=(joint_lower, joint_upper), x_scale="jac", max_nfev=max_nfev)
    if not shared_prompt_result.success:
        raise RuntimeError(f"Shared-baseline Gaussian fit failed: {shared_prompt_result.message}")
    shared_prompt_baseline = float(shared_prompt_result.x[-1])
    joint_parameter_count = len(shared_prompt_result.x)
    joint_fisher = np.zeros((joint_parameter_count, joint_parameter_count))
    for i, (x, y) in enumerate(prompt_data):
        a, center, sigma = shared_prompt_result.x[3*i:3*i+3]
        signal = np.exp(-0.5 * ((x - center) / sigma)**2)
        expected = np.maximum(a * signal + shared_prompt_baseline, 1e-12)
        jacobian = np.zeros((len(x), joint_parameter_count))
        jacobian[:, 3*i:3*i+3] = np.column_stack((signal,
            a * signal * (x - center) / sigma**2,
            a * signal * (x - center)**2 / sigma**3))
        jacobian[:, -1] = 1
        joint_fisher += jacobian.T @ (jacobian / expected[:, None])
    joint_covariance = (np.linalg.inv(joint_fisher)
        if np.linalg.matrix_rank(joint_fisher) == joint_parameter_count
        else np.full(joint_fisher.shape, np.nan))
    shared_prompt_deviance_reduced = float(np.sum(shared_prompt_result.fun**2) /
        (sum(len(y) for _, y in prompt_data) - joint_parameter_count))
    for i, name in enumerate(prompt_names):
        prompt = hist_peak_fits[name]["prompt"]
        indices = [3*i, 3*i+1, 3*i+2, joint_parameter_count-1]
        prompt["params"] = shared_prompt_result.x[indices].copy()
        prompt["covariance"] = joint_covariance[np.ix_(indices, indices)]
        prompt["deviance_reduced"] = shared_prompt_deviance_reduced
        prompt["at_bound"] = bool(np.any(shared_prompt_result.active_mask[indices]))
    rows = []
    for name, fit in hist_peak_fits.items():
        prompt, decay = fit["prompt"], fit["decay"]
        start, stop = decay["window"]
        variance = decay["covariance"][1, 1]
        rows.append(dict(peak=name, center_ns=prompt["params"][1],
            T1_ns=decay["params"][1],
            T1_se_ns=np.sqrt(max(0, variance)) if np.isfinite(variance) else np.nan,
            Gaussian_FWHM_ns=2*np.sqrt(2*np.log(2))*prompt["params"][2],
            shared_prompt_baseline_counts=shared_prompt_baseline,
            emission_window_counts=int(hist_fit_counts[(hist_fit_time_ns >= start) & (hist_fit_time_ns <= stop)].sum()),
            shared_prompt_deviance_reduced=prompt["deviance_reduced"],
            decay_deviance_reduced=decay["deviance_reduced"],
            fit_at_bound=prompt["at_bound"] or decay["at_bound"]))
    return dict(fits=hist_peak_fits, summary=pd.DataFrame(rows).set_index("peak"), error=None)


def summarize_window_correlations(counts, exposure, heralded_shots=None):
    """Keep count-based search statistics and separately herald-normalized bars.

    heralded_shots gives photon-accepted trials before the final SSR-bright cut,
    separately for SSR settings e1/e2. Those denominators cannot be recovered
    from the four bright-SSR coincidence counts alone.
    """
    counts = np.asarray(counts, dtype=np.int64).T.reshape(4)
    exposure = np.tile(np.asarray(exposure), 2)
    total = int(counts.sum())
    probabilities = counts / total if total else np.full(4, np.nan)
    covariance = ((np.diag(probabilities) - np.outer(probabilities, probabilities)) / total
                  if total else np.full((4, 4), np.nan))
    errors = np.sqrt(np.maximum(0, np.diag(covariance)))
    weights = np.array([0., 1., 1., 0.])
    correct = int(counts[1]+counts[2])
    balance_fraction = float(counts[1]/correct) if correct else float("nan")
    rates = np.divide(counts, exposure, out=np.full(4, np.nan), where=exposure > 0)
    if heralded_shots is None:
        heralded = np.zeros(2, dtype=np.int64)
    else:
        heralded = np.asarray(heralded_shots)
        if heralded.shape != (2,) or not np.isfinite(heralded).all() or (heralded < 0).any():
            raise ValueError("Need two finite nonnegative photon-herald counts, one per SSR setting")
        if (counts.reshape(2, 2).sum(axis=0) > heralded).any():
            raise ValueError("SSR-bright coincidences cannot exceed photon-heralded trials")
    bar_denominators = np.tile(heralded, 2)
    # Denominators include photon-heralded dark-SSR outcomes, but exclude shots
    # without a valid herald. First correct differing SSR run sizes, then
    # normalize the four corrected rates together so their sum is one.
    bar_rates = np.divide(counts, bar_denominators, out=np.full(4, np.nan), where=bar_denominators > 0)
    if not (bar_denominators > 0).all():
        bar_rates[:] = np.nan
    rate_sum = float(bar_rates.sum())
    has_bars = bool(np.isfinite(bar_rates).all())
    has_normalized_bars = has_bars and rate_sum > 0
    normalized_bars = bar_rates / rate_sum if has_normalized_bars else np.full(4, np.nan)
    rate_covariance = np.zeros((4, 4))
    if has_bars:
        # Early/late are exclusive outcomes of each setting's multinomial shot
        # sample; the two SSR acquisition samples are independent.
        for indices in ([0, 2], [1, 3]):
            pair = bar_rates[indices]
            rate_covariance[np.ix_(indices, indices)] = (
                np.diag(pair) - np.outer(pair, pair)) / bar_denominators[indices[0]]
    rate_covariance = rate_covariance if has_bars else np.full((4, 4), np.nan)
    if has_normalized_bars:
        jacobian = (np.eye(4) - normalized_bars[:, None]) / rate_sum
        normalized_covariance = jacobian @ rate_covariance @ jacobian.T
    else:
        normalized_covariance = np.full((4, 4), np.nan)
    bar_covariance = normalized_covariance
    bar_errors = np.sqrt(np.maximum(0, np.diag(bar_covariance)))
    bar_fidelity = float(weights @ normalized_bars)
    bar_fidelity_se = (float(np.sqrt(max(0, weights @ normalized_covariance @ weights)))
                       if has_normalized_bars else np.nan)
    corrected_events = float(normalized_bars[1]+normalized_bars[2])
    bar_balance_fraction = float(normalized_bars[1]/corrected_events) if corrected_events > 0 else np.nan
    table = pd.DataFrame(dict(spin=["e1", "e2", "e1", "e2"],
        photon_window=["early", "early", "late", "late"], counts=counts,
        charge_valid_shots=exposure, coincidence_per_charge_valid_shot=rates,
        probability=probabilities, probability_se=errors, normalization="total_counts",
        photon_heralded_shots=bar_denominators, coincidence_per_photon_herald=bar_rates,
        bar_probability=normalized_bars, bar_probability_se=bar_errors,
        renormalized_bar_probability=normalized_bars,
        bar_normalization="per_ssr_photon_heralds_then_sum"))
    return dict(normalization="total_counts", counts=counts, exposures=exposure,
        probabilities=probabilities, probability_se=errors, covariance=covariance,
        has_probabilities=bool(total), fidelity=float(weights @ probabilities),
        bar_normalization="per_ssr_photon_heralds_then_sum", bar_probabilities=normalized_bars,
        renormalized_bar_probabilities=normalized_bars,
        bar_denominators=bar_denominators,
        bar_probability_se=bar_errors, bar_covariance=bar_covariance,
        has_bar_probabilities=has_normalized_bars, bar_fidelity=bar_fidelity, bar_fidelity_se=bar_fidelity_se,
        bar_balance_fraction=bar_balance_fraction,
        bar_population_sum=float(normalized_bars.sum()),
        bar_population_sum_se=0.0 if has_normalized_bars else np.nan,
        unnormalized_herald_yield_sum=rate_sum,
        balance_fraction=balance_fraction,
        fidelity_se=float(np.sqrt(max(0, weights @ covariance @ weights))) if total else np.nan,
        table=table)


def _source_signature(sources, ranges, bin_width):
    files = []
    for source, _ in sources:
        dependencies = [source]
        if source.suffix == ".ttbin":
            dependencies += [source.with_suffix(".json"), source.with_suffix(".counts.npy")]
            dependencies += [part for part in source.parent.glob(source.stem + ".*.ttbin")
                             if part.name[len(source.stem)+1:-6].isdigit()]
        files.extend((str(path.resolve()), path.stat().st_size, path.stat().st_mtime_ns)
                     for path in sorted(set(dependencies)))
    return ("reference-validity-v1", tuple(files),
            tuple((name, tuple(value)) for name, value in sorted(ranges.items())), bin_width)


def load_analysis(data_dir, views_ns=None, windows_ns=None, peak_windows_ns=None, sweep_range=None,
                  drop_sweeps=(), bin_width_ps=None, require_both_photon_bins=False, previous=None,
                  ssr_readout_state='both'):
    """Select acquisitions and decompress raw events once; reuse an unchanged cache."""
    data_dir = Path(data_dir)
    metadata = json.loads((data_dir / "measurement.json").read_text(encoding="utf-8"))
    if metadata.get("format") != "nuclearops-efficient-traces":
        raise ValueError("Expected nuclearops-efficient-traces measurement data")
    payload = json.loads((data_dir / "results.json").read_text(encoding="utf-8"))
    acquisitions = pd.DataFrame(payload["data"])
    if not {"sweeps", "init_state", "SSR_state", "trace"}.issubset(acquisitions):
        raise ValueError("Results are missing sweep, preparation, SSR projection or trace labels")
    if ssr_readout_state not in ('both', 'e1', 'e2'):
        raise ValueError("SSR_READOUT_STATE must be 'both', 'e1' or 'e2'.")
    if ssr_readout_state != 'both':
        acquisitions = acquisitions.loc[acquisitions.SSR_state.eq(ssr_readout_state)]
    if sweep_range is not None:
        first, last = sweep_range
        if first > last:
            raise ValueError("Sweep range must have first <= last")
        acquisitions = acquisitions.loc[acquisitions.sweeps.between(first, last)]
    acquisitions = acquisitions.loc[~acquisitions.sweeps.isin(drop_sweeps)].reset_index(drop=True)
    if acquisitions.empty:
        raise ValueError("No acquisitions remain after selecting sweeps and SSR readout state")
    rows = []
    for row in acquisitions.itertuples(index=False):
        trace = np.load(data_dir / row.trace, mmap_mode="r", allow_pickle=False)
        if not trace.size or trace.size % 5:
            raise ValueError(f"{row.trace}: expected complete shots with five count values")
        shots = trace.reshape(-1, 5)
        early, late = int(shots[:, 1].sum()), int(shots[:, 2].sum())
        failed = (early == 0 or late == 0) if require_both_photon_bins else (early == 0 and late == 0)
        start = pd.to_datetime(getattr(row, "start_time", None), errors="coerce")
        end = pd.to_datetime(getattr(row, "end_time", None), errors="coerce")
        duration = (end-start).total_seconds() if pd.notna(start) and pd.notna(end) else np.nan
        rows.append(dict(sweep=row.sweeps, SSR_state=row.SSR_state, trace=str(row.trace),
            shots=len(shots), raw_early_counts=early, raw_late_counts=late,
            duration_s=duration, included=not failed,
            exclusion_reason="No counts in required photon bins" if failed else ""))
    diagnostics = pd.DataFrame(rows)
    retained = acquisitions.loc[diagnostics.included.to_numpy()].reset_index(drop=True)
    if retained.empty:
        raise ValueError("All acquisitions failed the raw photon-bin check")
    sources = selected_raw_histogram_sources(data_dir, retained)
    if views_ns is None and windows_ns is None and peak_windows_ns is None:
        # The full recorded histogram is cached before locating either peak.
        ranges = dict(early=(-10, 0), late=(-10, 0))
    elif any(value is None for value in (views_ns, windows_ns, peak_windows_ns)):
        raise ValueError("Provide all three timing templates or omit them for automatic alignment")
    else:
        ranges = {name: (min(views_ns[name][0], windows_ns[name][0],
                             peak_windows_ns[name.capitalize()]["prompt"][0]-10),
                         max(views_ns[name][1], windows_ns[name][1],
                             peak_windows_ns[name.capitalize()]["decay"][1])) for name in ("early", "late")}
    signature = _source_signature(sources, ranges, bin_width_ps)
    reuse = previous is not None and getattr(previous, "signature", None) == signature
    if previous is not None:
        previous.close()
    cache = previous.cache if reuse else build_collection_event_cache(sources, ranges, bin_width_ps)
    diagnostics["excluded_reference_shots"] = 0
    diagnostics["missing_reference_shots"] = 0
    diagnostics["duplicate_reference_shots"] = 0
    for (source, meta), entry in zip(sources, cache["entries"]):
        matching = np.ones(len(retained), dtype=bool)
        for key, value in meta["scan_rows"][0].items():
            if key in retained:
                matching &= retained[key].eq(value).to_numpy()
        trace_name = str(retained.loc[matching, "trace"].iloc[0])
        for key in ("excluded_reference_shots", "missing_reference_shots", "duplicate_reference_shots"):
            diagnostics.loc[diagnostics.trace.eq(trace_name), key] = entry[key]
    durations = diagnostics.loc[diagnostics.included, "duration_s"]
    duration = (float(durations.sum()) if np.isfinite(durations).all() and (durations > 0).all() else np.nan)
    return CorrelationAnalysis(data_dir, sources, cache, retained, diagnostics, duration, signature, reuse)


def enable_widget_backend():
    """Enable the small interactive canvas; native sliders also work without ipympl."""
    from IPython import get_ipython
    shell = get_ipython()
    if shell is not None:
        available = importlib.util.find_spec("ipympl") is not None
        shell.run_line_magic("matplotlib", "widget" if available else "inline")
        if not available:
            print("ipympl is unavailable: use the Early/Late sliders to select windows.")


class CorrelationAnalysis:
    def __init__(self, data_dir, sources, cache, acquisitions, diagnostics, duration, signature, reused):
        self.data_dir, self.sources, self.cache = data_dir, sources, cache
        self.acquisitions, self.diagnostics = acquisitions, diagnostics
        self.duration_s, self.signature, self.cache_reused = duration, signature, reused
        self.editor = None
        self.timing_alignment = None

    def describe(self):
        sweeps = sorted(self.acquisitions.sweeps.unique())
        shots = sum(len(entry["shot_counts"]) for entry in self.cache["entries"])
        excluded = int((~self.diagnostics.included).sum())
        print(f"{len(self.sources)} acquisitions; {len(sweeps)} sweeps ({sweeps[0]}–{sweeps[-1]}); "
              f"{shots:,} shots; {excluded} excluded acquisitions.")
        duration = f"{self.duration_s:.1f} s" if np.isfinite(self.duration_s) else "unavailable (missing timing)"
        print(f"Acquisition time: {duration}. Cache: {self.cache['memory_bytes']/2**20:.1f} MiB "
              f"({'reused' if self.cache_reused else 'loaded'}).")
        for entry in self.cache["entries"]:
            if entry["excluded_reference_shots"]:
                print(f"Sweep {entry['sweep']}, SSR {entry['state']}: excluded "
                      f"{entry['excluded_reference_shots']:,} of {entry['recorded_shots']:,} shots "
                      f"({entry['missing_reference_shots']:,} missing / "
                      f"{entry['duplicate_reference_shots']:,} duplicated histogram references).")

    def close(self):
        if self.editor is not None:
            self.editor["close"]()
            self.editor = None

    def show_widget(self, count_settings, windows_ns=None, peak_windows_ns=None, views_ns=None, output_dir=None,
                    threshold_bounds=None, window_bounds_relative_ns=None, optimizer_target=0.95,
                    optimizer_options=None, threshold_step=1.0, display_ui=True,
                    collection_offsets_ns=None, decay_offsets_ns=None, view_offsets_ns=None,
                    prompt_search_ranges_ns=None, prompt_fit_half_width_ns=2.0,
                    optimizer_balance_tolerance=0.05, analysis_mode='heralded',
                    calibration_source_dir=None):
        self.close()
        ui, optimizer = _load_helper("collection_editor_ui"), _load_helper("collection_window_optimizer")
        settings = dict(count_settings)
        probe_states = tuple(sorted({entry['state'] for entry in self.cache['entries']}))
        if len(probe_states) == 1 and analysis_mode != 'full_ssr':
            raise ValueError('A single SSR probe state requires full binary SSR analysis.')
        settings['probe_states'] = probe_states
        if analysis_mode not in ('heralded', 'full_ssr'):
            raise ValueError('Choose heralded or full_ssr analysis mode.')
        settings['full_ssr'] = analysis_mode == 'full_ssr'
        full = _load_helper('correlation_full_ssr') if settings['full_ssr'] else None
        calibration = full.load_calibration(self.data_dir, calibration_source_dir) if full else None
        if full:
            full.assignment(calibration, settings)
        fit_snapshot, optimizer_problem = None, None
        output_dir = Path(output_dir) if output_dir is not None else self.data_dir/"histogram_postselected/interactive"
        initial_histogram = cached_photon_histogram(self.cache, settings)
        alignment = locate_prompt_peaks(initial_histogram["time_ns"], initial_histogram["counts"],
                                        prompt_search_ranges_ns, prompt_fit_half_width_ns)
        centers = alignment["centers_ns"]

        def relative_intervals(values, default):
            return {name: tuple(map(float, values[name] if isinstance(values, dict) else
                                    (default[name] if values is None else values))) for name in ("early", "late")}

        # Old absolute-time templates remain supported: retain their offsets
        # from the old prompt center, then translate each peak independently.
        if all(value is not None for value in (windows_ns, peak_windows_ns, views_ns)):
            reference = {name: float(np.mean(peak_windows_ns[name.capitalize()]["prompt"])) for name in centers}
            collection_default = {name: tuple(v-reference[name] for v in windows_ns[name]) for name in centers}
            decay_default = {name: tuple(v-reference[name] for v in peak_windows_ns[name.capitalize()]["decay"])
                             for name in centers}
            view_default = {name: tuple(v-reference[name] for v in views_ns[name]) for name in centers}
        elif any(value is not None for value in (windows_ns, peak_windows_ns, views_ns)):
            raise ValueError("Provide all three timing templates or use relative offsets")
        else:
            collection_default = decay_default = dict(early=(3, 28.5), late=(3, 28.5))
            view_default = dict(early=(-10, 34), late=(-10, 34))
        collection_offsets = relative_intervals(collection_offsets_ns, collection_default)
        decay_offsets = relative_intervals(decay_offsets_ns, decay_default)
        view_offsets = relative_intervals(view_offsets_ns, view_default)
        for group in (collection_offsets, decay_offsets, view_offsets):
            if any(not np.isfinite(v).all() or len(v) != 2 or v[0] >= v[1] for v in group.values()):
                raise ValueError("Timing offsets must be two increasing finite values in ns")
        windows = {name: tuple(center+v for v in collection_offsets[name]) for name, center in centers.items()}
        views = {name: (center-10, max(center+view_offsets[name][1], windows[name][1]))
                 for name, center in centers.items()}
        peak_windows_ns = {name.capitalize(): dict(
            prompt=(center-prompt_fit_half_width_ns, center+prompt_fit_half_width_ns),
            decay=tuple(center+v for v in decay_offsets[name])) for name, center in centers.items()}
        if windows["early"][1] > windows["late"][0] or views["early"][1] > views["late"][0]:
            raise ValueError("Aligned early/late windows or zooms overlap; reduce their relative widths")
        for name, regions in peak_windows_ns.items():
            for limits in regions.values():
                if not initial_histogram["time_ns"][0] <= limits[0] < limits[1] <= initial_histogram["time_ns"][-1]:
                    raise ValueError(f"{name}: aligned fit region leaves the recorded histogram; reduce its offsets")
        available_low = max(entry["range_ps"][0] for entry in self.cache["entries"])/1000
        available_high = min(entry["range_ps"][1] for entry in self.cache["entries"])/1000
        if any(low < available_low or high > available_high for low, high in (*windows.values(), *views.values())):
            raise ValueError("Aligned collection windows or zooms leave the cached histogram; reduce their offsets")
        alignment.update(collection_offsets_ns=collection_offsets, decay_offsets_ns=decay_offsets,
                         view_offsets_ns=view_offsets, initial_collection_windows_ns=dict(windows))
        self.timing_alignment = alignment

        def photon_fit(histogram):
            nonlocal fit_snapshot
            if fit_snapshot is None or fit_snapshot[0] is not histogram:
                try:
                    result = fit_histogram_peaks(histogram["time_ns"], histogram["counts"], peak_windows_ns)
                except (ValueError, RuntimeError, np.linalg.LinAlgError) as error:
                    result = dict(fits={}, summary=pd.DataFrame(), error=str(error))
                fit_snapshot = (histogram, result)
            return fit_snapshot[1]

        photon_fit(initial_histogram)

        def refresh(selected, ax):
            if full:
                matrices, calibration_counts = full.assignment(calibration, settings)
                counts, acquisitions = full.count_events(self.cache, selected, settings)
                statistics = full.summarize(counts, matrices, calibration_counts)
                statistics['acquisition_rates'] = acquisition_rates(acquisitions, self.duration_s)
                full.plot(statistics, acquisitions, self.duration_s, ax)
                histogram = cached_photon_histogram(self.cache, settings)
                return dict(statistics=statistics, acquisitions=acquisitions, histogram=histogram,
                    count_settings=dict(settings), photon_fit=photon_fit(histogram),
                    check_histograms=ui.summarize_collection_checks(self.cache, settings),
                    analysis_mode=analysis_mode)
            counts, exposure, acquisitions, histogram = count_cached_collection_events(self.cache, selected, settings)
            heralds = acquisitions.groupby("SSR_state").photon_heralded_shots.sum().reindex(["e1", "e2"], fill_value=0)
            statistics = summarize_window_correlations(counts, exposure, heralds.to_numpy())
            statistics['acquisition_rates'] = acquisition_rates(acquisitions, self.duration_s)
            plot_window_correlation_chart(statistics, selected, self.duration_s, ax)
            return dict(statistics=statistics, acquisitions=acquisitions, histogram=histogram,
                count_settings=dict(settings), photon_fit=photon_fit(histogram),
                check_histograms=ui.summarize_collection_checks(self.cache, settings))

        def optimize(selected, proposed, target, bounds, window_bounds, balance_tolerance):
            nonlocal optimizer_problem
            options = dict(optimizer_options or {})
            validation_fraction = options.pop("validation_fraction", 0.2)
            options["threshold_bounds"] = bounds
            options["threshold_values"] = optimizer.threshold_grid_from_bounds(bounds, step=threshold_step)
            options["window_bounds"] = window_bounds
            options["balance_tolerance"] = balance_tolerance
            options["centers_ns"] = centers
            if optimizer_problem is None:
                optimizer_problem = optimizer.prepare_optimizer_data(self.cache, views, validation_fraction)
            return optimizer.optimize_collection_settings(optimizer_problem, selected, proposed,
                target_fidelity=target, acquisition_time_s=self.duration_s, **options)

        if display_ui:
            print(f"Fitted prompt centers: early {centers['early']:.3f} ns; late {centers['late']:.3f} ns. "
                  "Collection and fit windows follow these peaks.")
        self.editor = ui.create_collection_editor(initial_histogram["time_ns"], initial_histogram["counts"],
            windows, views, refresh,
            lambda figure, selected, result: (full.save(result, output_dir / 'full_ssr', figure,
                selected, calibration, self.duration_s) if full else
                self.save(figure, selected, result, output_dir, centers, views)),
            count_settings=settings, centers_ns=centers, optimize=optimize,
            optimization_target=optimizer_target, threshold_bounds=threshold_bounds,
            optimization_balance_tolerance=optimizer_balance_tolerance,
            window_bounds_relative_ns=window_bounds_relative_ns,
            check_histograms=ui.summarize_collection_checks(self.cache, settings), display_ui=display_ui)
        self.editor["timing_alignment"] = alignment
        return self.editor


    def show_mode_selector(self, count_settings, **options):
        """Switch analysis without reloading raw acquisitions; share applied count cuts."""
        import ipywidgets as widgets
        from IPython.display import display
        single_probe = len({entry['state'] for entry in self.cache['entries']}) == 1
        modes = [('Full binary SSR + calibration correction', 'full_ssr')]
        if not single_probe:
            modes.insert(0, ('Positive SSR heralding', 'heralded'))
        selector = widgets.Dropdown(options=modes,
                                    description='SSR analysis:', layout=widgets.Layout(width='600px'))
        output = widgets.Output()
        holder, shared_settings = {}, dict(count_settings)

        def select(change=None):
            if holder and holder.get('state', {}).get('valid'):
                shared_settings.update(holder['count_settings'])
            self.close()
            holder.clear()
            with output:
                output.clear_output(wait=True)
                mode = selector.value
                if single_probe:
                    print('One SSR probe state selected: binary analysis only; both inferred spin outcomes retained.')
                print('Bright: counts > SSR threshold; dark: counts <= threshold (including zero).')
                if mode == 'full_ssr':
                    print('Both answers retained. Matrix recalculated with your SSR, initialization and CSR cuts. '
                          'Optimizer uses observed binary counts, the same confidence/balance criteria and held-out checks.')
                try:
                    current = self.show_widget(shared_settings,
                                               analysis_mode=mode, **options)
                    holder.update(current)
                    holder['analysis_mode'] = mode
                except Exception as error:
                    print(f'Cannot open {mode} analysis: {error}')
            holder['mode_selector'] = selector
        selector.observe(select, names='value')
        display(widgets.VBox([selector, output]))
        select()
        return holder


    def save(self, figure, windows, result, destination, centers, views):
        destination.mkdir(parents=True, exist_ok=True)
        self.diagnostics.to_csv(destination / "acquisition_selection.csv", index=False)
        statistics = result["statistics"]
        statistics["table"].to_csv(destination / "window_state_probabilities.csv", index=False)
        result["acquisitions"].to_csv(destination / "window_acquisitions.csv", index=False)
        settings = dict(normalization=statistics["normalization"],
            acquisition_rates=statistics.get('acquisition_rates'),
            bar_normalization=statistics["bar_normalization"],
            photon_heralded_shots_by_ssr=dict(zip(("e1", "e2"), map(int, statistics["bar_denominators"][:2]))),
            bar_population_sum=statistics["bar_population_sum"],
            bar_population_sum_se=statistics["bar_population_sum_se"],
            bar_balance_fraction=statistics["bar_balance_fraction"],
            bar_fidelity_definition="Expected populations divided by the measured population sum; not SSR-corrected Bell fidelity",
            bar_fidelity=statistics["bar_fidelity"], bar_fidelity_se=statistics["bar_fidelity_se"],
            e2_l1_balance_fraction=statistics["balance_fraction"],
            collection_windows_ns=windows, count_settings=result["count_settings"],
            threshold_bounds=result.get("threshold_bounds"),
            detection_window_bounds_ns=result.get("window_bounds_ns"),
            detection_window_bounds_relative_ns={
                name: [value - centers[name] for value in limits]
                for name, limits in (result.get("window_bounds_ns") or {}).items()},
            gaussian_centers_ns=centers,
            collection_windows_relative_ns={name: [value - centers[name] for value in limits]
                                            for name, limits in windows.items()},
            zoom_views_ns=views, sources=[str(source) for source, _ in self.sources],
            accepted_acquisition_time_s=self.duration_s)
        (destination / "window_selection.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
        (destination / "pulse_alignment.json").write_text(json.dumps(self.timing_alignment, indent=2), encoding="utf-8")
        np.savez_compressed(destination / "window_state_statistics.npz",
            normalization=statistics["normalization"],
            covariance=statistics["covariance"], counts=statistics["counts"], exposure=statistics["exposures"],
            probabilities=statistics["probabilities"], fidelity=statistics["fidelity"], fidelity_se=statistics["fidelity_se"],
            bar_normalization=statistics["bar_normalization"], bar_probabilities=statistics["bar_probabilities"],
            bar_denominators=statistics["bar_denominators"],
            renormalized_bar_probabilities=statistics["renormalized_bar_probabilities"],
            bar_population_sum=statistics["bar_population_sum"],
            bar_population_sum_se=statistics["bar_population_sum_se"],
            bar_balance_fraction=statistics["bar_balance_fraction"],
            bar_covariance=statistics["bar_covariance"], bar_probability_se=statistics["bar_probability_se"],
            bar_fidelity=statistics["bar_fidelity"], bar_fidelity_se=statistics["bar_fidelity_se"],
            e2_l1_balance_fraction=statistics["balance_fraction"])
        np.savez_compressed(destination / "histogram.npz", **result["histogram"],
            count_settings_json=json.dumps(result["count_settings"]))
        if "check_histogram_figure" in result:
            result["check_histogram_figure"].savefig(destination / "ssr_csr_count_histograms.png", dpi=220)
            result["check_histogram_figure"].savefig(destination / "ssr_csr_count_histograms.pdf")
            check_rows = []
            for field, projections in result["check_histograms"].items():
                for projection, data in projections.items():
                    check_rows.extend(dict(check=field, projection=projection, counts=int(value), shots=int(shots))
                        for value, shots in zip(data["values"], data["counts"]))
            pd.DataFrame(check_rows).to_csv(destination / "ssr_csr_count_histograms.csv", index=False)
        photon_fit = result.get("photon_fit", {})
        photon_fit.get("summary", pd.DataFrame()).to_csv(destination / "photon_fit_summary.csv")
        fit_parameters = {name: {kind: dict(params=component["params"].tolist(),
            window_ns=list(component["window"]), at_bound=component["at_bound"],
            covariance=component["covariance"].tolist()) for kind, component in fit.items()
            if kind in ("prompt", "decay")} for name, fit in photon_fit.get("fits", {}).items()}
        (destination / "photon_fit_parameters.json").write_text(
            json.dumps(dict(fits=fit_parameters, error=photon_fit.get("error"),
                           gaussian_centers_reference_ns=centers,
                           count_settings=result["count_settings"]), indent=2), encoding="utf-8")
        if "optimization" in result:
            proposal = result["optimization"]
            report = {key: value for key, value in proposal.items() if key != "trials"}
            report["applied_to_saved_selection"] = (
                proposal["success"] and all(tuple(windows[name]) == tuple(proposal["windows"][name]) for name in windows)
                and all(result['count_settings'].get(key) == value for key, value in proposal['settings'].items())
                and result['count_settings'].get('apply_init_cut', True)
                and result['count_settings'].get('apply_csr_cut', True))
            (destination / "optimization_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            pd.DataFrame(proposal["trials"]).to_csv(destination / "optimization_candidates.csv", index=False)
        figure.savefig(destination / "collection_windows_zoomed.png", dpi=220)
        figure.savefig(destination / "collection_windows_zoomed.pdf")
        result["bar_figure"].savefig(destination / "spin_photon_window_bars.png", dpi=220)
        result["bar_figure"].savefig(destination / "spin_photon_window_bars.pdf", dpi=220)
        return destination

"""Small Matplotlib window selector with native Jupyter controls.

Text editing, button hover, status messages and bar-chart updates never redraw
the peak canvas. Counts and file loading are supplied by the notebook.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from html import escape
from io import BytesIO
import time

import ipywidgets as widgets
import matplotlib.pyplot as plt
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.widgets import SpanSelector
from matplotlib.ticker import MaxNLocator
import numpy as np


def summarize_collection_checks(cache, settings):
    """Match the notebook's SSR-after-CSR and unfiltered final-CSR figure.

    SSR projections use initial < initial_max AND final > final_min, without
    bright-SSR or photon cuts. Final CSR pools every selected shot. Results
    are reused when only the SSR threshold or photon windows change.
    """
    key = (float(settings["initial_max"]), float(settings["final_min"]),
           settings.get('apply_init_cut', True), settings.get('apply_csr_cut', True))
    if not np.isfinite(key).all() or min(key) < 0:
        raise ValueError("CSR thresholds must be finite and nonnegative")
    previous = cache.get("projection_check_histograms")
    if previous is not None and previous[0] == key:
        return previous[1]
    totals = {"ssr_threshold": {spin: {} for spin in ("e1", "e2")}, "final_min": {"all": {}}}
    rebuild_final = "unfiltered_final_csr_histogram" not in cache
    for entry in cache["entries"]:
        shots = np.asarray(entry["shot_counts"])
        spin = entry["state"]
        if shots.ndim != 2 or shots.shape[1] != 3 or spin not in ("e1", "e2"):
            raise ValueError("Expected three check counts per shot and e1/e2 readout projection")
        if ((shots.size and shots.min() < 0) or (shots.dtype.kind not in "iu" and
                (not np.isfinite(shots).all() or np.any(shots != np.floor(shots))))):
            raise ValueError("Check counts must be finite nonnegative integers")
        valid = np.ones(len(shots), dtype=bool)
        if key[2]:
            valid &= shots[:, 0] < key[0]
        if key[3]:
            valid &= shots[:, 2] > key[1]
        sources = [("ssr_threshold", spin, shots[valid, 1])]
        if rebuild_final:
            sources.append(("final_min", "all", shots[:, 2]))
        for field, projection, data in sources:
            values, counts = np.unique(data, return_counts=True)
            histogram = totals[field][projection]
            for value, count in zip(values, counts):
                value = int(value)
                histogram[value] = histogram.get(value, 0) + int(count)
    result = {}
    for field in totals:
        result[field] = {}
        for spin, histogram in totals[field].items():
            values = sorted(histogram)
            result[field][spin] = dict(values=np.asarray(values, dtype=np.int64),
                counts=np.asarray([histogram[v] for v in values], dtype=np.int64))
    if rebuild_final:
        cache["unfiltered_final_csr_histogram"] = result["final_min"]
    else:
        result["final_min"] = cache["unfiltered_final_csr_histogram"]
    cache["projection_check_histograms"] = (key, result)
    return result


def create_collection_editor(time_ns, counts, windows_ns, views_ns, refresh, save=None,
                             count_settings=None, centers_ns=None, optimize=None,
                             optimization_target=0.95, threshold_bounds=None, display_ui=True,
                             window_bounds_relative_ns=None, check_histograms=None,
                             optimization_balance_tolerance=0.05):
    """Native controls; explicit Apply/update is the default refresh policy."""
    names = ("early", "late")
    fields = (("initial_max", "Init SSR <"), ("ssr_threshold", "Readout SSR >"),
              ("final_min", "Final CSR >"), ("photon_threshold", "Photon count >"))
    settings = count_settings
    if settings is None:
        raise ValueError("Count settings are required")
    initial_settings = dict(settings)
    initial_windows = {name: tuple(map(float, windows_ns[name])) for name in names}
    centers = {name: float((centers_ns or {}).get(name, 0)) for name in names}
    defaults = dict(initial_max=(1, 5), ssr_threshold=(0, 12), final_min=(0, 30), photon_threshold=(0, 2))
    defaults.update(threshold_bounds or {})
    initial_bounds = dict(defaults)
    for name in names:
        low, high = views_ns[name]
        a, b = initial_windows[name]
        if not np.isfinite([low, high, a, b, centers[name]]).all() or not low <= a < b <= high:
            raise ValueError(f"{name}: collection window must fit within its zoom range")
    if initial_windows["early"][1] > initial_windows["late"][0]:
        raise ValueError("Collection windows must not overlap")
    initial_window_bounds = {name: tuple((window_bounds_relative_ns or {}).get(
        name, tuple(v - centers[name] for v in views_ns[name]))) for name in names}

    state = dict(closed=False, valid=False, dirty=False, pending_windows=False,
                 revision=0, optimization=None, optimization_running=False,
                 result=None, applied_bounds=None, applied_window_bounds=None, suspend=False)
    status = widgets.HTML(layout=widgets.Layout(min_height="50px"))
    bar_image = widgets.Image(format="png", layout=widgets.Layout(max_width="800px"))
    check_image = widgets.Image(format="png", layout=widgets.Layout(max_width="960px"))
    fit_status = widgets.HTML()
    check_figure, check_axes, check_lines = None, [], {}
    if check_histograms is not None:
        check_figure = Figure(figsize=(10.5, 3.3), dpi=90)
        FigureCanvasAgg(check_figure)
        check_axes = check_figure.subplots(1, 2)
        check_figure.subplots_adjust(left=0.07, right=0.99, bottom=0.2, top=0.78, wspace=0.25)
    bar_figure = Figure(figsize=(7.7, 4.7), dpi=90)
    FigureCanvasAgg(bar_figure)
    bar_ax = bar_figure.add_subplot(111)
    bar_figure.subplots_adjust(left=0.11, right=0.98, bottom=0.18, top=0.78)
    with plt.ioff():
        figure, axes = plt.subplots(1, 2, sharey=True, figsize=(9.6, 3.2), dpi=80)
    figure.subplots_adjust(left=0.08, right=0.99, bottom=0.23, top=0.83, wspace=0.13)
    lines, selectors, window_sliders, fit_lines, fit_shades = {}, {}, {}, {}, {}
    for ax, name in zip(axes, names):
        lines[name], = ax.plot([], [], color="0.25", linewidth=1)
        fit_lines[name] = {}
        fit_shades[name] = []
        for kind, color, label in (("prompt", "#AA3377", "Gaussian + baseline"),
                                   ("decay", "#EE7733", "Decay + background")):
            fit_lines[name][kind], = ax.plot([], [], color=color, linewidth=1.6, label=label)
        ax.set(xlim=tuple(value - centers[name] for value in views_ns[name]), yscale="log",
               xlabel="Time from fitted Gaussian center (ns)")
        ax.axvline(0, color="0.5", linestyle=":", linewidth=0.8)
        ax.grid(alpha=0.15, which="both")
    axes[0].set_ylabel("Counts / maximum bin count")
    axes[1].tick_params(axis="y", which="both", labelleft=False)

    def message(text, error=False):
        color = "#a11" if error else "inherit"
        status.value = f'<div style="color:{color};white-space:pre-wrap">{escape(str(text))}</div>'

    def png(fig, dpi=90):
        stream = BytesIO()
        fig.savefig(stream, format="png", dpi=dpi)
        return stream.getvalue()

    peak_widget = figure.canvas if isinstance(figure.canvas, widgets.Widget) else widgets.Image(format="png")

    def draw_peaks():
        if isinstance(peak_widget, widgets.Image):
            peak_widget.value = png(figure, 80)
        else:
            figure.canvas.draw_idle()

    def update_check_histograms(distributions):
        if check_figure is None:
            return
        key = tuple(settings[field] for field, _ in fields[:3])
        if state.get("check_histogram_key") == key and state.get("check_histograms") is distributions:
            return
        check_lines.clear()
        for ax, field, title, xlabel in zip(check_axes, ("ssr_threshold", "final_min"),
                ("SSR projections after CSR selection", "Final charge-state readout"),
                ("SSR photon counts", "Final CSR photon counts")):
            ax.clear()
            for projection, distribution in distributions[field].items():
                x, y = np.asarray(distribution["values"]), np.asarray(distribution["counts"])
                total = int(y.sum())
                edges = np.unique(np.r_[x - 0.5, x + 0.5]) if len(x) else np.array([-0.5, 0.5])
                heights = np.zeros(len(edges) - 1)
                if total:
                    heights[np.searchsorted(edges, x - 0.5)] = y / total
                final = field == "final_min"
                color = "tab:green" if final else ("tab:blue" if projection == "e1" else "tab:orange")
                label = f"Final CSR (N={total:,})" if final else f"SSR {projection} (N={total:,})"
                ax.stairs(heights, edges, color=color, linewidth=2, fill=final,
                          alpha=0.45 if final else 1, label=label)
            cut = settings[field]
            # Counts are integers: > cut begins at floor(cut)+1. Match the
            # original figure's half-integer boundary for integer thresholds.
            boundary = np.floor(cut) + 0.5
            check_lines[field] = ax.axvline(boundary, color="black", linestyle="--", linewidth=1.5,
                label=f"{'Bright' if field == 'ssr_threshold' else 'Accept'}: counts > {cut:g}")
            ax.set(xlabel=xlabel, ylabel="Probability per shot", title=title, ylim=(0, None))
            ax.xaxis.set_major_locator(MaxNLocator(integer=True))
            ax.legend(fontsize=8, loc="upper right", frameon=False)
        init_text = (f"initial check < {settings['initial_max']:g}" if settings.get('apply_init_cut', True)
                     else 'initial cut off')
        csr_text = (f"final CSR > {settings['final_min']:g}" if settings.get('apply_csr_cut', True)
                    else 'CSR cut off')
        check_figure.suptitle(f"Selection: {init_text}; {csr_text}", fontsize=10)
        check_image.value = png(check_figure)
        state["check_histogram_key"] = key
        state["check_histograms"] = distributions

    def histogram_update(histogram, photon_fit=None):
        times, values = np.asarray(histogram["time_ns"]), np.asarray(histogram["counts"])
        if (times.ndim != 1 or times.shape != values.shape or not len(times)
                or not np.isfinite(times).all() or not np.isfinite(values).all() or np.any(values < 0)):
            raise ValueError("Invalid histogram arrays")
        peak = float(values.max())
        normalized = values / peak if peak else np.zeros_like(values, dtype=float)
        visible = []
        notes = []
        for ax, name in zip(axes, names):
            low, high = views_ns[name]
            keep = (values > 0) & (times >= low) & (times <= high)
            lines[name].set_data(times[keep] - centers[name], normalized[keep])
            visible.extend(normalized[keep].tolist())
            for patch in fit_shades[name]:
                patch.remove()
            fit_shades[name].clear()
            fit = (photon_fit or {}).get("fits", {}).get(name.capitalize(), {})
            for kind, line in fit_lines[name].items():
                component = fit.get(kind)
                line.set_data([], [])
                if component is None or not peak:
                    continue
                start, stop = component["window"]
                grid = np.linspace(start, stop, 300)
                x = grid if kind == "prompt" else grid - start
                curve = np.asarray(component["model"](x, *component["params"]), dtype=float) / peak
                positive = np.isfinite(curve) & (curve > 0)
                line.set_data(grid[positive] - centers[name], curve[positive])
                if positive.any():
                    visible.append(float(curve[positive].max()))
                fit_shades[name].append(ax.axvspan(start-centers[name], stop-centers[name],
                    facecolor=line.get_color(), alpha=0.06, zorder=0))
            legend = ax.get_legend()
            if legend is not None:
                legend.remove()
            if fit:
                ax.legend(fontsize=7, loc="upper right", frameon=False)
                lifetime = fit["decay"]["params"][1]
                sigma = fit["prompt"]["params"][2]
                covariance = np.asarray(fit["decay"].get("covariance", np.full((3, 3), np.nan)))
                uncertainty = (f" +/- {np.sqrt(covariance[1, 1]):.2f}" if
                    covariance.shape == (3, 3) and np.isfinite(covariance[1, 1]) and covariance[1, 1] >= 0
                    else " (uncertainty unavailable)")
                warning = " (fit at bound)" if any(fit[k].get("at_bound") for k in ("prompt", "decay")) else ""
                notes.append(f"{name.capitalize()}: decay lifetime {lifetime:.2f}{uncertainty} ns; "
                             f"Gaussian FWHM {2*np.sqrt(2*np.log(2))*sigma:.2f} ns{warning}")
        current_fits = (photon_fit or {}).get("fits", {})
        if all(current_fits.get(name, {}).get("prompt") is not None for name in ("Early", "Late")):
            early = np.asarray(current_fits["Early"]["prompt"]["params"], dtype=float)
            late = np.asarray(current_fits["Late"]["prompt"]["params"], dtype=float)
            separation = (f"{late[1] - early[1]:.3f} ns" if np.isfinite([early[1], late[1]]).all()
                          else "unavailable")
            ratio = (f"{early[0] / late[0]:.3f}" if
                     np.isfinite([early[0], late[0]]).all() and late[0] > 0 else "unavailable")
            notes.append(f"Pulse separation (late - early): {separation}")
            notes.append(f"Gaussian amplitude ratio A_early / A_late: {ratio} "
                         "(1 = equal fitted peak heights; baseline excluded)")
        if photon_fit and photon_fit.get("error"):
            notes.append(f"Fits unavailable: {photon_fit['error']}")
        fit_status.value = "<br>".join(escape(note) for note in notes)
        axes[0].set_ylim((min(visible) / 2, max(visible) * 2) if visible else (0.1, 1))

    def titles():
        for ax, name in zip(axes, names):
            a, b = windows_ns[name]
            ax.set_title(f"{name.capitalize()}: [{a-centers[name]:.3f}, {b-centers[name]:.3f}) ns", fontsize=10)

    values, bounds = {}, {}
    rows = [widgets.HBox([widgets.HTML("<b>Threshold</b>", layout=widgets.Layout(width="125px")),
                         widgets.HTML("<b>Value</b>", layout=widgets.Layout(width="85px")),
                         widgets.HTML("<b>Min</b>", layout=widgets.Layout(width="85px")),
                         widgets.HTML("<b>Max</b>", layout=widgets.Layout(width="85px"))])]
    for key, label in fields:
        values[key] = widgets.FloatText(value=float(settings[key]), step=1, continuous_update=False,
                                        layout=widgets.Layout(width="85px"))
        bounds[key] = tuple(widgets.FloatText(value=float(v), step=1, continuous_update=False,
                                              layout=widgets.Layout(width="85px")) for v in defaults[key])
        rows.append(widgets.HBox([widgets.Label(label, layout=widgets.Layout(width="125px")),
                                 values[key], *bounds[key]]))
    window_bounds = {name: tuple(widgets.FloatText(value=float(v), step=0.1,
        continuous_update=False, layout=widgets.Layout(width="100px"))
        for v in initial_window_bounds[name]) for name in names}
    window_bound_rows = [widgets.HTML(
        "<b>Detection bounds (ns from each fitted Gaussian center)</b> — both window edges stay inside Min / Max.")]
    window_bound_rows.append(widgets.HBox([widgets.Label("Window", layout=widgets.Layout(width="125px")),
        widgets.Label("Min (ns)", layout=widgets.Layout(width="100px")),
        widgets.Label("Max (ns)", layout=widgets.Layout(width="100px"))]))
    for name in names:
        window_bound_rows.append(widgets.HBox([widgets.Label(name.capitalize(),
            layout=widgets.Layout(width="125px")), *window_bounds[name]]))
    exactly_one = widgets.Checkbox(value=bool(settings["exactly_one"]), description="Exactly one photon",
                                   indent=False)
    apply_init = widgets.Checkbox(value=settings.get('apply_init_cut', True), description='Apply initialization cut')
    apply_csr = widgets.Checkbox(value=settings.get('apply_csr_cut', True), description='Apply CSR cut')
    auto_update = widgets.Checkbox(value=False, description="Auto-update on window release", indent=False)
    target = widgets.FloatText(value=100 * optimization_target, description="Min observed F_Z (%)",
                               continuous_update=False, layout=widgets.Layout(width="260px"),
                               style={"description_width": "150px"})
    balance_tolerance = widgets.FloatText(value=100*optimization_balance_tolerance,
        description="50:50 tol (pp)", step=1, continuous_update=False,
        layout=widgets.Layout(width="200px"), style={"description_width": "95px"})
    apply_button = widgets.Button(description="Apply / update", button_style="primary")
    reset_button = widgets.Button(description="Reset values / bounds")
    reset_windows_button = widgets.Button(description="Reset windows")
    optimize_button = widgets.Button(description="Optimize", disabled=optimize is None)
    accept_button = widgets.Button(description="Apply suggestion", disabled=True)
    save_button = widgets.Button(description="Save windows + plots")
    controls = dict(values=values, bounds=bounds, exactly_one=exactly_one, auto_update=auto_update,
                    apply_init_cut=apply_init, apply_csr_cut=apply_csr,
                    optimization_target=target, optimization_balance_tolerance=balance_tolerance,
                    apply_button=apply_button, reset_button=reset_button,
                    optimize_button=optimize_button, accept_optimization_button=accept_button,
                    window_sliders=window_sliders, window_bounds=window_bounds)

    def synchronize_windows(limits=None):
        limits = read_window_bounds() if limits is None else limits
        previous = state["suspend"]
        state["suspend"] = True
        try:
            for name in names:
                relative = tuple(v - centers[name] for v in windows_ns[name])
                if name in selectors:
                    selectors[name].extents = relative
                if name in window_sliders:
                    slider = window_sliders[name]
                    low, high = (v - centers[name] for v in limits[name])
                    # Expand first so trait validation never clamps against an old range.
                    slider.min = min(slider.min, low)
                    slider.max = max(slider.max, high)
                    slider.value = relative
                    slider.min, slider.max = low, high
            titles()
        finally:
            state["suspend"] = previous

    def read_controls(require_within=True):
        proposed = {key: value for key, value in initial_settings.items()
                    if key not in dict(fields) and key != 'exactly_one'}
        limits = {}
        for key, _ in fields:
            value = float(values[key].value)
            low, high = (float(w.value) for w in bounds[key])
            if not np.isfinite([value, low, high]).all() or not 0 <= low <= high or value < 0:
                raise ValueError(f"{key}: use finite nonnegative values with Min <= Max")
            if require_within and not low <= value <= high:
                raise ValueError(f"{key}: value {value:g} is outside [{low:g}, {high:g}]")
            proposed[key], limits[key] = value, (low, high)
        proposed["exactly_one"] = bool(exactly_one.value)
        proposed['apply_init_cut'] = apply_init.value
        proposed['apply_csr_cut'] = apply_csr.value
        return proposed, limits

    def read_window_bounds():
        limits = {}
        for name in names:
            relative = [float(box.value) for box in window_bounds[name]]
            low, high = (v + centers[name] for v in relative)
            view_low, view_high = views_ns[name]
            if not np.isfinite(relative).all() or not view_low <= low < high <= view_high:
                raise ValueError(f"{name}: detection Min < Max must fit inside "
                                 f"[{view_low-centers[name]:g}, {view_high-centers[name]:g}] ns")
            limits[name] = (low, high)
        if limits["early"][0] >= limits["late"][1]:
            raise ValueError("Detection bounds must permit ordered, non-overlapping windows")
        return limits

    def bounded_windows(limits):
        selected = {}
        for name in names:
            low, high = limits[name]
            a, b = windows_ns[name]
            a, b = max(low, a), min(high, b)
            selected[name] = (a, b) if a < b else (low, high)
        if selected["early"][1] > selected["late"][0]:
            raise ValueError("Choose non-overlapping detection windows")
        return selected

    def invalidate(change=None, experiment=True):
        if state["suspend"] or state["closed"]:
            return
        state["revision"] += 1
        state["optimization"] = None
        accept_button.disabled = True
        if experiment:
            state["dirty"] = True
        message("Edits pending. Apply / update for the plot, or Optimize within the new bounds.")

    def refresh_plot():
        state["valid"] = False
        result = refresh(dict(windows_ns), bar_ax)
        if "histogram" in result and result["histogram"] is not state.get("last_histogram"):
            histogram_update(result["histogram"], result.get("photon_fit"))
            state["last_histogram"] = result["histogram"]
            draw_peaks()
        state.update(result=result, valid=True, pending_windows=False,
                     data_windows={name: tuple(windows_ns[name]) for name in names})
        bar_image.value = png(bar_figure)
        update_check_histograms(result.get("check_histograms", check_histograms))

    def apply_settings(event=None):
        if state["closed"]:
            return
        try:
            proposed, limits = read_controls()
            detection_limits = read_window_bounds()
            selected = bounded_windows(detection_limits)
            changed = selected != windows_ns
            windows_ns.update(selected)
            synchronize_windows(detection_limits)
            settings.clear()
            settings.update(proposed)
            refresh_plot()
            state.update(dirty=False, applied_bounds=limits, applied_window_bounds=detection_limits)
            if changed:
                draw_peaks()
            message("Updated. " + ("Windows clipped to detection bounds. " if changed else "") +
                    "Bounds apply to dragging, sliders and optimization. Save to record the result.")
        except Exception as error:
            message(f"Update failed: {error}", True)

    def select_window(name, lower, upper):
        if state["closed"]:
            return
        try:
            limits = read_window_bounds()
        except ValueError as error:
            synchronize_windows(state["applied_window_bounds"] or views_ns)
            message(str(error), True)
            return
        low, high = limits[name]
        lower, upper = sorted((float(lower), float(upper)))
        if not np.isfinite([lower, upper]).all():
            message("Choose finite detection-window edges", True)
            return
        selected = (max(low, round(lower, 3)), min(high, round(upper, 3)))
        try:
            proposed = bounded_windows(limits)
        except ValueError as error:
            message(str(error), True)
            return
        proposed[name] = selected
        if selected[0] >= selected[1] or proposed["early"][1] > proposed["late"][0]:
            synchronize_windows(state["applied_window_bounds"] or views_ns)
            message("Choose nonempty, non-overlapping windows", True)
        elif proposed != windows_ns:
            windows_ns.update(proposed)
            synchronize_windows(limits)
            state.update(pending_windows=True, optimization=None, revision=state["revision"] + 1)
            accept_button.disabled = True
            titles()
            if auto_update.value and not state["dirty"]:
                apply_settings()
            else:
                message("Window selected. Click Apply / update when ready.")
        else:
            # The dragged span may extend outside the limits even when clipping
            # produces the same numerical window as before.
            synchronize_windows(limits)
        draw_peaks()

    class ResponsiveSpanSelector(SpanSelector):
        last_motion = float("-inf")

        def onmove(self, event):
            now = time.monotonic()
            if now - self.last_motion < 0.08:
                return False
            self.last_motion = now
            return super().onmove(event)

        def release(self, event):
            super().onmove(event)
            return super().release(event)

    histogram_update(dict(time_ns=time_ns, counts=counts))
    for ax, name, color in zip(axes, names, ("#4477AA", "#EE7733")):
        selectors[name] = ResponsiveSpanSelector(
            ax, lambda a, b, key=name: select_window(key, a + centers[key], b + centers[key]),
            "horizontal", interactive=True, drag_from_anywhere=True, ignore_event_outside=False,
            useblit=bool(figure.canvas.supports_blit), minspan=0.001,
            props=dict(facecolor=color, alpha=0.25), handle_props=dict(color=color, linewidth=1.5))
        selectors[name].extents = tuple(v - centers[name] for v in windows_ns[name])
    titles()

    # Native sliders move entirely in the browser; only the release is sent to
    # Python. They provide a smoother alternative to dragging on the canvas.
    for name in names:
        low, high = views_ns[name]
        slider = widgets.FloatRangeSlider(
            value=tuple(v - centers[name] for v in windows_ns[name]),
            min=low - centers[name], max=high - centers[name], step=0.001,
            description=f"{name.capitalize()} (ns)", continuous_update=False, readout_format=".3f",
            layout=widgets.Layout(width="95%"), style={"description_width": "85px"})
        def slider_changed(change, key=name):
            if not state["suspend"]:
                select_window(key, *(float(v) + centers[key] for v in change["new"]))
        slider.observe(slider_changed, names="value")
        window_sliders[name] = slider

    def reset_values(event=None):
        state["suspend"] = True
        try:
            for key, _ in fields:
                values[key].value = initial_settings[key]
                for box, value in zip(bounds[key], initial_bounds[key]):
                    box.value = value
            exactly_one.value = initial_settings["exactly_one"]
            apply_init.value = initial_settings.get('apply_init_cut', True)
            apply_csr.value = initial_settings.get('apply_csr_cut', True)
        finally:
            state["suspend"] = False
        invalidate()
        apply_settings()

    def reset_windows(event=None):
        state["suspend"] = True
        try:
            for name in names:
                for box, value in zip(window_bounds[name], initial_window_bounds[name]):
                    box.value = value
        finally:
            state["suspend"] = False
        windows_ns.update(initial_windows)
        try:
            limits = read_window_bounds()
            windows_ns.update(bounded_windows(limits))
            synchronize_windows(limits)
        except ValueError as error:
            message(str(error), True)
            return
        state["dirty"] = True
        state.update(pending_windows=True, revision=state["revision"] + 1, optimization=None)
        accept_button.disabled = True
        draw_peaks()
        message("Windows and detection bounds reset. Click Apply / update.")

    def finish_optimization(proposal, error, revision):
        if state["closed"]:
            return
        state["optimization_running"] = False
        optimize_button.disabled = False
        if state["revision"] != revision:
            message("Inputs changed during search. Click Optimize again.")
            return
        if error is not None:
            message(f"Optimization failed: {error}", True)
            return
        state["optimization"] = proposal
        accept_button.disabled = not proposal["success"]
        if not proposal["success"]:
            best = max(proposal.get('trials', []), key=lambda row: row['training_lower'], default=None)
            diagnostic = (f" Highest observed-count training lower bound searched: "
                          f"{100*best['training_lower']:.2f}% "
                          f"(point estimate {100*best['training_fidelity']:.2f}%, "
                          f"N={best['training_events']}; may fail balance/support)." if best else '')
            message("No supported candidate met both the fidelity and 50:50 balance targets. "
                    f"Target is an observed-count lower bound of {100*proposal['target_fidelity']:.2f}%, "
                    "not the SSR-calibrated value on the plot." + diagnostic +
                    " Adjust Min observed F_Z, the balance tolerance, bounds or search budget.", True)
            return
        full, train, check = proposal["full"], proposal["training"], proposal["validation"]
        def ratio(metric):
            value = metric.get("balance_fraction", float("nan"))
            return f"{100*value:.1f}:{100*(1-value):.1f}" if np.isfinite(value) else "unavailable"
        validation = (f"Held-out F_Z {100*check['fidelity']:.2f}% (lower {100*check['lower']:.2f}%, N={check['events']})"
                      if check is not None and check["events"] else "Held-out check unavailable")
        if check is not None and check["lower"] < proposal["target_fidelity"]:
            validation += "; BELOW target, not validated"
        if check is not None and check.get("events"):
            validation += f"; e2:l1 {ratio(check)}"
            if proposal.get("validation_balance_passed") is False:
                validation += "; balance OUTSIDE tolerance, not validated"
        balance_warning = "; all-data balance OUTSIDE tolerance" if proposal.get("full_balance_passed") is False else ""
        duration_note = (f"Shared early/late duration: {proposal['window_duration_ns']:g} ns.\n"
                         if "window_duration_ns" in proposal else "")
        if "window_offsets_ns" in proposal:
            low, high = proposal["window_offsets_ns"]
            duration_note = (f"Both windows: {low:g} to {high:g} ns relative to their fitted zero "
                             f"(duration {proposal['window_duration_ns']:g} ns).\n")
        message(f"Suggested all-data count-based F_Z {100*full['fidelity']:.2f}%, {full['rate_hz']:.3f} Hz; "
                f"search lower bound {100*train['lower']:.2f}% ({proposal['evaluations']} trials).\n"
                f"e2:l1 {ratio(full)}; training {ratio(train)} "
                f"(50:50 +/- {100*proposal.get('balance_tolerance', 0.05):g} pp){balance_warning}.\n"
                f"{validation}.\n{duration_note}Apply suggestion to view its windows and cuts.")

    def start_optimization(event=None):
        if optimize is None or state["closed"] or state["optimization_running"]:
            return
        try:
            proposed, limits = read_controls(require_within=False)
            detection_limits = read_window_bounds()
            goal = float(target.value) / 100
            tolerance = float(balance_tolerance.value)/100
            if not np.isfinite(goal) or not 0 < goal < 1:
                raise ValueError("Min F_Z must be between 0 and 100 percent")
            if not np.isfinite(tolerance) or not 0 <= tolerance <= 0.5:
                raise ValueError("50:50 tolerance must be between 0 and 50 percentage points")
        except Exception as error:
            message(str(error), True)
            return
        revision = state["revision"]
        state.update(optimization_running=True, optimization=None, optimization_bounds=limits)
        optimize_button.disabled = accept_button.disabled = True
        message("Searching cached events in the background; current plot remains active.")
        arguments = (dict(windows_ns), proposed, goal, dict(limits), dict(detection_limits), tolerance)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                finish_optimization(optimize(*arguments), None, revision)
            except Exception as error:
                finish_optimization(None, error, revision)
            return
        if "executor" not in state:
            state["executor"] = ThreadPoolExecutor(max_workers=1, thread_name_prefix="native-window-search")
        future = state["executor"].submit(optimize, *arguments)
        state["optimization_future"] = future

        def completed(future):
            if state["closed"]:
                return
            try:
                result, error = future.result(), None
            except Exception as exception:
                result, error = None, exception
            try:
                loop.call_soon_threadsafe(finish_optimization, result, error, revision)
            except RuntimeError:
                pass
        future.add_done_callback(completed)

    def apply_optimization(event=None):
        proposal = state["optimization"]
        if state["optimization_running"] or proposal is None or not proposal["success"]:
            message("Optimize successfully before applying a suggestion.", True)
            return
        try:
            _, limits = read_controls(require_within=False)
            detection_limits = read_window_bounds()
            for key, _ in fields:
                if not limits[key][0] <= proposal["settings"][key] <= limits[key][1]:
                    raise ValueError(f"Suggested {key} is outside the bounds")
            for name, (low, high) in proposal["windows"].items():
                if not detection_limits[name][0] <= low < high <= detection_limits[name][1]:
                    raise ValueError("Suggested window leaves its detection bounds")
            if proposal.get("search_config", {}).get("equal_window_durations"):
                durations_ps = [round(high * 1000) - round(low * 1000)
                                for low, high in proposal["windows"].values()]
                if len(set(durations_ps)) != 1:
                    raise ValueError("Suggested early and late windows must have equal durations")
            if proposal.get("search_config", {}).get("equal_relative_windows"):
                reference = proposal["search_config"]["reference_centers_ns"]
                offsets = [tuple(round(v * 1000) - round(reference[name] * 1000)
                                 for v in proposal["windows"][name]) for name in ("early", "late")]
                if offsets[0] != offsets[1]:
                    raise ValueError("Suggested early and late windows must have identical offsets from their fitted zero")
        except Exception as error:
            message(str(error), True)
            return
        state["suspend"] = True
        try:
            for key, _ in fields:
                values[key].value = proposal["settings"][key]
            exactly_one.value = proposal["settings"]["exactly_one"]
            windows_ns.update({key: tuple(value) for key, value in proposal["windows"].items()})
            synchronize_windows()
        finally:
            state["suspend"] = False
        titles()
        draw_peaks()
        apply_settings()

    def save_windows(event=None):
        if state["dirty"] or state["pending_windows"] or not state["valid"]:
            message("Apply / update before saving so the plot and saved settings agree.", True)
            return
        if save is not None:
            try:
                payload = dict(state["result"], threshold_bounds=state["applied_bounds"],
                               window_bounds_ns=state["applied_window_bounds"], bar_figure=bar_figure)
                if check_figure is not None:
                    payload["check_histogram_figure"] = check_figure
                    payload["check_histograms"] = state["check_histograms"]
                if state["optimization"] is not None:
                    payload["optimization"] = state["optimization"]
                destination = save(figure, dict(windows_ns), payload)
                message(f"Saved windows, bounds, settings and plots to {destination}")
            except Exception as error:
                message(f"Save failed: {error}", True)

    for control in [*values.values(), *(box for pair in bounds.values() for box in pair),
                    *(box for pair in window_bounds.values() for box in pair), exactly_one, apply_init, apply_csr]:
        control.observe(invalidate, names="value")
    target.observe(lambda change: invalidate(change, experiment=False), names="value")
    balance_tolerance.observe(lambda change: invalidate(change, experiment=False), names="value")
    apply_button.on_click(apply_settings)
    reset_button.on_click(reset_values)
    reset_windows_button.on_click(reset_windows)
    optimize_button.on_click(start_optimization)
    accept_button.on_click(apply_optimization)
    save_button.on_click(save_windows)
    root = widgets.VBox([
        widgets.HTML("<b>Drag windows, then Apply / update.</b> Editing controls does not redraw the plots. "
                     "Pan/zoom must be off while selecting. Bounds are inclusive limits on threshold values. "
                     "Optimization uses identical start/stop offsets from each fitted zero for early and late."),
        *([check_image] if check_figure is not None else []),
        fit_status,
        peak_widget,
        widgets.VBox(list(window_sliders.values())),
        widgets.VBox(window_bound_rows),
        widgets.HBox([widgets.VBox(rows), widgets.VBox([apply_init, apply_csr, exactly_one, auto_update, target, balance_tolerance,
                                                      apply_button, reset_button])],
                     layout=widgets.Layout(flex_flow="row wrap")),
        widgets.HBox([reset_windows_button, optimize_button, accept_button, save_button],
                     layout=widgets.Layout(flex_flow="row wrap")),
        status, bar_image])

    def close_editor(event=None):
        if state["closed"]:
            return
        state["closed"] = True
        for selector in selectors.values():
            selector.disconnect_events()
        if "executor" in state:
            state["executor"].shutdown(wait=False, cancel_futures=True)
        plt.close(figure)
        bar_figure.clear()
        if check_figure is not None:
            check_figure.clear()
        pending, seen = [root], set()
        while pending:
            control = pending.pop()
            if id(control) in seen:
                continue
            seen.add(id(control))
            pending.extend(getattr(control, "children", ()))
            control.close()

    figure.canvas.mpl_connect("close_event", close_editor)
    apply_settings()
    draw_peaks()
    if display_ui:
        from IPython.display import display
        display(root)
    return dict(figure=figure, selectors=selectors, root=root, controls=controls, state=state,
                status=status, bar_axis=bar_ax, bar_image=bar_image, histogram_lines=lines,
                check_histogram_figure=check_figure, check_histogram_image=check_image,
                check_threshold_lines=check_lines, photon_fit_lines=fit_lines, fit_status=fit_status,
                select_window=select_window, apply_settings=apply_settings,
                optimize=start_optimization, apply_optimization=apply_optimization,
                reset=reset_windows, reset_settings=reset_values, save=save_windows, close=close_editor,
                count_settings=settings, centers_ns=centers)

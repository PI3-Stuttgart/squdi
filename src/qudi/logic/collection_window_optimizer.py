"""Bounded offline search for photon windows and SSR/CSR count thresholds.

Only event-bearing shots are needed: the objective uses overall coincidence
counts, without per-projection exposure correction. Acquisition time is fixed.
This module has no Qudi, GUI, hardware, or file-access dependencies.
"""
import time

import numpy as np


def threshold_grid_from_bounds(bounds, step=1.0, max_points=512):
    """Inclusive, bounded threshold grids without allocating enormous ranges."""
    if not np.isfinite(step) or step <= 0:
        raise ValueError("Threshold grid step must be positive")
    grids = {}
    for key, limits in bounds.items():
        values = np.asarray(limits, dtype=float)
        if values.shape != (2,) or not np.isfinite(values).all() or not 0 <= values[0] <= values[1]:
            raise ValueError(f"{key}: need finite nonnegative Min <= Max")
        low, high = map(float, values)
        if (high - low) / step + 2 > max_points:
            raise ValueError(f"{key}: range is too wide; narrow the bounds or increase the threshold step")
        grids[key] = np.unique(np.r_[np.arange(low, high, step), low, high]).tolist()
    return grids


def prepare_optimizer_data(cache, views_ns, validation_fraction=0.2):
    """Build a small, immutable search table and a separate sweep holdout."""
    if not 0 <= validation_fraction < 0.5:
        raise ValueError("validation_fraction must be in [0, 0.5)")
    views = {key: tuple(map(float, views_ns[key])) for key in ("early", "late")}
    if any(not np.isfinite(v).all() or v[0] >= v[1] for v in views.values()):
        raise ValueError("Need increasing finite zoom ranges")
    if views["early"][1] > views["late"][0]:
        raise ValueError("Optimization zoom ranges must not overlap")
    sweeps = sorted({entry["sweep"] for entry in cache["entries"]})
    held_out = set()
    if validation_fraction and len(sweeps) >= 5:
        n = max(1, int(np.ceil(len(sweeps) * validation_fraction)))
        proposed = set(sweeps[-n:])
        train_states = {e["state"] for e in cache["entries"] if e["sweep"] not in proposed}
        test_states = {e["state"] for e in cache["entries"] if e["sweep"] in proposed}
        required_states = {entry['state'] for entry in cache['entries']}
        if train_states == test_states == required_states:
            held_out = proposed
    checks, spins, training, indices, delays = [], [], [], [], []
    offset = 0
    for entry in cache["entries"]:
        keep = np.zeros(len(entry["delay_ps"]), dtype=bool)
        for low, high in views.values():
            keep |= ((entry["delay_ps"] >= round(low * 1000))
                     & (entry["delay_ps"] < round(high * 1000)))
        shot_ids, inverse = np.unique(entry["shot_index"][keep], return_inverse=True)
        checks.append(entry["shot_counts"][shot_ids].copy())
        spins.append(np.full(len(shot_ids), ("e1", "e2").index(entry["state"]), dtype=np.uint8))
        training.append(np.full(len(shot_ids), entry["sweep"] not in held_out, dtype=bool))
        indices.append(inverse.astype(np.int64) + offset)
        delays.append(entry["delay_ps"][keep].copy())
        offset += len(shot_ids)
    if not checks or not offset:
        raise ValueError("No photons in the permitted collection ranges")
    result = dict(checks=np.concatenate(checks), spin=np.concatenate(spins),
                  training=np.concatenate(training), indices=np.concatenate(indices),
                  delays=np.concatenate(delays), views=views,
                  training_sweeps=[s for s in sweeps if s not in held_out],
                  validation_sweeps=sorted(held_out))
    for key in ("checks", "spin", "training", "indices", "delays"):
        result[key].setflags(write=False)
    return result


def _population_metrics(counts):
    counts = np.asarray(counts, dtype=np.int64)
    total = int(counts.sum())
    correct = int(counts[1, 0] + counts[0, 1])
    fraction = float(counts[1, 0]/correct) if correct else float("nan")
    deviation = abs(fraction-0.5) if correct else 0.5
    balance_score = 4*fraction*(1-fraction) if correct else 0.0
    balance = dict(balance_fraction=fraction, balance_deviation=deviation,
                   balance_score=balance_score, balanced_events=total*balance_score)
    if not total:
        return dict(events=0, correct=0, fidelity=float("nan"), lower=0.0,
                    counts=counts.tolist(), **balance)
    p, z = correct / total, 1.959963984540054
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    half = z * np.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return dict(events=total, correct=correct, fidelity=p, lower=max(0.0, float(center - half)),
                counts=counts.tolist(), **balance)


def optimizer_counts(problem, windows_ns, settings):
    """Exact full-data and search-subset coincidences from the sparse table."""
    n = len(problem["checks"])
    counts = []
    for name in ("early", "late"):
        low, high = (int(round(v * 1000)) for v in windows_ns[name])
        inside = (problem["delays"] >= low) & (problem["delays"] < high)
        counts.append(np.bincount(problem["indices"][inside], minlength=n))
    early_counts, late_counts = counts
    if settings["exactly_one"]:
        early = (early_counts == 1) & (late_counts == 0)
        late = (early_counts == 0) & (late_counts == 1)
    else:
        a = early_counts > settings["photon_threshold"]
        b = late_counts > settings["photon_threshold"]
        early, late = a & ~b, b & ~a
    checks = problem["checks"]
    valid = np.ones(n, dtype=bool)
    if settings.get('apply_init_cut', True):
        valid &= checks[:, 0] < settings['initial_max']
    if settings.get('apply_csr_cut', True):
        valid &= checks[:, 2] > settings['final_min']
    bright = checks[:, 1] > settings['ssr_threshold']
    answers = problem['spin']
    if settings.get('full_ssr', False):
        answers = np.where(bright, answers, 1-answers)
    else:
        valid &= bright
    full, train = np.zeros((2, 2), dtype=np.int64), np.zeros((2, 2), dtype=np.int64)
    for column, selected in enumerate((early, late)):
        mask = valid & selected
        full[:, column] = np.bincount(answers[mask], minlength=2)
        train[:, column] = np.bincount(answers[mask & problem["training"]], minlength=2)
    return full, train


def optimize_collection_settings(problem, windows_ns, settings, target_fidelity=0.95,
                                 window_step_ns=1.0, min_window_ns=2.0,
                                 min_events=50, min_events_per_projection=10,
                                 max_evaluations=5000, max_seconds=3.0,
                                 threshold_values=None, seed=7,
                                 acquisition_time_s=None, threshold_bounds=None, window_bounds=None,
                                 balance_tolerance=0.05, centers_ns=None):
    """Maximize rate with fidelity, 50:50 and identical-relative-window constraints.

    Seeded multistart coordinate search; bounded, heuristic, not a proof of a
    global maximum. Held-out sweeps never influence selection. The photon mode
    (exactly one vs threshold-based) is fixed throughout the search.
    r = early/e2 / (early/e2 + late/e1); require |r - 0.5| <= tolerance.
    Within these constraints, maximize events * 4*r*(1-r), rewarding rate and
    closer balance. Raw counts and bar normalization are never rescaled.
    Search ONE start offset and ONE duration relative to each fitted prompt
    center. Both offsets are identical in every trial. Centers are rounded to
    the integer-picosecond precision used to count photons. Legacy callers
    without centers use the documented zoom origin (view start + 10 ns).
    """
    if not 0 < target_fidelity < 1:
        raise ValueError("Target fidelity must be between zero and one")
    if not np.isfinite(balance_tolerance) or not 0 <= balance_tolerance <= 0.5:
        raise ValueError("50:50 balance tolerance must be between zero and 0.5")
    if min(window_step_ns, min_window_ns, max_seconds) <= 0:
        raise ValueError("Search spacing, minimum width and time budget must be positive")
    if min_events < 1 or min_events_per_projection < 1 or max_evaluations < 1:
        raise ValueError("Event guards and evaluation budget must be positive")
    started = time.perf_counter()
    rng = np.random.default_rng(seed)
    defaults = dict(initial_max=range(1, 6), ssr_threshold=range(13), final_min=range(31),
                    photon_threshold=range(3))
    defaults.update(threshold_values or {})
    keys = ("initial_max", "ssr_threshold", "final_min", "photon_threshold")
    bounds = threshold_bounds or {}
    # Validate even fixed/inactive thresholds, and never append a current value
    # outside a requested bound as an extra optimization candidate.
    for key, limits in bounds.items():
        values = np.asarray(limits, dtype=float)
        if (key not in keys or values.shape != (2,) or not np.isfinite(values).all()
                or not 0 <= values[0] <= values[1]):
            raise ValueError(f"{key}: need finite nonnegative Min <= Max")
    grids = []
    for key in keys:
        values = ([settings[key]] if key == "photon_threshold" and settings["exactly_one"]
                  else [*defaults[key], settings[key]])
        values = np.unique(np.asarray(values, dtype=float))
        if not len(values) or not np.isfinite(values).all() or (values < 0).any():
            raise ValueError("Threshold grids must contain finite nonnegative values")
        if key in bounds:
            low, high = map(float, bounds[key])
            values = np.unique(np.r_[values[(values >= low) & (values <= high)], low, high])
            if key == "photon_threshold" and settings["exactly_one"]:
                values = np.array([float(np.clip(settings[key], low, high))])
        grids.append(values)
    detection_bounds = dict(problem["views"])
    for name, limits in (window_bounds or {}).items():
        values = np.asarray(limits, dtype=float)
        if name not in detection_bounds or values.shape != (2,) or not np.isfinite(values).all():
            raise ValueError(f"{name}: detection bounds need two finite times in ns")
        low, high = values
        view_low, view_high = problem["views"][name]
        if not view_low <= low < high <= view_high:
            raise ValueError(f"{name}: detection bounds must fit inside its cached zoom range")
        detection_bounds[name] = (float(low), float(high))
    step_ps = int(round(window_step_ns * 1000))
    min_width_ps = int(np.ceil(min_window_ns * 1000 - 1e-9))
    if step_ps < 1:
        raise ValueError("Window search spacing must be at least one picosecond")
    supplied_centers = (centers_ns if centers_ns is not None else
                        {name: problem["views"][name][0] + 10 for name in ("early", "late")})
    fitted_centers = {}
    for name in ("early", "late"):
        if name not in supplied_centers or not np.isfinite(supplied_centers[name]):
            raise ValueError("Need finite early/late fitted centers for relative-window optimization")
        fitted_centers[name] = float(supplied_centers[name])
    center_ps = {name: int(round(value * 1000)) for name, value in fitted_centers.items()}
    reference_centers = {name: value / 1000 for name, value in center_ps.items()}
    bounds_ps = {}
    for name in ("early", "late"):
        view_low, view_high = problem["views"][name]
        current = np.asarray(windows_ns[name], dtype=float)
        if (current.shape != (2,) or not np.isfinite(current).all()
                or not view_low <= current[0] < current[1] <= view_high):
            raise ValueError("Current collection windows must be inside optimization ranges")
        low, high = detection_bounds[name]
        lo_ps = int(np.ceil(low * 1000 - 1e-9))
        hi_ps = int(np.floor(high * 1000 + 1e-9))
        bounds_ps[name] = (lo_ps, hi_ps)
        if hi_ps - lo_ps < min_width_ps:
            raise ValueError(f"{name}: detection bounds are narrower than min_window_ns")
    if detection_bounds["early"][0] + min_window_ns > detection_bounds["late"][1] - min_window_ns:
        raise ValueError("Detection bounds cannot fit two ordered windows of the minimum width")
    # Intersect the bounds AFTER translating each range to its own fitted zero.
    # This prevents separate clipping from breaking the shared relative window.
    relative_low = max(bounds_ps[name][0] - center_ps[name] for name in ("early", "late"))
    relative_high = min(bounds_ps[name][1] - center_ps[name] for name in ("early", "late"))
    if relative_high - relative_low < min_width_ps:
        raise ValueError("Early/late detection bounds have no common relative window of the minimum width")
    relative_current = [np.rint(np.asarray(windows_ns[name]) * 1000) - center_ps[name]
                        for name in ("early", "late")]
    values = np.concatenate((np.arange(relative_low, relative_high - min_width_ps + 1, step_ps),
                             [relative_high - min_width_ps], *relative_current,
                             [np.mean([value[0] for value in relative_current])]))
    values = np.unique(np.clip(np.rint(values).astype(np.int64), relative_low, relative_high - min_width_ps))
    grids.append(values / 1000)
    max_width_ps = relative_high - relative_low
    current_widths_ps = [int(round((stop - start) * 1000)) for start, stop in windows_ns.values()]
    widths_ps = np.r_[np.arange(min_width_ps, max_width_ps + 1, step_ps),
                      max_width_ps, current_widths_ps]
    widths_ps = np.unique(np.clip(widths_ps, min_width_ps, max_width_ps)).astype(np.int64)
    grids.append(widths_ps / 1000)

    def decode(vector):
        values = [float(grid[index]) for grid, index in zip(grids, vector)]
        proposed = dict(zip(keys, values[:4]), exactly_one=bool(settings["exactly_one"]))
        proposed.update({key: settings[key] for key in ('full_ssr', 'apply_init_cut', 'apply_csr_cut', 'probe_states')
                         if key in settings})
        offset_ps = int(round(values[4] * 1000))
        width_ps = int(round(values[5] * 1000))
        windows = {}
        for name in ("early", "late"):
            start_ps = center_ps[name] + offset_ps
            windows[name] = (start_ps / 1000, (start_ps + width_ps) / 1000)
        return windows, proposed

    def encode_windows(windows):
        """Project initial/seed windows onto one shared relative interval."""
        desired_width = min(stop - start for start, stop in windows.values())
        width_index = int(np.argmin(abs(grids[5] - desired_width)))
        width_ps = int(widths_ps[width_index])
        vector = [int(np.argmin(abs(grid - settings[key]))) for key, grid in zip(keys, grids[:4])]
        allowed = np.flatnonzero(np.rint(grids[4] * 1000).astype(np.int64) + width_ps <= relative_high)
        desired_start = np.mean([windows[name][0] - reference_centers[name] for name in ("early", "late")])
        target = float(np.clip(desired_start, relative_low / 1000, (relative_high - width_ps) / 1000))
        start_index = int(allowed[np.argmin(abs(grids[4][allowed] - target))])
        return tuple([*vector, start_index, width_index])

    baseline = encode_windows(windows_ns)
    records, best = {}, None

    class BudgetReached(Exception):
        pass

    def evaluate(vector):
        nonlocal best
        if time.perf_counter() - started >= max_seconds:
            raise BudgetReached
        vector = tuple(vector)
        if vector in records:
            return records[vector]
        if len(records) >= max_evaluations:
            raise BudgetReached
        windows, proposed = decode(vector)
        if any(not bounds_ps[name][0] <= round(start * 1000) < round(stop * 1000) <= bounds_ps[name][1]
               for name, (start, stop) in windows.items()):
            return None
        if any(stop - start < min_window_ns - 1e-9 for start, stop in windows.values()):
            return None
        if windows["early"][1] > windows["late"][0]:
            return None
        full_counts, train_counts = optimizer_counts(problem, windows, proposed)
        metric = _population_metrics(train_counts)
        per_projection = train_counts.sum(axis=1)
        supported = (metric["events"] >= min_events
                     and int(per_projection.min()) >= min_events_per_projection)
        balance_ok = bool(metric["correct"] and metric["balance_deviation"] <= balance_tolerance+1e-12)
        feasible = supported and metric["lower"] >= target_fidelity and balance_ok
        support = min(1.0, metric["events"] / min_events) * min(
            1.0, float(per_projection.min()) / min_events_per_projection)
        balance_progress = (1.0 if balance_tolerance == 0.5 else max(0.0,
            1-max(0.0, metric["balance_deviation"]-balance_tolerance)/(0.5-balance_tolerance)))
        rank = ((1, metric["balanced_events"], metric["balance_score"], metric["lower"], metric["events"])
                if feasible else (0, support*min(1.0, metric["lower"]/target_fidelity)*balance_progress,
                                  metric["balance_score"], metric["lower"], metric["events"]))
        row = dict(vector=vector, windows=windows, settings=proposed, training=metric,
                   full_counts=full_counts, training_counts=train_counts,
                   feasible=bool(feasible), rank=rank)
        records[vector] = row
        if best is None or rank > best["rank"]:
            best = row
        return row

    try:
        evaluate(baseline)
        # Explore shared relative starts/durations, anchored to the fitted centers.
        seeds = [baseline]
        for start_offset in (0, 2, 4, 6):
            for stop_offset in (10, 20, 30):
                seed_windows = {}
                for name in ("early", "late"):
                    center = reference_centers[name]
                    seed_windows[name] = (center + start_offset, center + stop_offset)
                vector = encode_windows(seed_windows)
                seeds.append(vector)
                evaluate(vector)
        for _ in range(96):
            vector = tuple(int(rng.integers(len(grid))) for grid in grids)
            evaluate(vector)
        seeds += [row["vector"] for row in sorted(records.values(), key=lambda r: r["rank"], reverse=True)[:12]]
        seeds = list(dict.fromkeys(seeds))
        for seed_vector in seeds:
            current = evaluate(seed_vector)
            if current is None:
                continue
            for _ in range(3):
                improved = False
                for dimension in rng.permutation(len(grids)):
                    local = current
                    for index in range(len(grids[dimension])):
                        trial = list(current["vector"])
                        trial[dimension] = index
                        row = evaluate(trial)
                        if row is not None and row["rank"] > local["rank"]:
                            local = row
                    if local["rank"] > current["rank"]:
                        current, improved = local, True
                if not improved:
                    break
    except BudgetReached:
        pass
    elapsed = time.perf_counter() - started
    if best is None:
        raise ValueError("No valid window combinations fit the minimum window width")
    full = _population_metrics(best["full_counts"])
    validation = (_population_metrics(best["full_counts"] - best["training_counts"])
                  if problem["validation_sweeps"] else None)
    duration = float(acquisition_time_s) if acquisition_time_s is not None else float("nan")
    full["rate_hz"] = full["events"] / duration if np.isfinite(duration) and duration > 0 else float("nan")
    full["balanced_rate_hz"] = full["balanced_events"]/duration if np.isfinite(duration) and duration > 0 else float("nan")
    full_balance_passed = bool(full["correct"] and full["balance_deviation"] <= balance_tolerance+1e-12)
    validation_fidelity_passed = (bool(validation["events"] and validation["lower"] >= target_fidelity)
                                  if validation is not None else None)
    validation_balance_passed = (bool(validation["correct"] and
        validation["balance_deviation"] <= balance_tolerance+1e-12) if validation is not None else None)
    trials = []
    for row in records.values():
        trials.append(dict(**row["settings"], early_start_ns=row["windows"]["early"][0],
            early_stop_ns=row["windows"]["early"][1], late_start_ns=row["windows"]["late"][0],
            late_stop_ns=row["windows"]["late"][1], window_duration_ns=float(grids[5][row["vector"][5]]),
            start_offset_ns=float(grids[4][row["vector"][4]]),
            stop_offset_ns=float(grids[4][row["vector"][4]] + grids[5][row["vector"][5]]),
            training_events=row["training"]["events"],
            training_fidelity=row["training"]["fidelity"], training_lower=row["training"]["lower"],
            training_balance_fraction=row["training"]["balance_fraction"],
            training_balance_deviation=row["training"]["balance_deviation"],
            training_balanced_events=row["training"]["balanced_events"],
            feasible=row["feasible"]))
    return dict(success=best["feasible"], windows=best["windows"], settings=best["settings"],
                window_duration_ns=float(grids[5][best["vector"][5]]),
                window_offsets_ns=(float(grids[4][best["vector"][4]]),
                                   float(grids[4][best["vector"][4]] + grids[5][best["vector"][5]])),
                training=best["training"], validation=validation, full=full,
                validation_passed=(validation_fidelity_passed and validation_balance_passed
                                   if validation is not None else None),
                validation_fidelity_passed=validation_fidelity_passed,
                validation_balance_passed=validation_balance_passed, full_balance_passed=full_balance_passed,
                target_fidelity=float(target_fidelity), balance_tolerance=float(balance_tolerance),
                evaluations=len(records), elapsed_s=elapsed,
                training_sweeps=problem["training_sweeps"], validation_sweeps=problem["validation_sweeps"],
                search_config=dict(window_step_ns=window_step_ns, min_window_ns=min_window_ns,
                    min_events=min_events, min_events_per_projection=min_events_per_projection,
                    max_evaluations=max_evaluations, max_seconds=max_seconds, seed=seed,
                    balance_tolerance=float(balance_tolerance),
                    equal_window_durations=True, window_precision_ps=1,
                    equal_relative_windows=True, reference_centers_ns=reference_centers,
                    fitted_centers_ns=fitted_centers,
                    common_relative_bounds_ns=[relative_low / 1000, relative_high / 1000],
                    shared_start_values_ns=grids[4].tolist(), shared_duration_values_ns=grids[5].tolist(),
                    objective="events * 4*r*(1-r); r = early_e2 / (early_e2 + late_e1)",
                    threshold_values={key: grid.tolist() for key, grid in zip(keys, grids[:4])},
                    threshold_bounds={key: list(map(float, limits)) for key, limits in bounds.items()},
                    window_bounds_ns={key: list(limits) for key, limits in detection_bounds.items()}),
                trials=trials)

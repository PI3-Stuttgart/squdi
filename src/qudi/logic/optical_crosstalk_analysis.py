"""Offline, matched-exposure optical crosstalk analysis; no Qudi/hardware imports."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
from scipy.stats import beta
from scipy.optimize import least_squares
from scipy.special import erf, xlogy
from scipy.ndimage import gaussian_filter1d


def fit_prompt_gaussians(analysis, window_ns=None, search_window_ns=None, half_width_ns=3.0):
    """Bin-integrated Gaussian + constant, fitted to each state's Poisson counts.

    Widths describe the detected prompt, including the instrument response.
    """
    edges = np.asarray(analysis.edges_ps, dtype=float)/1000
    centers = (edges[:-1]+edges[1:])/2
    if not np.isfinite(half_width_ns) or half_width_ns <= 0:
        raise ValueError('Gaussian fit half width must be finite and positive.')
    if window_ns is None:
        search = np.ones(len(centers), dtype=bool)
        if search_window_ns is not None:
            search &= (centers >= search_window_ns[0]) & (centers <= search_window_ns[1])
        pooled = sum(np.asarray(values, dtype=float) for values in analysis.counts.values())
        if not search.any() or pooled[search].sum() <= 0:
            raise ValueError('No prompt counts in the Gaussian search range.')
        smoothed = gaussian_filter1d(pooled, max(.3/analysis.bin_width_ns, .5))
        index = np.flatnonzero(search)[np.argmax(smoothed[search])]
        window_ns = (max(edges[0], centers[index]-half_width_ns),
                     min(edges[-1], centers[index]+half_width_ns))
        # Include the requested span even when its edges fall between coarse bins.
        window_ns = (edges[max(0, np.searchsorted(edges, window_ns[0], side='right')-1)],
                     edges[min(len(edges)-1, np.searchsorted(edges, window_ns[1], side='left'))])
    lo, hi = np.asarray(window_ns, dtype=float)
    if not np.isfinite([lo, hi]).all() or not edges[0] <= lo < hi <= edges[-1]:
        raise ValueError('Gaussian fit window must be increasing and inside the histogram.')
    selected = (edges[:-1] >= lo-1e-9) & (edges[1:] <= hi+1e-9)
    left, right, time = edges[:-1][selected], edges[1:][selected], centers[selected]
    if len(time) < 8:
        raise ValueError('Gaussian fit needs at least eight complete histogram bins.')
    span = right[-1]-left[0]
    sigma_min, sigma_max = analysis.bin_width_ns/10, span/2
    conversion = 2*np.sqrt(2*np.log(2))
    fits, rows = {}, []
    for state, counts in analysis.counts.items():
        y = np.asarray(counts, dtype=float)[selected]
        if analysis.exposures[state] <= 0 or y.sum() < 20:
            rows.append(dict(state=state, status='Too few selected prompt photons', reliable=False))
            continue

        def expected(p):
            amplitude, center, sigma, baseline = p
            return np.maximum(amplitude*sigma*np.sqrt(np.pi/2)*(
                erf((right-center)/(np.sqrt(2)*sigma))-erf((left-center)/(np.sqrt(2)*sigma)))
                + baseline*(right-left), 1e-12)

        def residual(p):
            mu = expected(p)
            deviance = 2*(xlogy(y, y/mu)-y+mu)
            return np.sign(y-mu)*np.sqrt(np.maximum(deviance, 0))

        density = y/(right-left)
        baseline = max(float(np.percentile(density, 15)), .01)
        initial = [max(float(density.max()-baseline), 1), time[np.argmax(y)],
                   min(.8, span/4), baseline]
        result = least_squares(residual, initial, bounds=(
            [0, left[0], sigma_min, 0], [np.inf, right[-1], sigma_max, np.inf]), max_nfev=5000)
        p = result.x
        covariance = np.linalg.pinv(result.jac.T@result.jac)
        se = np.sqrt(np.maximum(np.diag(covariance), 0))
        reliable = bool(result.success and np.linalg.matrix_rank(result.jac) == 4
                        and p[2] > sigma_min*1.01 and p[2] < sigma_max*.99
                        and left[0]+p[2] < p[1] < right[-1]-p[2])
        fits[state] = dict(params=p, covariance=covariance, window_ns=(left[0], right[-1]),
            reliable=reliable, model=lambda t, p=p: p[0]*np.exp(-.5*((np.asarray(t)-p[1])/p[2])**2)+p[3])
        rows.append(dict(state=state, center_ns=p[1], center_se_ns=se[1], sigma_ns=p[2],
            fwhm_ns=conversion*p[2], fwhm_se_ns=conversion*se[2],
            amplitude_counts_per_ns=p[0], baseline_counts_per_ns=p[3],
            fit_start_ns=left[0], fit_stop_ns=right[-1], prompt_counts=int(y.sum()),
            deviance_reduced=float(np.sum(residual(p)**2)/(len(y)-4)),
            reliable=reliable, status='ok' if reliable else 'Fit poorly constrained'))
    return dict(fits=fits, summary=pd.DataFrame(rows), window_ns=tuple(window_ns))


def _raw_helpers():
    path = Path(__file__).with_name('correlation_analysis.py')
    spec = importlib.util.spec_from_file_location('crosstalk_raw_io', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _index(directory, raw, wanted, recording_io):
    files = sorted(directory.glob('*.npz'))
    if raw:
        files += [p.with_suffix('.ttbin') for p in sorted(directory.glob('*.json'))
                  if not p.with_suffix('.npz').exists() and p.with_suffix('.ttbin').exists()]
    result = {}
    for path in files:
        meta = recording_io.recording_metadata(path)
        if raw and meta.get('status') != 'complete':
            continue
        rows = meta.get('scan_rows', [])
        if len(rows) != 1:
            raise ValueError(f'{path.name}: expected one scan row')
        row = rows[0]
        key = (int(row['sweeps']), row.get('init_state'))
        if key not in wanted:
            continue
        if key in result:
            raise ValueError(f'Duplicate acquisition {key}; choose a single measurement condition')
        result[key] = path, meta
    return result


def _check_masks(shots, sequence):
    init = [i for i, step in enumerate(sequence) if step[0] == 'init']
    masks = []
    for i in init:
        op, threshold = sequence[i][1:3]
        if not isinstance(threshold, (float, int)) or not np.isfinite(threshold):
            raise ValueError('Automatic/invalid thresholds need an explicit analysis-time threshold')
        if op not in ('<', '>'):
            raise ValueError(f'Unsupported threshold operator: {op}')
        masks.append(shots[:, i] < threshold if op == '<' else shots[:, i] > threshold)
    all_true = np.ones(len(shots), dtype=bool)
    initial = masks[0] if masks else all_true
    prep_charge = initial & masks[-1] if masks else all_true
    all_checks = np.logical_and.reduce(masks) if masks else all_true
    return dict(all=all_true, initial=initial, prep_charge=prep_charge, all_checks=all_checks)


def load_crosstalk(data_dir, states=('e1', 'e2'), sweep_range=None, drop_sweeps=(),
                   paired=True, source='auto', bin_width_ns=1, hist_range_ns=(0, 300),
                   normalization_shots=1_000_000, selection='all'):
    """Match histogram events and gated counts to the same completed shots.

    selection='all' retains all timing-valid shots. 'prep_charge' applies the
    recorded initial SSR and final CSR strict cuts; 'all_checks' also applies
    the post-optical SSR cut when present. Thresholds are read from each trace.
    """
    data_dir = Path(data_dir)
    if len(states) != 2 or states[0] == states[1]:
        raise ValueError('Choose two distinct init states')
    if source not in ('auto', 'raw', 'saved') or selection not in ('all', 'prep_charge', 'all_checks'):
        raise ValueError('Invalid histogram source or shot selection')
    if sweep_range is not None and sweep_range[0] > sweep_range[1]:
        raise ValueError('Sweep range must have first <= last')
    rows = pd.DataFrame(json.loads((data_dir/'results.json').read_text(encoding='utf-8'))['data'])
    finished = pd.to_datetime(rows.end_time, errors='coerce').notna()
    rows = rows.loc[finished & rows.init_state.isin(states) & ~rows.sweeps.isin(drop_sweeps)].copy()
    if sweep_range is not None:
        rows = rows.loc[rows.sweeps.between(*sweep_range)]
    if rows.duplicated(['sweeps', 'init_state']).any():
        raise ValueError('Multiple conditions share a sweep/init-state key; select a single condition')
    wanted = set(zip(rows.sweeps.astype(int), rows.init_state))
    unpaired = []
    if paired:
        common = set.intersection(*[{s for s, state in wanted if state == name} for name in states])
        unpaired = sorted({s for s, _ in wanted} - common)
        wanted = {(s, state) for s, state in wanted if s in common}
    if not wanted or any(not any(state == name for _, state in wanted) for name in states):
        raise ValueError('No completed acquisitions for both states remain')
    raw_io = _raw_helpers()
    recording_io = raw_io.deferred_recordings
    raw_files = (_index(recording_io.recording_directory(data_dir, 'shot'), True, wanted, recording_io)
                 if source != 'saved' else {})
    source_used = ('raw' if wanted <= raw_files.keys() else 'saved') if source == 'auto' else source
    files = (raw_files if source_used == 'raw' else
             _index(recording_io.recording_directory(data_dir, 'histogram'), False, wanted, recording_io))
    if not wanted <= files.keys():
        raise FileNotFoundError(f'Missing {source_used} histograms for {sorted(wanted-files.keys())}')
    if source_used == 'saved' and selection != 'all':
        raise ValueError('SSR/CSR selection of histogram photons requires raw timestamps')
    width = int(round(bin_width_ns*1000))
    start, stop = (int(round(t*1000)) for t in hist_range_ns)
    if width <= 0 or stop <= start or (stop-start) % width:
        raise ValueError('Histogram span must be a positive integer multiple of bin width')
    if not np.isfinite(normalization_shots) or normalization_shots <= 0:
        raise ValueError('Normalization exposure must be positive and finite')
    edges = np.arange(start, stop+width, width, dtype=np.int64)
    totals = {state: np.zeros(len(edges)-1, dtype=np.int64) for state in states}
    exposures = dict.fromkeys(states, 0)
    entries, records, channels = [], [], set()
    for sweep, state in sorted(wanted):
        row = rows.loc[rows.sweeps.eq(sweep) & rows.init_state.eq(state)].iloc[0]
        trace_path = data_dir/row.trace
        settings = json.loads(trace_path.with_suffix('.json').read_text(encoding='utf-8'))
        sequence = settings['analyze_sequence']
        if settings['number_of_simultaneous_measurements'] != 1 or any(step[3] != 1 or step[5] != 1 for step in sequence):
            raise ValueError('This analysis expects one gate per step and one simultaneous measurement')
        trace = np.load(trace_path, allow_pickle=False)
        if not trace.size or trace.size % len(sequence):
            raise ValueError(f'{trace_path.name}: incomplete gated shot table')
        shots = trace.reshape(-1, len(sequence))
        if not np.isfinite(shots).all() or (shots < 0).any():
            raise ValueError(f'{trace_path.name}: gated counts must be finite and nonnegative')
        result_columns = [i for i, step in enumerate(sequence) if step[0] == 'result']
        if len(result_columns) != 1:
            raise ValueError('Choose data with one optical result gate per shot')
        column = result_columns[0]
        masks = _check_masks(shots, sequence)
        path, meta = files[(sweep, state)]
        if meta.get("trace_reference") and meta["trace_reference"] != row.trace:
            raise ValueError(f"{path.name}: histogram references a different acquisition trace")
        gate_start_ns = gate_stop_ns = np.nan
        if source_used == 'raw':
            with raw_io.readable_raw_histogram(path, meta) as archive:
                data = raw_io.shot_histogram_helper.load_shot_events(archive)
                if not np.array_equal(shots, data['shot_counts']):
                    raise ValueError(f'{path.name}: raw histogram shot counts differ from the saved gated trace')
                valid = data['reference_valid']
                if data['metadata']['version'] == 1 and start < 0:
                    raise ValueError('Version 1 archives do not retain negative photon delays')
                with np.load(archive, allow_pickle=False) as saved:
                    if all(key in saved for key in ('gate_start_ps', 'gate_stop_ps', 'reference_ps')):
                        starts = saved['gate_start_ps'].astype(np.int64)[:shots.size].reshape(shots.shape)[:, column]
                        ends = saved['gate_stop_ps'].astype(np.int64)
                        stops = ends[np.searchsorted(ends, starts, side='right')]
                        refs = saved['reference_ps'].astype(np.int64)
                        gate_low, gate_high = starts-refs, stops-refs
                        gate_start_ns = float(np.median(gate_low[valid])/1000)
                        gate_stop_ns = float(np.median(gate_high[valid])/1000)
            selected = valid & masks[selection]
            ids, delays = data['shot_index'], data['delay_ps']
            # Validate the same physical gate/detector against raw timestamps.
            if meta['step_click_channels'][column] != meta['detector_channel']:
                raise ValueError('Optical gate and histogram use different detectors')
            if np.isfinite(gate_start_ns):
                in_gate = (delays >= gate_low[ids]) & (delays < gate_high[ids])
                reconstructed = np.bincount(ids[in_gate], minlength=len(shots))
                if not np.array_equal(reconstructed[valid], shots[valid, column]):
                    raise ValueError(f'{path.name}: photon timestamps do not reconstruct the optical gated counts')
            keep = selected[ids] & (delays >= start) & (delays < stop)
            delays, ids = delays[keep], ids[keep]
            hist = np.bincount((delays-start)//width, minlength=len(edges)-1)
            channels.add((meta['detector_channel'], meta['histogram_trigger_channel']))
        else:
            valid = np.ones(len(shots), dtype=bool)
            selected = valid.copy()
            with np.load(path, allow_pickle=False) as saved:
                times = np.rint(saved['time_s']*1e12).astype(np.int64)
                values = saved['counts']
            native = int(round(meta['Bin Width']*1e12))
            if (not len(times) or native <= 0 or np.any(np.diff(times) != native)
                    or start < times[0] or stop > times[-1]+native or (start-times[0]) % native or width % native):
                raise ValueError('Saved histograms require in-range, aligned integer rebinning')
            if int(meta['counted_shots']) != len(shots):
                raise ValueError('Saved histogram exposure differs from gated trace')
            keep = (times >= start) & (times < stop)
            hist = np.zeros(len(edges)-1, dtype=np.int64)
            np.add.at(hist, (times[keep]-start)//width, values[keep])
            delays = ids = None
            channels.add((meta['Histogram Channel'], meta['Trigger Channel']))
        n = int(selected.sum())
        totals[state] += hist
        exposures[state] += n
        gated = shots[selected, column].astype(np.int64)
        record = dict(sweep=sweep, init_state=state, file=path.name, trace=row.trace,
            recorded_shots=len(shots), timing_valid_shots=int(valid.sum()), selected_shots=n,
            initial_ssr_pass=int((valid & masks['initial']).sum()),
            initial_ssr_and_csr_pass=int((valid & masks['prep_charge']).sum()),
            all_checks_pass=int((valid & masks['all_checks']).sum()),
            gate_photons=int(gated.sum()), gate_detection_shots=int((gated > 0).sum()),
            gate_start_ns=gate_start_ns, gate_stop_ns=gate_stop_ns,
            published_events=row.get('events', np.nan), published_result_0=row.get('result_0', np.nan),
            published_average_counts=row.get('average_counts', np.nan))
        records.append(record)
        entries.append(dict(state=state, sweep=sweep, n=n, hist=hist, delays_ps=delays,
                            gate_photons=record['gate_photons']))
    if len(channels) != 1:
        raise ValueError('Different detector/reference channels cannot be combined')
    table = pd.DataFrame(records)
    normalized = {s: totals[s]*normalization_shots/exposures[s] if exposures[s] else np.full(len(edges)-1, np.nan)
                  for s in states}
    se = {s: np.sqrt(totals[s])*normalization_shots/exposures[s] if exposures[s] else np.full(len(edges)-1, np.nan)
          for s in states}
    return SimpleNamespace(data_dir=data_dir, states=states, source=source_used, selection=selection,
        edges_ps=edges, time_ns=(edges[:-1]+edges[1:])/2000, bin_width_ns=width/1000,
        normalization_shots=normalization_shots, counts=totals, exposures=exposures,
        normalized=normalized, se=se, acquisitions=table, entries=entries, unpaired_sweeps=unpaired)


def poisson_ratio(bright_count, dark_count, bright_n, dark_n, confidence=0.95):
    """Dark/bright yield and conditional Poisson interval; no arbitrary pseudocount."""
    if bright_n <= 0 or dark_n <= 0 or bright_count+dark_count == 0:
        return np.nan, np.nan, np.nan
    alpha = (1-confidence)/2
    low = beta.ppf(alpha, dark_count, bright_count+1) if dark_count else 0.0
    high = beta.ppf(1-alpha, dark_count+1, bright_count) if bright_count else 1.0
    transform = lambda p: p/(1-p)*bright_n/dark_n if p < 1 else np.inf
    point = dark_count/bright_count*bright_n/dark_n if bright_count else np.inf
    return point, transform(low), transform(high)


def summarize_windows(analysis, signal_window_ns=(200, 240), background_windows_ns=((120, 180),), bright_state='e1'):
    if bright_state not in analysis.states:
        raise ValueError('Bright state must be one of the two init states')
    dark_state = next(s for s in analysis.states if s != bright_state)
    def window_counts(entry, windows):
        total = 0
        for left, right in windows:
            low, high = int(round(left*1000)), int(round(right*1000))
            if low >= high or low < analysis.edges_ps[0] or high > analysis.edges_ps[-1]:
                raise ValueError('Collection/background windows must be increasing and inside HIST_RANGE_NS')
            if analysis.source == 'raw':
                total += int(np.count_nonzero((entry['delays_ps'] >= low) & (entry['delays_ps'] < high)))
            else:
                if low not in analysis.edges_ps or high not in analysis.edges_ps:
                    raise ValueError('Saved-histogram integration windows must align with analysis bin edges')
                total += int(entry['hist'][(analysis.edges_ps[:-1] >= low) & (analysis.edges_ps[:-1] < high)].sum())
        return total
    all_windows = [tuple(signal_window_ns), *map(tuple, background_windows_ns)]
    for i, a in enumerate(all_windows):
        for b in all_windows[i+1:]:
            if max(a[0], b[0]) < min(a[1], b[1]):
                raise ValueError('Signal and background windows must not overlap')
    per_acq = []
    background_width = sum(b-a for a, b in background_windows_ns)
    signal_width = signal_window_ns[1]-signal_window_ns[0]
    for entry in analysis.entries:
        signal = window_counts(entry, [signal_window_ns])
        background = window_counts(entry, background_windows_ns)
        per_acq.append(dict(sweep=entry['sweep'], init_state=entry['state'], shots=entry['n'],
                            histogram_photons=signal, background_photons=background,
                            gated_photons=entry['gate_photons']))
    per_acq = pd.DataFrame(per_acq)
    totals = per_acq.groupby('init_state')[['shots', 'histogram_photons', 'background_photons', 'gated_photons']].sum().reindex(analysis.states)
    metrics = []
    for method, column in [('Histogram collection window', 'histogram_photons'), ('Gated-counter optical gate', 'gated_photons')]:
        b, d = totals.loc[bright_state], totals.loc[dark_state]
        ratio, low, high = poisson_ratio(b[column], d[column], b.shots, d.shots)
        rb = b[column]/b.shots if b.shots else np.nan
        rd = d[column]/d.shots if d.shots else np.nan
        metrics.append(dict(method=method, bright_state=bright_state, dark_state=dark_state,
            bright_photons=int(b[column]), dark_photons=int(d[column]),
            bright_per_shot=rb, dark_per_shot=rd, crosstalk_ratio=ratio,
            ratio_ci95_low=low, ratio_ci95_high=high,
            contrast=(rb-rd)/(rb+rd) if rb+rd > 0 else np.nan))
    metrics = pd.DataFrame(metrics).set_index('method')
    for state in analysis.states:
        row = totals.loc[state]
        factor = signal_width/background_width if background_width else 0.0
        totals.loc[state, 'background_in_signal_estimate'] = row.background_photons*factor
        totals.loc[state, 'net_histogram_photons'] = row.histogram_photons-row.background_photons*factor
    return SimpleNamespace(metrics=metrics, totals=totals, per_acquisition=per_acq,
                           bright_state=bright_state, dark_state=dark_state,
                           signal_window_ns=signal_window_ns, background_windows_ns=background_windows_ns)

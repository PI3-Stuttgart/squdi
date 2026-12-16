"""Offline pulsed self-HOM analysis. No Qudi/hardware imports at module load."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import correlate, find_peaks
from scipy.ndimage import gaussian_filter1d
from scipy.stats import beta, chi2
from scipy.optimize import least_squares
from scipy.stats import exponnorm


def recording_io():
    """Load the shared reader from an analysis-only environment."""
    import importlib.util
    spec=importlib.util.spec_from_file_location('hom_deferred_recordings',Path(__file__).with_name('deferred_recordings.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def prepare_raw_recordings(*args, **kwargs):
    """Portable entry point for analysis-only environments and calibration loaders."""
    return recording_io().prepare_recordings(*args, kind='hom', **kwargs)


def raw_hom_archives(run):
    return sorted(recording_io().recording_directory(run, 'hom').glob('*.npz'))


def cached_analyse_run(data_dir, *, cache_dir, source_files, **kwargs):
    """Reuse an analysis only for identical source files, settings and code.

    Cache is a locally generated pickle; use a cache directory you control.
    Discovery/conversion must run first so newly completed blocks invalidate it.
    """
    import hashlib
    import pickle
    import os
    import tempfile
    files=[Path(p) for p in source_files]
    signature=dict(files=[(str(p.resolve()),p.stat().st_size,p.stat().st_mtime_ns) for p in files],
        data_dir=str(Path(data_dir).resolve()),settings=kwargs,
        code=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    digest=hashlib.sha256(json.dumps(signature,sort_keys=True,default=str).encode()).hexdigest()
    folder=Path(cache_dir);folder.mkdir(parents=True,exist_ok=True)
    target=folder/('arrival_analysis_'+digest[:24]+'.pickle')
    if target.exists():
        with target.open('rb') as stream:result=pickle.load(stream)
        print('Reused cached arrival analysis (identical files and settings).')
        return result
    result=analyse_run(data_dir,source_files=files,fit_cache_dir=folder,**kwargs)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=folder,suffix='.tmp',delete=False) as stream:
            temporary=Path(stream.name);pickle.dump(result,stream,protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temporary,target)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)
    print('Saved arrival-analysis cache.')
    return result


def gaussian_core(x, amplitude, center, sigma, background):
    return background+amplitude*np.exp(-.5*((x-center)/sigma)**2)


def fit_arrival_centers(records,*args,cache_dir=None,**kwargs):
    """Cache timing fits independently of fluorescence and coincidence cuts."""
    import hashlib,pickle,tempfile,os
    if cache_dir is None:return _fit_arrival_centers(records,*args,**kwargs)
    identity=[(str(Path(f).resolve()),Path(f).stat().st_size,Path(f).stat().st_mtime_ns) for f,_ in records]
    signature=(identity,args,kwargs,hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    key=hashlib.sha256(pickle.dumps(signature,protocol=4)).hexdigest()[:24]
    folder=Path(cache_dir);folder.mkdir(parents=True,exist_ok=True);target=folder/f'timing_fit_{key}.pickle'
    if target.exists():
        with target.open('rb') as stream:return pickle.load(stream)
    value=_fit_arrival_centers(records,*args,**kwargs)
    with tempfile.NamedTemporaryFile(dir=folder,suffix='.tmp',delete=False) as stream:
        temporary=Path(stream.name);pickle.dump(value,stream,protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(temporary,target)
    return value


def _fit_arrival_centers(records, edges, spacing, delay, detector_offsets, first_guess,
                        search_range, halfwidth, fit_bin, detector_label=None, path_shifts_ns=None,
                        merge_tolerance_ns=.5,histogram_counts=None,histogram_edges=None):
    """Poisson fit of prompt Gaussians plus Gaussian-convolved exponential tails."""
    fine_edges = np.arange(edges[0], edges[-1]+fit_bin, fit_bin)
    x = (fine_edges[:-1]+fine_edges[1:])/2
    counts = np.zeros(len(x))
    if histogram_counts is not None:
        cumulative=np.r_[0.,np.cumsum(histogram_counts)]
        counts=np.diff(np.interp(fine_edges,histogram_edges,cumulative,left=0.,right=cumulative[-1]))
    for filename, _ in ([] if histogram_counts is not None else records):
        with np.load(filename, allow_pickle=False) as archive:
            for label, offset in zip(('a', 'b'), detector_offsets):
                if detector_label is not None and label != detector_label:
                    continue
                t = archive[f'{label}_delay_ps']/1000-offset
                counts += np.histogram(t, fine_edges)[0]
    if first_guess is None:
        smoothed = gaussian_filter1d(counts, max(.3/fit_bin, .5))
        inside = (x >= search_range[0]) & (x <= search_range[1])
        if not inside.any():
            raise ValueError('Peak search window contains no recorded arrival bins.')
        peaks, _ = find_peaks(smoothed, prominence=max(1., .1*smoothed[inside].max()),
                              distance=max(1, int(min(spacing, delay)/3/fit_bin)))
        peaks = peaks[inside[peaks]]
        if not len(peaks):
            raise ValueError('No laser core found. Set FIRST_SHORT_PEAK_NS explicitly.')
        first_guess = x[peaks[0]]
    requested_shifts=np.array([0.,delay,spacing,spacing+delay] if path_shifts_ns is None else path_shifts_ns)
    if path_shifts_ns is None and abs(spacing-delay)<=merge_tolerance_ns:
        requested_shifts[1:3]=(spacing+delay)/2
    shifts = np.unique(requested_shifts)
    pieces = [np.flatnonzero((x >= first_guess+shift-halfwidth) &
                            (x <= first_guess+shift+min(25., float(np.diff(shifts).min())-halfwidth))) for shift in shifts]
    if any(len(part) < 7 for part in pieces) or sum(counts[part].sum() for part in pieces) < 50:
        raise ValueError('Too few laser-core counts for a joint Gaussian timing fit.')
    indices = np.concatenate(pieces)
    groups = np.concatenate([np.full(len(part), k) for k, part in enumerate(pieces)])
    def model(p):
        center0, sigma, tau = p[:3]
        n = len(shifts)
        amplitudes, tails, backgrounds = p[3:3+n], p[3+n:3+2*n], p[3+2*n:]
        relative = x[indices]-center0-shifts[groups]
        return (backgrounds[groups]+amplitudes[groups]*np.exp(-.5*(relative/sigma)**2)
                +tails[groups]*exponnorm.pdf(relative, tau/sigma, loc=0., scale=sigma))
    amplitudes = [max(counts[part].max()-counts[part].min(), 1.) for part in pieces]
    backgrounds = [max(float(np.percentile(counts[part],10)), .01) for part in pieces]
    initial = [first_guess,.5,6., *amplitudes, *[a*2 for a in amplitudes], *backgrounds]
    observed = counts[indices]
    def residual(p):
        predicted = np.maximum(model(p), 1e-12)
        deviance = predicted-observed
        positive = observed > 0
        deviance[positive] += observed[positive]*np.log(observed[positive]/predicted[positive])
        return np.sign(predicted-observed)*np.sqrt(np.maximum(2*deviance,0))
    solution = least_squares(residual, initial, x_scale='jac', max_nfev=3000,
        bounds=([first_guess-halfwidth, fit_bin/3,.5]+[0.]*(3*len(shifts)),
                [first_guess+halfwidth, halfwidth,50.]+[np.inf]*(3*len(shifts))))
    if not solution.success:
        raise ValueError('Gaussian plus decay fit failed: '+solution.message)
    p = solution.x
    covariance = np.linalg.pinv(solution.jac.T@solution.jac)
    if abs(p[0]-first_guess) > .95*halfwidth or p[1] > .95*halfwidth:
        raise ValueError('Laser timing fit hit bounds. Check the first peak and fit width.')
    fits = [dict(guess_ns=float(first_guess+shift), center_ns=float(p[0]+shift),
                 sigma_ns=float(p[1]), fwhm_ns=float(2.35482*p[1]), tau_ns=float(p[2]),
                 amplitude=float(p[3+k]), tail_amplitude=float(p[3+len(shifts)+k]),
                 background=float(p[3+2*len(shifts)+k]),
                 center_error_ns=float(np.sqrt(covariance[0,0]))) for k, shift in enumerate(shifts)]
    centers = p[0]+requested_shifts
    return centers, dict(x_ns=x, counts=counts, fits=fits)



def compact_recording(filename, metadata, expected_shots=None, reader_factory=None):
    """Keep the original .ttbin; export two detector streams with validated trial IDs."""
    if reader_factory is None:
        from TimeTagger import FileReader
        reader_factory = FileReader
    filename = Path(filename)
    a, b = metadata['detector_channels']
    reference = metadata['reference_channel']
    begin, end = metadata['begin_channel'], metadata['end_channel']
    if len({a, b, reference, begin, end}) != 5:
        raise ValueError('HOM detectors, histogram reference, gate and stop channels must be distinct.')
    chunks = {c: [] for c in (a, b, reference, begin, end)}
    reader = reader_factory(str(filename))
    try:
        while reader.hasData():
            data = reader.getData(1_000_000)
            kinds = np.asarray(data.getEventTypes())
            if (kinds != 0).any():
                raise ValueError('Lost/error TimeTagger events: refusing uncertain trial assignment. Raw file retained.')
            channels, times = np.asarray(data.getChannels()), np.asarray(data.getTimestamps(), dtype=np.int64)
            for c in chunks:
                chunks[c].append(times[channels == c].copy())
    finally:
        del reader
    tags = {c: np.concatenate(v) if v else np.empty(0, dtype=np.int64) for c, v in chunks.items()}
    starts, stops = tags[begin], tags[end]
    if expected_shots is None:
        starts = starts[starts < (stops[-1] if len(stops) else -1)]
    else:
        if len(starts) < expected_shots:
            raise ValueError(f'Only {len(starts)} start markers for {expected_shots} recorded trials.')
        starts = starts[:expected_shots]
    if not len(starts):
        raise ValueError('No complete HOM trials were recorded.')
    stop_index = np.searchsorted(stops, starts, side='right')
    if (stop_index >= len(stops)).any():
        raise ValueError('Missing trial stop marker; raw file retained.')
    stops = stops[stop_index]
    if len(starts) > 1 and (stops[:-1] >= starts[1:]).any():
        raise ValueError('Overlapping or missing trial markers; raw file retained.')
    ref_id = np.searchsorted(starts, tags[reference], side='right')-1
    valid = (ref_id >= 0) & (ref_id < len(starts))
    valid &= tags[reference] <= stops[np.clip(ref_id, 0, len(starts)-1)]
    selected_ids, selected_refs = ref_id[valid], tags[reference][valid]
    if not np.all(np.bincount(selected_ids, minlength=len(starts)) == 1):
        raise ValueError('Need exactly one reference per complete HOM trial; check the histogram trigger channel.')
    references = np.empty(len(starts), dtype=np.int64)
    references[selected_ids] = selected_refs
    output = dict(reference_ps=references, begin_ps=starts, end_ps=stops)
    for label, channel in [('a', a), ('b', b)]:
        times = tags[channel]
        shot = np.searchsorted(starts, times, side='right')-1
        keep = (shot >= 0) & (shot < len(starts))
        keep &= times <= stops[np.clip(shot, 0, len(starts)-1)]
        output[f'{label}_shot'] = shot[keep].astype(np.int64)
        output[f'{label}_delay_ps'] = times[keep]-references[shot[keep]]
    record = dict(metadata, format='self-hom-two-detector', version=1, shots=len(starts),
                  raw_file=filename.name, stored_photons_a=len(output['a_shot']), stored_photons_b=len(output['b_shot']))
    output['metadata_json'] = json.dumps(record)
    destination = filename.with_suffix('.npz')
    temporary = destination.with_suffix('.npz.tmp')
    with temporary.open('wb') as stream:
        np.savez_compressed(stream, **output)
    temporary.replace(destination)
    return destination


def find_run(path):
    path = Path(path)
    directory = recording_io().recording_directory
    if directory(path, 'hom').is_dir():
        return path
    candidates = sorted(p for p in path.glob('*') if directory(p, 'hom').is_dir())
    if not candidates:
        raise FileNotFoundError(f'No self-HOM run with hom_raw data found under {path}. Run self_hom_two_pulse.py first.')
    return candidates[-1]


def _inside(t, start, offsets):
    return (t >= start+offsets[0]) & (t < start+offsets[1])


def window_pair_matrix(ids_a, times_a, centers_a, ids_b, times_b, centers_b, offsets):
    """Independent same-trial cross-detector counts for every arrival-window pair."""
    centers_a, centers_b = np.unique(centers_a), np.unique(centers_b)
    streams = []
    for ids, times, centers in [(ids_a,times_a,centers_a),(ids_b,times_b,centers_b)]:
        if len(centers)>1 and np.min(np.diff(centers)) <= offsets[1]-offsets[0]:
            raise ValueError('Arrival gates overlap. Use the delay-scan model instead of assigning path labels.')
        streams.append([np.unique(ids[_inside(times,c,offsets)], return_counts=True) for c in centers])
    matrix = np.zeros((len(centers_a),len(centers_b)),dtype=np.int64)
    for i,(ua,na) in enumerate(streams[0]):
        for j,(ub,nb) in enumerate(streams[1]):
            _,ia,ib=np.intersect1d(ua,ub,return_indices=True)
            matrix[i,j]=np.dot(na[ia],nb[ib])
    singles = [np.array([counts.sum() for _,counts in stream],dtype=np.int64) for stream in streams]
    return matrix, singles[0], singles[1]


def poisson_pair_contrast(overlap_pairs, control_pairs, gate_pair_ratio=1., alpha=.05):
    """Raw path contrast; exact conditional count-ratio interval includes control noise.

    Gate ratio = expected MM/EL acceptance for distinguishable photons. Unit
    ratio is an explicit assumption until independently calibrated. No clipping.
    """
    a,b=int(overlap_pairs),int(control_pairs)
    if a<0 or b<0 or gate_pair_ratio<=0:
        raise ValueError('Nonnegative pair counts and a positive gate ratio are required.')
    result=dict(value=None,ci95_low=None,ci95_high=None,overlap_pairs=a,control_pairs=b,
                gate_pair_ratio=float(gate_pair_ratio),background_subtracted=False,
                status='provisional_raw_path_contrast',intrinsic_indistinguishability=None)
    if not b:
        return result
    low=beta.ppf(alpha/2,a,b+1) if a else 0.
    high=beta.ppf(1-alpha/2,a+1,b)
    result.update(value=1-a/b/gate_pair_ratio,
        ci95_low=1-high/(1-high)/gate_pair_ratio,
        ci95_high=1-low/(1-low)/gate_pair_ratio)
    return result


def _phase_stream(archive, label, edges, correction_ns):
    t = archive[f'{label}_delay_ps'].astype(float)/1000-correction_ns
    ids = archive[f'{label}_shot'].astype(np.int64)
    keep = (t >= edges[0]) & (t < edges[-1])
    return ids[keep], t[keep], np.floor((t[keep]-edges[0])/(edges[1]-edges[0])).astype(np.int64)


def analyse_run(data_dir, *, interferometer_delay_ns=56., bin_width_ns=.5,
                phase_range_ns=(0., 800.), max_lag_ns=220., first_short_peak_ns=None,
                peak_search_ns=(100., 600.), photon_offsets_ns=(1.5, 30.),
                detector_offsets_ns=(0., 0.), reference_tolerance_ns=.5,
                fit_gaussian_centers=True, gaussian_fit_halfwidth_ns=3., gaussian_fit_bin_ns=.2,
                optical_power_nw=None, matched_only=False, source_files=None, prepare_raw=True,fit_cache_dir=None):
    """Return exposure-normalized coincidences, pulsed g2 and path-selected visibility.

    g2 uses a different-trial, same-acquisition baseline, so it accounts for the
    pulsed arrival profile. It is not the stationary R_a*R_b*dt*T normalization.
    """
    if bin_width_ns <= 0 or not phase_range_ns[0] < phase_range_ns[1] or max_lag_ns <= 0:
        raise ValueError('Use positive bin/lag widths and an increasing phase range.')
    if not 0 <= photon_offsets_ns[0] < photon_offsets_ns[1] or interferometer_delay_ns <= 0:
        raise ValueError('Invalid fluorescence window or interferometer delay.')
    if gaussian_fit_halfwidth_ns <= 0 or gaussian_fit_bin_ns <= 0:
        raise ValueError('Gaussian fit width and histogram bin width must be positive.')
    root = find_run(data_dir)
    conversion_report=None
    if source_files is not None:
        files=[Path(p) for p in source_files]
    elif prepare_raw:
        conversion_report=prepare_raw_recordings(root,matched_only=matched_only,
            interferometer_delay_ns=interferometer_delay_ns,reference_tolerance_ns=reference_tolerance_ns,
            mode='signal',power_nw=optical_power_nw)
        files=conversion_report['files']
    else:
        files=raw_hom_archives(root)
    records = []
    for filename in files:
        with np.load(filename, allow_pickle=False) as archive:
            meta = json.loads(str(archive['metadata_json']))
        if meta.get('format') != 'self-hom-two-detector' or meta.get('status') != 'complete':
            continue
        if meta.get('acquisition_mode','signal') != 'signal':
            continue
        if matched_only and abs(float(meta['pulse_spacing_ns'])-interferometer_delay_ns)>reference_tolerance_ns:
            continue
        power=meta.get('scan_rows',[{}])[0].get('Laser_620_pi_power')
        if optical_power_nw is not None and (power is None or not np.isclose(float(power),optical_power_nw)):
            continue
        records.append((filename, meta))
    if not records:
        raise FileNotFoundError('No complete compact HOM recordings. Raw .ttbin files are retained; inspect conversion errors.')
    records.sort(key=lambda record:(record[1].get('scan_rows',[{}])[0].get('sweeps',0),
                                    float(record[1]['pulse_spacing_ns'])))
    powers={m.get('scan_rows',[{}])[0].get('Laser_620_pi_power') for _,m in records}
    if len(powers)>1:
        raise ValueError('Multiple optical powers: analyse each separately with optical_power_nw; do not pool them.')
    mappings = {tuple(m['detector_channels']) for _, m in records}
    if len(mappings) != 1:
        raise ValueError('Detector channel mapping changed within this run; analyse the recordings separately.')
    n_bins = int(np.ceil((phase_range_ns[1]-phase_range_ns[0])/bin_width_ns))
    edges = phase_range_ns[0]+np.arange(n_bins+1)*bin_width_ns
    phase = (edges[:-1]+edges[1:])/2
    lag = np.arange(-n_bins+1, n_bins)*bin_width_ns
    conditions, rows = {}, []
    width = photon_offsets_ns[1]-photon_offsets_ns[0]
    arrival_fits = {}
    if fit_gaussian_centers:
        for spacing in sorted({float(m['pulse_spacing_ns']) for _, m in records}):
            group = [(f, m) for f, m in records if float(m['pulse_spacing_ns']) == spacing]
            arrival_fits[spacing] = {label: fit_arrival_centers(group, edges, spacing, interferometer_delay_ns,
                detector_offsets_ns, (first_short_peak_ns[0 if label == 'a' else 1]
                    if isinstance(first_short_peak_ns, (tuple, list)) else first_short_peak_ns), peak_search_ns,
                gaussian_fit_halfwidth_ns, gaussian_fit_bin_ns, detector_label=label,
                merge_tolerance_ns=reference_tolerance_ns,cache_dir=fit_cache_dir) for label in ('a', 'b')}
    for filename, meta in records:
        spacing = float(meta['pulse_spacing_ns'])
        matched = abs(spacing-interferometer_delay_ns) <= reference_tolerance_ns
        if not matched and abs(spacing-interferometer_delay_ns) <= width:
            raise ValueError('Reference middle windows overlap. Choose a spacing mismatch larger than the fluorescence-window width.')
        state = 'matched' if matched else 'reference'
        if state in conditions and not np.isclose(conditions[state]['spacing_ns'], spacing):
            raise ValueError('Multiple spacings for one condition; select separate runs for this comparison.')
        item = conditions.setdefault(state, dict(spacing_ns=spacing, trials=0, duration_s=0.,
            counts=np.zeros(len(lag), dtype=np.int64), expected=np.zeros(len(lag)),
            hom_counts=np.zeros(len(lag), dtype=np.int64),
            phase_a=np.zeros(n_bins, dtype=np.int64), phase_b=np.zeros(n_bins, dtype=np.int64),
            inner_pairs=0, outer_first=0, outer_second=0, first_peaks=[], accepted_a=0, accepted_b=0))
        with np.load(filename, allow_pickle=False) as archive:
            ids_a, time_a, bins_a = _phase_stream(archive, 'a', edges, detector_offsets_ns[0])
            ids_b, time_b, bins_b = _phase_stream(archive, 'b', edges, detector_offsets_ns[1])
        trials = int(meta['shots'])
        if trials < 2:
            raise ValueError('At least two recorded trials per acquisition are required for the g2 baseline.')
        h_a = np.bincount(bins_a, minlength=n_bins)
        h_b = np.bincount(bins_b, minlength=n_bins)
        first = first_short_peak_ns
        if fit_gaussian_centers:
            ca, fit_a = arrival_fits[spacing]['a']
            cb, fit_b = arrival_fits[spacing]['b']
            first = ca[0]
            item['arrival_fit'] = {'a': fit_a, 'b': fit_b}
            item['centers_ns'] = {'a': ca, 'b': cb}
        elif first is None:
            smoothed = gaussian_filter1d((h_a+h_b).astype(float), max(.5/bin_width_ns, .5))
            peaks, _ = find_peaks(smoothed, prominence=max(.5, .08*smoothed.max()),
                                  distance=max(1, round(min(spacing, interferometer_delay_ns)/3/bin_width_ns)))
            peaks = peaks[(phase[peaks] >= peak_search_ns[0]) & (phase[peaks] <= peak_search_ns[1])]
            if not len(peaks):
                raise ValueError('No short-arm first-photon peak found. Set FIRST_SHORT_PEAK_NS from the arrival histogram.')
            first = float(phase[peaks[0]])
        if not edges[0] <= first+photon_offsets_ns[0] < first+spacing+interferometer_delay_ns+photon_offsets_ns[1] <= edges[-1]:
            raise ValueError('The four path windows leave PHASE_RANGE_NS; widen the recorded analysis range.')
        if not fit_gaussian_centers:
            ca = cb = np.array([first, first+interferometer_delay_ns, first+spacing, first+spacing+interferometer_delay_ns])
        matrix, singles_a, singles_b = window_pair_matrix(ids_a,time_a,ca,ids_b,time_b,cb,photon_offsets_ns)
        item.setdefault('window_matrix',np.zeros_like(matrix))
        item.setdefault('window_singles_a',np.zeros_like(singles_a))
        item.setdefault('window_singles_b',np.zeros_like(singles_b))
        item['window_matrix'] += matrix
        item['window_singles_a'] += singles_a
        item['window_singles_b'] += singles_b
        if fit_gaussian_centers:
            middle_a = [ca[1]] if matched else [ca[1], ca[2]]
            middle_b = [cb[1]] if matched else [cb[1], cb[2]]
            if not matched and min(abs(ca[2]-ca[1]), abs(cb[2]-cb[1])) <= width:
                raise ValueError('Fitted middle selection windows overlap; shorten PHOTON_OFFSETS_NS.')
            keep_a = np.logical_or.reduce([_inside(time_a, center, photon_offsets_ns) for center in middle_a])
            keep_b = np.logical_or.reduce([_inside(time_b, center, photon_offsets_ns) for center in middle_b])
            # Outer peaks remain available for brightness normalization and diagnostics.
            original_a, original_b = time_a.copy(), time_b.copy()
            ids_a, time_a, bins_a = ids_a[keep_a], time_a[keep_a], bins_a[keep_a]
            ids_b, time_b, bins_b = ids_b[keep_b], time_b[keep_b], bins_b[keep_b]
            baseline_a = np.bincount(bins_a, minlength=n_bins)
            baseline_b = np.bincount(bins_b, minlength=n_bins)
        else:
            original_a, original_b = time_a, time_b
            baseline_a, baseline_b = h_a, h_b
        u_a, start_a, count_a = np.unique(ids_a, return_index=True, return_counts=True)
        u_b, start_b, count_b = np.unique(ids_b, return_index=True, return_counts=True)
        _, ia, ib = np.intersect1d(u_a, u_b, return_indices=True)
        same = np.zeros(len(lag), dtype=np.int64)
        hom_same = np.zeros(len(lag), dtype=np.int64)
        hom_edges = np.r_[lag-bin_width_ns/2, lag[-1]+bin_width_ns/2]
        inner = 0
        for i, j in zip(ia, ib):
            sa, sb = slice(start_a[i], start_a[i]+count_a[i]), slice(start_b[j], start_b[j]+count_b[j])
            differences = (bins_b[sb, None]-bins_a[sa][None, :]).ravel()
            same += np.bincount(differences+n_bins-1, minlength=len(lag))
            ta, tb = time_a[sa], time_b[sb]
            # Align corresponding photon paths, not just the detector cables.
            # Reference pairs move from +/- mismatch to zero on this comparison axis.
            assignments = [(1,1)] if matched else [(1,2),(2,1)]
            for ai, bi in assignments:
                qa = ta[_inside(ta, ca[ai], photon_offsets_ns)]-ca[ai]
                qb = tb[_inside(tb, cb[bi], photon_offsets_ns)]-cb[bi]
                if len(qa) and len(qb):
                    hom_same += np.histogram((qb[:,None]-qa[None,:]).ravel(), hom_edges)[0]
            if matched:
                inner += int(_inside(ta, ca[1], photon_offsets_ns).sum()*
                             _inside(tb, cb[1], photon_offsets_ns).sum())
            else:
                inner += int(_inside(ta, ca[1], photon_offsets_ns).sum()*
                             _inside(tb, cb[2], photon_offsets_ns).sum()+
                             _inside(tb, cb[1], photon_offsets_ns).sum()*
                             _inside(ta, ca[2], photon_offsets_ns).sum())
        # All pairs of different trials, averaged to the same trial exposure.
        all_pairs = np.rint(correlate(baseline_b.astype(float), baseline_a.astype(float), mode='full', method='fft'))
        expected = np.maximum((all_pairs-same)/(trials-1), 0)
        outer1 = int(_inside(original_a, ca[0], photon_offsets_ns).sum()+_inside(original_b, cb[0], photon_offsets_ns).sum())
        outer2 = int(_inside(original_a, ca[3], photon_offsets_ns).sum()+
                     _inside(original_b, cb[3], photon_offsets_ns).sum())
        item['counts'] += same
        item['hom_counts'] += hom_same
        item['accepted_a'] += len(time_a)
        item['accepted_b'] += len(time_b)
        item['expected'] += expected
        item['phase_a'] += h_a
        item['phase_b'] += h_b
        item['trials'] += trials
        item['duration_s'] += float(meta.get('duration_s', 0))
        item['inner_pairs'] += inner
        item['outer_first'] += outer1
        item['outer_second'] += outer2
        item['first_peaks'].append(first)
        rows.append(dict(file=filename.name, condition=state, spacing_ns=spacing, shots=trials,
                         sweep=meta.get('scan_rows',[{}])[0].get('sweeps',0),
                         first_short_peak_ns=first, inner_pairs=inner, outer_first=outer1, outer_second=outer2,
                         mm_pairs=int(matrix[1,1]) if matched else int(matrix[1,2]+matrix[2,1]),
                         el_pairs=int(matrix[0,-1]+matrix[-1,0]),
                         same_window_pairs=int(np.trace(matrix)),
                         photons_a=int(singles_a.sum()),photons_b=int(singles_b.sum())))
        # Keep normalization local to each block, so source drift is not mixed across blocks.
        item.setdefault('pair_exposure', 0.)
        item['pair_exposure'] += outer1*outer2/trials
    conditions = {key: conditions[key] for key in ('matched', 'reference') if key in conditions}
    selected = np.abs(lag) <= max_lag_ns
    tables = []
    for state, item in conditions.items():
        c, e = item['counts'][selected], item['expected'][selected]
        item['g2'] = np.divide(c, e, out=np.full(len(c), np.nan), where=e > 0)
        item['selected_counts'], item['selected_expected'] = c, e
        item['normalized_pair_yield'] = item['inner_pairs']/item['pair_exposure'] if item['pair_exposure'] > 0 else np.nan
        tables.append(dict(condition=state, pulse_spacing_ns=item['spacing_ns'], shots=item['trials'],
            duration_s=item['duration_s'], inner_pairs=item['inner_pairs'],
            pairs_per_attempt=item['inner_pairs']/item['trials'],
            pair_rate_hz=item['inner_pairs']/item['duration_s'] if item['duration_s'] > 0 else np.nan,
            outer_first=item['outer_first'], outer_second=item['outer_second'],
            accepted_channel_a=item['accepted_a'], accepted_channel_b=item['accepted_b'],
            normalized_pair_yield=item['normalized_pair_yield']))
    visibility = dict(value=None, ci95_low=None, ci95_high=None,status='unvalidated_two_spacing_diagnostic',
        definition='1 - (C_matched/E_matched)/(C_reference/E_reference); E=sum_blocks(S_1short*S_2long/N)',
        note='LEGACY two-spacing suppression diagnostic, NOT a validated HOM visibility; assumes comparable two-photon production and gated noise. '
             '95% interval treats singles-derived exposures as fixed; excludes their uncertainty and systematics.')
    if {'matched', 'reference'} <= conditions.keys():
        m, r = conditions['matched'], conditions['reference']
        cm, cr, em, er = m['inner_pairs'], r['inner_pairs'], m['pair_exposure'], r['pair_exposure']
        if em > 0 and er > 0 and cr > 0:
            visibility['value'] = float(1-(cm/em)/(cr/er))
            low = beta.ppf(.025, cm, cr+1) if cm else 0.
            high = beta.ppf(.975, cm+1, cr)
            visibility['ci95_low'] = float(1-high/(1-high)*er/em)
            visibility['ci95_high'] = float(1-low/(1-low)*er/em)
    return dict(source_files=[file for file,_ in records],source_metadata=[meta for _,meta in records],
                conversion_report=conversion_report,
                detector_channels=list(next(iter(mappings))), data_dir=root, conditions=conditions, lag_ns=lag[selected], phase_ns=phase,
                summary=pd.DataFrame(tables), acquisitions=pd.DataFrame(rows), visibility=visibility,
                settings=dict(interferometer_delay_ns=interferometer_delay_ns, bin_width_ns=bin_width_ns,
                    phase_range_ns=phase_range_ns, max_lag_ns=max_lag_ns, photon_offsets_ns=photon_offsets_ns,
                    detector_offsets_ns=detector_offsets_ns, first_short_peak_ns=first_short_peak_ns,
                    reference_tolerance_ns=reference_tolerance_ns, optical_power_nw=optical_power_nw, matched_only=matched_only,
                    fit_gaussian_centers=fit_gaussian_centers, gaussian_fit_halfwidth_ns=gaussian_fit_halfwidth_ns,
                    gaussian_fit_bin_ns=gaussian_fit_bin_ns))


def plot_analysis(result, normalize_arrivals=False, hom_bin_ns=4.):
    import matplotlib.pyplot as plt
    fig, comparison_axes = plt.subplots(1, 2, figsize=(12, 4.8), constrained_layout=True, gridspec_kw={'width_ratios':[1.8,1]})
    arrival, arrival_axes = plt.subplots(1, len(result['conditions']), figsize=(7*len(result['conditions']), 5.5),
                                         constrained_layout=True, squeeze=False)
    channel_a, channel_b = result['detector_channels']
    colors = dict(matched='#4477AA', reference='#EE7733')
    for row, (state, item) in enumerate(result['conditions'].items()):
        ax = arrival_axes[0, row]
        spacing = item['spacing_ns']
        delay = result['settings']['interferometer_delay_ns']
        offsets = result['settings']['photon_offsets_ns']
        first = float(np.median(item['first_peaks']))
        all_centers = item.get('centers_ns', {'a': [first, first+delay, first+spacing, first+spacing+delay],
                                               'b': [first, first+delay, first+spacing, first+spacing+delay]})
        shifts = []
        for label, channel, color, style in [('a', channel_a, '#0072B2', '-'),
                                              ('b', channel_b, '#D55E00', '--')]:
            centers = all_centers[label]
            origin = centers[1]  # One rigid detector offset; retain the reference peak separation.
            shifts.append(f'Ch {channel}: subtract {origin:.2f} ns')
            selected_centers = [centers[1]] if state == 'matched' else [centers[1], centers[2]]
            fit = item.get('arrival_fit', {}).get(label)
            if fit is None:
                x = result['phase_ns']
                y = item['phase_'+label].astype(float)
                fit_rows = []
            else:
                x, y = fit['x_ns'], fit['counts']
                fit_rows = [min(fit['fits'],key=lambda f:abs(f['center_ns']-t)) for t in selected_centers]
            scale = (max(y.max(), 1.) if normalize_arrivals else item['trials']/1e6)
            ax.step(x-origin, y/scale, where='mid', color=color, linestyle=style,
                    linewidth=1.3, alpha=.85, label=f'TimeTagger ch {channel}')
            for k, f in enumerate(fit_rows):
                grid = np.linspace(f['center_ns']-4*f['sigma_ns'], f['center_ns']+offsets[1], 400)
                curve = gaussian_core(grid, f['amplitude'], f['center_ns'], f['sigma_ns'], f['background'])
                tail = f.get('tail_amplitude',0)*exponnorm.pdf(grid-f['center_ns'], f.get('tau_ns',6)/f['sigma_ns'], loc=0., scale=f['sigma_ns'])
                ax.plot(grid-origin, (curve+tail)/scale, color=color, linewidth=2.2,
                        label=f'Ch {channel} laser + decay fit' if k == 0 else None)
                ax.plot(grid-origin, (curve-f['background'])/scale, color=color, linewidth=1, linestyle=':',alpha=.7)
        relative_centers = [0.] if state == 'matched' else [0., spacing-delay]
        for k, center in enumerate(relative_centers):
            ax.axvspan(center+offsets[0], center+offsets[1], color='#009E73', alpha=.13,
                       label='Accepted decay window' if k == 0 else None, zorder=0)
            ax.axvline(center, color='#444444', linestyle=':', linewidth=1)
            ax.text(center, .98, 'Middle peak' if state == 'matched' else f'Middle peak {k+1}',
                    transform=ax.get_xaxis_transform(), ha='left', va='top', fontsize=9,
                    bbox=dict(facecolor='white',alpha=.85,edgecolor='none'))
        title = 'Interfering' if state == 'matched' else 'Non-interfering reference'
        ax.set(title=f"{title} | {spacing:g} ns\n{item['inner_pairs']:,} HOM-window coincidences / {item['trials']:,} attempts",
               xlabel='Time relative to the first middle laser peak (ns)',
               ylabel='Peak-normalized counts' if normalize_arrivals else 'Clicks per million attempts / bin',
               xlim=(min(relative_centers)-7, max(relative_centers)+offsets[1]+5))
        ax.set_yscale('log')
        ax.set_ylim(bottom=(.5/max(v['arrival_fit'][label]['counts'].max() for label in ('a','b'))
                           if normalize_arrivals and 'arrival_fit' in item else .5/(item['trials']/1e6)))
        ax.legend(fontsize=8, loc='upper right', bbox_to_anchor=(1., -.14), ncol=2, frameon=False)
        ax.text(.02, .03, '\n'.join(shifts)+f'\nAccept: center +{offsets[0]:g} to +{offsets[1]:g} ns',
                transform=ax.transAxes, fontsize=8, va='bottom',
                bbox=dict(facecolor='white',alpha=.9,edgecolor='#DDDDDD',boxstyle='round,pad=.5'))
        ax.grid(which='major',alpha=.18)
        ax.spines[['top','right']].set_visible(False)
    arrival.suptitle('Time-aligned detector outputs and selected fluorescence', fontsize=15, fontweight='bold')
    arrival.supxlabel('Display alignment removes one detector timing offset; the two reference peaks keep their physical separation. Coincidence calculations are unchanged.', fontsize=9)
    left, right = comparison_axes
    width = result['settings']['photon_offsets_ns'][1]-result['settings']['photon_offsets_ns'][0]
    step = max(float(hom_bin_ns), result['settings']['bin_width_ns'])
    plot_edges = np.arange(-np.ceil(width/step)*step, np.ceil(width/step)*step+step*.5, step)
    exposure = result['conditions'].get('matched', next(iter(result['conditions'].values())))['pair_exposure']
    original_bin = result['settings']['bin_width_ns']
    # Accumulated histograms use the same lag axis as the full correlation.
    for state, item in result['conditions'].items():
        full_lag = (np.arange(len(item['hom_counts']))-(len(item['hom_counts'])-1)/2)*original_bin
        hist = np.histogram(full_lag, plot_edges, weights=item['hom_counts'])[0]
        scale = exposure/item['pair_exposure'] if item['pair_exposure'] > 0 else 1.
        color = '#0072B2' if state == 'matched' else '#999999'
        name = 'Interfering' if state == 'matched' else 'Non-interfering reference'
        left.stairs(hist*scale, plot_edges, color=color, linewidth=2.2,
                    fill=state=='reference', alpha=.25 if state=='reference' else 1.,
                    label=f"{name}: {item['inner_pairs']} measured pairs")
        centers = (plot_edges[:-1]+plot_edges[1:])/2
        low = np.where(hist>0,.5*chi2.ppf(.15865,2*np.maximum(hist,1)),0)
        high = .5*chi2.ppf(.84135,2*(hist+1))
        left.errorbar(centers,hist*scale,yerr=np.array([hist-low,high-hist])*scale,
                      fmt='o',markersize=3,capsize=2,color=color,alpha=.8)
    left.set(xlabel='Difference of photon arrival times relative to their laser centers (ns)',
             ylabel='Coincidences per bin at matched exposure', title='HOM coincidence suppression',
             xlim=(plot_edges[0],plot_edges[-1]),ylim=(0,None))
    left.legend(fontsize=8,frameon=False)
    left.axvline(0,color='#555555',linewidth=.8,linestyle=':')
    v = result['visibility']
    if v['value'] is not None:
        ratio = 1-v['value']
        right.bar([0,1],[ratio,1],color=['#0072B2','#BBBBBB'],width=.55,alpha=.8)
        right.errorbar(0,ratio,yerr=[[max(0,ratio-(1-v['ci95_high']))],
                                   [max(0,(1-v['ci95_low'])-ratio)]],fmt='none',ecolor='#333333',capsize=5)
        right.text(0,ratio+.04,f'{ratio:.1%}',ha='center',fontsize=11)
        right.text(1,1.04,'Reference = 1',ha='center',fontsize=9)
        right.set_xticks([0,1],['Interfering','Reference'])
        right.set(ylabel='Integrated coincidence yield / reference yield',title='Integrated comparison',ylim=(0,max(1.25,1-v['ci95_low']+.15)))
        fig.suptitle(f"Legacy two-spacing contrast {v['value']:.1%}: control not validated as a HOM reference",fontsize=12,fontweight='bold')
    else:
        right.text(.5,.5,'Need reference coincidences\nfor a visibility estimate.',ha='center',transform=right.transAxes)
        right.set_axis_off()
        fig.suptitle('HOM comparison: insufficient coincidence statistics',fontsize=13)
    for ax in comparison_axes:
        ax.grid(axis='y',alpha=.18)
        ax.spines[['top','right']].set_visible(False)
    fig.supxlabel('Reference path peaks are shifted to a common origin for comparison. Exposure uses outer-peak singles; intervals exclude its uncertainty/systematics.',fontsize=8)
    return fig, arrival


def wide_coincidences(result, max_delay_ns=6000., bin_ns=4., selection='all', cache_dir=None):
    """Timestamp correlations including different trials, without period folding.

    Middle selection removes each photon's individual fitted window origin;
    all-path selection retains physical path delays. CRC gaps remain real gaps.
    Pairs are formed only within each continuous recording.
    """
    if selection not in ('all','middle'):
        raise ValueError("selection must be 'all' or 'middle'")
    if max_delay_ns <= 0 or bin_ns <= 0:
        raise ValueError('Use positive wide-histogram range and bin width.')
    files=[Path(p) for p in (result['source_files'] if 'source_files' in result
                            else raw_hom_archives(result['data_dir']))]
    cache_file=None
    if cache_dir is not None:
        import hashlib
        signature=dict(version=4,selection=selection,max_delay_ns=max_delay_ns,bin_ns=bin_ns,
            settings=result['settings'],centers={s:{k:list(v) for k,v in item['centers_ns'].items()} for s,item in result['conditions'].items()},
            files=[(str(p),p.stat().st_size,p.stat().st_mtime_ns) for p in files])
        key=hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()[:20]
        directory=Path(cache_dir);directory.mkdir(parents=True,exist_ok=True)
        cache_file=directory/f'wide_{selection}_{key}.npz'
        if cache_file.exists():
            with np.load(cache_file,allow_pickle=False) as z:
                metadata=json.loads(str(z['metadata_json']))
                return dict(edges_ns=z['edges_ns'],counts={s:z[f'counts_{s}'] for s in metadata['conditions']},**metadata)
    limit = np.ceil(max_delay_ns/bin_ns)*bin_ns
    edges = np.arange(-limit, limit+bin_ns*.5, bin_ns)
    histograms = {key: np.zeros(len(edges)-1,dtype=np.int64) for key in result['conditions']}
    periods = []
    periods_by_condition = {key: [] for key in result['conditions']}
    for filename in files:
        with np.load(filename,allow_pickle=False) as archive:
            meta = json.loads(str(archive['metadata_json']))
            if meta.get('status') != 'complete' or meta.get('format') != 'self-hom-two-detector':
                continue
            if meta.get('acquisition_mode','signal') != 'signal':
                continue
            state = ('matched' if abs(float(meta['pulse_spacing_ns'])-result['settings']['interferometer_delay_ns']) <= result['settings'].get('reference_tolerance_ns',.5)
                     else 'reference')
            item = result['conditions'][state]
            if 'centers_ns' not in item:
                raise ValueError('Wide analysis requires the Gaussian timing fits.')
            refs = archive['reference_ps']
            block_periods = (np.diff(refs[:min(len(refs),20000)]).astype(float)/1000).tolist()
            periods.extend(block_periods)
            periods_by_condition[state].extend(block_periods)
            streams = []
            stream_windows = []
            for k,label in enumerate(('a','b')):
                centers = item['centers_ns'][label]
                ids = archive[f'{label}_shot']
                phases = archive[f'{label}_delay_ps'].astype(float)/1000-result['settings']['detector_offsets_ns'][k]
                chosen = (np.unique(centers) if selection=='all' else
                          np.array([centers[1]]) if state=='matched' else np.unique(centers[1:3]))
                keep = np.logical_or.reduce([_inside(phases,t,result['settings']['photon_offsets_ns'])
                                             for t in chosen])
                membership=np.zeros(int(keep.sum()),dtype=int)
                if selection=='middle' and state=='reference':
                    membership=_inside(phases[keep],chosen[1],result['settings']['photon_offsets_ns']).astype(int)
                # For middle comparisons remove each photon's fitted path origin.
                # Reference opposite-window pairs then overlap at zero residual lag.
                # Keep the attempt timestamps: cross-attempt peaks are not folded.
                origin=(chosen[membership] if selection=='middle' else centers[0])
                times=(refs[ids[keep]]-refs[0]).astype(float)/1000+phases[keep]-origin
                order=np.argsort(times)
                streams.append(times[order])
                stream_windows.append(membership[order])
        a,b = streams
        lo,hi = np.searchsorted(b,a-limit),np.searchsorted(b,a+limit,side='right')
        for i in np.flatnonzero(hi>lo):
            differences=b[lo[i]:hi[i]]-a[i]
            if selection=='middle' and state=='reference':
                differences=differences[stream_windows[1][lo[i]:hi[i]]!=stream_windows[0][i]]
            histograms[state] += np.histogram(differences,edges)[0]
    metadata=dict(selection=selection,conditions=list(histograms),
                pair_rule='opposite middle windows for reference, at every attempt offset' if selection=='middle' else 'all selected window pairs',
                timing_alignment='individual fitted middle-window origins removed' if selection=='middle' else 'physical path timing retained',
                median_attempt_spacing_ns=float(np.median(periods)) if periods else None,
                periods_ns={key:float(np.median(values)) for key,values in periods_by_condition.items() if values})
    if cache_file is not None:
        temporary=cache_file.with_suffix('.tmp')
        with temporary.open('wb') as f:
            np.savez_compressed(f,edges_ns=edges,metadata_json=json.dumps(metadata),
                                **{f'counts_{key}':value for key,value in histograms.items()})
        temporary.replace(cache_file)
    return dict(edges_ns=edges,counts=histograms,**metadata)


def plot_wide_coincidences(result, wide, output_dir=None, central_range_ns=190., central_bin_ns=8.):
    """Resolve the same-attempt structure; use distant group areas as context."""
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(2,1,figsize=(12,7),constrained_layout=True,
                          gridspec_kw={'height_ratios':[1.8,1]})
    edges=wide['edges_ns']; lag=(edges[:-1]+edges[1:])/2
    periods=wide.get('periods_ns',{})
    if not periods:
        raise ValueError('Rerun wide_coincidences to measure a period for each condition.')
    common=periods.get('matched',next(iter(periods.values())))
    n_groups=int(np.floor((min(-edges[0],edges[-1])-central_range_ns)/max(periods.values())))
    if n_groups<1:
        raise ValueError('Widen WIDE_MAX_DELAY_NS to include at least one complete side group.')
    orders=np.arange(-n_groups,n_groups+1)
    rows=[]
    central_bin=max(float(central_bin_ns),float(np.median(np.diff(edges))))
    central_edges=np.arange(-np.ceil(central_range_ns/central_bin)*central_bin,
                            np.ceil(central_range_ns/central_bin)*central_bin+central_bin*.5,central_bin)
    for state,counts in wide['counts'].items():
        period=periods[state]
        nearest=np.rint(lag/period).astype(int)
        residual=lag-nearest*period
        keep=(np.abs(nearest)<=n_groups)&(np.abs(residual)<=central_range_ns)
        areas=np.array([counts[keep&(nearest==n)].sum() for n in orders],dtype=float)
        baseline=areas[orders!=0].mean()
        if baseline<=0:
            continue
        # Main panel stays on a true detector-corrected nanosecond axis.
        central_counts=np.histogram(lag,central_edges,weights=counts)[0]
        name='Interfering' if state=='matched' else 'Reference'
        color='#0072B2' if state=='matched' else '#888888'
        axes[0].stairs(central_counts/baseline,central_edges,color=color,linewidth=2,
                       label=f'{name}: {int(areas[orders==0][0]):,} pairs, all same-attempt paths',
                       fill=state=='reference',alpha=.22 if state=='reference' else 1)
        if state=='reference':
            axes[0].stairs(central_counts/baseline,central_edges,color=color,linewidth=1.5,alpha=.8)
        spacing=result['conditions'][state]['spacing_ns']
        delay=result['settings']['interferometer_delay_ns']
        times=np.unique([0.,delay,spacing,spacing+delay])
        expected=np.unique(np.round((times[:,None]-times[None,:]).ravel(),6))
        marker_y=.95 if state=='matched' else .88
        axes[0].plot(expected,np.full(len(expected),marker_y),linestyle='none',marker='v',
                     markersize=5,color=color,transform=axes[0].get_xaxis_transform())
        offset=-.09 if state=='matched' else .09
        low=np.where(areas>0,.5*chi2.ppf(.15865,2*np.maximum(areas,1)),0)
        high=.5*chi2.ppf(.84135,2*(areas+1))
        axes[1].errorbar(orders+offset,areas/baseline,
                        yerr=np.array([areas-low,high-areas])/baseline,fmt='o',
                        markersize=5,capsize=3,color=color,label=name)
        for n,area in zip(orders,areas):
            rows.append(dict(condition=state,group_order=int(n),raw_coincidences=int(area),
                             mean_side_group=baseline,relative_area=area/baseline,period_ns=period))
    for ax in axes:
        ax.set_ylim(bottom=0)
        ax.grid(axis='y',alpha=.18)
        ax.spines[['top','right']].set_visible(False)
    axes[0].set(title='Same-attempt coincidence structure: the region containing the HOM feature',
                ylabel=f'Pairs / {central_bin:g} ns / mean distant-group area',
                xlabel='Detector-corrected click-time difference (ns)',
                xlim=(-central_range_ns,central_range_ns))
    axes[0].axvline(0,color='#444444',linestyle=':',linewidth=1)
    axes[0].legend(loc='upper left',frameon=True,facecolor='white',framealpha=.9,fontsize=9)
    axes[0].text(.99,.97,'Triangles: possible photon-path delays\nBlue: 56 ns spacing | grey: 88 ns spacing',
                 transform=axes[0].transAxes,ha='right',va='top',fontsize=8,
                 bbox=dict(facecolor='white',edgecolor='none',alpha=.9))
    axes[0].set_ylim(top=axes[0].get_ylim()[1]*1.3)
    axes[1].axvspan(-.35,.35,color='#E69F00',alpha=.09,zorder=0)
    axes[1].set_xlim(-n_groups-.45,n_groups+.45)
    axes[1].set_xticks(orders)
    axes[1].axhline(1,color='#555555',linestyle=':',linewidth=1)
    axes[1].set(title='Supporting check: integrated coincidence groups',
                ylabel='Group area / mean distant-group area',
                xlabel='Attempt separation | 0 = same attempt; left/right = different attempts')
    axes[1].legend(frameon=False,fontsize=9,loc='best')
    fig.suptitle('Central coincidence suppression with side-group reference',fontsize=14,fontweight='bold')
    fig.supxlabel('All decay windows retained. Each condition is divided by its mean distant-group area. Bottom error bars: 68% count intervals, normalization held fixed.\nThe complete central group includes other photon paths; its suppression is not the middle-window HOM visibility.',fontsize=8)
    if output_dir is not None:
        output=Path(output_dir);output.mkdir(parents=True,exist_ok=True)
        for ext in ('png','pdf'):fig.savefig(output/f'wide_coincidences.{ext}',dpi=180,bbox_inches='tight')
        pd.DataFrame(rows).to_csv(output/'wide_peak_group_areas.csv',index=False)
        for state,counts in wide['counts'].items():
            pd.DataFrame(dict(lag_ns=lag,raw_pairs=counts)).to_csv(output/f'wide_coincidences_{state}.csv',index=False)
        (output/'wide_plot_settings.json').write_text(json.dumps(dict(periods_ns=periods,
            group_halfwidth_ns=central_range_ns,central_bin_ns=central_bin,groups=n_groups,
            normalization='each condition: mean noncentral group area'),indent=2),encoding='utf-8')
    plt.close(fig)
    return fig


def peak_train_visibility(table, no_hom_baseline=.5):
    """Apparent HOM contrast from matched central/side areas under a stated model.

    The 0.5 null requires balanced, equally bright independent single-photon
    excitations in this middle-only paired sequence. It is not universal.
    Counting intervals include side-count noise; not lag correlations/systematics.
    """
    if not np.isfinite(no_hom_baseline) or no_hom_baseline<=0:
        raise ValueError('Supply a positive finite no-HOM central/side baseline.')
    matched=table[table.condition=='matched']
    center=matched[matched.attempt_offset==0]
    sides=matched[matched.attempt_offset!=0]
    if len(center)!=1 or not len(sides):
        return dict(value=None,status='missing matched central/side peaks')
    central=int(center.raw_pairs.iloc[0]);total=int(sides.raw_pairs.sum());k=len(sides)
    estimate=poisson_pair_contrast(central,total,gate_pair_ratio=no_hom_baseline/k)
    estimate.update(status='model_dependent_side_peak_visibility',central_pairs=central,
        side_pairs_total=total,number_of_side_peaks=k,no_hom_baseline=float(no_hom_baseline),
        measured_central_side_ratio=central/(total/k) if total else None,
        formula='V_side = 1 - (A0 / mean(A_side)) / g0_distinguishable_model',
        assumptions='Nominal balanced interferometer; equally bright independent single-photon excitations; equivalent gated wave packets.',
        uncertainty_note='Poisson counting interval includes central and side totals; excludes lag correlations, CRC-gap exposure differences, blinking, background and model/calibration uncertainty.',
        intrinsic_indistinguishability=None)
    return estimate


def plot_middle_peak_train(result, wide, output_dir=None, group_halfwidth_ns=80., no_hom_baseline=.5, bar_plot=False, show_inset=True):
    """Fig. 4(d)-inspired integrated pulse-delay correlations, middle selection only.

    The experiment here uses paired pulses and a spacing reference, not the
    continuous pulse train and orthogonal-polarization control of the paper.
    """
    import matplotlib.pyplot as plt
    if wide.get('selection') != 'middle':
        raise ValueError('Run wide_coincidences with selection="middle" for this plot.')
    edges=wide['edges_ns']; lag=(edges[:-1]+edges[1:])/2
    periods=wide['periods_ns']
    n=int(np.floor((min(-edges[0],edges[-1])-group_halfwidth_ns)/max(periods.values())))
    if n<1:
        raise ValueError('Increase max_delay_ns to include complete neighboring peaks.')
    orders=np.arange(-n,n+1)
    fig,ax=plt.subplots(figsize=(11,5),constrained_layout=True)
    inset=ax.inset_axes([.55,.10,.42,.35]) if show_inset else None
    inset_max=0.
    rows=[]
    for state,counts in wide['counts'].items():
        period=periods[state]
        areas=np.array([counts[np.abs(lag-k*period)<=group_halfwidth_ns].sum() for k in orders])
        baseline=float(areas[orders!=0].mean())
        if baseline<=0:
            continue
        color='#0072B2' if state=='matched' else '#D55E00'
        name='Interfering: middle-middle pairs' if state=='matched' else 'Timing reference: opposite-middle pairs only'
        low=np.where(areas>0,.5*chi2.ppf(.15865,2*np.maximum(areas,1)),0)
        high=.5*chi2.ppf(.84135,2*(areas+1))
        offset=0.  # Both measurements correspond to the same integer attempt offsets.
        if bar_plot:
            offset=0.
            ax.bar(orders,areas/baseline,width=.7,color=color,
                   alpha=.35 if state=='matched' else .55,
                   edgecolor=color,linewidth=1.5,label=name,zorder=3 if state=='matched' else 2)
            ax.errorbar(orders+offset,areas/baseline,
                        yerr=np.array([areas-low,high-areas])/baseline,
                        fmt='o' if state=='matched' else 's',markersize=3.5,
                        markerfacecolor='white',ecolor=color,color=color,
                        capsize=4,elinewidth=1.2,zorder=5 if state=='matched' else 4)
        else:
            ax.errorbar(orders+offset,areas/baseline,yerr=np.array([areas-low,high-areas])/baseline,
                        fmt='o-' if state=='matched' else 's--',color=color,capsize=3,
                        markersize=5.5,markerfacecolor=color if state=='matched' else 'white',
                        markeredgewidth=1.4,linewidth=1.3,label=name,zorder=3 if state=='matched' else 2)
        zero=int(areas[orders==0][0])
        ax.annotate(f'{zero} pairs',xy=(offset,zero/baseline),xytext=(15 if state=='reference' else -60,12),
                    textcoords='offset points',color=color,fontsize=9)
        if inset is not None: inset.stairs(counts/baseline,edges,color=color,linewidth=1.3)
        inset_max=max(inset_max,float(counts[np.abs(lag)<=70].max())/baseline)
        for order,area in zip(orders,areas):
            rows.append(dict(condition=state,attempt_offset=int(order),raw_pairs=int(area),
                             mean_side_peak=baseline,normalized_area=float(area/baseline),
                             period_ns=period,group_halfwidth_ns=group_halfwidth_ns))
    ax.axhline(1,color='#888888',linestyle=':',linewidth=1)
    ax.axvspan(-.3,.3,color='#E69F00',alpha=.07)
    ax.set(xlabel='Attempt offset (each condition uses its measured repetition period)',
           ylabel='Integrated coincidence area / mean side-peak area',
           title='Middle-window photon selection: pulsed coincidence peaks',
           xlim=(-n-.4,n+.4),ylim=(0,None),xticks=orders)
    if bar_plot:
        ax.set_title('Middle-window coincidences',fontsize=11,pad=42)
        ax.set_xlabel('Attempt offset (0 = same attempt)')
        ax.set_ylabel('Coincidence area / mean side-peak area')
        ax.legend(loc='lower left',bbox_to_anchor=(0,1.01),ncol=2,frameon=False,fontsize=9)
        ax.axhline(no_hom_baseline,color='#555555',linestyle='--',linewidth=1,zorder=1)
        ax.text(.99,no_hom_baseline+.025,'Assumed no-HOM central level',
                transform=ax.get_yaxis_transform(),ha='right',fontsize=8,color='#555555',
                bbox=dict(facecolor='white',edgecolor='none',alpha=.85),zorder=6)
    else:
        ax.legend(loc='upper left',frameon=False,fontsize=9)
    ax.grid(axis='y',alpha=.14)
    ax.set_axisbelow(True)
    ax.spines[['top','right']].set_visible(False)
    if inset is not None:
        inset.set(xlim=(-70,70),ylim=(0,max(.01,inset_max*1.25)),xlabel='Residual click-time difference (ns)',ylabel='Pairs / bin / side area',
                  title='Path-aligned central timing (not folded)')
        inset.tick_params(labelsize=8)
        inset.xaxis.label.set_size(8);inset.yaxis.label.set_size(8);inset.title.set_size(9)
        inset.axvline(0,color='#888888',linestyle=':',linewidth=.8)
    table=pd.DataFrame(rows)
    visibility=peak_train_visibility(table,no_hom_baseline)
    if visibility.get('value') is not None:
        upper_error=100*(visibility['ci95_high']-visibility['value'])
        lower_error=100*(visibility['value']-visibility['ci95_low'])
        estimate_label=(rf"$V = {100*visibility['value']:.1f}^{{+{upper_error:.1f}}}_{{-{lower_error:.1f}}}\%$")
        fig.suptitle('Side-peak HOM visibility: '+estimate_label+
                     ' (95% counting uncertainty)',fontsize=12,fontweight='bold')
    fig.supxlabel(f'Model estimate: V = 1 - (matched central area / mean matched side area) / {no_hom_baseline:g}. '
                 'The no-HOM baseline is assumed, not calibrated.\nReference uses opposite-middle pairs only. Do not divide the two central points. Counting intervals exclude timing-gap exposure/model/background systematics.',fontsize=8)
    if output_dir is not None:
        output=Path(output_dir);output.mkdir(parents=True,exist_ok=True)
        table.to_csv(output/'middle_peak_train_areas.csv',index=False)
        (output/'middle_peak_train_visibility.json').write_text(json.dumps(visibility,indent=2),encoding='utf-8')
        for state,counts in wide['counts'].items():
            pd.DataFrame(dict(lag_ns=lag,raw_pairs=counts)).to_csv(output/f'middle_peak_train_{state}.csv',index=False)
        stem='middle_peak_train_bars' if bar_plot else 'middle_peak_train'
        for ext in ('png','pdf'):fig.savefig(output/f'{stem}.{ext}',dpi=180,bbox_inches='tight')
    plt.close(fig)
    return fig,table


def save_analysis(result, output_dir, normalize_arrivals=False, hom_bin_ns=4.):
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    result['summary'].to_csv(output/'hom_summary.csv', index=False)
    result['acquisitions'].to_csv(output/'hom_acquisitions.csv', index=False)
    fits = [dict(condition=state, detector_stream=label, **f) for state, item in result['conditions'].items()
            for label, fit in item.get('arrival_fit', {}).items() for f in fit['fits']]
    if fits:
        pd.DataFrame(fits).to_csv(output/'laser_gaussian_fits.csv', index=False)
    for state, item in result['conditions'].items():
        pd.DataFrame(dict(lag_ns=result['lag_ns'], coincidences=item['selected_counts'],
            different_trial_expectation=item['selected_expected'], g2=item['g2'])).to_csv(output/f'g2_{state}.csv', index=False)
    (output/'hom_analysis.json').write_text(json.dumps(dict(settings=result['settings'], visibility=result['visibility']), indent=2), encoding='utf-8')
    figures = plot_analysis(result, normalize_arrivals=normalize_arrivals, hom_bin_ns=hom_bin_ns)
    for name, figure in zip(('hom_comparison', 'arrival_histograms'), figures):
        for suffix in ('png', 'pdf'):
            figure.savefig(output/f'{name}.{suffix}', dpi=180, bbox_inches='tight')
    # Notebook displays explicitly; close pyplot managers to prevent duplicate inline output.
    import matplotlib.pyplot as plt
    for figure in figures:
        plt.close(figure)
    return figures


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data_dir')
    parser.add_argument('--delay-ns', type=float, default=56.)
    parser.add_argument('--first-peak-ns', type=float)
    parser.add_argument('--bin-ns', type=float, default=.5)
    parser.add_argument('--output')
    args = parser.parse_args()
    result = analyse_run(args.data_dir, interferometer_delay_ns=args.delay_ns,
                         first_short_peak_ns=args.first_peak_ns, bin_width_ns=args.bin_ns)
    save_analysis(result, args.output or result['data_dir']/'self_hom_analysis')
    print(result['summary'].to_string(index=False))
    print(result['visibility'])

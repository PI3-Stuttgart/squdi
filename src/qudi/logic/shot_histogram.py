"""Compact, shot-resolved histogram storage and offline postselection.

Only the histogram detector and synchronization markers are streamed. SSR/CSR
counts come from NuclearOps' existing gated acquisition, not extra APD streams.
The final NPZ retains every detector timestamp, synchronization marker, shot
index, and shot-count table. No SSR/CSR or photon-window cuts are applied.
"""
import json
from pathlib import Path

import numpy as np


def _unsigned(values):
    values = np.asarray(values)
    if values.size and values.min() < 0:
        raise ValueError('Shot indices, delays and counts must be nonnegative')
    return values.astype(np.min_scalar_type(int(values.max()) if values.size else 0))


def compact_recording(filename, trace, metadata, reader_factory=None, *, exclude_ambiguous_references=False,
                      retain_raw=False):
    """Validate shot association and save compact data; optionally retain raw files.

    Deferred conversion sets retain_raw=True. Raw files always remain on disk
    if reconstruction or export fails. FileReader
    automatically reads any numbered parts of a FileWriter recording. Offline
    recovery may explicitly flag shots without exactly one reference as unusable;
    gate/count mismatches and TimeTagger losses always remain errors.
    """
    if reader_factory is None:
        from TimeTagger import FileReader
        reader_factory = FileReader
    filename = Path(filename)
    sequence = metadata['analyze_sequence']
    if (metadata['simultaneous_measurements'] != 1
            or any(step[3] != 1 or step[5] != 1 for step in sequence)):
        raise ValueError('Shot histograms currently require sm=1 and one gate per analysis step')
    trace = np.asarray(trace)
    if not trace.size or trace.size % len(sequence):
        raise ValueError('Incomplete NuclearOps shot-count table')
    counts = trace.reshape(-1, len(sequence))
    n_shots = len(counts)
    detector = metadata['detector_channel']
    start_ch, stop_ch = metadata['gate_start_channel'], metadata['gate_stop_channel']
    hist_ch = metadata['histogram_trigger_channel']
    if len({detector, start_ch, stop_ch, hist_ch}) != 4:
        raise ValueError('Choose a dedicated histogram trigger, distinct from detector/gate/stop channels')
    parts = {channel: [] for channel in (detector, start_ch, stop_ch, hist_ch)}
    reader = reader_factory(str(filename))
    try:
        while reader.hasData():
            buffer = reader.getData(1_000_000)
            event_types = np.asarray(buffer.getEventTypes())
            invalid = event_types != 0
            if invalid.any():
                kinds, numbers = np.unique(event_types[invalid], return_counts=True)
                markers = ', '.join(f'type {int(kind)}: {int(n)}' for kind, n in zip(kinds, numbers))
                raise ValueError(f'TimeTagger reported lost/error events in {filename.name} '
                                 f'({markers}); refusing uncertain shot association')
            channels, times = buffer.getChannels(), buffer.getTimestamps()
            for channel in parts:
                parts[channel].append(np.asarray(times[channels == channel], dtype=np.int64).copy())
    finally:
        # The native FileReader has no close() method. Release it even when
        # validation raises: an exception traceback otherwise keeps this frame
        # and the Windows file handle alive during TemporaryDirectory cleanup.
        del reader
    tags = {channel: np.concatenate(chunks) if chunks else np.array([], dtype=np.int64)
            for channel, chunks in parts.items()}
    all_begins, ends = tags[start_ch], tags[stop_ch]
    begins = all_begins
    if len(begins) < counts.size:
        raise ValueError('Not enough recorded gates to match the NuclearOps counts')
    begins = begins[:counts.size]
    stop_indices = np.searchsorted(ends, begins, side='right')
    if np.any(stop_indices >= len(ends)):
        raise ValueError('Missing stop marker in a saved acquisition')
    stops = ends[stop_indices]
    if np.any(stops[:-1] >= begins[1:]) or len(np.unique(stop_indices)) != len(stop_indices):
        raise ValueError('Missing/overlapping gate markers; refusing uncertain shot association')
    # Cross-check every gate that uses the histogram detector. Other APDs are
    # deliberately not recorded; their SSR/CSR values are already in counts.
    photons = tags[detector]
    reconstructed = (np.searchsorted(photons, stops, side='left')
                     - np.searchsorted(photons, begins, side='left')).reshape(counts.shape)
    for step, channel in enumerate(metadata['step_click_channels']):
        if channel == detector and not np.array_equal(reconstructed[:, step], counts[:, step]):
            raise ValueError('Recorded gates do not match saved counts; no automatic shot shifting is allowed')

    shot_begin = begins.reshape(counts.shape)[:, 0]
    shot_end = stops.reshape(counts.shape)[:, -1]
    all_references = tags[hist_ch]
    references = all_references
    ref_shot = np.searchsorted(shot_begin, references, side='right') - 1
    valid = (ref_shot >= 0) & (ref_shot < n_shots)
    valid &= references <= shot_end[np.clip(ref_shot, 0, n_shots - 1)]
    ref_shot, references = ref_shot[valid], references[valid]
    reference_counts = np.bincount(ref_shot, minlength=n_shots)
    reference_valid = reference_counts == 1
    missing_references = int(np.count_nonzero(reference_counts == 0))
    duplicate_references = int(np.count_nonzero(reference_counts > 1))
    if not reference_valid.all():
        if not exclude_ambiguous_references or not reference_valid.any():
            raise ValueError('Need exactly one histogram reference per complete NuclearOps shot '
                             f'({missing_references} missing, {duplicate_references} duplicated)')
    # Keep the original shot table and all events. A zero reference is only a
    # placeholder for flagged shots; load_shot_events excludes them before using it.
    shot_references = np.zeros(n_shots, dtype=np.int64)
    unique = reference_valid[ref_shot]
    shot_references[ref_shot[unique]] = references[unique]
    # Preserve ALL photons, including preparation, cooldown, failed shots and
    # acquisition boundaries. Associate [initial gate, next initial gate) with
    # each complete shot. Events outside counted shots remain stored with -1.
    origin = min(int(values[0]) for values in tags.values() if values.size)
    last_tag = max(int(values[-1]) for values in tags.values() if values.size)
    last_boundary = int(all_begins[counts.size]) if len(all_begins) > counts.size else last_tag + 1
    shot_interval_end = np.r_[shot_begin[1:], last_boundary]
    photon_shot = np.searchsorted(shot_begin, photons, side='right') - 1
    photon_shot[photons >= last_boundary] = -1
    metadata = {**metadata, 'format': 'nuclearops-shot-histogram', 'version': 2,
                'shots': n_shots, 'photons': len(photons), 'time_unit': 'ps',
                'clock_origin_ps': origin,
                'photons_scope': 'all recorded detector events; no acquisition-time threshold/window cuts',
                'shot_interval': 'initial gate start inclusive to next initial gate start exclusive',
                'missing_reference_shots': missing_references,
                'duplicate_reference_shots': duplicate_references,
                'excluded_reference_shots': int(np.count_nonzero(~reference_valid)),
                'unassigned_photons': int(np.count_nonzero(photon_shot < 0))}
    arrays = {
        'timestamp_ps': _unsigned(photons - origin),
        'shot_index': photon_shot.astype(np.min_scalar_type(-max(1, n_shots))),
        'shot_counts': _unsigned(counts),
        'reference_ps': _unsigned(np.where(reference_valid, shot_references - origin, 0)),
        'reference_valid': reference_valid,
        'shot_begin_ps': _unsigned(shot_begin - origin),
        'shot_interval_end_ps': _unsigned(shot_interval_end - origin),
        'gate_start_ps': _unsigned(all_begins - origin),
        'gate_stop_ps': _unsigned(ends - origin),
        'histogram_trigger_ps': _unsigned(all_references - origin),
    }
    target = filename.with_suffix('.npz')
    temporary = target.with_suffix('.npz.tmp')
    with temporary.open('wb') as stream:
        np.savez_compressed(stream, **arrays, metadata_json=json.dumps(metadata))
    # Verify the archive before discarding the temporary TimeTagger stream.
    with np.load(temporary, allow_pickle=False) as saved:
        for name, expected in arrays.items():
            if not np.array_equal(saved[name], expected):
                raise IOError('Compact histogram verification failed')
    temporary.replace(target)
    # Only remove this acquisition's header/numbered parts, never other dumps.
    if not retain_raw:
        for raw in filename.parent.glob(filename.stem + '*.ttbin'):
            suffix = raw.name[len(filename.stem):-len('.ttbin')]
            if suffix == '' or (suffix.startswith('.') and suffix[1:].isdigit()):
                raw.unlink()
    return target


def load_shot_events(filename, conditions=None):
    """Apply analysis-time count cuts and return linked detector events.

    The archive still contains every event. Unassigned boundary events (shot -1)
    are excluded from postselection because no trustworthy SSR/CSR exists for
    them. Shots flagged with ambiguous references are likewise excluded from
    accepted_mask and events, while their original counts remain in shot_counts.
    Negative delays refer to events before the histogram trigger.
    """
    with np.load(filename, allow_pickle=False) as saved:
        meta = json.loads(str(saved['metadata_json']))
        if meta.get('format') != 'nuclearops-shot-histogram' or meta.get('version') not in (1, 2):
            raise ValueError(f'Unsupported shot-histogram format: {filename}')
        shots = saved['shot_counts']
        reference_valid = (saved['reference_valid'].astype(bool) if 'reference_valid' in saved
                           else np.ones(len(shots), dtype=bool))
        if reference_valid.shape != (len(shots),):
            raise ValueError('Invalid per-shot histogram reference validity mask')
        mask = reference_valid.copy()
        for step, (operator, threshold) in (conditions or {}).items():
            if not 0 <= step < shots.shape[1]:
                raise ValueError(f'Unknown analysis step {step}')
            if operator == '>':
                mask &= shots[:, step] > threshold
            elif operator == '<':
                mask &= shots[:, step] < threshold
            else:
                raise ValueError("Use strict '>' or '<' comparisons")
        indices = saved['shot_index'].astype(np.int64)
        valid = (indices >= 0) & (indices < len(shots))
        valid[valid] &= mask[indices[valid]]
        selected = indices[valid]
        if meta['version'] == 2:
            timestamps = saved['timestamp_ps'][valid].astype(np.int64)
            delays = timestamps - saved['reference_ps'][selected].astype(np.int64)
        else:
            timestamps = None
            delays = saved['delay_ps'][valid].astype(np.int64)
    return {'metadata': meta, 'shot_counts': shots, 'accepted_mask': mask,
            'reference_valid': reference_valid,
            'shot_index': selected, 'delay_ps': delays, 'timestamp_ps': timestamps}


def filtered_histogram(files, conditions=None, bin_width_ps=None, number_of_bins=None,
                       time_window_ps=None):
    """Rebin selected events; normalize by all accepted shots, including dark ones.

    time_window_ps=(start, stop) is chosen AFTER acquisition and can include
    negative delays. Without it, the original GUI range is used for plotting.
    No stored event is removed when changing the plot range.
    """
    total = None
    accepted = recorded = 0
    geometry = None
    for filename in files:
        data = load_shot_events(filename, conditions)
        meta = data['metadata']
        width = int(bin_width_ps if bin_width_ps is not None else meta['bin_width_ps'])
        if width <= 0:
            raise ValueError('Histogram bin width must be positive')
        if time_window_ps is None:
            start = 0
            n_bins = int(number_of_bins if number_of_bins is not None else meta['number_of_bins'])
            stop = n_bins * width
        else:
            if number_of_bins is not None:
                raise ValueError('Choose time_window_ps or number_of_bins, not both')
            start, stop = map(int, time_window_ps)
            n_bins = (stop - start + width - 1) // width
            if meta['version'] == 1 and start < 0:
                raise ValueError('Version 1 archives did not retain pre-trigger photons')
        if n_bins <= 0 or stop <= start:
            raise ValueError('Histogram range must be positive')
        current = (width, n_bins, start, stop, meta['detector_channel'], meta['histogram_trigger_channel'])
        if geometry is not None and current != geometry:
            raise ValueError('Histogram geometry/channels differ; analyze these acquisitions separately')
        geometry = current
        delays = data['delay_ps']
        delays = delays[(delays >= start) & (delays < stop)]
        bins = (delays - start) // width
        hist = np.bincount(bins, minlength=n_bins)
        total = hist if total is None else total + hist
        accepted += int(data['accepted_mask'].sum())
        recorded += len(data['shot_counts'])
    if total is None:
        raise ValueError('No compact shot-histogram files were selected')
    return {'time_ns': (geometry[2] + np.arange(geometry[1]) * geometry[0]) / 1000,
            'counts': total, 'accepted_shots': accepted, 'recorded_shots': recorded,
            'counts_per_accepted_shot': total / accepted if accepted else np.full(total.shape, np.nan)}


def photon_window_correlations(files, early_window_ps, late_window_ps, conditions=None):
    """Count early/late detections in the SAME accepted shot, grouped by SSR state.

    Windows are half-open [start, stop), relative to the histogram trigger.
    No photon presence is required for a shot to enter the denominator.
    """
    for window in (early_window_ps, late_window_ps):
        if len(window) != 2 or window[0] >= window[1]:
            raise ValueError('Each photon window must have start < stop')
    if max(early_window_ps[0], late_window_ps[0]) < min(early_window_ps[1], late_window_ps[1]):
        raise ValueError('Early and late photon windows must not overlap')
    summary = {}
    channels = None
    for filename in files:
        data = load_shot_events(filename, conditions)
        meta = data['metadata']
        current_channels = (meta['detector_channel'], meta['histogram_trigger_channel'])
        if channels is not None and channels != current_channels:
            raise ValueError('Detector/reference channels differ between acquisitions')
        channels = current_channels
        states = {row.get('SSR_state', 'unknown') for row in meta['scan_rows']}
        if len(states) != 1:
            raise ValueError('Each acquisition must have a single SSR projection')
        state = next(iter(states))
        row = summary.setdefault(state, dict(accepted_shots=0, early=0, late=0,
                                            both=0, early_only=0, late_only=0, neither=0))
        n = len(data['shot_counts'])
        detections = []
        for start, stop in (early_window_ps, late_window_ps):
            event_mask = (data['delay_ps'] >= start) & (data['delay_ps'] < stop)
            detections.append(np.bincount(data['shot_index'][event_mask], minlength=n) > 0)
        early, late = detections
        accepted = data['accepted_mask']
        row['accepted_shots'] += int(accepted.sum())
        for name, mask in (('early', early), ('late', late), ('both', early & late),
                           ('early_only', early & ~late), ('late_only', late & ~early),
                           ('neither', ~early & ~late)):
            row[name] += int(np.count_nonzero(mask & accepted))
    for row in summary.values():
        for name in ('early', 'late', 'both', 'early_only', 'late_only', 'neither'):
            row[name + '_per_accepted_shot'] = (row[name] / row['accepted_shots']
                                               if row['accepted_shots'] else np.nan)
    return summary

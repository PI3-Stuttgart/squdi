"""Offline analysis of compact online HOM pairs (no TimeTagger/Qudi dependency)."""
from pathlib import Path
import numpy as np
from self_hom_analysis import fit_arrival_centers, recording_io


def pair_exposure(blocks):
    """Count actual included sweep IDs, not their range or the number of files."""
    sweeps={int(row['sweeps']) for block in blocks
            for row in block['metadata']['scan_rows'] if 'sweeps' in row}
    return dict(sweeps=len(sweeps),blocks=len(blocks),
                attempts=sum(int(block['metadata']['shots']) for block in blocks))


def gated_photon_count(run, item, photon_offsets_ns, detector_offsets_ns=(0., 0.), *, blocks=None):
    """Estimate the number of detector clicks in the selected E/M/L windows.

    Singles are stored in histogram bins. Weight a bin by its fractional
    overlap with the selected window when a boundary falls inside it.
    """
    edges_ns = run['arrival_edges_ps'] / 1000
    histograms = run['arrival_counts'] if blocks is None else np.sum(
        [block['arrival_counts'] for block in blocks], axis=0
    )
    start_ns, stop_ns = photon_offsets_ns
    total = 0.
    for index, label in enumerate(('a', 'b')):
        centers = np.unique(item['centers_ns'][label]) + detector_offsets_ns[index]
        cumulative_counts = np.r_[0., np.cumsum(histograms[index], dtype=float)]
        upper = np.interp(centers + stop_ns, edges_ns, cumulative_counts)
        lower = np.interp(centers + start_ns, edges_ns, cumulative_counts)
        total += (upper - lower).sum()
    return float(total)


def load_pair_run(data_dir,spacing_ns=56.,mode='signal',power_nw=None,*,
                  max_b_clicks_per_million=None,excluded_sweeps=()):
    """Load completed blocks with optional sweep and detector singles exclusions."""
    excluded_sweeps=set(excluded_sweeps)
    if max_b_clicks_per_million is not None:
        if not np.isfinite(max_b_clicks_per_million) or max_b_clicks_per_million <= 0:
            raise ValueError('Detector B singles limit must be positive and finite, or None')
    root = Path(data_dir)
    storage = recording_io()
    files = sorted(storage.recording_directory(root, 'pairs').glob('*.npz'))
    blocks=[];counts=None;edges=None;mapping=None
    for file in files:
        with np.load(file,allow_pickle=False) as z:
            meta=storage.recording_metadata(file, archive=z)
            if meta.get('format')!='self-hom-pairs' or meta.get('version')!=1:continue
            if meta.get('status')!='complete' or meta.get('errors') or meta.get('error'):continue
            if meta.get('acquisition_mode','signal')!=mode or not np.isclose(meta['pulse_spacing_ns'],spacing_ns):continue
            power=meta['scan_rows'][0].get('Laser_620_pi_power')
            if power_nw is not None and (power is None or not np.isclose(power,power_nw)):continue
            if blocks and power!=blocks[0]['metadata']['scan_rows'][0].get('Laser_620_pi_power'):
                raise ValueError('Mixed optical powers; select power_nw explicitly')
            if mapping is not None and mapping!=meta['detector_channels']:raise ValueError('Detector mapping changed')
            mapping=meta['detector_channels']
            e=z['arrival_edges_ps'].copy();h=z['arrival_counts'].copy();pairs=z['pairs'].copy()
            if edges is not None and not np.array_equal(e,edges):raise ValueError('Arrival histogram grid changed; analyse runs separately')
            if pairs.ndim!=2 or pairs.shape[1]!=4:raise ValueError(f'Invalid pair array: {file}')
            if np.any(pairs[:,:2]<0) or np.any(pairs[:,:2]>=meta['shots']):raise ValueError('Pair attempt outside acquisition')
            edges=e
            blocks.append(dict(file=file,metadata=meta,pairs=pairs,arrival_counts=h))
    if not blocks:raise FileNotFoundError('No complete online HOM pair blocks for this selection')
    singles_audit=[]
    included=[]
    for block in blocks:
        meta=block['metadata'];histogram=block['arrival_counts']
        a_rate,b_rate=histogram.sum(axis=1)*1e6/meta['shots']
        sweep=meta['scan_rows'][0].get('sweeps')
        excluded_by_sweep=sweep in excluded_sweeps
        excluded_by_singles=max_b_clicks_per_million is not None and b_rate>max_b_clicks_per_million
        singles_audit.append(dict(sweep=sweep,file=block['file'].name,
            detector_a_clicks_per_million=float(a_rate),detector_b_clicks_per_million=float(b_rate),
            excluded_by_sweep=excluded_by_sweep,excluded_by_singles_cut=bool(excluded_by_singles)))
        if not (excluded_by_sweep or excluded_by_singles):
            included.append(block)
            counts=histogram.copy() if counts is None else counts+histogram
    blocks=included
    if not blocks:raise ValueError('The configured exclusions removed every completed block')
    return dict(data_dir=root,blocks=blocks,source_files=[b['file'] for b in blocks],
        source_metadata=[b['metadata'] for b in blocks],arrival_counts=counts,arrival_edges_ps=edges,
        detector_channels=mapping,shots=sum(b['metadata']['shots'] for b in blocks),spacing_ns=spacing_ns,
        singles_audit=singles_audit)


def fit_pair_arrivals(run,delay_ns=56.,detector_offsets_ns=(0.,0.),fit_bin_ns=.2,fit_halfwidth_ns=3.,
                      first_peak_ns=None,cache_dir=None,peak_search_ns=None):
    """Fit arrivals using a shared search interval or one interval per detector."""
    fits={};centers={};edges=run['arrival_edges_ps']/1000
    default_search = (edges[0]+100., min(edges[0]+600., edges[-1]))
    search = np.asarray(default_search if peak_search_ns is None else peak_search_ns, dtype=float)
    if search.shape == (2,):
        search = np.broadcast_to(search, (2, 2))
    if search.shape != (2, 2) or not np.isfinite(search).all() or np.any(search[:, 0] >= search[:, 1]):
        raise ValueError('Give a finite increasing peak search interval (start, stop) in ns, or one per detector')
    if fit_bin_ns+1e-9<np.min(np.diff(edges)):
        raise ValueError('Fit bin cannot be finer than the recorded arrival histogram')
    for d,label in enumerate(('a','b')):
        shifted=edges-detector_offsets_ns[d]
        guess=first_peak_ns[d] if isinstance(first_peak_ns,(tuple,list)) else first_peak_ns
        centers[label],fits[label]=fit_arrival_centers(list(zip(run['source_files'],run['source_metadata'])),
            shifted,run['spacing_ns'],delay_ns,(0.,0.),guess,
            tuple(float(value)-detector_offsets_ns[d] for value in search[d]),fit_halfwidth_ns,fit_bin_ns,
            detector_label=label,cache_dir=cache_dir,
            histogram_counts=run['arrival_counts'][d],histogram_edges=shifted)
    return dict(centers_ns=centers,arrival_fit=fits,trials=run['shots'])


def select_pair_data(run,item,photon_offsets_ns=(2.,22.),max_pulse_offset=20,
                     detector_offsets_ns=(0.,0.),blocks=None,same_crc_block_only=True,
                     *, include_outer_side_pairs=False):
    """Select M-M and E-L pairs, optionally retaining E-E and L-L at nonzero offsets."""
    blocks=run['blocks'] if blocks is None else blocks
    lo,hi=photon_offsets_ns
    if int(max_pulse_offset)!=max_pulse_offset or max_pulse_offset<0:
        raise ValueError('Nonnegative integer pulse offset required')
    centers={k:np.unique(v) for k,v in item['centers_ns'].items()}
    if not 0<=lo<hi:raise ValueError('Invalid fluorescence gate')
    if any(len(v)!=3 or hi-lo>=np.min(np.diff(v)) for v in centers.values()):
        raise ValueError('This notebook requires three nonoverlapping E/M/L windows (matched delay)')
    orders=np.arange(-max_pulse_offset,max_pulse_offset+1);opportunities=np.zeros(len(orders),dtype=np.int64)
    selections = [('MM', 1, 1, None), ('EL', 0, 2, 'EL_forward'), ('EL', 2, 0, 'EL_reverse')]
    if include_outer_side_pairs:
        selections.extend([('EE', 0, 0, None), ('LL', 2, 2, None)])
    arrays = {key: [] for key in ('MM', 'EL', 'EL_forward', 'EL_reverse')}
    offsets = {category: [] for category, _, _, _ in selections}
    lags = {category: [] for category in offsets}
    for block in blocks:
        meta=block['metadata'];p=block['pairs'];n=int(meta['shots']);crc=int(meta['crc_every_attempts'])
        if max_pulse_offset>meta['max_attempt_offset']:raise ValueError('Requested attempt offset exceeds recording range')
        for d,label in enumerate(('a','b')):
            bounds=(centers[label][0]+lo+detector_offsets_ns[d],centers[label][-1]+hi+detector_offsets_ns[d])
            if bounds[0]*1000<meta['arrival_range_ps'][0] or bounds[1]*1000>meta['arrival_range_ps'][1]:
                raise ValueError('Requested photon window lies outside recorded candidate range')
        if crc<1:raise ValueError('Positive CRC block size required')
        full,tail=divmod(n,crc)
        opportunities+=(full*np.maximum(crc-abs(orders),0)+np.maximum(tail-abs(orders),0)
                        if same_crc_block_only else np.maximum(n-abs(orders),0))
        delta=p[:,1]-p[:,0];valid=abs(delta)<=max_pulse_offset
        if same_crc_block_only:valid &= p[:,0]//crc==p[:,1]//crc
        a=p[:,2]/1000-detector_offsets_ns[0];b=p[:,3]/1000-detector_offsets_ns[1]
        for category,ai,bi,orientation in selections:
            qa=a-centers['a'][ai];qb=b-centers['b'][bi]
            keep=valid&(qa>=lo)&(qa<hi)&(qb>=lo)&(qb<hi)
            if category in ('EE', 'LL'):
                keep &= delta != 0
            q=qb[keep]-qa[keep];k=delta[keep]
            offsets[category].append(k)
            lags[category].append(q)
            if category in arrays:
                central = q[k == 0]
                arrays[category].append(central)
                if orientation:
                    arrays[orientation].append(central)
    def cat(values,dtype=float):return np.concatenate(values).astype(dtype) if values else np.empty(0,dtype=dtype)
    return dict(pulse_orders=orders,pulse_opportunities=opportunities,
        **{f'lags_{k}_ns':cat(v) for k,v in arrays.items()},
        **{f'pulse_offsets_{k}':cat(v,np.int64) for k,v in offsets.items()},
        **{f'pulse_lags_{k}_ns':cat(v) for k,v in lags.items()})

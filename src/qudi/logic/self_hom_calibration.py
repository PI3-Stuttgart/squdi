"""Offline reports for manually routed HOM calibration recordings."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.stats import chi2
try:
    from .self_hom_analysis import find_run, fit_arrival_centers, window_pair_matrix, prepare_raw_recordings
except ImportError:
    from self_hom_analysis import find_run, fit_arrival_centers, window_pair_matrix, prepare_raw_recordings


def calibration_records(data_dir, mode=None, spacing_ns=56.,power_nw=None,allow_multiple_powers=False):
    root=find_run(data_dir);records=[]
    prepared=prepare_raw_recordings(root,mode=mode,spacing_ns=spacing_ns,power_nw=power_nw)
    for file in prepared['files']:
        with np.load(file,allow_pickle=False) as z:meta=json.loads(str(z['metadata_json']))
        if meta.get('status')!='complete':continue
        if mode is not None and meta.get('acquisition_mode','signal')!=mode:continue
        if not np.isclose(float(meta['pulse_spacing_ns']),spacing_ns):continue
        actual_power=meta.get('scan_rows',[{}])[0].get('Laser_620_pi_power')
        if power_nw is not None and (actual_power is None or not np.isclose(actual_power,power_nw)):continue
        records.append((file,meta))
    if not records:raise ValueError(f'No completed {mode} records at spacing {spacing_ns:g} ns.')
    powers={row.get('Laser_620_pi_power') for _,m in records for row in m.get('scan_rows',[])}
    if len(powers)>1 and not allow_multiple_powers:
        raise ValueError('Calibration has multiple optical powers; select individual power records before comparing timing/HBT.')
    return root,records


def calibration_arrivals(data_dir,mode,spacing_ns=56.,phase_range_ns=(0.,800.),bin_ns=.2,first_peaks_ns=None,power_nw=None):
    root,records=calibration_records(data_dir,mode,spacing_ns,power_nw)
    if mode not in {'short_arm_only','long_arm_only','hbt_bypass'}:
        raise ValueError('Arrival timing fits need a single-arm or HBT routed signal run.')
    edges=np.arange(phase_range_ns[0],phase_range_ns[1]+bin_ns*.5,bin_ns)
    fits={};centers={}
    for k,label in enumerate(['a','b']):
        guess=None if first_peaks_ns is None else first_peaks_ns[k]
        centers[label],fits[label]=fit_arrival_centers(records,edges,spacing_ns,spacing_ns,(0.,0.),guess,
            phase_range_ns,3.,bin_ns,detector_label=label,path_shifts_ns=[0.,spacing_ns])
    return dict(data_dir=root,records=records,mode=mode,spacing_ns=spacing_ns,centers_ns=centers,arrival_fit=fits,
                detector_channels=records[0][1]['detector_channels'])


def measure_arm_delay(short_result,long_result):
    if short_result['detector_channels']!=long_result['detector_channels']:
        raise ValueError('Detector channel mappings must agree.')
    if short_result['spacing_ns']!=long_result['spacing_ns']:
        raise ValueError('Excitation spacings must agree for arm timing calibration.')
    records=short_result['records']+long_result['records']
    snapshots=[m.get('timing_snapshot') for _,m in records]
    if any(s is None for s in snapshots) or any(s!=snapshots[0] for s in snapshots):
        raise ValueError('Missing or changed digital-delay snapshots; cannot infer a physical arm delay reliably.')
    parameter_rows=[m.get('scan_rows',[{}])[0] for _,m in records]
    for key in ['Laser_620_pi_power','pulse_shape_ppg','pulse_width_ppg','pulse_delay_ppg','common_aom_gate_ns']:
        if any(row.get(key)!=parameter_rows[0].get(key) for row in parameter_rows):
            raise ValueError(f'Arm calibration optical/timing settings differ: {key}')
    rows=[]
    for label,channel in zip(['a','b'],short_result['detector_channels']):
        a=short_result['arrival_fit'][label]['fits'][0];b=long_result['arrival_fit'][label]['fits'][0]
        rows.append(dict(channel=channel,short_center_ns=a['center_ns'],long_center_ns=b['center_ns'],
                         measured_arm_delay_ns=b['center_ns']-a['center_ns'],
                         fit_error_ns=np.hypot(a['center_error_ns'],b['center_error_ns'])))
    return pd.DataFrame(rows)


def single_arm_hbt(calibration,window_offsets=(1.5,25.)):
    matrix=np.zeros((2,2),dtype=np.int64);expected=np.zeros((2,2));shots=0
    for file,meta in calibration['records']:
        n=int(meta['shots'])
        if n<2:continue
        with np.load(file,allow_pickle=False) as z:
            m,a,b=window_pair_matrix(z['a_shot'],z['a_delay_ps']/1000,calibration['centers_ns']['a'],
                                     z['b_shot'],z['b_delay_ps']/1000,calibration['centers_ns']['b'],window_offsets)
        matrix+=m;expected+=np.maximum((a[:,None]*b[None,:]-m)/(n-1),0);shots+=n
    rows=[]
    for i,j in [(0,0),(1,1),(0,1),(1,0)]:
        count=matrix[i,j];baseline=expected[i,j]
        rows.append(dict(pulse_a=i+1,pulse_b=j+1,pairs=int(matrix[i,j]),mixed_trial_expectation=expected[i,j],
                         g2=matrix[i,j]/expected[i,j] if expected[i,j]>0 else np.nan,
                         count95_low=(.5*chi2.ppf(.025,2*count)/baseline if count else 0.) if baseline>0 else np.nan,
                         count95_high=.5*chi2.ppf(.975,2*(count+1))/baseline if baseline>0 else np.nan,
                         uncertainty_note='Counting interval, mixed-trial singles baseline held fixed; raw noise included',
                         meaning='same-pulse purity + noise diagnostic' if i==j else 'two-pulse emission correlation + noise'))
    return pd.DataFrame(rows)


def background_window_rates(data_dir,signal_result,mode='off_resonant'):
    """Measured gated noise rates; do not silently subtract correlated backgrounds."""
    rows=[]
    for state,item in signal_result['conditions'].items():
        _,records=calibration_records(data_dir,mode,item['spacing_ns'])
        ca,cb=item['centers_ns']['a'],item['centers_ns']['b']
        totals_a=np.zeros(len(np.unique(ca)));totals_b=np.zeros(len(np.unique(cb)))
        matrix=np.zeros((len(totals_a),len(totals_b)));shots=0
        for file,meta in records:
            if meta['detector_channels']!=signal_result['detector_channels']:
                raise ValueError('Background and signal detectors differ.')
            signal_metadata=[m for m in signal_result.get('source_metadata',[]) if np.isclose(m['pulse_spacing_ns'],item['spacing_ns'])]
            for sm in signal_metadata:
                a=sm.get('scan_rows',[{}])[0];b=meta.get('scan_rows',[{}])[0]
                for key in ['Laser_620_pi_power','pulse_shape_ppg','pulse_width_ppg','pulse_delay_ppg','common_aom_gate_ns']:
                    if key in a and key in b and a[key]!=b[key]:
                        raise ValueError(f'Background/signal setting mismatch: {key}')
                if sm.get('timing_snapshot') is not None and meta.get('timing_snapshot')!=sm['timing_snapshot']:
                    raise ValueError('Background/signal digital timing mismatch.')
                for key in ['reference_channel','begin_channel','end_channel']:
                    if sm.get(key)!=meta.get(key):raise ValueError(f'Background/signal marker mismatch: {key}')
            with np.load(file,allow_pickle=False) as z:
                m,a,b=window_pair_matrix(z['a_shot'],z['a_delay_ps']/1000-signal_result['settings']['detector_offsets_ns'][0],ca,
                                         z['b_shot'],z['b_delay_ps']/1000-signal_result['settings']['detector_offsets_ns'][1],cb,
                                         signal_result['settings']['photon_offsets_ns'])
            totals_a+=a;totals_b+=b;matrix+=m;shots+=meta['shots']
        for label,channel,counts in [('a',signal_result['detector_channels'][0],totals_a),('b',signal_result['detector_channels'][1],totals_b)]:
            for k,count in enumerate(counts):
                rows.append(dict(condition=state,channel=channel,window_index=k,noise_counts=int(count),shots=shots,
                                 noise_per_attempt=count/shots,mode=mode,
                                 note='Apply only after checking matched power, timing, routing and noise stationarity.'))
    return pd.DataFrame(rows)


def calibration_status(paths):
    return pd.DataFrame([dict(calibration=key,path=str(value) if value else '',
                              status='not measured / not supplied' if not value else 'supplied: verify metadata and routing')
                         for key,value in paths.items()])


def plot_calibration_arrivals(calibration):
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(1,2,figsize=(12,4),constrained_layout=True)
    for ax,label,channel in zip(axes,['a','b'],calibration['detector_channels']):
        fit=calibration['arrival_fit'][label]
        ax.step(fit['x_ns'],fit['counts'],where='mid')
        for f in fit['fits']:ax.axvline(f['center_ns'],color='#D55E00',linestyle=':')
        ax.set(title=f"{calibration['mode']} | channel {channel}",xlabel='Delay from reference (ns)',ylabel='Counts',
               xlim=(calibration['centers_ns'][label][0]-8,calibration['centers_ns'][label][-1]+30),yscale='log',ylim=(.7,None))
    plt.close(fig)
    return fig


def power_scan_counts(data_dir,timing_reference,window_offsets=(1.5,25.)):
    """Check pulse-power calibration in a single-arm geometry; no blind pi update."""
    _,records=calibration_records(data_dir,timing_reference['mode'],timing_reference['spacing_ns'],allow_multiple_powers=True)
    data={}
    for file,meta in records:
        power=meta.get('scan_rows',[{}])[0].get('Laser_620_pi_power')
        if power is None:raise ValueError('Missing optical power metadata.')
        item=data.setdefault(power,dict(shots=0,first=0,second=0))
        with np.load(file,allow_pickle=False) as z:
            for label in ['a','b']:
                phases=z[label+'_delay_ps']/1000
                for key,center in zip(['first','second'],timing_reference['centers_ns'][label]):
                    item[key]+=int(((phases>=center+window_offsets[0])&(phases<center+window_offsets[1])).sum())
        item['shots']+=meta['shots']
    return pd.DataFrame([dict(power_nw=p,**d,first_per_attempt=d['first']/d['shots'],
                             second_per_attempt=d['second']/d['shots']) for p,d in sorted(data.items())])


def plot_power_scan(table):
    import matplotlib.pyplot as plt
    fig,ax=plt.subplots(figsize=(8,4),constrained_layout=True)
    for key,marker in [('first','o-'),('second','s--')]:
        ax.errorbar(np.sqrt(table.power_nw),table[key+'_per_attempt'],
                    yerr=np.sqrt(table[key])/table.shots,fmt=marker,label=f'{key} excitation')
    ax.set(xlabel='sqrt(optical power / nW)',ylabel='Accepted fluorescence clicks / attempt',
           title='Actual paired-waveform power check (single-arm geometry)')
    ax.legend(frameon=False);ax.grid(alpha=.15)
    plt.close(fig)
    return fig

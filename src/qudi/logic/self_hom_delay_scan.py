"""Delay-scan analysis with finite, possibly overlapping middle gates."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from scipy.stats import chi2
try:
    from .self_hom_analysis import find_run, prepare_raw_recordings
    from .self_hom_analysis import poisson_pair_contrast
    from .self_hom_validation import paired_gate_probabilities
except ImportError:
    from self_hom_analysis import find_run, prepare_raw_recordings
    from self_hom_analysis import poisson_pair_contrast
    from self_hom_validation import paired_gate_probabilities


def _pairs(a,b):
    a,na=np.unique(a,return_counts=True);b,nb=np.unique(b,return_counts=True)
    _,ia,ib=np.intersect1d(a,b,return_indices=True)
    return int(np.dot(na[ia],nb[ib]))


def analyse_delay_scan(data_dir,timing_calibration,lifetime_ns,window_offsets=(1.5,25.),power_nw=None):
    """Require independently measured origins/delay; never fit them to maximize a dip."""
    required=['arm_delay_ns','first_short_centers_ns','timing_snapshot','detector_channels']
    if timing_calibration is None or any(k not in timing_calibration for k in required):
        raise ValueError('Supply the independently measured short/long-arm timing calibration first.')
    root=find_run(data_dir);data={};delay=float(timing_calibration['arm_delay_ns']);powers=set()
    prepared=prepare_raw_recordings(root,mode='delay_scan',power_nw=power_nw)
    for file in prepared['files']:
        with np.load(file,allow_pickle=False) as z:
            meta=json.loads(str(z['metadata_json']))
            if meta.get('status')!='complete' or meta.get('acquisition_mode')!='delay_scan':continue
            actual_power=meta.get('scan_rows',[{}])[0].get('Laser_620_pi_power')
            if power_nw is not None and (actual_power is None or not np.isclose(actual_power,power_nw)):continue
            powers.add(actual_power)
            if len(powers)>1:raise ValueError('Analyse each delay-scan optical power separately with power_nw.')
            if meta.get('timing_snapshot')!=timing_calibration['timing_snapshot']:
                raise ValueError('Delay-scan digital timing differs from the calibration.')
            if meta['detector_channels']!=timing_calibration['detector_channels']:
                raise ValueError('Delay-scan detector mapping differs from the calibration.')
            spacing=float(meta['pulse_spacing_ns'])
            if min(spacing,delay)<=window_offsets[1]:
                raise ValueError('Outer and middle gates encroach on another laser pulse; shorten the fluorescence window.')
            gated=paired_gate_probabilities(spacing,delay,lifetime_ns,window_offsets,merge_middle=True)
            streams=[]
            for label in ['a','b']:
                times=z[label+'_delay_ps']/1000-timing_calibration['first_short_centers_ns'][label]
                ids=z[label+'_shot'];selected=[]
                for intervals in gated['gates']:
                    keep=np.zeros(len(times),bool)
                    for lo,hi in intervals:keep|=(times>=lo)&(times<hi)
                    selected.append(ids[keep])
                streams.append(selected)
            mm=_pairs(streams[0][1],streams[1][1])
            el=_pairs(streams[0][0],streams[1][2])+_pairs(streams[0][2],streams[1][0])
            item=data.setdefault(spacing,dict(mm_pairs=0,el_pairs=0,shots=0))
            item['mm_pairs']+=mm;item['el_pairs']+=el;item['shots']+=int(meta['shots'])
    if not data:raise ValueError('No completed delay_scan records found.')
    if len(data)<3:raise ValueError('A delay scan needs at least three spacings; two settings do not determine a dip shape.')
    rows=[]
    for spacing,counts in sorted(data.items()):
        p0=paired_gate_probabilities(spacing,delay,lifetime_ns,window_offsets,overlap=0,merge_middle=True)['probabilities']
        p1=paired_gate_probabilities(spacing,delay,lifetime_ns,window_offsets,overlap=1,merge_middle=True)['probabilities']
        rows.append(dict(spacing_ns=spacing,mismatch_ns=spacing-delay,**counts,
            observed_mm_el=counts['mm_pairs']/counts['el_pairs'] if counts['el_pairs'] else np.nan,
            mm0=p0[1,1],mm1=p1[1,1],el0=p0[0,2]+p0[2,0],el1=p1[0,2]+p1[2,0]))
    table=pd.DataFrame(rows)
    if ((table.mm_pairs+table.el_pairs)>0).sum()<3 or table.el_pairs.sum()==0:
        raise ValueError('Collect control coincidences and informative pairs at at least three spacings before fitting a dip.')
    # Condition on MM+EL counts in every spacing: eliminate its unknown pair
    # production probability without assuming identical brightness across spacings.
    def nll(m):
        mm=table.mm0+m*(table.mm1-table.mm0);el=table.el0+m*(table.el1-table.el0)
        p=np.clip(mm/(mm+el),1e-14,1-1e-14)
        return float(-(table.mm_pairs*np.log(p)+table.el_pairs*np.log1p(-p)).sum())
    fit=minimize_scalar(nll,bounds=(0,1),method='bounded')
    grid=np.linspace(0,1,1001);values=np.array([nll(x) for x in grid]);best=float(grid[np.argmin(values)])
    ok=grid[(values-values.min())<=1.92073]
    observed_p=np.clip(table.mm_pairs/(table.mm_pairs+table.el_pairs),1e-14,1-1e-14)
    saturated=float(-(table.mm_pairs*np.log(observed_p)+table.el_pairs*np.log1p(-observed_p)).sum())
    deviance=max(0.,2*(nll(best)-saturated))
    inference=dict(effective_overlap_fit=best,profile95_low=float(ok.min()),profile95_high=float(ok.max()),
        goodness_of_fit_deviance=deviance,goodness_of_fit_asymptotic_pvalue=float(chi2.sf(deviance,len(table)-1)),
        interval_method='approximate profile likelihood; not calibrated for very sparse data',
        status='conditional model diagnostic, NOT intrinsic indistinguishability',
        assumptions='exponential two-single-photon modes, nominal balanced splitters, no photon-number coherence or background correction',
        warning='Validate noise/HBT/arm throughput and model goodness before interpreting overlap physically.')
    return table,inference


def plot_delay_scan(table,inference,output_dir=None):
    import matplotlib.pyplot as plt
    fig,ax=plt.subplots(figsize=(9,4.5),constrained_layout=True)
    lower=[];upper=[]
    for _,row in table.iterrows():
        c=poisson_pair_contrast(row.mm_pairs,row.el_pairs)
        lower.append(1-c['ci95_high'] if c['ci95_high'] is not None else np.nan)
        upper.append(1-c['ci95_low'] if c['ci95_low'] is not None else np.nan)
    ax.errorbar(table.mismatch_ns,table.observed_mm_el,
                yerr=[np.maximum(table.observed_mm_el-np.array(lower),0),np.maximum(np.array(upper)-table.observed_mm_el,0)],
                fmt='o',capsize=3,color='#0072B2',label='Measured M-M / E-L counts (95% counting interval)')
    ax.plot(table.mismatch_ns,table.mm0/table.el0,'--',color='#999999',label='Gated model: distinguishable photons')
    ax.plot(table.mismatch_ns,table.mm1/table.el1,':',color='#777777',label='Gated model: identical single photons')
    m=inference['effective_overlap_fit']
    ax.plot(table.mismatch_ns,(table.mm0+m*(table.mm1-table.mm0))/(table.el0+m*(table.el1-table.el0)),
            color='#0072B2',label='Conditional model fit (uncorrected noise)')
    ax.set(xlabel='Excitation spacing minus independently measured arm delay (ns)',ylabel='Same-attempt path-pair ratio',
           title='Delay scan with the actual fluorescence gates',ylim=(0,None))
    ax.legend(fontsize=8,frameon=False);ax.grid(alpha=.15)
    if output_dir is not None:
        out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
        table.to_csv(out/'delay_scan.csv',index=False)
        (out/'delay_scan_model.json').write_text(json.dumps(inference,indent=2),encoding='utf-8')
        fig.savefig(out/'delay_scan.png',dpi=170,bbox_inches='tight')
    plt.close(fig)
    return fig

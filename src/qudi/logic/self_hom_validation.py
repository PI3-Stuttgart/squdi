"""Sequence-specific HOM path checks. No hardware control and no assumed calibrations."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.optimize import least_squares
from scipy.stats import chi2
from scipy.stats import binomtest
try:
    from .self_hom_analysis import poisson_pair_contrast, raw_hom_archives, window_pair_matrix
except ImportError:
    from self_hom_analysis import poisson_pair_contrast, raw_hom_archives, window_pair_matrix


def paired_path_report(result, gate_pair_ratio=1.):
    """Same-attempt early/late control for a pair of single-photon excitations.

    MM and EL both contain the product of short/long arm throughput and the
    same source two-pulse emission probability. For equal gated wave packets,
    C_MM/C_EL = 1 - [2RT/(R**2+T**2)]*mode_overlap**2*M.
    This is a raw contrast, not an intrinsic-indistinguishability calibration.
    Multiphotons, photon-number coherence and background are not removed.
    """
    if 'matched' not in result['conditions']:
        raise ValueError('A spacing-matched signal run is required.')
    matrix=result['conditions']['matched']['window_matrix']
    if matrix.shape!=(3,3):
        raise ValueError('Need three separated matched arrival windows.')
    em=int(matrix[0,1]+matrix[1,0]);ml=int(matrix[1,2]+matrix[2,1])
    el=int(matrix[0,2]+matrix[2,0]);mm=int(matrix[1,1])
    contrast=poisson_pair_contrast(mm,el,gate_pair_ratio)
    contrast.update(definition='1 - C_middle-middle / (gate_pair_ratio * C_early-late)',
        assumptions=['one photon per excitation apart from uncorrected noise',
                     'equal short/long-arm gated fluorescence fractions unless calibrated',
                     'same pulse pair for numerator and control',
                     'interferometer phase / photon-number coherence not independently calibrated'],
        calibration_status='unvalidated: raw contrast only')
    # Balanced final-BS illustration: EM=a^2, ML=b^2, EL=a*b.
    # Fit ONLY the three non-overlap path categories; never use MM to set the null.
    y=np.array([em,el,ml],float)
    def expectation(log_ab):
        a,b=np.exp(log_ab)
        return np.array([a*a,a*b,b*b])
    def residual(log_ab):
        mu=np.maximum(expectation(log_ab),1e-12)
        dev=mu-y
        good=y>0
        dev[good]+=y[good]*np.log(y[good]/mu[good])
        return np.sign(mu-y)*np.sqrt(np.maximum(2*dev,0))
    fit=least_squares(residual,np.log(np.sqrt(np.maximum([em,ml],.1))))
    predicted=expectation(fit.x)
    categories=pd.DataFrame(dict(path=['E-M','E-L control','M-M overlap','M-L','E-E diagnostic','L-L diagnostic'],
        counts=[em,el,mm,ml,int(matrix[0,0]),int(matrix[2,2])],
        distinguishable_model=[predicted[0],predicted[1],predicted[1]*gate_pair_ratio,predicted[2],np.nan,np.nan]))
    ref_rows=[]
    for state,item in result['conditions'].items():
        m=item['window_matrix']
        if state=='matched':
            target=int(m[1,1]);same_window_extra=0
        else:
            target=int(m[1,2]+m[2,1]);same_window_extra=int(m[1,1]+m[2,2])
        outer=int(m[0,-1]+m[-1,0])
        ref_rows.append(dict(condition=state,target_pairs=target,non_target_middle_pairs=same_window_extra,
                             early_late_control_pairs=outer,
                             early_a_late_b=int(m[0,-1]),late_a_early_b=int(m[-1,0]),
                             assignment_symmetry_pvalue=binomtest(int(m[0,-1]),outer,.5).pvalue if outer else np.nan,
                             target_to_control=target/outer if outer else np.nan,
                             distinguishable_equal_path_pvalue=(binomtest(target,target+outer,.5).pvalue
                                 if state=='reference' and target+outer else np.nan),
                             outer_singles_ratio=item['outer_first']/item['outer_second'] if item['outer_second'] else np.nan))
    return dict(contrast=contrast,categories=categories,control_audit=pd.DataFrame(ref_rows),
                model_note='Balanced final beamsplitter is assumed for the plotted side-path null; model includes no measured background correction.')


def _merged(intervals):
    out=[]
    for lo,hi in sorted(intervals):
        if hi<=lo:raise ValueError('Invalid gate interval.')
        if out and lo<=out[-1][1]:out[-1]=(out[-1][0],max(hi,out[-1][1]))
        else:out.append((lo,hi))
    return out


def paired_gate_probabilities(spacing_ns,delay_ns,tau_ns,window_offsets=(1.5,25.),
                              overlap=0.,first_bs_short=.5,final_bs_transmission=.5,
                              short_transmission=1.,long_transmission=1.,merge_middle=False,
                              gate_centers_ns=None):
    """Two Fock photons, four MZI paths, finite fluorescence gates, loss and BS imbalance.

    overlap is the wave-packet exchange coherence (0 distinguishable, 1 pure
    identical exponential photons). No laser number coherence/background is
    inferred from this model. Timing jitter is negligible only for sufficiently
    late gates; measured jitter/background need calibration for intrinsic M.
    Returns *pair probabilities*, not arbitrary normalized peak-height weights.
    """
    if min(spacing_ns,delay_ns,tau_ns)<=0 or not 0<=overlap<=1:
        raise ValueError('Positive times and overlap in [0,1] required.')
    if not 0<first_bs_short<1 or not 0<final_bs_transmission<1:
        raise ValueError('BS probabilities must be strictly between 0 and 1.')
    if not 0<short_transmission<=1 or not 0<long_transmission<=1:
        raise ValueError('Arm transmissions must be in (0,1].')
    lo,hi=window_offsets
    if not 0<=lo<hi:raise ValueError('Invalid fluorescence gate.')
    if gate_centers_ns is not None:
        gates=[[(start+lo,start+hi)] for start in gate_centers_ns]
    elif merge_middle:
        gates=[[(lo,hi)],_merged([(delay_ns+lo,delay_ns+hi),(spacing_ns+lo,spacing_ns+hi)]),
               [(spacing_ns+delay_ns+lo,spacing_ns+delay_ns+hi)]]
    else:
        starts=np.unique([0.,delay_ns,spacing_ns,spacing_ns+delay_ns])
        gates=[[(start+lo,start+hi)] for start in starts]
    def integral(t1,t2,gate):
        value=0.
        for left,right in gate:
            left=max(left,t1,t2)
            if right>left:
                origin=(t1+t2)/2
                value+=np.exp(-(left-origin)/tau_ns)-np.exp(-(right-origin)/tau_ns)
        return value
    times=np.array([[0.,delay_ns],[spacing_ns,spacing_ns+delay_ns]])
    weights=np.array([first_bs_short*short_transmission,(1-first_bs_short)*long_transmission])
    t=final_bs_transmission;r=1-t
    a=np.array([t,r]);b=np.array([r,t])
    p=np.zeros((len(gates),len(gates)))
    for i,gx in enumerate(gates):
        for j,gy in enumerate(gates):
            for path1 in range(2):
                for path2 in range(2):
                    u,v=times[0,path1],times[1,path2]
                    p[i,j]+=weights[path1]*weights[path2]*(
                        a[path1]*b[path2]*integral(u,u,gx)*integral(v,v,gy)+
                        a[path2]*b[path1]*integral(v,v,gx)*integral(u,u,gy))
            for path1,path2 in [(0,1),(1,0)]:
                u,v=times[0,path1],times[1,path2]
                p[i,j]-=2*weights[0]*weights[1]*t*r*overlap*integral(u,v,gx)*integral(u,v,gy)
    if np.min(p)<-1e-10:raise ValueError('Unphysical negative path probability.')
    return dict(probabilities=np.maximum(p,0),gates=gates,
                assumptions='two single photons; exponential modes; no background, detector jitter or photon-number coherence')


def sequence_model_audit(result, tau_ns=None):
    """Check both spacings against the explicit gated distinguishable-photon model."""
    rows=[]
    for state,item in result['conditions'].items():
        lifetime=tau_ns
        if lifetime is None:
            lifetime=float(np.mean([f['tau_ns'] for fit in item['arrival_fit'].values() for f in fit['fits']]))
        theory=paired_gate_probabilities(item['spacing_ns'],result['settings']['interferometer_delay_ns'],lifetime,
            result['settings']['photon_offsets_ns'],overlap=0.,
            gate_centers_ns=([0.,(item['spacing_ns']+result['settings']['interferometer_delay_ns'])/2,
                              item['spacing_ns']+result['settings']['interferometer_delay_ns']] if state=='matched' else None))['probabilities']
        m=item['window_matrix']
        target=m[1,1] if state=='matched' else m[1,2]+m[2,1]
        control=m[0,-1]+m[-1,0]
        ptarget=theory[1,1] if state=='matched' else theory[1,2]+theory[2,1]
        pcontrol=theory[0,-1]+theory[-1,0]
        ratio=ptarget/pcontrol if pcontrol else np.nan
        # For the 88 ns reference only: intended photons are essentially temporally
        # orthogonal; testing equal normalized path yields flags an invalid control.
        pnull=ptarget/(ptarget+pcontrol)
        pvalue=binomtest(int(target),int(target+control),pnull).pvalue if target+control else np.nan
        rows.append(dict(condition=state,lifetime_ns=lifetime,target_pairs=int(target),control_pairs=int(control),
                         model_no_hom_target_to_control=ratio,observed_target_to_control=target/control if control else np.nan,
                         no_hom_conditional_pvalue=pvalue,
                         interpretation=('suppression test conditional on the model' if state=='matched' else
                             'reference-model consistency check; small p means investigate noise/selection/calibration')))
    return pd.DataFrame(rows)


def plot_paired_paths(result, report, output_dir=None):
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(1,3,figsize=(16,4.8),constrained_layout=True,
                          gridspec_kw={'width_ratios':[1,1.6,1]})
    matrix=result['conditions']['matched']['window_matrix']
    axes[0].imshow(matrix,cmap='Blues',vmin=0)
    for (i,j),v in np.ndenumerate(matrix):
        axes[0].text(j,i,str(v),ha='center',va='center',color='white' if v>matrix.max()*.6 else '#222222')
    axes[0].set(xticks=range(3),yticks=range(3),xticklabels=['Early','Middle','Late'],yticklabels=['Early','Middle','Late'],
                xlabel=f"Channel {result['detector_channels'][1]} window",ylabel=f"Channel {result['detector_channels'][0]} window",
                title='All same-attempt window pairs (56 ns)')
    cats=report['categories'];x=np.arange(len(cats));counts=cats.counts.to_numpy()
    colors=['#BBBBBB','#777777','#0072B2','#BBBBBB','#DDDDDD','#DDDDDD']
    axes[1].bar(x,counts,color=colors,width=.65)
    lo=np.where(counts>0,.5*chi2.ppf(.15865,2*np.maximum(counts,1)),0)
    hi=.5*chi2.ppf(.84135,2*(counts+1))
    axes[1].errorbar(x,counts,yerr=np.array([counts-lo,hi-counts]),fmt='none',ecolor='#444444',capsize=3)
    axes[1].plot(x,cats.distinguishable_model,'kx',markersize=7,label='No-HOM model: fitted to side paths only')
    axes[1].set(xticks=x,xticklabels=cats.path,ylabel='Measured coincidence pairs',title='Path model and background diagnostics',ylim=(0,None))
    axes[1].tick_params(axis='x',rotation=35);axes[1].legend(fontsize=7,frameon=False)
    c=report['contrast']
    if c['value'] is not None:
        ratio=1-c['value'];low=1-c['ci95_high'];high=1-c['ci95_low']
        axes[2].bar([0,1],[ratio,1],color=['#0072B2','#999999'],width=.55)
        axes[2].errorbar(0,ratio,yerr=[[max(ratio-low,0)],[max(high-ratio,0)]],fmt='none',ecolor='#333333',capsize=4)
        axes[2].set(xticks=[0,1],xticklabels=['M-M overlap','E-L control'],ylabel='Coincidence yield relative to E-L',
                    title=f"{c['overlap_pairs']} overlap / {c['control_pairs']} control pairs",ylim=(0,max(1.3,high*1.1)))
        fig.suptitle(f"Raw same-attempt path contrast: {c['value']:.1%} (95% counting interval {c['ci95_low']:.1%} to {c['ci95_high']:.1%})",fontsize=13,fontweight='bold')
    else:
        axes[2].text(.5,.5,'No E-L control pairs yet',ha='center',transform=axes[2].transAxes)
    for ax in axes[1:]:
        ax.grid(axis='y',alpha=.15);ax.spines[['top','right']].set_visible(False)
    fig.supxlabel('Same pulse pair, same recording, equal gated path acceptance assumed. No background subtraction. Not a calibrated intrinsic HOM indistinguishability.',fontsize=9)
    if output_dir is not None:
        out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
        for ext in ['png','pdf']:fig.savefig(out/f'paired_path_audit.{ext}',dpi=180,bbox_inches='tight')
        cats.to_csv(out/'paired_path_counts.csv',index=False)
        report['control_audit'].to_csv(out/'control_selection_audit.csv',index=False)
        (out/'paired_path_contrast.json').write_text(json.dumps(c,indent=2),encoding='utf-8')
        for state,item in result['conditions'].items():
            pd.DataFrame(item['window_matrix']).to_csv(out/f'window_pair_matrix_{state}.csv',index=False)
    plt.close(fig)
    return fig


def plot_block_diagnostics(result, output_dir=None):
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(2,1,figsize=(11,6),constrained_layout=True,sharex=True)
    table=result['acquisitions'].copy()
    for state,g in table.groupby('condition',sort=False):
        x=g['sweep'] if 'sweep' in g else np.arange(len(g))
        color='#0072B2' if state=='matched' else '#D55E00'
        axes[0].plot(x,g.outer_first/g.shots,'o-',markersize=3,color=color,label=f'{state}: first outer window')
        axes[0].plot(x,g.outer_second/g.shots,'s--',markersize=3,color=color,alpha=.6,label=f'{state}: second outer window')
        axes[1].plot(x,g.outer_first/g.outer_second,'o-',markersize=3,color=color,label=state)
    axes[0].set(ylabel='Outer-window clicks / attempt',title='Brightness drift and first/second-pulse imbalance')
    axes[1].set(xlabel='Acquisition sweep (measurement order)',ylabel='First / second outer-window counts')
    for ax in axes:
        ax.legend(fontsize=8,frameon=False);ax.grid(alpha=.15)
    if output_dir is not None:
        out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
        fig.savefig(out/'block_diagnostics.png',dpi=160,bbox_inches='tight')
        table.to_csv(out/'block_diagnostics.csv',index=False)
    plt.close(fig)
    return fig


def window_sensitivity(result, windows):
    """Recount fixed timing fits; never optimize a window for maximum suppression."""
    matrices={tuple(w):np.zeros((3,3),dtype=np.int64) for w in windows}
    item=result['conditions']['matched'];ca=item['centers_ns']['a'];cb=item['centers_ns']['b']
    for file in (result['source_files'] if 'source_files' in result else raw_hom_archives(result['data_dir'])):
        with np.load(file,allow_pickle=False) as z:
            meta=json.loads(str(z['metadata_json']))
            if meta.get('status')!='complete' or meta.get('acquisition_mode','signal')!='signal':continue
            if abs(float(meta['pulse_spacing_ns'])-result['settings']['interferometer_delay_ns'])>result['settings'].get('reference_tolerance_ns',.5):continue
            ia,ib=z['a_shot'],z['b_shot']
            ta=z['a_delay_ps']/1000-result['settings']['detector_offsets_ns'][0]
            tb=z['b_delay_ps']/1000-result['settings']['detector_offsets_ns'][1]
            for window in matrices:
                matrices[window]+=window_pair_matrix(ia,ta,ca,ib,tb,cb,window)[0]
    rows=[]
    for window,m in matrices.items():
        c=poisson_pair_contrast(m[1,1],m[0,2]+m[2,0])
        rows.append(dict(start_ns=window[0],stop_ns=window[1],**c))
    return pd.DataFrame(rows)


def plot_window_sensitivity(table,output_dir=None):
    import matplotlib.pyplot as plt
    fig,ax=plt.subplots(figsize=(9,4),constrained_layout=True)
    x=np.arange(len(table));values=table.value.to_numpy(dtype=float)
    lo=table.ci95_low.to_numpy(dtype=float);hi=table.ci95_high.to_numpy(dtype=float)
    ax.errorbar(x,values,yerr=[np.maximum(values-lo,0),np.maximum(hi-values,0)],fmt='o',color='#0072B2',capsize=4)
    for i,row in table.iterrows():ax.annotate(f"{row.overlap_pairs}/{row.control_pairs} pairs",(i,values[i]),xytext=(5,8),textcoords='offset points',fontsize=8)
    ax.set(xticks=x,xticklabels=[f'+{r.start_ns:g} to +{r.stop_ns:g} ns' for _,r in table.iterrows()],
           ylabel='Raw M-M / E-L suppression contrast',title='Fixed-window sensitivity (95% counting intervals)')
    ax.grid(axis='y',alpha=.15)
    if output_dir is not None:
        out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
        table.to_csv(out/'window_sensitivity.csv',index=False)
        fig.savefig(out/'window_sensitivity.png',dpi=160,bbox_inches='tight')
    plt.close(fig)
    return fig


def crc_age_report(result,max_age=100):
    """Infer CRC boundaries from real trigger gaps; exclude an unknown first burst.

    This is a timing-gap diagnostic, not a measurement of CRC pass/fail counts.
    """
    rows=[]
    totals={state:dict(attempts=np.zeros(max_age,dtype=np.int64),early=np.zeros(max_age,dtype=np.int64),
                       late=np.zeros(max_age,dtype=np.int64)) for state in result['conditions']}
    offsets=result['settings']['photon_offsets_ns']
    for file in (result['source_files'] if 'source_files' in result else raw_hom_archives(result['data_dir'])):
        with np.load(file,allow_pickle=False) as z:
            meta=json.loads(str(z['metadata_json']))
            if meta.get('status')!='complete' or meta.get('acquisition_mode','signal')!='signal':continue
            state='matched' if abs(meta['pulse_spacing_ns']-result['settings']['interferometer_delay_ns'])<=result['settings'].get('reference_tolerance_ns',.5) else 'reference'
            refs=z['reference_ps'];delta=np.diff(refs)
            if not len(delta):continue
            period=np.median(delta[:min(len(delta),20000)])
            starts=np.flatnonzero(delta>1.5*period)+1
            if not len(starts):continue
            lengths=np.diff(np.r_[starts,len(refs)])
            # Every burst contributes one denominator trial to each age it reaches.
            hist=np.bincount(np.minimum(lengths,max_age),minlength=max_age+1)
            totals[state]['attempts']+=np.cumsum(hist[::-1])[::-1][1:]
            for k,label in enumerate(['a','b']):
                ids=z[label+'_shot'];times=z[label+'_delay_ps']/1000-result['settings']['detector_offsets_ns'][k]
                burst=np.searchsorted(starts,ids,side='right')-1
                ages=ids-starts[np.clip(burst,0,len(starts)-1)]
                valid=(burst>=0)&(ages<max_age)&(ages>=0)
                centers=result['conditions'][state]['centers_ns'][label]
                for key,center in [('early',centers[0]),('late',centers[-1])]:
                    keep=valid&(times>=center+offsets[0])&(times<center+offsets[1])
                    totals[state][key]+=np.bincount(ages[keep],minlength=max_age)
    for state,values in totals.items():
        for age,n in enumerate(values['attempts']):
            if n:rows.append(dict(condition=state,attempt_age=age,attempts=int(n),
                early_photons=int(values['early'][age]),late_photons=int(values['late'][age]),
                early_per_attempt=values['early'][age]/n,late_per_attempt=values['late'][age]/n))
    return pd.DataFrame(rows)


def plot_crc_age(table,output_dir=None):
    import matplotlib.pyplot as plt
    fig,ax=plt.subplots(figsize=(10,4),constrained_layout=True)
    if table.empty:
        ax.text(.5,.5,'No identifiable CRC-sized gaps in these records.',ha='center',transform=ax.transAxes)
    else:
        for state,g in table.groupby('condition'):
            color='#0072B2' if state=='matched' else '#D55E00'
            for pulse,style in [('early','o-'),('late','s--')]:
                ax.errorbar(g.attempt_age,g[pulse+'_per_attempt'],yerr=np.sqrt(g[pulse+'_photons'])/g.attempts,
                            fmt=style,color=color,markersize=2,linewidth=.8,alpha=.7,label=f'{state}: {pulse}')
        ax.legend(fontsize=8,frameon=False)
    ax.set(xlabel='Attempt number since a long timing gap (CRC boundary inferred)',ylabel='Outer-window clicks / attempt',
           title='Preparation-age dependence: does brightness change after CRC?')
    ax.grid(alpha=.15)
    if output_dir is not None:
        out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
        table.to_csv(out/'crc_age_diagnostics.csv',index=False)
        fig.savefig(out/'crc_age_diagnostics.png',dpi=160,bbox_inches='tight')
    plt.close(fig)
    return fig

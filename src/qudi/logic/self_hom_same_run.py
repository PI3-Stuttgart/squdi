"""Matched-spacing self-HOM: same-attempt MM signal and EL reference only."""
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.stats import chi2
from self_hom_analysis import poisson_pair_contrast, gaussian_core
from scipy.stats import exponnorm


def collect_same_attempt_pairs(result,cache_dir=None):
    """Exactly the two routing alternatives, with no cross-attempt reference."""
    if set(result['conditions'])!={'matched'}:
        raise ValueError('Only the matched-spacing acquisition is allowed.')
    centers={k:np.unique(v) for k,v in result['conditions']['matched']['centers_ns'].items()}
    if any(len(v)!=3 for v in centers.values()):raise ValueError('Three E/M/L timing origins required.')
    files=[Path(p) for p in result['source_files']]
    signature=dict(version=1,settings=result['settings'],centers={k:list(v) for k,v in centers.items()},
        files=[(str(p),p.stat().st_size,p.stat().st_mtime_ns) for p in files])
    cache=None
    if cache_dir is not None:
        cache=Path(cache_dir)/('same_attempt_only_'+hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()[:20]+'.npz')
        cache.parent.mkdir(parents=True,exist_ok=True)
        if cache.exists():
            with np.load(cache,allow_pickle=False) as z:return {k:z[k].copy() for k in z.files}
    lags={key:[] for key in ('MM','EL','EL_forward','EL_reverse')};lo,hi=result['settings']['photon_offsets_ns']
    for file in files:
        with np.load(file,allow_pickle=False) as z:
            meta=json.loads(str(z['metadata_json']))
            if abs(float(meta['pulse_spacing_ns'])-result['settings']['interferometer_delay_ns'])>result['settings']['reference_tolerance_ns']:
                raise ValueError('Unmatched recording in source_files.')
            streams={}
            for label,offset in zip(('a','b'),result['settings']['detector_offsets_ns']):
                phase=z[f'{label}_delay_ps'].astype(float)/1000-offset;ids=z[f'{label}_shot']
                for i,center in enumerate(centers[label]):
                    residual=phase-center;keep=(residual>=lo)&(residual<hi)
                    shots=ids[keep];q=residual[keep];order=np.argsort(shots,kind='stable')
                    shots=shots[order];q=q[order]
                    unique,start,count=np.unique(shots,return_index=True,return_counts=True)
                    streams[label,i]=(unique,start,count,q)
        for key,ai,bi,orientation in [('MM',1,1,None),('EL',0,2,'EL_forward'),('EL',2,0,'EL_reverse')]:
            ua,sa,na,qa=streams['a',ai];ub,sb,nb,qb=streams['b',bi]
            _,ia,ib=np.intersect1d(ua,ub,assume_unique=True,return_indices=True)
            for i,j in zip(ia,ib):
                differences=(qb[sb[j]:sb[j]+nb[j],None]-qa[None,sa[i]:sa[i]+na[i]]).ravel().tolist()
                lags[key].extend(differences)
                if orientation is not None:lags[orientation].extend(differences)
    output={f'lags_{key}_ns':np.asarray(v,float) for key,v in lags.items()}
    if cache is not None:
        temporary=cache.with_suffix('.tmp')
        with temporary.open('wb') as f:np.savez_compressed(f,**output)
        temporary.replace(cache)
    return output


def collect_pairs(result, max_delay_ns=6000., bin_ns=4., cache_dir=None, max_pulse_offset=20,
                  workers=1, compute_wide=True, _single=False):
    """Exact residual lags and wide histograms, retaining both EL orientations.

    Remove each click's fitted E/M/L origin, preserve attempt timestamps.
    Only complete matched recordings from result.source_files are opened.
    """
    if set(result['conditions'])!={'matched'}:
        raise ValueError('Use analyse_run(..., matched_only=True).')
    files=[Path(p) for p in result['source_files']]
    if len(files)>1 and not _single:
        # Independent immutable blocks: bound parallelism to avoid saturating disk/RAM.
        from concurrent.futures import ThreadPoolExecutor
        def process(file):
            return collect_pairs({**result,'source_files':[file]},max_delay_ns,bin_ns,
                cache_dir,max_pulse_offset,workers=1,compute_wide=compute_wide,_single=True)
        with ThreadPoolExecutor(max_workers=max(1,int(workers))) as pool:
            parts=list(pool.map(process,files))
        output={}
        for key in parts[0]:
            values=[p[key] for p in parts]
            if key in ('edges_ns','pulse_orders'):output[key]=values[0]
            elif key.startswith('counts_') or key=='pulse_opportunities':output[key]=np.sum(values,axis=0)
            elif key=='period_ns':continue
            else:output[key]=np.concatenate(values)
        output['period_ns']=np.array(np.median(output['period_samples_ns']))
        return output
    centers={k:np.unique(v) for k,v in result['conditions']['matched']['centers_ns'].items()}
    pair_settings={k:result['settings'][k] for k in ('interferometer_delay_ns','reference_tolerance_ns','detector_offsets_ns','photon_offsets_ns')}
    signature=dict(version=4,compute_wide=compute_wide,max_pulse_offset=max_pulse_offset,settings=pair_settings,centers={k:list(v) for k,v in centers.items()},
        max_delay_ns=max_delay_ns,bin_ns=bin_ns,
        files=[(str(p),p.stat().st_size,p.stat().st_mtime_ns) for p in files])
    cache=None
    if cache_dir is not None:
        cache=Path(cache_dir)/('same_run_'+hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()[:20]+'.npz')
        cache.parent.mkdir(parents=True,exist_ok=True)
        if cache.exists():
            with np.load(cache,allow_pickle=False) as z:
                return {k:z[k].copy() for k in z.files}
    edges=np.arange(-max_delay_ns,max_delay_ns+bin_ns*.5,bin_ns)
    hist={k:np.zeros(len(edges)-1,dtype=np.int64) for k in ('MM','EL')}
    same={k:[] for k in ('MM','EL','EL_forward','EL_reverse')}
    period_samples=[]
    pulse_orders=np.arange(-max_pulse_offset,max_pulse_offset+1)
    pulse_opportunities=np.zeros(len(pulse_orders),dtype=np.int64)
    pulse_pairs={key:[] for key in ('MM','EL')}
    pulse_lags={key:[] for key in ('MM','EL')}
    lo,hi=result['settings']['photon_offsets_ns']
    for file in files:
        with np.load(file,allow_pickle=False) as z:
            meta=json.loads(str(z['metadata_json']))
            if abs(float(meta['pulse_spacing_ns'])-result['settings']['interferometer_delay_ns'])>result['settings']['reference_tolerance_ns']:
                raise ValueError('Unmatched recording in source_files.')
            # Reference markers dominate file size. Cache their small summary
            # independently of cuts/fits; pulse-index plots need no full array.
            ref_cache=None if cache_dir is None else Path(cache_dir)/('reference_summary_'+hashlib.sha256(
                f'{file.resolve()}:{file.stat().st_size}:{file.stat().st_mtime_ns}'.encode()).hexdigest()[:24]+'.npz')
            if not compute_wide and ref_cache is not None and ref_cache.exists():
                with np.load(ref_cache,allow_pickle=False) as saved:
                    total=int(saved['total']);sample=saved['sample']
                refs=None
            else:
                refs=z['reference_ps'];total=len(refs);sample=refs[:20000]
                if ref_cache is not None:
                    import tempfile,os
                    with tempfile.NamedTemporaryFile(dir=ref_cache.parent,suffix='.tmp',delete=False) as stream:
                        temporary=Path(stream.name);np.savez(stream,total=total,sample=sample)
                    os.replace(temporary,ref_cache)
            block_size=int(meta['crc_every_attempts'])
            if block_size<1:raise ValueError('Positive CRC block size required.')
            full,remainder=divmod(total,block_size)
            pulse_opportunities+=full*np.maximum(block_size-np.abs(pulse_orders),0)+np.maximum(remainder-np.abs(pulse_orders),0)
            period_samples.extend((np.diff(sample).astype(float)/1000).tolist())
            streams={}
            for label,offset in zip(('a','b'),result['settings']['detector_offsets_ns']):
                phases=z[f'{label}_delay_ps'].astype(float)/1000-offset
                ids=z[f'{label}_shot']
                for i in range(3):
                    residual=phases-centers[label][i]
                    keep=(residual>=lo)&(residual<hi)
                    shots=ids[keep];q=residual[keep]
                    times=(refs[shots]-refs[0]).astype(float)/1000+q if compute_wide else shots
                    order=np.argsort(times,kind='stable')
                    streams[label,i]=(times[order],shots[order],q[order])
        for category,ai,bi,orientation in [('MM',1,1,None),('EL',0,2,'EL_forward'),('EL',2,0,'EL_reverse')]:
            a,ida,qa=streams['a',ai];b,idb,qb=streams['b',bi]
            # Delft-style pulse-index histogram: compare only attempts in the same CRC block.
            pulse_left=np.searchsorted(idb,ida-max_pulse_offset)
            pulse_right=np.searchsorted(idb,ida+max_pulse_offset,side='right')
            for i in np.flatnonzero(pulse_right>pulse_left):
                candidates=np.arange(pulse_left[i],pulse_right[i])
                candidates=candidates[idb[candidates]//block_size==ida[i]//block_size]
                pulse_pairs[category].extend((idb[candidates]-ida[i]).tolist())
                pulse_lags[category].extend((qb[candidates]-qa[i]).tolist())
                if not compute_wide:
                    exact=qb[candidates[idb[candidates]==ida[i]]]-qa[i]
                    same[category].extend(exact.tolist())
                    if orientation is not None:same[orientation].extend(exact.tolist())
            if not compute_wide:continue
            left=np.searchsorted(b,a-max_delay_ns);right=np.searchsorted(b,a+max_delay_ns,side='right')
            for i in np.flatnonzero(right>left):
                selection=slice(left[i],right[i]);lag=b[selection]-a[i]
                hist[category]+=np.histogram(lag,edges)[0]
                equal=idb[selection]==ida[i]
                exact=qb[selection][equal]-qa[i]
                same[category].extend(exact.tolist())
                if orientation is not None:same[orientation].extend(exact.tolist())
    output=dict(edges_ns=edges,period_ns=np.array(np.median(period_samples)),period_samples_ns=np.asarray(period_samples),
        pulse_orders=pulse_orders,pulse_opportunities=pulse_opportunities,
        **{f'pulse_offsets_{k}':np.asarray(v,dtype=np.int64) for k,v in pulse_pairs.items()},
        **{f'pulse_lags_{k}_ns':np.asarray(v,float) for k,v in pulse_lags.items()},
        **{f'counts_{k}':v for k,v in hist.items()},
        **{f'lags_{k}_ns':np.asarray(v,float) for k,v in same.items()})
    if cache is not None:
        temporary=cache.with_suffix('.tmp')
        with temporary.open('wb') as f:np.savez_compressed(f,**output)
        temporary.replace(cache)
    return output


def estimate(pairs, halfwidth_ns=None, acceptance_ratio=1.):
    if halfwidth_ns is not None and (not np.isfinite(halfwidth_ns) or halfwidth_ns<=0):
        raise ValueError('Maximum aligned detection-time difference must be positive and finite, or None')
    def count(key):
        v=pairs[f'lags_{key}_ns']
        return int(len(v) if halfwidth_ns is None else np.count_nonzero(np.abs(v)<=halfwidth_ns))
    report=poisson_pair_contrast(count('MM'),count('EL'),acceptance_ratio)
    report.update(definition='V_raw = 1 - C_MM / (kappa * C_EL)',
        halfwidth_ns=halfwidth_ns,early_a_late_b=count('EL_forward'),late_a_early_b=count('EL_reverse'),
        normalization='Same matched attempts; common exposure cancels. No independent side-peak rescaling.',
        assumptions='Equal relative gated path acceptance assumed for kappa=1. Static arm-loss product cancels.',
        uncertainty_note='95% conditional Poisson counting interval; excludes acceptance, background, multiphoton and coherence systematics.')
    return report


def iter_sweep_hom(result,sweeps_per_group=100,halfwidth_ns=None,acceptance_ratio=1.,cache_dir=None,workers=2):
    """Nonoverlapping sweep-number ranges; reuse cached per-recording pair lags.

    Keep the full-run fitted timing origins and gates fixed across groups so
    drift is visible rather than absorbed by independent timing fits.
    """
    if int(sweeps_per_group)!=sweeps_per_group or sweeps_per_group<1:
        raise ValueError('Sweeps per group must be a positive integer')
    files=result['source_files'];metadata=result['source_metadata']
    if len(files)!=len(metadata):raise ValueError('Source files and metadata must match')
    groups={}
    for file,meta in zip(files,metadata):
        rows=meta.get('scan_rows',[])
        values={row['sweeps'] for row in rows if 'sweeps' in row}
        if len(values)!=1:raise ValueError(f'Expected one sweep number per recording: {file}')
        value=float(next(iter(values)))
        if not np.isfinite(value) or value<0 or int(value)!=value:
            raise ValueError(f'Invalid sweep number: {value}')
        sweep=int(value);start=sweep//int(sweeps_per_group)*int(sweeps_per_group)
        groups.setdefault(start,[]).append((file,meta,sweep))
    for start,records in sorted(groups.items()):
        subset={**result,'source_files':[r[0] for r in records],
                'source_metadata':[r[1] for r in records]}
        pairs=collect_pairs(subset,cache_dir=cache_dir,workers=workers,compute_wide=False)
        report=estimate(pairs,halfwidth_ns,acceptance_ratio)
        yield dict(start=start,stop=start+int(sweeps_per_group)-1,
            present_sweeps=len({r[2] for r in records}),recordings=len(records),
            pairs=pairs,report=report)


def visibility_label(report):
    if report['value'] is None:return 'Raw HOM contrast: insufficient E-L coincidences'
    v=100*report['value'];up=100*(report['ci95_high']-report['value']);down=100*(report['value']-report['ci95_low'])
    cut=report.get('halfwidth_ns')
    suffix='' if cut is None else f'\nSelected aligned detection-time difference: |delta t| <= {cut:g} ns'
    return rf'Raw HOM contrast: $V = {v:.1f}^{{+{up:.1f}}}_{{-{down:.1f}}}\%$ (95% counting uncertainty)'+suffix


def selected_window_matrix(result,halfwidth_ns=None):
    """All E/M/L categories with the same per-path residual-time cut as MM/EL."""
    if halfwidth_ns is None:return result['conditions']['matched']['window_matrix'].copy()
    if not np.isfinite(halfwidth_ns) or halfwidth_ns<=0:raise ValueError('Positive finite time cut required')
    centers={k:np.unique(v) for k,v in result['conditions']['matched']['centers_ns'].items()}
    lo,hi=result['settings']['photon_offsets_ns'];matrix=np.zeros((3,3),dtype=np.int64)
    for file in result['source_files']:
        streams={}
        with np.load(file,allow_pickle=False) as z:
            for label,offset in zip(('a','b'),result['settings']['detector_offsets_ns']):
                times=z[label+'_delay_ps'].astype(float)/1000-offset;ids=z[label+'_shot']
                for i,center in enumerate(centers[label]):
                    q=times-center;keep=(q>=lo)&(q<hi);shots=ids[keep];q=q[keep]
                    order=np.argsort(shots,kind='stable');shots=shots[order];q=q[order]
                    unique,start,count=np.unique(shots,return_index=True,return_counts=True)
                    streams[label,i]=(unique,start,count,q)
        for ai in range(3):
            for bi in range(3):
                ua,sa,na,qa=streams['a',ai];ub,sb,nb,qb=streams['b',bi]
                _,ia,ib=np.intersect1d(ua,ub,assume_unique=True,return_indices=True)
                for i,j in zip(ia,ib):
                    lag=qb[sb[j]:sb[j]+nb[j],None]-qa[None,sa[i]:sa[i]+na[i]]
                    matrix[ai,bi]+=np.count_nonzero(np.abs(lag)<=halfwidth_ns)
    return matrix


def save_fig(fig,out,stem):
    import matplotlib.pyplot as plt
    if out is not None:
        out=Path(out);out.mkdir(parents=True,exist_ok=True)
        for ext in ('png','pdf'):fig.savefig(out/f'{stem}.{ext}',dpi=170,bbox_inches='tight')
    plt.close(fig)
    return fig


def plot_arrivals(result,output_dir=None):
    import matplotlib.pyplot as plt
    item=result['conditions']['matched'];fig,axes=plt.subplots(1,2,figsize=(12,4),constrained_layout=True)
    lo,hi=result['settings']['photon_offsets_ns'];origin=item['centers_ns']['a'][0]
    for ax,label,ch in zip(axes,('a','b'),result['detector_channels']):
        fit=item['arrival_fit'][label];base=item['centers_ns'][label][0];scale=item['trials']/1e6
        ax.stairs(fit['counts']/scale,np.r_[fit['x_ns']-(fit['x_ns'][1]-fit['x_ns'][0])/2,
            fit['x_ns'][-1]+(fit['x_ns'][1]-fit['x_ns'][0])/2]-base,color='#444444',linewidth=1)
        for i,(center,name,color) in enumerate(zip(np.unique(item['centers_ns'][label]),['Early','Middle','Late'],['#D55E00','#0072B2','#D55E00'])):
            ax.axvspan(center-base+lo,center-base+hi,color=color,alpha=.14)
            ax.axvline(center-base,color=color,ls=':',lw=1)
            ax.text(center-base,.95,name,transform=ax.get_xaxis_transform(),color=color,va='top',fontsize=9)
        for f in fit['fits']:
            x=np.linspace(f['center_ns']-4*f['sigma_ns'],f['center_ns']+hi,400)
            y=gaussian_core(x,f['amplitude'],f['center_ns'],f['sigma_ns'],f['background'])
            y+=f.get('tail_amplitude',0)*exponnorm.pdf(x-f['center_ns'],f.get('tau_ns',6)/f['sigma_ns'],loc=0,scale=f['sigma_ns'])
            ax.plot(x-base,y/scale,lw=1.4,color='#009E73')
        ax.set(xlim=(-7,item['centers_ns'][label][-1]-base+hi+5),yscale='log',
               ylim=(.5/scale,None),xlabel='Arrival time relative to first laser centre (ns)',
               ylabel='Clicks / million attempts / bin',title=f'TimeTagger channel {ch}')
        ax.grid(alpha=.12);ax.spines[['top','right']].set_visible(False)
    fig.suptitle(f'56 ns data only | {item["trials"]:,} attempts | fluorescence gates +{lo:g} to +{hi:g} ns',fontsize=12)
    return save_fig(fig,output_dir,'same_run_arrivals')


def plot_central(pairs,report,bin_ns=4.,output_dir=None):
    import matplotlib.pyplot as plt
    width=max(np.max(np.abs(pairs['lags_'+k+'_ns']),initial=0) for k in ('MM','EL'))
    cut=report.get('halfwidth_ns')
    extent=max(bin_ns,np.ceil(width/bin_ns)*bin_ns) if cut is None else float(cut)
    bins=max(1,int(np.ceil(2*extent/bin_ns))) if cut is None else max(10,int(np.ceil(2*extent/bin_ns)))
    edges=np.linspace(-extent,extent,bins+1);actual_bin_ns=float(edges[1]-edges[0])
    fig,ax=plt.subplots(figsize=(10,4.5),constrained_layout=True)
    for key,color,name in [('EL','#D55E00','Early-late: distinguishable reference'),('MM','#0072B2','Middle-middle: interference')]:
        v=pairs[f'lags_{key}_ns']
        if cut is not None:v=v[np.abs(v)<=cut]
        h=np.histogram(v,edges)[0]
        centers=(edges[:-1]+edges[1:])/2
        ax.bar(centers,h,width=np.diff(edges),color=color,edgecolor=color,
               alpha=.35 if key=='MM' else .55,lw=1.3,
               label=f'{name} ({len(v)} accepted pairs)',zorder=3 if key=='MM' else 2)
        lower=np.where(h>0,.5*chi2.ppf(.15865,2*np.maximum(h,1)),0);upper=.5*chi2.ppf(.84135,2*(h+1))
        ax.errorbar(centers,h,yerr=[h-lower,upper-h],fmt='o' if key=='MM' else 's',
                    color=color,markerfacecolor='white',ms=3,capsize=2,zorder=5 if key=='MM' else 4)
    if report['halfwidth_ns'] is not None:ax.axvspan(-report['halfwidth_ns'],report['halfwidth_ns'],color='#009E73',alpha=.07,label='Accepted residual-time range')
    ax.axvline(0,color='#888888',ls=':',lw=1)
    ax.set(xlabel='Residual click-time difference after fitted path alignment (ns)',ylabel=f'Same-attempt coincidences / {actual_bin_ns:g} ns',title=visibility_label(report),xlim=(-extent,extent))
    ax.legend(frameon=False,fontsize=9);ax.grid(axis='y',alpha=.12);ax.spines[['top','right']].set_visible(False)
    fig.supxlabel('Same acquisition and exposure. Both E-L detector assignments included. No background subtraction.',fontsize=9)
    return save_fig(fig,output_dir,'same_run_aligned_coincidences')


def plot_train(pairs,report,output_dir=None,group_halfwidth_ns=80.,bar=True):
    import matplotlib.pyplot as plt
    edges=pairs['edges_ns'];lag=(edges[:-1]+edges[1:])/2;period=float(pairs['period_ns'])
    n=int((min(-edges[0],edges[-1])-group_halfwidth_ns)//period);orders=np.arange(-n,n+1)
    areas={key:np.array([pairs['counts_'+key][np.abs(lag-k*period)<=group_halfwidth_ns].sum() for k in orders]) for key in ('MM','EL')}
    # Same-attempt groups use exact shot association and exactly the reported cut.
    areas['MM'][orders==0]=report['overlap_pairs'];areas['EL'][orders==0]=report['control_pairs']
    if report['halfwidth_ns'] is not None:
        for key in areas:
            for i,k in enumerate(orders):
                if k:areas[key][i]=pairs['counts_'+key][np.abs(lag-k*period)<=report['halfwidth_ns']].sum()
    # ONE common scale: unlike separate per-colour normalization, retains C_MM/C_EL.
    scale=float(areas['EL'][orders!=0].mean());scale=scale if scale>0 else 1.
    rows=[];fig,ax=plt.subplots(figsize=(12,5.6),constrained_layout=True)
    for key,color,name in [('EL','#D55E00','Early-late: distinguishable reference'),('MM','#0072B2','Middle-middle: interference')]:
        h=areas[key];y=h/scale
        low=np.where(h>0,.5*chi2.ppf(.15865,2*np.maximum(h,1)),0);high=.5*chi2.ppf(.84135,2*(h+1))
        if bar:ax.bar(orders,y,width=.7,color=color,edgecolor=color,alpha=.35 if key=='MM' else .55,linewidth=1.4,label=name,zorder=3 if key=='MM' else 2)
        ax.errorbar(orders,y,yerr=[(h-low)/scale,(high-h)/scale],fmt=('o' if key=='MM' else 's')+('' if bar else '-'),
            color=color,markerfacecolor='white',ms=4,capsize=3,lw=1.1,label=None if bar else name,zorder=5 if key=='MM' else 4)
        count=int(h[orders==0][0]);ax.annotate(f'{count} pairs',xy=(0,count/scale),xytext=(-60 if key=='MM' else 12,12),textcoords='offset points',color=color,fontsize=10)
        for k,c in zip(orders,h):rows.append(dict(category=key,attempt_offset=int(k),raw_pairs=int(c),common_reference_scale=scale,plotted_area=c/scale))
    ax.axvspan(-.45,.45,color='#E69F00',alpha=.07)
    ax.axhline(report['control_pairs']/scale,color='#D55E00',ls='--',lw=1,alpha=.65)
    ax.set(xlabel='Attempt offset (0 = same attempt)',ylabel='Coincidence area / common E-L side-peak mean',xticks=orders,xlim=(-n-.6,n+.6),ylim=(0,None))
    ax.legend(loc='lower left',bbox_to_anchor=(0,1.01),ncol=2,frameon=False,fontsize=9)
    ax.grid(axis='y',alpha=.13);ax.set_axisbelow(True);ax.spines[['top','right']].set_visible(False)
    fig.suptitle(visibility_label(report),fontsize=13,fontweight='bold')
    fig.supxlabel('V = 1 - C(M-M) / [kappa C(E-L)] at offset 0. Same 56 ns acquisition; kappa = '+str(report['gate_pair_ratio'])+'.\nBoth colours share ONE scale; side peaks are context, not the visibility reference. Dashed line: measured E-L central level.',fontsize=9)
    table=pd.DataFrame(rows)
    if output_dir is not None:table.to_csv(Path(output_dir)/'same_run_peak_train.csv',index=False)
    return save_fig(fig,output_dir,'same_run_peak_train_bars' if bar else 'same_run_peak_train_lines'),table


def plot_cut_scan(pairs,acceptance_ratio=1.,output_dir=None,max_halfwidth_ns=23.5,selected_halfwidth_ns=None):
    import matplotlib.pyplot as plt
    full=estimate(pairs,None,acceptance_ratio);rows=[]
    selected=[] if selected_halfwidth_ns is None else [selected_halfwidth_ns]
    for width in np.unique(np.r_[np.arange(1.,max_halfwidth_ns,1.),max_halfwidth_ns,selected]):
        r=estimate(pairs,float(width),acceptance_ratio)
        rows.append(dict(halfwidth_ns=width,visibility=r['value'],ci95_low=r['ci95_low'],ci95_high=r['ci95_high'],
            mm_pairs=r['overlap_pairs'],el_pairs=r['control_pairs'],reference_retained=r['control_pairs']/full['control_pairs'] if full['control_pairs'] else np.nan))
    t=pd.DataFrame(rows);fig,axes=plt.subplots(2,1,figsize=(10,6),sharex=True,constrained_layout=True,gridspec_kw={'height_ratios':[2,1]})
    contrast = 100 * t['visibility'].to_numpy(dtype=float)
    lower = 100 * t['ci95_low'].to_numpy(dtype=float)
    upper = 100 * t['ci95_high'].to_numpy(dtype=float)
    axes[0].plot(t['halfwidth_ns'], contrast, 'o-', color='#0072B2', ms=4)
    axes[0].fill_between(t['halfwidth_ns'], lower, upper, color='#0072B2',
                         alpha=.15, label='95% counting interval')
    axes[0].set(ylabel='Raw HOM contrast (%)',title='Identical residual-time cut for M-M and E-L pairs')
    axes[0].legend(frameon=False);axes[1].plot(t.halfwidth_ns,100*t.reference_retained,color='#D55E00',label='E-L reference retained')
    axes[1].set(xlabel='Maximum aligned detection-time difference |delta t| (ns)',ylabel='Retained pairs (%)',ylim=(0,105))
    if selected_halfwidth_ns is not None:
        for ax in axes:ax.axvline(selected_halfwidth_ns,color='#555555',ls='--',lw=1)
        axes[0].text(.02,.04,f'Selected display cut: {selected_halfwidth_ns:g} ns',transform=axes[0].transAxes,fontsize=9)
    for ax in axes:ax.grid(alpha=.15);ax.spines[['top','right']].set_visible(False)
    fig.supxlabel('Cuts are nested, not independent measurements. No best-cut selection or background correction.',fontsize=9)
    if output_dir is not None:t.to_csv(Path(output_dir)/'same_run_time_cut_scan.csv',index=False)
    return save_fig(fig,output_dir,'same_run_time_cut_scan'),t


def pulse_index_table(pairs,halfwidth_ns=None,*,outer_window_side_peaks=False):
    """Count coincidences by exact pulse-number difference with their exposure."""
    reference = ('outer', ('EL', 'EE', 'LL')) if outer_window_side_peaks else ('EL', ('EL',))
    rows=[]
    for category, keys in (('MM', ('MM',)), reference):
        accepted_offsets = []
        for key in keys:
            offsets = pairs[f'pulse_offsets_{key}']
            if halfwidth_ns is not None:
                offsets = offsets[np.abs(pairs[f'pulse_lags_{key}_ns']) <= halfwidth_ns]
            accepted_offsets.append(offsets)
        for order,opportunities in zip(pairs['pulse_orders'],pairs['pulse_opportunities']):
            count = sum(int(np.count_nonzero(offsets == order)) for offsets in accepted_offsets)
            rows.append(dict(category=category,pulse_offset=int(order),raw_pairs=count,
                available_attempt_pairs=int(opportunities),
                pairs_per_opportunity=count/opportunities if opportunities else np.nan))
    return pd.DataFrame(rows)


def plot_pulse_indices(pairs,report,output_dir=None,exposure_correct=False):
    """Raw occurrence plot like Delft Fig.3b; selections differ physically.

    Optional exposure correction divides by exact available pulse pairs, not
    by observed side coincidences. The two categories share identical exposure.
    """
    import matplotlib.pyplot as plt
    table=pulse_index_table(pairs,report['halfwidth_ns'])
    fig,ax=plt.subplots(figsize=(12,5.5),constrained_layout=True)
    for key,color,name in [('EL','#D55E00','E-L internal distinguishable reference'),('MM','#0072B2','M-M overlap selection')]:
        t=table[table.category==key];h=t.raw_pairs.to_numpy();x=t.pulse_offset.to_numpy()
        scale=(1e8/np.maximum(t.available_attempt_pairs.to_numpy(),1)) if exposure_correct else np.ones(len(h))
        y=h*scale
        ax.bar(x,y,width=.82,color=color,alpha=.35 if key=='MM' else .55,edgecolor=color,lw=1.1,
               label=name,zorder=3 if key=='MM' else 2)
        low=np.where(h>0,.5*chi2.ppf(.15865,2*np.maximum(h,1)),0);high=.5*chi2.ppf(.84135,2*(h+1))
        ax.errorbar(x,y,yerr=[(h-low)*scale,(high-h)*scale],fmt='none',color=color,capsize=2,lw=.8,
                    zorder=5 if key=='MM' else 4)
        zero=t[t.pulse_offset==0].iloc[0]
        expected=report['overlap_pairs'] if key=='MM' else report['control_pairs']
        if zero.raw_pairs!=expected:raise ValueError('Pulse-index central count disagrees with exact same-attempt count.')
        ax.annotate(f'{expected} pairs',xy=(0,y[x==0][0]),xytext=(-65 if key=='MM' else 12,12),
                    textcoords='offset points',color=color,fontsize=9)
    ax.axvspan(-.5,.5,color='#E69F00',alpha=.06)
    ax.set(xlabel='Excitation-pair number difference within the same CRC block',
           ylabel='Coincidences / 100 million available attempt pairs' if exposure_correct else 'Coincidence occurrences',
           xlim=(pairs['pulse_orders'][0]-.8,pairs['pulse_orders'][-1]+.8),ylim=(0,None))
    ax.legend(loc='lower left',bbox_to_anchor=(0,1.01),ncol=2,frameon=False,fontsize=9)
    ax.grid(axis='y',alpha=.13);ax.set_axisbelow(True);ax.spines[['top','right']].set_visible(False)
    fig.suptitle(visibility_label(report),fontsize=12,fontweight='bold')
    fig.supxlabel('Exact pulse IDs, same CRC block, identical residual-time cuts. '+
        ('Divided by measured pair opportunities; no side-peak fitting.' if exposure_correct else
         'Raw counts: fewer available pairs at larger offsets, as in Delft Fig. 3(b).')+
        '\nE-L and M-M are different path selections, not independent interference-off/on acquisitions. No forced side-peak matching.',fontsize=8)
    if output_dir is not None:table.to_csv(Path(output_dir)/'same_run_pulse_index_counts.csv',index=False)
    return save_fig(fig,output_dir,'pulse_indices_per_opportunity' if exposure_correct else 'pulse_indices_raw'),table


def plot_paper_panel(pairs,report,output_dir=None):
    """Delft Fig.3b visual/counting convention, with actual MM/EL selections."""
    import matplotlib.pyplot as plt
    table=pulse_index_table(pairs,report['halfwidth_ns'])
    fig,ax=plt.subplots(figsize=(10,3.8),constrained_layout=True)
    for key,color,name,shift in [('EL','#AC7AC5','Distinguishable (E-L)',-.21),
                                ('MM','#49A88E','Indistinguishable setting (M-M)',.21)]:
        t=table[table.category==key];x=t.pulse_offset.to_numpy();y=t.raw_pairs.to_numpy()
        ax.bar(x+shift,y,width=.4,color=color,edgecolor='white',linewidth=.35,label=name)
        central=int(t.loc[t.pulse_offset==0,'raw_pairs'].iloc[0])
        expected=report['overlap_pairs'] if key=='MM' else report['control_pairs']
        if central!=expected:raise ValueError('Central pulse-offset counts disagree with same-attempt estimate.')
    ax.set(xlabel='Pulse-pair number difference',ylabel='Occurrences',
           xlim=(pairs['pulse_orders'][0]-.7,pairs['pulse_orders'][-1]+.7),ylim=(0,None))
    ax.set_xticks(np.arange(-20,21,5))
    ax.tick_params(direction='in',top=True,right=True)
    ax.legend(loc='upper left',frameon=True,framealpha=.85,fontsize=9)
    ax.text(-.065,1.04,'(b)',transform=ax.transAxes,fontsize=15)
    ax.set_title(visibility_label(report),fontsize=11,pad=12)
    fig.supxlabel('56 ns acquisition only; exact pulse IDs within each CRC block; raw counts, no side-peak rescaling.\nE-L and M-M select different paths, so their side distributions need not coincide as in Delft.',fontsize=8)
    if output_dir is not None:table.to_csv(Path(output_dir)/'paper_panel_pulse_counts.csv',index=False)
    return save_fig(fig,output_dir,'same_run_delft_panel_b'),table


def plot_selection_normalized(pairs,report,side_combination_factor=2.,output_dir=None,table=None,
                              *,outer_window_side_peaks=False):
    """Plot the two selections on the common scale set by the reference side rate."""
    import matplotlib.pyplot as plt
    side_weight = 1. if outer_window_side_peaks else side_combination_factor
    if not np.isfinite(side_weight) or side_weight<=0:
        raise ValueError('Positive finite side combination factor required.')
    table=(pulse_index_table(pairs,report['halfwidth_ns'],outer_window_side_peaks=outer_window_side_peaks)
           if table is None else table.copy())
    reference_key = 'outer' if outer_window_side_peaks else 'EL'
    reference = table.category == reference_key
    side_reference = table[reference & (table.pulse_offset != 0)]
    if side_reference.raw_pairs.sum() <= 0 or side_reference.available_attempt_pairs.sum() <= 0:
        label = 'outer-window' if outer_window_side_peaks else 'EL'
        # A growing acquisition can contain singles but no coincidences yet.
        # Return raw counts, explicitly leaving normalized values undefined.
        table['normalized_area'] = np.nan
        table['normalization_status'] = 'unavailable_no_reference_side_pairs'
        fig, ax = plt.subplots(figsize=(10, 3.8), constrained_layout=True)
        for key, shift, color in ((reference_key, -.18, '#AC7AC5'), ('MM', .18, '#49A88E')):
            rows = table[table.category == key]
            ax.bar(rows.pulse_offset + shift, rows.raw_pairs, width=.35, color=color, label=key)
        ax.set(xlabel='Pulse-pair number difference', ylabel='Raw coincidence counts',
               title=f'Normalization unavailable: no {label} reference side coincidences')
        ax.legend(frameon=False)
        if report.get('value') is not None:
            fig.suptitle(visibility_label(report), fontsize=11)
        if output_dir is not None:
            table.to_csv(Path(output_dir)/'selection_normalized_pulse_counts.csv', index=False)
        return save_fig(fig, output_dir, 'same_run_selection_normalized'), table
    # Keep the finite-block count envelope. Use one zero-offset exposure for every bar.
    central_exposure=float(table.loc[reference&(table.pulse_offset==0),'available_attempt_pairs'].iloc[0])
    reference_rate=side_reference.raw_pairs.sum()/side_reference.available_attempt_pairs.sum()
    common_scale=side_weight*reference_rate
    table['combination_weight']=np.where(reference&(table.pulse_offset!=0),side_weight,1.)
    table['normalized_area']=table.raw_pairs/central_exposure*table.combination_weight/common_scale
    fig,ax=plt.subplots(figsize=(10,3.8),constrained_layout=True)
    reference_label = 'Outer-window pairs' if outer_window_side_peaks else 'Distinguishable'
    for key,color,name,error_color,x_shift in [
        (reference_key,'#AC7AC5',reference_label,'#60347D',-.12),
        ('MM','#49A88E','Indistinguishable setting','#145C49',.12),
    ]:
        t=table[table.category==key];x=t.pulse_offset.to_numpy()
        ax.bar(x,t.normalized_area,width=.64 if key=='MM' else .90,color=color,
               edgecolor='white',linewidth=.35,label=name,zorder=3 if key=='MM' else 2)
        counts = t['raw_pairs'].to_numpy(dtype=float)
        scale = t['combination_weight'].to_numpy() / (central_exposure * common_scale)
        lower = np.zeros_like(counts)
        positive = counts > 0
        lower[positive] = .5 * chi2.ppf(.025, 2 * counts[positive])
        upper = .5 * chi2.ppf(.975, 2 * (counts + 1))
        ax.errorbar(x + x_shift, t['normalized_area'],
                    yerr=[(counts - lower) * scale, (upper - counts) * scale],
                    fmt='none', ecolor=error_color, elinewidth=.85, capsize=2, zorder=6)
    ax.axhline(1.,color='#555555',linestyle='--',linewidth=1.,zorder=5)
    ax.axhline(.5,color='#555555',linestyle='--',linewidth=1.,zorder=5)
    ax.set(xlabel='Pulse-pair number difference',ylabel='Scaled coincidence occurrences',
           xlim=(table.pulse_offset.min()-.7,table.pulse_offset.max()+.7),ylim=(0,None))
    ax.legend(loc='lower left',frameon=True,framealpha=.85,fontsize=9)
    ax.set_xticks(np.arange(-20,21,5))
    ax.tick_params(direction='in',top=True,right=True)
    fig.suptitle(visibility_label(report),fontsize=11)
    selection_note = ('Purple sides: E–E, E–L, L–E and L–L. At zero: E–L and L–E.' if outer_window_side_peaks else
                      'Finite-block envelope retained. Path-combination display correction preserves the central ratio.')
    fig.supxlabel('95% Poisson counting intervals with the display normalization held fixed.\n'
                  + selection_note,fontsize=8)
    if output_dir is not None:table.to_csv(Path(output_dir)/'selection_normalized_pulse_counts.csv',index=False)
    return save_fig(fig,output_dir,'same_run_selection_normalized'),table

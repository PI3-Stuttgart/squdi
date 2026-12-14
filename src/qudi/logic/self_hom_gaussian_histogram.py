"""Constrained Gaussian arrival peaks with optional fluorescence decay tails."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.special import ndtr
from scipy.signal import find_peaks
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import least_squares
from scipy.stats import chi2, exponnorm

DEFAULT_OFFSETS_NS=(0.,56.,88.,112.,176.)
DEFAULT_FRACTIONS=(1/4,3/8,1/8,1/8,1/8)


def read_histogram(path,bin_ns=.5):
    path=Path(path)
    with np.load(path,allow_pickle=False) as z:
        starts=np.asarray(z['time_s'],float)*1e9
        counts=np.asarray(z['counts'],float)
        metadata=json.loads(str(z['metadata_json'])) if 'metadata_json' in z else {}
    if len(starts)<2 or counts.shape!=starts.shape or (counts<0).any():
        raise ValueError('Need a nonnegative one-dimensional saved histogram.')
    native=float(np.median(np.diff(starts)))
    factor=int(round(bin_ns/native))
    if factor<1 or not np.isclose(factor*native,bin_ns,atol=1e-6):
        raise ValueError(f'Choose a display bin that is an integer multiple of {native:g} ns.')
    if not np.allclose(np.diff(starts),native):raise ValueError('Histogram time bins must be uniform.')
    n=len(counts)//factor
    counts=counts[:n*factor].reshape(n,factor).sum(axis=1)
    edges=np.r_[starts[:n*factor:factor],starts[0]+n*factor*native]
    return dict(file=path,edges_ns=edges,counts=counts,metadata=metadata)


def fit_gaussian_pattern(profile,offsets_ns=DEFAULT_OFFSETS_NS,fractions=DEFAULT_FRACTIONS,
                         first_center_ns=None,shared_width=True,constant_background=True,
                         center_search_ns=(100.,450.),center_freedom_ns=5.,max_sigma_ns=10.,
                         fit_range_ns=None, gaussian_fwhm_ns=None, include_decay=False,
                         shared_decay_fractions=True):
    """Fit binned Poisson counts. Gaussian areas/relative centers remain constrained."""
    offsets=np.asarray(offsets_ns,float);weights=np.asarray(fractions,float)
    if len(offsets)!=5 or len(weights)!=5 or (weights<=0).any() or not np.isclose(weights.sum(),1):
        raise ValueError('Supply five positive integrated fractions summing to one.')
    if offsets[0]!=0 or np.any(np.diff(offsets)<=0):raise ValueError('Use five increasing offsets starting at zero.')
    edges=profile['edges_ns'];counts=profile['counts'];x=(edges[:-1]+edges[1:])/2
    bin_ns=float(np.median(np.diff(edges)))
    if first_center_ns is None:
        smooth=gaussian_filter1d(counts,max(.3/bin_ns,.5))
        peaks,_=find_peaks(smooth,prominence=max(1.,.08*smooth.max()),distance=max(1,int(15/bin_ns)))
        peaks=peaks[(x[peaks]>=center_search_ns[0])&(x[peaks]<=center_search_ns[1])]
        if not len(peaks):raise ValueError('Set FIRST_GAUSSIAN_CENTER_NS from the histogram.')
        first_center_ns=float(x[peaks[0]])
    if fit_range_ns is None:
        fit_range_ns=(first_center_ns-8.,first_center_ns+max(offsets)+18.)
    mask=(x>=fit_range_ns[0])&(x<=fit_range_ns[1])
    if mask.sum()<15 or counts[mask].sum()<20:raise ValueError('Insufficient histogram data in fit range.')
    left,right=edges[:-1][mask],edges[1:][mask];y=counts[mask]
    if gaussian_fwhm_ns is not None and (not np.isfinite(gaussian_fwhm_ns) or gaussian_fwhm_ns<=0):
        raise ValueError('Gaussian FWHM must be positive and finite.')
    width_count=0 if gaussian_fwhm_ns is not None else (1 if shared_width else 5)
    min_sigma=max(.05,bin_ns/5)
    def unpack(p):
        area=np.exp(p[0]);origin=p[1]
        if gaussian_fwhm_ns is not None:
            sigmas=np.repeat(gaussian_fwhm_ns/2.354820045,5)
        else:
            sigmas=np.exp(p[2:2+width_count])
            if shared_width:sigmas=np.repeat(sigmas,5)
        index=2+width_count
        tau=None;decay_areas=np.zeros(5)
        if include_decay:
            tau=np.exp(p[index]);index+=1
            decay_areas=(np.exp(p[index])*weights if shared_decay_fractions else np.exp(p[index:index+5]))
        background=np.exp(p[-1]) if constant_background else 0.
        return area,origin,sigmas,background,decay_areas,tau
    def predict(p):
        area,origin,sigmas,background,decay_areas,tau=unpack(p)
        centers=origin+offsets
        components=area*weights[:,None]*(ndtr((right[None,:]-centers[:,None])/sigmas[:,None])-
                                       ndtr((left[None,:]-centers[:,None])/sigmas[:,None]))
        if include_decay:
            components+=decay_areas[:,None]*(
                exponnorm.cdf(right[None,:],tau/sigmas[:,None],loc=centers[:,None],scale=sigmas[:,None])-
                exponnorm.cdf(left[None,:],tau/sigmas[:,None],loc=centers[:,None],scale=sigmas[:,None]))
        return components.sum(axis=0)+background*(right-left)
    initial=[np.log(max(y.sum()*(.35 if include_decay else 1.),1.)),first_center_ns]+[np.log(.7)]*width_count
    lower=[-25.,first_center_ns-center_freedom_ns]+[np.log(min_sigma)]*width_count
    upper=[np.log(max(y.sum()*100,1.)),first_center_ns+center_freedom_ns]+[np.log(max_sigma_ns)]*width_count
    if include_decay:
        initial+=[np.log(7.)];lower+=[np.log(.3)];upper+=[np.log(60.)]
        tail_start=np.array([y.sum()*.65]) if shared_decay_fractions else y.sum()*.65*weights
        initial+=np.log(np.maximum(tail_start,1.)).tolist()
        lower += [-25.]*len(tail_start);upper += [np.log(max(y.sum()*100,1.))]*len(tail_start)
    if constant_background:
        initial+=[np.log(max(np.percentile(y,20)/bin_ns,.01))];lower+=[-25.];upper+=[np.log(max(y.max()/bin_ns,1.))]
    def residual(p):
        mu=np.maximum(predict(p),1e-12);dev=mu-y;positive=y>0
        dev[positive]+=y[positive]*np.log(y[positive]/mu[positive])
        return np.sign(mu-y)*np.sqrt(np.maximum(2*dev,0))
    solution=least_squares(residual,initial,bounds=(lower,upper),x_scale='jac',max_nfev=10000)
    area,origin,sigmas,background,decay_areas,tau=unpack(solution.x)
    deviance=float(np.sum(residual(solution.x)**2));dof=max(1,len(y)-len(initial))
    table=pd.DataFrame(dict(peak=np.arange(1,6),offset_ns=offsets,center_ns=origin+offsets,
        area_fraction=weights,gaussian_area_counts=area*weights,sigma_ns=sigmas,fwhm_ns=2.354820045*sigmas,
        decay_area_counts=decay_areas,tau_ns=tau,component_area_counts=area*weights+decay_areas,
        combined_area_fraction=(area*weights+decay_areas)/(area+decay_areas.sum())))
    return dict(profile=profile,table=table,total_gaussian_area=area,origin_ns=origin,
        background_per_ns=background,shared_width=shared_width,fit_range_ns=fit_range_ns,
        include_decay=include_decay,gaussian_fwhm_ns=gaussian_fwhm_ns,shared_decay_fractions=shared_decay_fractions,
        decay_lifetime_ns=tau,
        mask=mask,expected=predict(solution.x),residuals=-residual(solution.x),
        success=bool(solution.success),deviance=deviance,dof=dof,
        approximate_gof_pvalue=float(chi2.sf(deviance,dof)),
        at_bounds=bool(np.any(np.isclose(solution.x,lower,atol=.01)) or np.any(np.isclose(solution.x,upper,atol=.01))))


def plot_gaussian_pattern(requested,comparison=None,output_dir=None):
    import matplotlib.pyplot as plt
    profile=requested['profile'];edges=profile['edges_ns'];x=(edges[:-1]+edges[1:])/2
    bin_ns=float(np.median(np.diff(edges)))
    fig,axes=plt.subplots(2,1,figsize=(12,6.5),constrained_layout=True,sharex=True,
                          gridspec_kw={'height_ratios':[3,1]})
    origin=requested['origin_ns'];colors=['#0072B2','#D55E00','#009E73','#CC79A7','#E69F00']
    axes[0].stairs(profile['counts'],edges-origin,color='#555555',linewidth=1,label='Measured arrival histogram')
    grid=np.linspace(origin-8,origin+max(requested['table'].offset_ns)+18,2500)
    summed=np.full(len(grid),requested['background_per_ns']*bin_ns)
    for i,row in requested['table'].iterrows():
        curve=row.gaussian_area_counts/(np.sqrt(2*np.pi)*row.sigma_ns)*np.exp(-.5*((grid-row.center_ns)/row.sigma_ns)**2)*bin_ns
        if requested.get('include_decay',False):
            axes[0].plot(grid-origin,curve,color=colors[i],linewidth=.8,linestyle=':',alpha=.65)
            curve+=row.decay_area_counts*exponnorm.pdf(grid-row.center_ns,row.tau_ns/row.sigma_ns,loc=0.,scale=row.sigma_ns)*bin_ns
        summed+=curve
        axes[0].plot(grid-origin,curve,color=colors[i],linewidth=1.2,alpha=.8)
        axes[0].fill_between(grid-origin,curve,color=colors[i],alpha=.05)
        axes[0].axvline(row.offset_ns,color=colors[i],linestyle=':',alpha=.5)
        axes[0].text(row.offset_ns,.96-.09*(i%2),f'#{int(row.peak)}: {row.area_fraction:.1%}\n+{row.offset_ns:g} ns',
                     transform=axes[0].get_xaxis_transform(),ha='center',va='top',fontsize=9,
                     bbox=dict(facecolor='white',edgecolor='none',alpha=.85))
    axes[0].plot(grid-origin,summed,color='#111111',linewidth=2,label='Constrained sum: last peak +176 ns' if requested['table'].offset_ns.iloc[-1]==176 else 'Constrained Gaussian sum')
    axes[1].plot(x[requested['mask']]-origin,requested['residuals'],color='#111111',linewidth=1,label='Requested model')
    if comparison is not None:
        model=np.full(len(grid),comparison['background_per_ns']*bin_ns)
        for _,row in comparison['table'].iterrows():
            model+=row.gaussian_area_counts/(np.sqrt(2*np.pi)*row.sigma_ns)*np.exp(-.5*((grid-row.center_ns)/row.sigma_ns)**2)*bin_ns
            if comparison.get('include_decay',False):
                model+=row.decay_area_counts*exponnorm.pdf(grid-row.center_ns,row.tau_ns/row.sigma_ns,loc=0.,scale=row.sigma_ns)*bin_ns
        axes[0].plot(grid-origin,model,'--',color='#009E73',linewidth=2,label=f"Geometry check: last peak +{comparison['table'].offset_ns.iloc[-1]:g} ns")
        axes[1].plot(x[comparison['mask']]-origin,comparison['residuals'],color='#009E73',alpha=.8,linewidth=1,label='Geometry check')
    model_title=(f"Five prompt Gaussians (FWHM {requested['gaussian_fwhm_ns']:g} ns) + exponential fluorescence tails"
                 if requested.get('include_decay') and requested.get('gaussian_fwhm_ns') else
                 'Five Gaussians, fixed relative areas and spacings; no exponential decay')
    axes[0].set(ylabel=f'Counts / {bin_ns:g} ns',title=model_title)
    axes[0].set_ylim(0,axes[0].get_ylim()[1]*1.22)
    axes[0].legend(loc='upper right',bbox_to_anchor=(1.,.73),fontsize=8,frameon=True)
    axes[1].axhline(0,color='#888888',linestyle=':',linewidth=1)
    axes[1].set(xlabel='Time relative to fitted first Gaussian center (ns)',ylabel='Deviance\nresidual')
    axes[1].legend(fontsize=8,frameon=False,loc='best')
    axes[1].set_xlim(-8,max(requested['table'].offset_ns)+18)
    for ax in axes:ax.grid(axis='y',alpha=.15);ax.spines[['top','right']].set_visible(False)
    meta=profile['metadata'];channel=meta.get('Histogram Channel','?')
    fig.suptitle(f"Saved histogram, TimeTagger channel {channel} | prescribed areas 1/4 : 3/8 : 1/8 : 1/8 : 1/8",fontsize=12,fontweight='bold')
    note=f"Requested model: deviance/dof {requested['deviance']/requested['dof']:.1f}"
    if comparison is not None:note+=f" | 144 ns check: {comparison['deviance']/comparison['dof']:.1f}"
    if requested.get('include_decay'):
        note+=f" | decay lifetime {requested['decay_lifetime_ns']:.2f} ns"
        if comparison is not None:note+=f" (144 ns check: {comparison['decay_lifetime_ns']:.2f} ns)"
    fig.supxlabel(note+' | Fixed component fractions; optional flat background excluded. Separate diagnostic; HOM gates unchanged.',fontsize=8)
    if output_dir is not None:
        out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
        for ext in ['png','pdf']:fig.savefig(out/f'five_gaussian_histogram.{ext}',dpi=180,bbox_inches='tight')
        requested['table'].to_csv(out/'five_gaussian_requested_fit.csv',index=False)
        if comparison is not None:comparison['table'].to_csv(out/'five_gaussian_geometry_fit.csv',index=False)
        report={key:requested[key] for key in ['success','deviance','dof','approximate_gof_pvalue','at_bounds','total_gaussian_area','origin_ns','background_per_ns','shared_width','fit_range_ns','include_decay','gaussian_fwhm_ns','shared_decay_fractions','decay_lifetime_ns']}
        if comparison is not None:report['geometry_check']={key:comparison[key] for key in ['success','deviance','dof','approximate_gof_pvalue','at_bounds','origin_ns','decay_lifetime_ns']}
        (out/'five_gaussian_fit_report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    plt.close(fig)
    return fig

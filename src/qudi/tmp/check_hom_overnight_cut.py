import sys
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
sys.path.insert(0,'logic')
from self_hom_pair_analysis import load_pair_run,fit_pair_arrivals,select_pair_data
from self_hom_same_run import estimate
out=Path('tmp/hom_overnight_audit')
root=Path('F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261129-h10m54s15_self_hom_two_pulse')
run=load_pair_run(root);filtered=load_pair_run(root,max_b_clicks_per_million=5000)
audit=pd.DataFrame(filtered['singles_audit']).sort_values('sweep');audit.to_csv(out/'singles_quality_cut.csv',index=False)
assert audit.loc[audit.excluded_by_singles_cut,'sweep'].tolist()==[183]
assert filtered['shots']==run['shots']-10_000_000
np.testing.assert_array_equal(filtered['arrival_counts'],sum(b['arrival_counts'] for b in filtered['blocks']))
fit=fit_pair_arrivals(run);clean_fit=fit_pair_arrivals(filtered)
print('Fit centers before/after',fit['centers_ns'],clean_fit['centers_ns'])
all_rows=[]
for selection,item in ((run,fit),(filtered,fit),(filtered,clean_fit)):
 for lo,hi in ((0,222),(100,199),(175,199),(183,183)):
  blocks=[b for b in selection['blocks'] if lo<=b['metadata']['scan_rows'][0]['sweeps']<=hi]
  if not blocks:continue
  pairs=select_pair_data(selection,item,(2,22),0,blocks=blocks)
  r=estimate(pairs,20)
  all_rows.append([len(selection['blocks']),item is clean_fit,lo,hi,r['overlap_pairs'],r['control_pairs'],*[round(100*r[k],1) for k in ('value','ci95_low','ci95_high')]])
print(pd.DataFrame(all_rows,columns=['total sweeps','refit','first','last','MM','EL','V','low','high']).to_string(index=False))
by_sweep={b['metadata']['scan_rows'][0]['sweeps']:b for b in run['blocks']}
bad=by_sweep[183];normal=[by_sweep[s] for s in (181,182,184,185)]
edges=run['arrival_edges_ps']/1000;x=(edges[1:]+edges[:-1])/2;centers=np.unique(clean_fit['centers_ns']['b'])
gated=np.any((x[None,:]>=centers[:,None]+2)&(x[None,:]<centers[:,None]+22),axis=0)
singles=bad['arrival_counts'][1];shots=bad['metadata']['shots']
print('B other sweeps max',audit.loc[~audit.excluded_by_singles_cut,'detector_b_clicks_per_million'].max())
print('B sweep183 outside gates fraction',singles[~gated].sum()/singles.sum(),'total clicks',int(singles.sum()),'errors',bad['metadata']['errors'])
for index in (0,1):
 print('Candidate pair involvement vs shot decile',index,np.histogram(bad['pairs'][:,index],bins=np.linspace(0,shots,11))[0].tolist())
fig,(ax,bx)=plt.subplots(2,1,figsize=(10,6),layout='constrained')
a=ax.plot(audit['sweep'],audit['detector_a_clicks_per_million'],color='#3877a8',lw=1,label='Detector A (ch 1)')
ax.plot(audit['sweep'],audit['detector_b_clicks_per_million'],color='#b24e1c',lw=1,label='Detector B (ch 3)')
ax.scatter([183],[singles.sum()*1e6/shots],color='#b24e1c',zorder=3)
ax.axhline(5000,color='0.45',ls='--',lw=1,label='Optional B threshold')
ax.annotate('Sweep 183\nFirst block after pause',xy=(183,singles.sum()*1e6/shots),xytext=(157,180000),ha='right',va='center',arrowprops=dict(arrowstyle='-',color='0.4'))
ax.set(yscale='log',ylabel='Clicks / million attempts',xlabel='Sweep',ylim=(900,420000));ax.legend(loc='upper left',frameon=False,ncol=2)
normal_h=sum(b['arrival_counts'][1] for b in normal)/sum(b['metadata']['shots'] for b in normal)*1e6
bx.stairs(np.where(normal_h>0,normal_h,np.nan),edges,color='#3877a8',lw=1,label='Nearby valid sweeps 181, 182, 184, 185')
bad_h=singles*1e6/shots
bx.stairs(np.where(bad_h>0,bad_h,np.nan),edges,color='#b24e1c',lw=1,label='Sweep 183')
for n,c in enumerate(centers):bx.axvspan(c+2,c+22,color='#849fab',alpha=.22,label='Fluorescence windows' if not n else None)
bx.set(xlim=(320,545),yscale='log',xlabel='Arrival time after reference (ns)',ylabel='Ch 3 clicks / million attempts / 0.2 ns bin');bx.legend(frameon=False,fontsize=9)
for a in (ax,bx):a.spines[['top','right']].set_visible(False);a.grid(alpha=.15,axis='y')
fig.suptitle('Overnight HOM run | Detector B singles outlier',fontsize=13)
fig.savefig(out/'detector_b_outlier.png',dpi=160)

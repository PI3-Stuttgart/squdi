import sys, json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.ndimage import gaussian_filter1d
from scipy.stats import spearmanr
sys.path.insert(0,'logic')
from self_hom_pair_analysis import load_pair_run,fit_pair_arrivals,select_pair_data
from self_hom_same_run import estimate
root=Path('F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261129-h10m54s15_self_hom_two_pulse')
run=load_pair_run(root);item=fit_pair_arrivals(run)
centers=np.array([np.unique(item['centers_ns'][k]) for k in ('a','b')]);print('Global centers',centers)
x=(run['arrival_edges_ps'][:-1]+run['arrival_edges_ps'][1:])/2000
results={r['sweeps']:r for r in json.loads((root/'results.json').read_text())['data']}
rows=[]
for block in run['blocks']:
 m=block['metadata'];s=int(m['scan_rows'][0]['sweeps']);h=block['arrival_counts'];n=m['shots'];r=results.get(s,{})
 row=dict(sweep=s,end=r.get('end_time'),mtime=pd.Timestamp(block['file'].stat().st_mtime,unit='s',tz='UTC').tz_convert('Europe/Berlin').isoformat(),shots=n,attempt_khz=n/m['duration_s']/1e3,ple_A1=r.get('ple_A1'),ple_A2=r.get('ple_A2'),reference_count=r.get('result_0'))
 for d,label in enumerate(('A','B')):
  row[label+'_total']=h[d].sum()/n*1e6
  for name,c in zip(('E','M','L'),centers[d]):
   def counts(lo,hi):return h[d,(x>=c+lo)&(x<c+hi)].sum()/n*1e6
   row[f'{label}_{name}_gate']=counts(2,22)
   row[f'{label}_{name}_prompt']=counts(-1,1)
   row[f'{label}_{name}_early_decay']=counts(2,7)
   row[f'{label}_{name}_late_decay']=counts(10,22)
   row[f'{label}_{name}_pre']=counts(-13,-3)
   sel=np.where(abs(x-c)<2)[0];smoothed=gaussian_filter1d(h[d].astype(float),1)
   i=sel[np.argmax(smoothed[sel])];ym,y0,yp=smoothed[i-1:i+2];den=ym-2*y0+yp
   row[f'{label}_{name}_shift']=x[i]-c + (.1*(ym-yp)/den if den<0 else 0)
 p=select_pair_data(run,item,(2,22),20,blocks=[block]);
 for w in (2,5,20):
  a=estimate(p,w);row[f'MM{w}']=a['overlap_pairs'];row[f'EL{w}']=a['control_pairs']
  for k in ('MM','EL'):
   row[f'{k}sides{w}']=np.count_nonzero((p[f'pulse_offsets_{k}']!=0)&(abs(p[f'pulse_lags_{k}_ns'])<=w))
 rows.append(row)
t=pd.DataFrame(rows).sort_values('sweep').reset_index(drop=True)
out=Path('tmp/hom_overnight_audit');out.mkdir(exist_ok=True);t.to_csv(out/'sweep_metrics.csv',index=False)
print('sweep range',t.sweep.min(),t.sweep.max(),'count',len(t),'missing',sorted(set(range(t.sweep.min(),t.sweep.max()+1))-set(t.sweep)))
cols=['attempt_khz','A_total','B_total','A_M_gate','B_M_gate','A_M_prompt','B_M_prompt','A_M_pre','B_M_pre','A_M_shift','B_M_shift','ple_A1','ple_A2']
for width in (100,25):
 for g,sub in t.groupby(t.sweep//width):
  a=int(sub.MM20.sum());b=int(sub.EL20.sum());p=estimate(dict(lags_MM_ns=np.zeros(a),lags_EL_ns=np.zeros(b),lags_EL_forward_ns=np.zeros(b),lags_EL_reverse_ns=np.zeros(0)))
  print('GROUP',sub.sweep.min(),sub.sweep.max(),len(sub),sub.mtime.iloc[0][5:16],sub.mtime.iloc[-1][5:16],[(w,int(sub[f'MM{w}'].sum()),int(sub[f'EL{w}'].sum())) for w in (2,5,20)],'V [CI]',[round(100*p[k],1) if p[k] is not None else None for k in ('value','ci95_low','ci95_high')]);print(sub[cols].median().round(3).to_dict())
print('time gaps',t.loc[pd.to_datetime(t.mtime).diff().dt.total_seconds()>800,['sweep','mtime']].to_string(index=False))
print('sweep diagnostic ranges',t[cols].describe().round(3).to_string())

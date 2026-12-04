import json
from pathlib import Path
import numpy as np
import pandas as pd
D=Path('F:/Data/NuclearOps/Qinu/SSR_assignment_calibration/20261118-h15m41s44_SSR_assignment_calibration')
rows=json.loads((D/'results.json').read_text())['data']
nb=json.loads(Path('jupyternotebooks/Qinu_stuff/SSR_assignment_calibration.ipynb').read_text())
source=next(''.join(c['source']) for c in nb['cells'] if 'def assignment_statistics' in ''.join(c['source']))
exec(source[:source.index('protocols=')])
setup=json.loads((D/'setup_parameters.json').read_text())['parameters']
print('saved thresholds',setup['ssr'],setup['csr'])
samples={}; parts={}
for s in ('e1','e2'):
    parts[s]=[(r['sweeps'],np.load(D/r['trace']).reshape(-1,7)) for r in rows if r['Init_state']==s]
    samples[s]=np.concatenate([x for _,x in parts[s]])
print('counts', {s:len(x) for s,x in samples.items()})
for cuts in ('none','csr','both'):
    def mask(x,p):
        a,b=(3,6) if p else (0,2)
        return (x[:,b]>setup['csr']['csr_threshold'] if cuts!='none' else np.ones(len(x),bool)) & (x[:,a]<setup['ssr']['init_threshold'] if cuts=='both' else True)
    for t in (1,2,3):
        for p in ('Single binary','Pair priority','Pair binary'):
            c,m,a,v=assignment_statistics(samples,p,'e1',t,1,mask)
            print(cuts,t,p,'counts',c.tolist(),'metrics', {k:round(100*z,2) for k,z in v.items() if k!='protocol'})
print('DISTRIBUTIONS bins 0..10 and mean by true state')
for s,x in samples.items():
    print(s,[(g,np.bincount(x[:,g].astype(int),minlength=11)[:11].tolist(),round(x[:,g].mean(),3)) for g in range(7)])
print('per sweep single and pair first accuracy e1/e2')
for s,ps in parts.items():print(s,[(i,round(np.mean(x[:,1]>=1 if s=='e1' else x[:,1]<1),3),round(np.mean(x[:,4]>=1 if s=='e1' else x[:,4]<1),3),len(x)) for i,x in ps])
print('e1 first-dark paired second distribution and check conditional')
for s,x in samples.items():
    for gate in (1,4):
        dark=x[:,gate]==0
        print(s,gate,'dark',dark.sum(),'checkbright',np.mean(x[dark,0 if gate==1 else 3]>=1),'csrpass',np.mean(x[dark,2 if gate==1 else 6]>5))
# Threshold scan uncut for accuracy and yield; no reoptimization claims.
mask=lambda x,p:np.ones(len(x),bool)
scan=[]
for t1 in range(1,9):
 for t2 in range(1,9):
  _,_,_,v=assignment_statistics(samples,'Pair priority','e1',t1,t2,mask)
  scan.append(dict(t1=t1,t2=t2,**v))
print('pair scan best conclusive accuracy yield>=.8',sorted([v for v in scan if v['balanced_success']>=.8],key=lambda v:v['conclusive_accuracy_equal_raw_priors'],reverse=True)[:3])

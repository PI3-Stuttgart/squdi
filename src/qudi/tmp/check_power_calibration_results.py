import json
from pathlib import Path
import numpy as np
D=Path('F:/Data/NuclearOps/Qinu/SSR_assignment_calibration/20261118-h16m00s53_SSR_assignment_calibration')
r=json.loads((D/'results.json').read_text())['data']
print('Acquisitions',len(r),'sweeps',sorted({x['sweeps'] for x in r}))
for power,duration in [(15,200000),(25,50000),(25,300000)]:
 for split in ('training','validation','all'):
  ps=[];ns=[]
  for state in ('e1','e2'):
   matches=[x for x in r if x['ssr_power_nw']==power and x['ssr_duration_ns']==duration and x['Init_state']==state and (split=='all' or (x['sweeps']>=8)==(split=='validation'))]
   a=np.concatenate([np.load(D/x['trace']).reshape(-1,3) for x in matches])
   p=np.mean(a[:,1]>=1 if state=='e1' else a[:,1]<1);ps.append(p);ns.append(len(a))
  print(power,duration,split,'N',ns,'state accuracy',ps,'balanced',np.mean(ps))
print('snapshot',json.loads((D/'setup_parameters.json').read_text())['parameters']['ssr'])

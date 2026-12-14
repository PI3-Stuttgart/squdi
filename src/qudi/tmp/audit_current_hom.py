from pathlib import Path
import json,sys
import numpy as np
import pandas as pd
sys.path.insert(0,'logic')
from self_hom_analysis import analyse_run
from self_hom_same_run import collect_same_attempt_pairs,estimate
out=Path('tmp/hom_current_audit');out.mkdir(exist_ok=True)
roots={'new':'F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261126-h16m00s47_self_hom_two_pulse',
       'old':'F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261126-h10m23s14_self_hom_two_pulse'}
rows=[]
for name,folder in roots.items():
 root=Path(folder);files=[]
 for f in sorted((root/'hom_raw').glob('*.npz')):
  with np.load(f) as z:m=json.loads(str(z['metadata_json']))
  if m.get('status')=='complete' and abs(m['pulse_spacing_ns']-56)<.5 and m.get('acquisition_mode','signal')=='signal':files.append(f)
 if name=='new':newfiles=files
 for subset in (['all','first16'] if name=='old' else ['all']):
  chosen=files
  if subset=='first16':
   chosen=[]
   for f in files:
    with np.load(f) as z:m=json.loads(str(z['metadata_json']))
    if m['scan_rows'][0]['sweeps']<16:chosen.append(f)
  r=analyse_run(root,source_files=chosen,matched_only=True,photon_offsets_ns=(2.,22.),bin_width_ns=1.,gaussian_fit_bin_ns=.2)
  item=r['conditions']['matched'];matrix=item['window_matrix']
  pairs=collect_same_attempt_pairs(r,cache_dir=out/'cache');v=estimate(pairs)
  shots=item['trials'];sa=item['window_singles_a'];sb=item['window_singles_b']
  row=dict(run=name,subset=subset,blocks=len(chosen),shots=shots,mm=int(matrix[1,1]),el=int(matrix[0,2]+matrix[2,0]),
    el_forward=int(matrix[0,2]),el_reverse=int(matrix[2,0]),visibility=v['value'],ci_low=v['ci95_low'],ci_high=v['ci95_high'],
    singles_a=sa.tolist(),singles_b=sb.tolist(),singles_per_million_a=(sa/shots*1e6).tolist(),singles_per_million_b=(sb/shots*1e6).tolist(),
    m_singles_ratio=float(sa[1]/sb[1]),centres={k:list(val) for k,val in item['centers_ns'].items()})
  rows.append(row);print(json.dumps(row),flush=True)
  r['acquisitions'].sort_values('sweep').to_csv(out/f'{name}_{subset}_blocks.csv',index=False)
  pd.DataFrame(matrix,index=['E','M','L'],columns=['E','M','L']).to_csv(out/f'{name}_{subset}_matrix.csv')
  for k in ['a','b']:
   fit=item['arrival_fit'][k];np.savez(out/f'{name}_{subset}_arrival_{k}.npz',x=fit['x_ns'],counts=fit['counts'],shots=shots)
  cut=[]
  for w in [1.,2.,5.,10.,15.,20.,None]:cut.append(estimate(pairs,w))
  (out/f'{name}_{subset}_cut_scan.json').write_text(json.dumps(cut,indent=2))
(out/'summary.json').write_text(json.dumps(rows,indent=2))

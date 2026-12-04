from pathlib import Path
import json,sys,ast
import numpy as np,pandas as pd
sys.path.insert(0,'logic')
from self_hom_analysis import window_pair_matrix
from scipy.stats import fisher_exact
out=Path('tmp/hom_current_audit');summary=json.loads((out/'summary.json').read_text());rows=[]
for name,root in [('new',Path('F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261126-h16m00s47_self_hom_two_pulse')),('old',Path('F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261126-h10m23s14_self_hom_two_pulse'))]:
 r=next(r for r in summary if r['run']==name and r['subset']=='all');files=pd.read_csv(out/f'{name}_all_blocks.csv').file
 totals={lo:np.zeros((3,3),dtype=np.int64) for lo in [2.,3.,5.,8.]}
 background=np.zeros((2,3),dtype=np.int64)
 for file in files:
  with np.load(root/'hom_raw'/file) as z:
   ia=z['a_shot'];ib=z['b_shot'];ta=z['a_delay_ps']/1000;tb=z['b_delay_ps']/1000
  for lo in totals:
   m,_,_=window_pair_matrix(ia,ta,r['centres']['a'],ib,tb,r['centres']['b'],(lo,22.));totals[lo]+=m
  for d,t,label in [(0,ta,'a'),(1,tb,'b')]:
   for i,c in enumerate(np.unique(r['centres'][label])):background[d,i]+=np.count_nonzero((t>=c-15)&(t<c-5))
 for lo,m in totals.items():
  mm=int(m[1,1]);el=int(m[0,2]+m[2,0]);rows.append(dict(run=name,gate_start_ns=lo,gate_stop_ns=22.,mm=mm,el=el,contrast=1-mm/el if el else None))
 print(name,'pre-pulse background counts per million attempts per ns',np.round(background/r['shots']*1e6/10,3).tolist())
 # Assert the pulse program itself was not changed by the saving/progress edits.
 code=ast.parse((root/'meas_code.py').read_text());node=next(n for n in code.body if isinstance(n,ast.FunctionDef) and n.name=='ret_ret_mcas')
 if name=='new':new_program=ast.dump(node,include_attributes=False)
 else:print('Old/new saved QUA pulse-program source identical:',new_program==ast.dump(node,include_attributes=False))
table=pd.DataFrame(rows);print(table.to_string(index=False));table.to_csv(out/'gate_sensitivity.csv',index=False)

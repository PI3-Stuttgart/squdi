from pathlib import Path
import json,sys,io,base64
import numpy as np,pandas as pd
sys.path.insert(0,'logic')
from self_hom_analysis import plot_middle_peak_train,peak_train_visibility
out=Path('jupyternotebooks/Qinu_stuff/self_hom_results')
table=pd.read_csv(out/'middle_peak_train_areas.csv')
frames={k:pd.read_csv(out/f'middle_peak_train_{k}.csv') for k in table.condition.unique()}
x=next(iter(frames.values())).lag_ns.to_numpy();step=x[1]-x[0]
w=dict(selection='middle',edges_ns=np.r_[x-step/2,x[-1]+step/2],counts={k:f.raw_pairs.to_numpy() for k,f in frames.items()},periods_ns={k:g.period_ns.iloc[0] for k,g in table.groupby('condition')})
fig,_=plot_middle_peak_train({},w,output_dir=out,group_halfwidth_ns=table.group_halfwidth_ns.iloc[0])
visibility=peak_train_visibility(table)
p=Path('jupyternotebooks/Qinu_stuff/self_hom_analysis.ipynb');n=json.loads(p.read_text())
buf=io.BytesIO();fig.savefig(buf,format='png',dpi=120,bbox_inches='tight')
for c in reversed(n['cells']):
 if c['cell_type']=='code' and 'middle_train = wide_coincidences' in ''.join(c['source']):
  for output in c['outputs']:
   if 'image/png' in output.get('data',{}):output['data']['image/png']=base64.b64encode(buf.getvalue()).decode()
  c['outputs']=[o for o in c['outputs'] if o.get('output_type')!='stream']
  c['outputs'].append(dict(output_type='stream',name='stdout',text=f"Side-peak model HOM visibility: {visibility['value']:.1%} (95% counting interval {visibility['ci95_low']:.1%} to {visibility['ci95_high']:.1%})\n"+visibility['assumptions']+'\n'+visibility['uncertainty_note']+'\n'))
  break
p.write_text(json.dumps(n,indent=1),encoding='utf-8')
print('Updated plot and embedded notebook figure using the computed coincidence counts.')

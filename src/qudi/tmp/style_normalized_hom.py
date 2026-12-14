from pathlib import Path
import json,sys,io,base64
import pandas as pd
sys.path.insert(0,'logic')
from self_hom_same_run import plot_selection_normalized
p=Path('jupyternotebooks/Qinu_stuff/self_hom_analysis.ipynb');n=json.loads(p.read_text())
out=p.parent/'self_hom_results/same_run'
table=pd.read_csv(out/'selection_normalized_pulse_counts.csv');report=json.loads((out/'same_run_visibility.json').read_text())
fig,_=plot_selection_normalized(None,report,side_combination_factor=2.,output_dir=out,table=table)
buf=io.BytesIO();fig.savefig(buf,format='png',dpi=120,bbox_inches='tight')
for c in n['cells']:
 if c['cell_type']=='code' and 'fig_normalized,normalized_counts=plot_selection_normalized' in ''.join(c['source']):
  for o in c['outputs']:
   if 'image/png' in o.get('data',{}):o['data']['image/png']=base64.b64encode(buf.getvalue()).decode()
p.write_text(json.dumps(n,indent=1),encoding='utf8')
print('Refreshed normalized plot from the same saved counts; visibility unchanged.')

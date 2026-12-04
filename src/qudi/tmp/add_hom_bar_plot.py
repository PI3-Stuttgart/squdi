from pathlib import Path
import json,sys,io,base64
import numpy as np,pandas as pd
sys.path.insert(0,'logic')
from self_hom_analysis import plot_middle_peak_train
p=Path('jupyternotebooks/Qinu_stuff/self_hom_analysis.ipynb');n=json.loads(p.read_text())
out=p.parent/'self_hom_results';table=pd.read_csv(out/'middle_peak_train_areas.csv')
frames={k:pd.read_csv(out/f'middle_peak_train_{k}.csv') for k in table.condition.unique()}
x=next(iter(frames.values())).lag_ns.to_numpy();step=x[1]-x[0]
w=dict(selection='middle',edges_ns=np.r_[x-step/2,x[-1]+step/2],counts={k:f.raw_pairs.to_numpy() for k,f in frames.items()},periods_ns={k:g.period_ns.iloc[0] for k,g in table.groupby('condition')})
fig,_=plot_middle_peak_train({},w,output_dir=out,group_halfwidth_ns=table.group_halfwidth_ns.iloc[0],bar_plot=True,show_inset=False)
buf=io.BytesIO();fig.savefig(buf,format='png',dpi=120,bbox_inches='tight')
source='''# Same integrated coincidence areas as above, shown as bars without an inset.
if SHOW_MIDDLE_PEAK_TRAIN:
    fig_middle_bars, _ = plot_middle_peak_train(result, middle_train,
        output_dir=OUTPUT_DIR, group_halfwidth_ns=80.,
        no_hom_baseline=SIDE_PEAK_NO_HOM_BASELINE, bar_plot=True, show_inset=False)
    display(fig_middle_bars)
'''
idx=next(i for i,c in enumerate(n['cells']) if 'middle_train = wide_coincidences' in ''.join(c['source']))
cell=dict(cell_type='code',metadata={},source=source.splitlines(True),execution_count=None,outputs=[dict(output_type='display_data',metadata={},data={'image/png':base64.b64encode(buf.getvalue()).decode()})])
if idx+1<len(n['cells']) and 'fig_middle_bars' in ''.join(n['cells'][idx+1]['source']):
 n['cells'][idx+1]=cell
else:
 n['cells'].insert(idx+1,cell)
p.write_text(json.dumps(n,indent=1),encoding='utf8')
print('Added and rendered bar chart using existing computed coincidence data.')

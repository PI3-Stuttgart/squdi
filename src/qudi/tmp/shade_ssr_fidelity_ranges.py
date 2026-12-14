import json
from pathlib import Path
p=Path('jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb')
nb=json.loads(p.read_text(encoding='utf-8'))
for c in nb['cells']:
    s=''.join(c.get('source',[]))
    if c['cell_type']=='code' and 'balanced=ax.errorbar' in s:
        start=s.index('fig,ax=plt.subplots(figsize=(8,5)')
        s=s[:start]+'''fig,ax=plt.subplots(figsize=(10,6),constrained_layout=True)
for power,g in training.groupby('power_nw'):
    g=g.sort_values('duration_ns')
    x=g.duration_ns.to_numpy(dtype=float)/1000
    balanced=ax.errorbar(x,100*g.fidelity.to_numpy(dtype=float),
        yerr=100*g.standard_error.to_numpy(dtype=float),marker='o',linestyle='-',
        linewidth=2,capsize=3,label=f'{power:g} nW')
    color=balanced.lines[0].get_color()
    e1=100*g.e1_fidelity.to_numpy(dtype=float)
    e2=100*g.e2_fidelity.to_numpy(dtype=float)
    ax.fill_between(x,np.minimum(e1,e2),np.maximum(e1,e2),color=color,alpha=.10)
ax.set(xlabel='Duration (us)',ylabel='Assignment fidelity (%)',
    title='Balanced fidelity and range between e1/e2; binary success/selected = 100%')
ax.grid(alpha=.2)
ax.legend(title='Probe power',fontsize=9,ncol=3)
ax.text(.02,.03,'Lines: balanced fidelity; error bars: +/-1 statistical standard error\\n'
    'Shaded bands: range between individual e1 and e2 fidelities (not uncertainty)',
    transform=ax.transAxes,fontsize=9,va='bottom',
    bbox=dict(facecolor='white',edgecolor='none',alpha=.9))
plt.show()
'''
        compile(s,str(p),'exec')
        c['source']=s.splitlines(True);c['outputs']=[];c['execution_count']=None
        break
else:raise RuntimeError('Expected line plot cell not found')
p.write_text(json.dumps(nb,indent=1,ensure_ascii=False),encoding='utf-8')
import os
os.environ['MPLBACKEND']='Agg'
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
summary=pd.read_csv('jupyternotebooks/Qinu_stuff/SSR_power_duration_20261118-h16m00s53_SSR_assignment_calibration_e1_threshold1/all_settings.csv')
training=summary.loc[summary.split.eq('training')]
exec(s[s.index('fig,ax=plt.subplots(figsize=(10,6)'):])
fig.savefig('tmp/ssr_fidelity_shaded_ranges.png',dpi=130,bbox_inches='tight')
print('Updated plot: five balanced lines, shaded e1/e2 ranges, and statistical error bars.')

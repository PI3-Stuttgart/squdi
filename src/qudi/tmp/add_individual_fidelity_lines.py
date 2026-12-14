import json
from pathlib import Path
p=Path('jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb')
nb=json.loads(p.read_text(encoding='utf-8'))
for c in nb['cells']:
    s=''.join(c.get('source',[]))
    if c['cell_type']=='code' and "ax.errorbar(g.duration_ns/1000" in s:
        old="""    ax.errorbar(g.duration_ns/1000,100*g.fidelity,yerr=100*g.standard_error,marker='o',label=f'{power:g} nW')
ax.set(xlabel='Duration (us)',ylabel='Balanced fidelity (%)',title='Power/duration comparison; binary success/selected = 100%');ax.legend();plt.show()
"""
        new="""    balanced=ax.errorbar(g.duration_ns/1000,100*g.fidelity,yerr=100*g.standard_error,
        marker='o',linestyle='-',label=f'{power:g} nW: balanced')
    color=balanced.lines[0].get_color()
    for state,style,marker in [('e1','--','^'),('e2',':','s')]:
        values=g[f'{state}_fidelity']
        errors=np.sqrt(values*(1-values)/g[f'{state}_trials'])
        ax.errorbar(g.duration_ns/1000,100*values,yerr=100*errors,
            color=color,linestyle=style,marker=marker,label=f'{power:g} nW: {state}')
ax.set(xlabel='Duration (us)',ylabel='Assignment fidelity (%)',
    title='Balanced and individual e1/e2 fidelities; binary success/selected = 100%')
ax.legend(fontsize=8,ncol=3);plt.show()
"""
        if old not in s:raise RuntimeError('Unexpected plot contents')
        c['source']=s.replace(old,new).splitlines(True)
        c['outputs']=[];c['execution_count']=None
        compile(''.join(c['source']),str(p),'exec')
        changed=True
        break
else:raise RuntimeError('Plot cell not found')
p.write_text(json.dumps(nb,indent=1,ensure_ascii=False),encoding='utf-8')
# Render the edited plot cell using the saved calibration summary, without rerunning data acquisition/loading.
import os
os.environ['MPLBACKEND']='Agg'
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
summary=pd.read_csv('jupyternotebooks/Qinu_stuff/SSR_power_duration_20261118-h16m00s53_SSR_assignment_calibration_e1_threshold1/all_settings.csv')
training=summary.loc[summary.split.eq('training')]
source=''.join(c['source']);source=source[source.index('fig,ax=plt.subplots(figsize=(8,5)'):]
exec(source)
fig.savefig('tmp/ssr_individual_fidelity_lines.png',dpi=120,bbox_inches='tight')
assert len(ax.lines)==15
print('Updated and rendered all 15 balanced/e1/e2 curves.')

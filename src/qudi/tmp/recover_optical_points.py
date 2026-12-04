from pathlib import Path
import sys,json
import numpy as np,pandas as pd
sys.path.insert(0,'logic')
from snv_calibration import summarize_optical_counts
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
root=Path('log/transition_tracker_log/snv_calibration_runs/optical_power/20261126-h17m44s50_SnV_optical_power_Rabi_calibration')
rows=json.loads((root/'results.json').read_text())['data'];recovered=[];raw_photons=0
for row in rows:
 if not row.get('end_time') or not row.get('trace'):continue
 f=root/row['trace'];settings=json.loads(f.with_suffix('.json').read_text());trace=np.load(f)
 summary=summarize_optical_counts(trace,settings['analyze_sequence']);raw_photons+=int(trace.reshape(-1,3)[:,1].sum())
 recovered.append(dict(power_nw=row['Laser_620_pi_power'],previous_events=row['events'],**summary))
t=pd.DataFrame(recovered);out=Path('tmp/optical_power_points_check');out.mkdir(exist_ok=True)
t.to_csv(out/'recovered_points.csv',index=False)
fig,ax=plt.subplots(figsize=(9,4),constrained_layout=True)
ax.plot(np.sqrt(t.power_nw),t.average_counts,'o-',ms=4,color='#0072B2')
ax.set(xlabel='sqrt(optical pulse power / nW)',ylabel='Photons per accepted shot',title=f'All {len(t)} acquired power points, including zero detections')
ax.grid(alpha=.15);fig.savefig(out/'recovered_points.png',dpi=150)
print('Acquired points:',len(t),'previously hidden:',int((t.previous_events==0).sum()),'valid points:',int((t.events>0).sum()))
print('All raw fluorescence photons:',raw_photons,'accepted photons:',round(float((t.events*t.average_counts).sum())),'accepted trials:',int(t.events.sum()))

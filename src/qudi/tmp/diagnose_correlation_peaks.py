import os,json,importlib.util
from pathlib import Path
os.environ['MPLBACKEND']='Agg'
import numpy as np
from scipy.signal import find_peaks
from scipy.ndimage import gaussian_filter1d
import matplotlib.pyplot as plt
nb=json.loads(Path('jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb').read_text(encoding='utf-8'))
e={};exec(''.join(nb['cells'][1]['source']),e)
p=Path('logic/correlation_analysis.py').resolve();spec=importlib.util.spec_from_file_location('corr_diagnosis',p);c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
a=c.load_analysis(e['DATA_DIR'],sweep_range=e['SWEEP_RANGE']);a.describe()
fig,axes=plt.subplots(2,1,figsize=(12,7),constrained_layout=True)
for ax,settings,label in [(axes[0],e['COUNT_SETTINGS'],'Notebook cuts'),(axes[1],dict(e['COUNT_SETTINGS'],ssr_threshold=0),'SSR > 0')]:
 h=c.cached_photon_histogram(a.cache,settings)
 x=h['time_ns'];y=h['counts'];step=np.median(np.diff(x));smooth=gaussian_filter1d(y.astype(float),max(.35/step,.5));prom=max(smooth.max()*.01,4*np.sqrt(max(np.median(y),1)))
 peaks,properties=find_peaks(smooth,distance=int(np.ceil(8/step)),prominence=prom)
 print(label,'hist bins',len(y),'step',step,'photons',y.sum(),'maxbin',y.max(),'smoothmax',smooth.max(),'prominence cutoff',prom,'peaks',x[peaks].tolist(),'accepted shots',h['accepted_shots'])
 cand,props=find_peaks(smooth,distance=int(np.ceil(8/step)),prominence=.05)
 order=np.argsort(props['prominences'])[-8:][::-1]
 print('Top low-threshold peaks',[(round(float(x[cand[j]]),3),round(float(smooth[cand[j]]),3),round(float(props['prominences'][j]),3)) for j in order])
 ax.plot(x,y,lw=.7,label='raw bin counts');ax.plot(x,smooth,label='smoothed');ax.axhline(prom,color='r',ls=':',label='auto prominence cutoff (reference only)')
 ax.set(title=label,xlabel='Delay (ns)',ylabel='Counts');ax.legend()
 for s in (None,):
  try:print('alignment',c.locate_prompt_peaks(x,y)['centers_ns'])
  except Exception as ex:print('alignment failed',str(ex))
fig.savefig('tmp/correlation_peak_diagnosis.png',dpi=140)
for entry in a.cache['entries']:
 print('entry',entry['state'],'photons',len(entry['delay_ps']),'range',entry['range_ps'],'invalid ref',entry['excluded_reference_shots'])

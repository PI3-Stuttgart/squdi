import json,pathlib,importlib.util,os
os.environ['MPLBACKEND']='Agg'
import numpy as np
p=pathlib.Path('logic/correlation_analysis.py').resolve();spec=importlib.util.spec_from_file_location('corr',p);c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
n=json.load(open('jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb',encoding='utf-8'));e={};exec(''.join(n['cells'][1]['source']),e)
a=c.load_analysis(e['DATA_DIR'],sweep_range=e['SWEEP_RANGE'],ssr_readout_state=e.get('SSR_READOUT_STATE','both'));a.describe();settings=dict(e['COUNT_SETTINGS'],full_ssr=True)
h=c.cached_photon_histogram(a.cache,settings);centers=c.locate_prompt_peaks(h['time_ns'],h['counts'],e['PROMPT_SEARCH_RANGES_NS'])['centers_ns'];w={name:tuple(centers[name]+v for v in e['COLLECTION_OFFSETS_NS'][name]) for name in centers}
f=c._load_helper('correlation_full_ssr');counts,rows=f.count_events(a.cache,w,settings);print('YIELD',c.acquisition_rates(rows,a.duration_s),flush=True);print('CENTERS',centers)
fit_windows={name.capitalize():dict(prompt=(center-2,center+2),decay=tuple(center+v for v in e['DECAY_FIT_OFFSETS_NS'][name])) for name,center in centers.items()}
try:
 fit=c.fit_histogram_peaks(h['time_ns'],h['counts'],fit_windows);print('FIT',fit['summary'].to_dict('index'))
except Exception as ex:print('FITFAIL',repr(ex))
for start,stop in [(0,40),(1,40),(2,40),(3,28.5),(0,28.5),(3,40),(5,28.5)]:
 windows={name:(center+start,center+stop) for name,center in centers.items()};_,rr=f.count_events(a.cache,windows,settings);print('WINDOW',start,stop,c.acquisition_rates(rr,a.duration_s)['photons_per_shot_percent'])
cal=json.load(open('log/transition_tracker_log/snv_optical_power_rabi.json'));d=pathlib.Path(cal['source_run']);fit=json.load(open(d/'calibration_fit.json'));P=json.loads((e['DATA_DIR']/'setup_parameters.json').read_text())['parameters']['optical_pi_pulse']['laser_power'];print('CAL FIT AT POWER',P,np.interp(np.sqrt(P),fit['fit_sqrt_power'],fit['fit_counts'])*100,'percent');print('CAL maxfit',max(fit['fit_counts'])*100)
rows=json.loads((d/'results.json').read_text())['data'];powers=sorted(set(r['Laser_620_pi_power'] for r in rows));nearest=sorted(powers,key=lambda x:abs(np.sqrt(x)-np.sqrt(P)))[:3]
for power in nearest:
 raw=np.concatenate([np.load(d/r['trace']).reshape(-1,3) for r in rows if r['Laser_620_pi_power']==power]);valid=(raw[:,0]<settings['initial_max'])&(raw[:,2]>settings['final_min']);print('CAL RAW',power,'all',raw[:,1].mean()*100,'samecuts',raw[valid,1].mean()*100,'n',len(raw),'valid',valid.sum())

import json, importlib.util, pathlib, os, time
os.environ['MPLBACKEND']='Agg'
p=pathlib.Path('logic/correlation_analysis.py').resolve();spec=importlib.util.spec_from_file_location('corr',p);c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
f=c._load_helper('correlation_full_ssr'); opt=c._load_helper('collection_window_optimizer')
n=json.loads(pathlib.Path('jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb').read_text(encoding='utf-8'));e={};exec(''.join(n['cells'][1]['source']),e)
print('DATA',e['DATA_DIR'],flush=True);a=c.load_analysis(e['DATA_DIR'],sweep_range=e['SWEEP_RANGE']);a.describe();print('loaded',flush=True)
cal=f.load_calibration(a.data_dir,e.get('CALIBRATION_SOURCE_DIR'));s=dict(e['COUNT_SETTINGS'],full_ssr=True)
h=c.cached_photon_histogram(a.cache,s);centers=c.locate_prompt_peaks(h['time_ns'],h['counts'],e['PROMPT_SEARCH_RANGES_NS'])['centers_ns'];print('centers',centers,flush=True)
w={name:tuple(centers[name]+v for v in e['COLLECTION_OFFSETS_NS'][name]) for name in centers};views={name:(centers[name]-10,centers[name]+34) for name in centers}
rows=[]
for init in [1,2,3,4,5,10]:
 for ssr in [0,1,2,3]:
  ss=dict(s,initial_max=init,ssr_threshold=ssr)
  m,mc=f.assignment(cal,ss);counts,acq=f.count_events(a.cache,w,ss);p=f.fit_population(counts,m);raw=counts.sum(0)/counts.sum();per=[f.fit_population(cc[None],mm[None]) for cc,mm in zip(counts,m)]
  predicted=(m@p)*counts.sum((1,2))[:,None,None];chi=float(((counts-predicted)**2/(predicted+1e-12)).sum())
  row=dict(init_lt=init,ssr_gt=ssr,n=int(counts.sum()),raw_fz=float(raw[0,1]+raw[1,0]),corr_fz=float(p[0,1]+p[1,0]),probe_e1_fz=float(per[0][0,1]+per[0][1,0]),probe_e2_fz=float(per[1][0,1]+per[1][1,0]),fit_chi2=chi,cal_matrices=m.tolist(),cal_n=mc.sum(1).tolist())
  rows.append(row);print({k:round(v,5) if isinstance(v,float) else v for k,v in row.items() if k not in ['cal_matrices','cal_n']},flush=True)
problem=opt.prepare_optimizer_data(a.cache,views,e['OPTIMIZER_OPTIONS']['validation_fraction']);options=dict(e['OPTIMIZER_OPTIONS']);options.pop('validation_fraction');options.update(threshold_bounds=e['THRESHOLD_BOUNDS'],threshold_values=opt.threshold_grid_from_bounds(e['THRESHOLD_BOUNDS']),centers_ns=centers,balance_tolerance=e['OPTIMIZER_BALANCE_TOLERANCE'])
r=opt.optimize_collection_settings(problem,w,s,target_fidelity=e['OPTIMIZER_TARGET'],acquisition_time_s=a.duration_s,**options);print('OPTIMIZER', {k:v for k,v in r.items() if k not in ['trials','search_config']},flush=True)
pathlib.Path('tmp/ssr_threshold_diagnosis.json').write_text(json.dumps(dict(data=str(a.data_dir),windows=w,rows=rows,optimizer=r),indent=2),encoding='utf-8')

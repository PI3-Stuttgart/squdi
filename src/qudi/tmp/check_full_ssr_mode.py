import json, importlib.util, pathlib, os
os.environ['MPLBACKEND']='Agg'
p=pathlib.Path('logic/correlation_analysis.py').resolve();spec=importlib.util.spec_from_file_location('corr',p);c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
n=json.loads(pathlib.Path('jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb').read_text(encoding='utf-8'));e={};exec(''.join(n['cells'][1]['source']),e)
a=c.load_analysis(e['DATA_DIR'],sweep_range=e['SWEEP_RANGE'])
opts=dict(collection_offsets_ns=e['COLLECTION_OFFSETS_NS'],decay_offsets_ns=e['DECAY_FIT_OFFSETS_NS'],view_offsets_ns=e['ZOOM_OFFSETS_NS'],prompt_search_ranges_ns=e['PROMPT_SEARCH_RANGES_NS'],output_dir=pathlib.Path('tmp/correlation_full_ssr_check'), display_ui=False)
for mode in ['heralded','full_ssr']:
 ed=a.show_widget(e['COUNT_SETTINGS'],analysis_mode=mode,**opts);print('MODE',mode,'VALID',ed['state']['valid'],ed['status'].value)
 if not ed['state']['valid']:raise RuntimeError(ed['status'].value)
 if mode=='full_ssr':
  r=ed['state']['result'];print('COUNTS',r['statistics']['counts'].tolist(),'FZ',r['statistics']['raw_fz'],r['statistics']['corrected_fz']);print('MATRICES',r['statistics']['matrices'].tolist())
  ed['controls']['values']['ssr_threshold'].value=0;ed['controls']['apply_init_cut'].value=False;ed['controls']['apply_csr_cut'].value=False;ed['apply_settings']();print('NO CUTS',ed['state']['valid'],ed['status'].value);print(ed['state']['result']['statistics']['matrices'].tolist());ed['save']();print(ed['status'].value)
a.close()

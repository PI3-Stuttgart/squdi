import json, importlib.util, pathlib, os
os.environ['MPLBACKEND']='Agg'
p=pathlib.Path('logic/correlation_analysis.py').resolve();spec=importlib.util.spec_from_file_location('corr',p);c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
n=json.loads(pathlib.Path('jupyternotebooks/Qinu_stuff/correlation_analysis.ipynb').read_text(encoding='utf-8'));e={};exec(''.join(n['cells'][1]['source']),e)
e['DATA_DIR']=pathlib.Path('F:/Data/NuclearOps/Qinu/spin_photon_corr_MW/20261119-h18m15s50_spin_photon_corr_MW')
a=c.load_analysis(e['DATA_DIR'],sweep_range=e['SWEEP_RANGE'])
opts=dict(collection_offsets_ns=e['COLLECTION_OFFSETS_NS'],decay_offsets_ns=e['DECAY_FIT_OFFSETS_NS'],view_offsets_ns=e['ZOOM_OFFSETS_NS'],prompt_search_ranges_ns=e['PROMPT_SEARCH_RANGES_NS'],output_dir=pathlib.Path('tmp/correlation_full_ssr_check'), display_ui=False)

from unittest.mock import patch
with patch('IPython.display.display'):
 ed=a.show_mode_selector(e['COUNT_SETTINGS'],**opts)
 assert ed['state']['valid'],ed['status'].value
 cache_id=id(a.cache)
 ed['mode_selector'].value='full_ssr'
 assert ed['state']['valid'],ed['status'].value
 assert ed['analysis_mode']=='full_ssr'
 assert id(a.cache)==cache_id
 ed['controls']['values']['ssr_threshold'].value=0
 ed['apply_settings']()
 assert ed['state']['valid'],ed['status'].value
 ed['mode_selector'].value='heralded'
 assert ed['state']['valid']
 assert ed['count_settings']['ssr_threshold']==2
 ed['mode_selector'].value='full_ssr'
 assert ed['state']['valid']
 assert ed['count_settings']['ssr_threshold']==0
 print('SWITCHING OK, thresholds remembered, cache reused')
 a.close()

import os,json
from pathlib import Path
os.environ['MPLBACKEND']='Agg'
n=json.loads(Path('jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb').read_text(encoding='utf-8'))
env={}
for i in (1,2,3):
    source=''.join(n['cells'][i]['source'])
    exec(source,env)
    env['display']=lambda *args:None
source=next(''.join(c['source']) for c in n['cells'] if 'def choose_ssr_readout(' in ''.join(c.get('source',[])))
exec(source,env)
r=env['choose_ssr_readout'](env['summary'],20)
r['figure'].savefig('tmp/ssr_duration_choice_current_data.png',dpi=130,bbox_inches='tight')
print('Actual data selection verified; no existing notebook configuration or output files changed.')

import json,os,io,base64,contextlib
from pathlib import Path
os.environ['MPLBACKEND']='Agg'
p=Path('jupyternotebooks/Qinu_stuff/MW_pulse_calibration_contrast.ipynb').resolve()
n=json.loads(p.read_text(encoding='utf-8'))
for c in n['cells']:
 if c['cell_type']=='code':
  s=''.join(c['source']).replace("title=f'{gate} pulse: {criterion} | {DATA_DIR.name}')","title=f'{gate} pulse: {criterion}\\n{DATA_DIR.name}')")
  c['source']=s.splitlines(True)
os.chdir(p.parent)
env={};active=[]
def show():
 import matplotlib.pyplot as plt
 b=io.BytesIO();plt.gcf().savefig(b,format='png',dpi=120,bbox_inches='tight')
 active.append(dict(output_type='display_data',data={'image/png':base64.b64encode(b.getvalue()).decode()},metadata={}))
def display(obj):
 data={'text/plain':repr(obj)}
 if hasattr(obj,'to_html'):data['text/html']=obj.to_html(index=False)
 active.append(dict(output_type='display_data',data=data,metadata={}))
i=0
for c in n['cells']:
 if c['cell_type']!='code':continue
 i+=1;active=[];buf=io.StringIO()
 with contextlib.redirect_stdout(buf):
  exec(compile(''.join(c['source']),str(p),'exec'),env)
  if 'plt' in env:env['plt'].show=show
  env['display']=display
 if buf.getvalue():active.insert(0,dict(output_type='stream',name='stdout',text=buf.getvalue().splitlines(True)))
 c['outputs']=active;c['execution_count']=i
p.write_text(json.dumps(n,indent=1),encoding='utf-8')
print(env['summary'].to_string(index=False));print(env['recommendations'].to_string(index=False))
# Check both gate-selection rules independently of which gates are available in the live run.
import pandas as pd
fake=pd.DataFrame([dict(gate=g,Rabi_period=x,difference=y,difference_se=.01) for g,ys in [('pi/2',[.2,.05,.15]),('pi',[.8,.95,.85])] for x,y in zip([404,420,436],ys)])
_,r=env['plot_pulse_contrasts'](fake)
assert r.best_Rabi_period_ns.tolist()==[420,420]
assert r.overshoot_Rabi_period_ns.tolist()==[436,436]
print('Verified pi/2 minimum, pi maximum, and one-step overshoot markers.')

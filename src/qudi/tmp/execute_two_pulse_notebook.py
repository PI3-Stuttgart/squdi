import json,io,contextlib,base64,pathlib,os
os.environ['MPLBACKEND']='Agg'
import IPython.display
from matplotlib.figure import Figure
p=pathlib.Path('jupyternotebooks/Qinu_stuff/optical_two_pulse_histogram_analysis.ipynb');n=json.loads(p.read_text(encoding='utf-8'));ns={};current=[]
def capture(*args,**kwargs):
 for obj in args:
  if isinstance(obj,Figure):
   buf=io.BytesIO();obj.savefig(buf,format='png',dpi=130,bbox_inches='tight');data={'image/png':base64.b64encode(buf.getvalue()).decode(),'text/plain':'Two optical pulse histogram and fits'}
  elif hasattr(obj,'to_html'):data={'text/html':obj.to_html(),'text/plain':str(obj)}
  else:data={'text/plain':str(obj)}
  current.append(dict(output_type='display_data',metadata={},data=data))
IPython.display.display=capture
execution=0
for i,c in enumerate(n['cells']):
 if c['cell_type']!='code':continue
 execution+=1;current=[];buf=io.StringIO()
 try:
  with contextlib.redirect_stdout(buf):exec(compile(''.join(c['source']),f'cell {i}','exec'),ns)
 except Exception:
  print(buf.getvalue());raise
 c['execution_count']=execution
 c['outputs']=([dict(output_type='stream',name='stdout',text=buf.getvalue())] if buf.getvalue() else [])+current
 print(buf.getvalue())
p.write_text(json.dumps(n,ensure_ascii=False,indent=1)+'\n',encoding='utf-8')
print(ns['summary'].to_string())

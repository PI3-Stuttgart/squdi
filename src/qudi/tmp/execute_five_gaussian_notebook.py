from pathlib import Path
import json,sys,io,contextlib,base64
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import IPython.display
path=Path('jupyternotebooks/Qinu_stuff/self_hom_analysis.ipynb')
nb=json.loads(path.read_text(encoding='utf-8')); scope={}; captured=[]
def display(*items):
 for item in items:
  if isinstance(item,plt.Figure):
   buf=io.BytesIO();item.savefig(buf,format='png',dpi=120,bbox_inches='tight')
   captured.append(dict(output_type='display_data',metadata={},data={'image/png':base64.b64encode(buf.getvalue()).decode()}))
  elif hasattr(item,'_repr_html_'):
   captured.append(dict(output_type='display_data',metadata={},data={'text/html':item._repr_html_(),'text/plain':str(item)}))
  else:captured.append(dict(output_type='stream',name='stdout',text=str(item)+'\n'))
IPython.display.display=display
number=0
for c in nb['cells']:
 if c['cell_type']!='code':continue
 if 'DATA_DIR = ' not in ''.join(c['source']) and 'FIVE_GAUSSIAN_OFFSETS_NS' not in ''.join(c['source']):continue
 number+=1;captured=[];out=io.StringIO()
 with contextlib.redirect_stdout(out):exec(compile(''.join(c['source']),f'cell_{number}','exec'),scope)
 if out.getvalue():captured.append(dict(output_type='stream',name='stdout',text=out.getvalue()))
 c['execution_count']=number;c['outputs']=captured
path.write_text(json.dumps(nb,indent=1),encoding='utf-8')
print('Executed notebook successfully against its configured data; outputs embedded.')

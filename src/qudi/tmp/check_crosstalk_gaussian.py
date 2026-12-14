import os,json,pathlib
os.environ['MPLBACKEND']='Agg'
n=json.loads(pathlib.Path('jupyternotebooks/Qinu_stuff/optical_crosstalk_analysis.ipynb').read_text(encoding='utf-8'));ns={}
exec(''.join(n['cells'][1]['source']),ns);ns['SAVE_OUTPUT']=False
for i in [2,3]:exec(''.join(n['cells'][i]['source']),ns)
print('GAUSSIAN RESULTS',ns['gaussian_fit_summary'].to_dict('records'))
ns['fig_overlay'].savefig('tmp/crosstalk_gaussian_overlay.png',dpi=140,bbox_inches='tight')

import ast,json,tempfile,os
from pathlib import Path
from collections import OrderedDict
from types import SimpleNamespace as NS
from unittest.mock import Mock
os.environ['MPLBACKEND']='Agg'
import numpy as np
import matplotlib.pyplot as plt
root=Path.cwd()
script=root/'UserScripts/Qinu/SSR_assignment_calibration.py'
tree=ast.parse(script.read_text(encoding='utf-8'))
settings=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='settings')
counter=Mock()
nuclear=NS(setup_parameters=NS(ssr=NS(init_threshold=1,threshold=1),csr=NS(csr_threshold=5)),queue=NS(gated_counter=counter))
ns=dict(np=np,OrderedDict=OrderedDict,nuclear=nuclear,meas_code='',sch=NS(settings=Mock()),ret_ret_mcas=lambda p:None)
exec(compile(ast.Module(body=[settings],type_ignores=[]),'<settings>','exec'),ns)
ns['settings']()
assert counter.set_n_values.call_args.kwargs['n_values']==7000
assert nuclear.parameters['Init_state'][0]==['e1','e2']
nb=json.loads((root/'jupyternotebooks/Qinu_stuff/SSR_assignment_calibration.ipynb').read_text(encoding='utf-8'))
for c in nb['cells']:
    if c['cell_type']=='code': compile(''.join(c['source']),'<notebook>','exec')
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp); rows=[]
    # e1: 80 correct first-bright, 10 wrong second-bright, 10 inconclusive.
    # e2: 90 correct second-bright, 5 wrong first-bright, 5 inconclusive.
    for state,patterns in [('e1',[(2,2,80),(0,2,10),(0,0,10)]),('e2',[(0,2,90),(2,0,5),(0,0,5)])]:
        x=np.array([[0,a,6,0,a,b,6] for a,b,n in patterns for _ in range(n)])
        np.save(d/f'{state}.npy',x.ravel())
        rows.append(dict(trace=f'{state}.npy',Init_state=state,SSR_state='e1',init_check_duration_ns=300000,first_ssr_duration_ns=300000,second_ssr_duration_ns=300000))
    (d/'results.json').write_text(json.dumps(dict(data=rows)))
    (d/'setup_parameters.json').write_text(json.dumps(dict(parameters=dict(ssr=dict(init_threshold=1),csr=dict(csr_threshold=5)))))
    env={}
    for i,c in enumerate(nb['cells']):
        if c['cell_type']!='code':continue
        source=''.join(c['source'])
        if 'REPLACE_WITH_RUN_FOLDER' in source:
            exec(source,env);env['DATA_DIR']=d;env['SAVE_OUTPUTS']=True
        else:exec(source,env)
    single=env['results']['Single binary'][1]
    pair=env['results']['Pair priority'][1]
    assert np.allclose(single,[[.8,.05],[.2,.95],[0,0]])
    assert np.allclose(pair,[[.8,.05],[.1,.9],[.1,.05]])
    assert np.allclose(env['results']['Pair priority'][2].sum(axis=0),1)
    # Reverse order and selection rejection: always preserve per-input normalization.
    samples=env['samples'];samples['e1'][0,3]=1
    r=env['assignment_statistics'](samples,'Pair priority','e2',1,1,lambda x,p:x[:,3]<1)
    assert np.allclose(r[2].sum(axis=0),1)
    assert r[0][3,0]==1
    import shutil
    shutil.rmtree(env['out'])
plt.close('all')
print('PASS: script settings, seven gates, notebook end-to-end, priority/binary matrices, reverse order and rejection normalization')

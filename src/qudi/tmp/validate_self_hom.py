from pathlib import Path
import json, ast, importlib.util
import numpy as np
p=Path('jupyternotebooks/Qinu_stuff/self_hom_analysis.ipynb')
nb=json.loads(p.read_text())
for i,c in enumerate(nb['cells']):
 if c['cell_type']=='code': ast.parse(''.join(c['source']))
spec=importlib.util.spec_from_file_location('hom','logic/self_hom_analysis.py')
hom=importlib.util.module_from_spec(spec);spec.loader.exec_module(hom)
folder=Path('tmp/self_hom_validation'); raw=folder/'hom_raw';raw.mkdir(parents=True,exist_ok=True)
rng=np.random.default_rng(4)
for spacing in [56,88]:
 n=10000; ids_a=[];ids_b=[];times_a=[];times_b=[]
 for trial in range(n):
  for pulse in [0,spacing]:
   if rng.random()<.3:
    delay=342+pulse+rng.choice([0,56])+rng.exponential(5)
    if rng.random()<.5:ids_a.append(trial);times_a.append(round(delay*1000))
    else:ids_b.append(trial);times_b.append(round(delay*1000))
 meta=dict(format='self-hom-two-detector',status='complete',detector_channels=[2,3],shots=n,pulse_spacing_ns=spacing,duration_s=10.)
 np.savez(raw/f'{spacing}.npz',metadata_json=json.dumps(meta),a_shot=ids_a,a_delay_ps=times_a,b_shot=ids_b,b_delay_ps=times_b)
result=hom.analyse_run(folder,bin_width_ns=2,first_short_peak_ns=342)
hom.save_analysis(result,folder/'plots')
print('Notebook cells parse; synthetic figure exported. Synthetic data only, not experiment.')

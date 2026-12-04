import json
from pathlib import Path
cells=[]
def md(s):cells.append(dict(cell_type='markdown',metadata={},source=s.splitlines(True)))
def code(s):cells.append(dict(cell_type='code',metadata={},source=s.splitlines(True),execution_count=None,outputs=[]))
md('''# Single-pulse SSR: power and duration calibration
For the **three-count** version of `SSR_assignment_calibration.py`. Earlier seven-count runs belong in `SSR_assignment_calibration.ipynb`.

Binary decision: counts >= threshold means the addressed state; otherwise the other state. Fidelity = equal-weight mean of correct assignment for prepared e1 and e2. Preparation is assumed perfect; preparation/check errors are included. No SSR-brightness rejection. Default analysis uses all trials without initialization/charge cuts.

Power is calibrated nW; duration is the full counted optical pulse. Preparation, check and CSR powers are fixed. An opposite-state initialization check remains part of the preparation history and can disturb the spin. Match this history when applying the calibration.''')
code('''from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from IPython.display import display

DATA_DIR = Path('F:/Data/NuclearOps/Qinu/SSR_assignment_calibration/REPLACE_WITH_NEW_RUN_FOLDER')
SSR_STATE = 'e1'
THRESHOLD = 1 # bright >= this photon count; same threshold for all settings
VALIDATION_FRACTION = 0.2 # reserve the latest sweeps, never use them to select the optimum
INIT_CHECK_DURATION_NS = 300_000
APPLY_INIT_CUT = False
APPLY_CSR_CUT = False
FIXED_SETTINGS = {} # additional field settings if enabled in the script
SAVE_OUTPUTS = True
''')
code('''rows=pd.DataFrame(json.loads((DATA_DIR/'results.json').read_text(encoding='utf-8'))['data'])
setup=json.loads((DATA_DIR/'setup_parameters.json').read_text(encoding='utf-8'))['parameters']
required={'trace','sweeps','Init_state','SSR_state','ssr_power_nw','ssr_duration_ns','init_check_duration_ns'}
if not required.issubset(rows): raise ValueError('This notebook requires the NEW three-count power/duration run')
if SSR_STATE not in ('e1','e2'): raise ValueError('Invalid SSR state')
if not isinstance(THRESHOLD,(int,np.integer)) or THRESHOLD<1: raise ValueError('Use a positive integer threshold')
if not 0<VALIDATION_FRACTION<1: raise ValueError('Validation fraction must lie between zero and one')
rows=rows.loc[rows.SSR_state.eq(SSR_STATE)&rows.init_check_duration_ns.eq(INIT_CHECK_DURATION_NS)].copy()
for key,value in FIXED_SETTINGS.items():
    if key in required: raise ValueError('Use explicit notebook settings; retain both preparations and all powers/durations')
    rows=rows.loc[rows[key].eq(value)]
for key in ('B_phi','B_theta','B_amp','click_channel'):
    if key in rows and rows[key].nunique(dropna=False)>1: raise ValueError(f'Select one {key}')
if rows.empty or set(rows.Init_state)!={'e1','e2'}: raise ValueError('Both preparations required')
if rows.trace.duplicated().any(): raise ValueError('Duplicate trace files')
sweeps=sorted(rows.sweeps.unique())
if len(sweeps)<2: raise ValueError('Acquire at least two complete sweeps for independent validation')
n_validation=max(1,int(np.ceil(len(sweeps)*VALIDATION_FRACTION)))
validation_sweeps=set(sweeps[-n_validation:])
records=[];samples={}
for row in rows.itertuples(index=False):
    raw=np.load(DATA_DIR/row.trace,allow_pickle=False)
    if raw.ndim!=1 or not raw.size or raw.size%3: raise ValueError(f'Invalid three-count trace {row.trace}')
    x=raw.reshape(-1,3)
    if not np.isfinite(x).all() or (x<0).any() or not (x==np.floor(x)).all(): raise ValueError('Invalid counts')
    valid=np.ones(len(x),dtype=bool)
    if APPLY_INIT_CUT:valid &= x[:,0]<setup['ssr']['init_threshold']
    if APPLY_CSR_CUT:valid &= x[:,2]>setup['csr']['csr_threshold']
    split='validation' if row.sweeps in validation_sweeps else 'training'
    bright=x[:,1]>=THRESHOLD
    correct=bright if row.Init_state==SSR_STATE else ~bright
    records.append(dict(power_nw=row.ssr_power_nw,duration_ns=row.ssr_duration_ns,state=row.Init_state,split=split,
        raw=len(x),selected=int(valid.sum()),correct=int((correct&valid).sum()),sweep=row.sweeps))
    samples.setdefault((row.ssr_power_nw,row.ssr_duration_ns,row.Init_state,split),[]).append(x[valid,1])
records=pd.DataFrame(records)
print('Training sweeps:',[s for s in sweeps if s not in validation_sweeps],'; validation sweeps:',sorted(validation_sweeps))
print('Cuts: initialization',APPLY_INIT_CUT,'; final CSR',APPLY_CSR_CUT,'; bright >=',THRESHOLD)
''')
code('''def summarize(records):
    output=[]
    for (power,duration,split),group in records.groupby(['power_nw','duration_ns','split']):
        g=group.groupby('state')[['raw','selected','correct']].sum()
        if set(g.index)!={'e1','e2'} or (g.selected<=0).any(): continue
        p=g.correct/g.selected
        se=.5*np.sqrt(np.sum(p*(1-p)/g.selected))
        output.append(dict(power_nw=power,duration_ns=duration,split=split,
            fidelity=.5*p.sum(),standard_error=se,e1_fidelity=p['e1'],e2_fidelity=p['e2'],
            success_selected=1.,success_raw=np.mean(g.selected/g.raw),
            e1_trials=int(g.loc['e1','selected']),e2_trials=int(g.loc['e2','selected'])))
    return pd.DataFrame(output)
summary=summarize(records)
if summary.empty: raise ValueError('No complete settings with both preparations')
training=summary.loc[summary.split.eq('training')].copy()
validation=summary.loc[summary.split.eq('validation')].copy()
if training.empty:raise ValueError('No training settings')
# Ties favor shorter readout, then lower power. Validation never selects the winner.
best=training.sort_values(['fidelity','duration_ns','power_nw'],ascending=[False,True,True]).iloc[0]
best_power=float(best.power_nw);best_duration=int(best.duration_ns)
print(f'Training-selected setting: {best_power:g} nW, {best_duration/1000:g} us, bright >= {THRESHOLD}')
display(summary.sort_values(['split','fidelity'],ascending=[True,False]).round(5))
''')
md('''## Training maps
Fidelity is the probability of correctly reporting each input, averaged equally. Success/selected is 100% because every selected shot receives a binary answer. Success/raw is reduced only if optional initialization/CSR cuts are enabled. Empty settings remain blank. Error bars below are binomial standard errors; drift can produce additional uncertainty.''')
code('''fig,axes=plt.subplots(1,3,figsize=(16,5),constrained_layout=True)
for ax,metric,title in zip(axes,['fidelity','e1_fidelity','e2_fidelity'],['Balanced fidelity','Prepared e1: correct','Prepared e2: correct']):
    grid=training.pivot(index='power_nw',columns='duration_ns',values=metric).sort_index().sort_index(axis=1)
    im=ax.imshow(100*grid.to_numpy(),origin='lower',aspect='auto',vmin=50,vmax=100,cmap='viridis')
    for i in range(len(grid.index)):
        for j in range(len(grid.columns)):
            v=grid.iloc[i,j]
            if np.isfinite(v):ax.text(j,i,f'{100*v:.1f}',ha='center',va='center',color='white',fontsize=8)
    ax.set(xticks=range(len(grid.columns)),xticklabels=[f'{v/1000:g}' for v in grid.columns],yticks=range(len(grid.index)),yticklabels=[f'{v:g}' for v in grid.index],xlabel='Duration (us)',ylabel='Probe power (nW)',title=title+' (%)')
    fig.colorbar(im,ax=ax,label='%')
fig.suptitle('Training data; binary assignment success/selected = 100%')
plt.show()
fig,ax=plt.subplots(figsize=(8,5),constrained_layout=True)
for power,g in training.groupby('power_nw'):
    g=g.sort_values('duration_ns')
    ax.errorbar(g.duration_ns/1000,100*g.fidelity,yerr=100*g.standard_error,marker='o',label=f'{power:g} nW')
ax.set(xlabel='Duration (us)',ylabel='Balanced fidelity (%)',title='Power/duration comparison; binary success/selected = 100%');ax.legend();plt.show()
''')
md('''## Best training setting: independent validation
This cell uses only held-out later sweeps for its final matrix and fidelity. It does not choose a new winner on validation data. Repeat the selected setting in a fresh acquisition before adopting it. A large training/validation difference can indicate drift or selection bias.''')
code('''chosen=validation.loc[validation.power_nw.eq(best_power)&validation.duration_ns.eq(best_duration)]
if chosen.empty: raise ValueError('Best training setting has no complete validation data yet; wait for both preparations')
v=chosen.iloc[0]
print(f'USE: SSR state {SSR_STATE}, power {best_power:g} nW, duration {best_duration/1000:g} us, bright >= {THRESHOLD}')
print(f"Held-out balanced fidelity: {100*v.fidelity:.2f} +/- {100*v.standard_error:.2f}% (statistical standard error)")
print(f"Correct e1: {100*v.e1_fidelity:.2f}%; correct e2: {100*v.e2_fidelity:.2f}%")
print(f"Assignment success/selected: 100%; acceptance/raw: {100*v.success_raw:.2f}%")
g=records.loc[records.power_nw.eq(best_power)&records.duration_ns.eq(best_duration)&records.split.eq('validation')].groupby('state')[['selected','correct']].sum()
matrix=np.array([[v.e1_fidelity,1-v.e2_fidelity],[1-v.e1_fidelity,v.e2_fidelity]])
display(pd.DataFrame(matrix,index=['answer e1','answer e2'],columns=['prepared e1','prepared e2']))
fig,axes=plt.subplots(1,2,figsize=(11,4),constrained_layout=True)
axes[0].imshow(matrix,vmin=0,vmax=1,cmap='Blues')
for i in range(2):
    for j in range(2):axes[0].text(j,i,f'{100*matrix[i,j]:.2f}%',ha='center',va='center')
axes[0].set(xticks=[0,1],xticklabels=['e1','e2'],yticks=[0,1],yticklabels=['e1','e2'],xlabel='Prepared state',ylabel='Reported state',title=f'Validation fidelity {100*v.fidelity:.2f}%\\nSuccess/selected 100%, acceptance/raw {100*v.success_raw:.2f}%')
for state in ('e1','e2'):
    x=np.concatenate(samples[(best_power,best_duration,state,'validation')])
    axes[1].hist(x,bins=np.arange(int(x.max())+2)-.5,weights=np.ones(len(x))/len(x),histtype='step',label=f'prepared {state}, N={len(x)}')
axes[1].axvline(THRESHOLD-.5,color='k',ls=':');axes[1].set(xlabel='Photons',ylabel='Probability per count bin',title=f'{best_power:g} nW, {best_duration/1000:g} us; bright >= {THRESHOLD}');axes[1].legend()
plt.show()
if SAVE_OUTPUTS:
    out=Path.cwd()/f'SSR_power_duration_{DATA_DIR.name}_{SSR_STATE}_threshold{THRESHOLD}'
    out.mkdir(exist_ok=True)
    summary.to_csv(out/'all_settings.csv',index=False)
    pd.DataFrame(matrix,index=['e1','e2'],columns=['e1','e2']).to_csv(out/'best_validation_matrix.csv')
    fig.savefig(out/'best_validation.png',dpi=180)
    (out/'settings.json').write_text(json.dumps(dict(data_dir=str(DATA_DIR),ssr_state=SSR_STATE,power_nw=best_power,duration_ns=best_duration,threshold=THRESHOLD,init_check_duration_ns=INIT_CHECK_DURATION_NS,apply_init_cut=APPLY_INIT_CUT,apply_csr_cut=APPLY_CSR_CUT,validation_sweeps=[int(s) for s in sorted(validation_sweeps)],fixed_settings=FIXED_SETTINGS),indent=2))
    print('Saved:',out.resolve())
''')
nb=dict(cells=cells,metadata=dict(kernelspec=dict(display_name='Python 3',language='python',name='python3'),language_info=dict(name='python',version='3.12')),nbformat=4,nbformat_minor=5)
Path('jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb').write_text(json.dumps(nb,indent=1),encoding='utf-8')

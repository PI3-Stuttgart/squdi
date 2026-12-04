import json
from pathlib import Path
cells=[]
def md(s): cells.append(dict(cell_type='markdown',metadata={},source=s.splitlines(True)))
def code(s): cells.append(dict(cell_type='code',metadata={},source=s.splitlines(True),outputs=[],execution_count=None))
md('''# Single and consecutive opposite-state SSR calibration
Run `UserScripts/Qinu/SSR_assignment_calibration.py`, then select its saved folder below. Each repetition has TWO separately initialized trials: single probe and paired probes. Both known inputs are recorded. Preparation is assumed perfect; probabilities refer to preparation labels and include initialization/check errors.

Columns = prepared e1/e2; rows = reported e1/e2/inconclusive. No selection on readout brightness. The initialization check can disturb the prepared state. Match powers, timing, field and check history to your photon experiment before transferring this calibration.''')
code(r'''from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from IPython.display import display
DATA_DIR = Path('F:/Data/NuclearOps/Qinu/SSR_assignment_calibration/REPLACE_WITH_RUN_FOLDER')
FIRST_STATE = 'e1'
DURATIONS_NS = (300_000,300_000,300_000) # init check, first/single, second
THRESHOLD_FIRST = 1 # bright means >= threshold
THRESHOLD_SECOND = 1
APPLY_INIT_CUT = False
APPLY_CSR_CUT = False
INITIAL_MAX = None # None: saved threshold, counts < limit
FINAL_MIN = None # None: saved threshold, counts > limit
FIXED_SETTINGS = {} # additional swept parameters, e.g. {'B_amp':132}
SAVE_OUTPUTS = True
''')
code('''duration_columns = ['init_check_duration_ns','first_ssr_duration_ns','second_ssr_duration_ns']
rows = pd.DataFrame(json.loads((DATA_DIR/'results.json').read_text(encoding='utf-8'))['data'])
setup = json.loads((DATA_DIR/'setup_parameters.json').read_text(encoding='utf-8'))['parameters']
if FIRST_STATE not in ('e1','e2'): raise ValueError('Invalid first state')
for t in (THRESHOLD_FIRST,THRESHOLD_SECOND):
    if not isinstance(t,(int,np.integer)) or t<1: raise ValueError('Use positive integer thresholds')
rows = rows.loc[rows.SSR_state.eq(FIRST_STATE)].copy()
for key,value in zip(duration_columns,DURATIONS_NS): rows=rows.loc[rows[key].eq(value)]
for key,value in FIXED_SETTINGS.items():
    if key in ['Init_state','SSR_state',*duration_columns]: raise ValueError('Use explicit controls')
    rows=rows.loc[rows[key].eq(value)]
for key in ('B_phi','B_theta','B_amp','click_channel'):
    if key in rows and rows[key].nunique(dropna=False)>1: raise ValueError(f'Select one {key} in FIXED_SETTINGS')
if rows.empty or set(rows.Init_state)!={'e1','e2'}: raise ValueError('Both input preparations required')
if rows.trace.duplicated().any(): raise ValueError('Duplicate trace files')
initial_max=setup['ssr']['init_threshold'] if INITIAL_MAX is None else INITIAL_MAX
final_min=setup['csr']['csr_threshold'] if FINAL_MIN is None else FINAL_MIN
chunks={s:[] for s in ('e1','e2')}
for row in rows.itertuples(index=False):
    raw=np.load(DATA_DIR/row.trace,allow_pickle=False)
    if raw.ndim!=1 or not raw.size or raw.size%7: raise ValueError(f'Invalid seven-count trace {row.trace}')
    x=raw.reshape(-1,7)
    if not np.isfinite(x).all() or (x<0).any() or not (x==np.floor(x)).all(): raise ValueError('Invalid counts')
    chunks[row.Init_state].append(x)
samples={s:np.concatenate(v) for s,v in chunks.items()}
def valid_mask(x,paired):
    init,csr=(3,6) if paired else (0,2)
    valid=np.ones(len(x),dtype=bool)
    if APPLY_INIT_CUT: valid &= x[:,init]<initial_max
    if APPLY_CSR_CUT: valid &= x[:,csr]>final_min
    return valid
print('Raw trials per protocol:',{s:len(v) for s,v in samples.items()})
print('Init cut:',initial_max if APPLY_INIT_CUT else 'disabled','CSR cut:',final_min if APPLY_CSR_CUT else 'disabled')
''')
md('''## Distributions, including zero photons
The second paired probe measures a state disturbed by the first. A bright second probe alone does not prove the original spin was in that state.''')
code('''fig,axes=plt.subplots(1,3,figsize=(15,4),constrained_layout=True)
for ax,gate,paired,title,t in zip(axes,[1,4,5],[False,True,True],['Single','Pair first','Pair opposite'],[THRESHOLD_FIRST,THRESHOLD_FIRST,THRESHOLD_SECOND]):
    for state,x in samples.items():
        counts=x[valid_mask(x,paired),gate]
        if not len(counts): raise ValueError('No selected shots')
        ax.hist(counts,bins=np.arange(int(counts.max())+2)-.5,weights=np.ones(len(counts))/len(counts),histtype='step',label=f'{state}, N={len(counts)}')
    ax.axvline(t-.5,color='k',ls=':',label=f'bright >= {t}')
    ax.set(title=title,xlabel='Photons',ylabel='Probability per count bin');ax.legend()
plt.show()
''')
md('''## Rules and matrices
**Single binary:** bright ? first state; dark ? other state.

**Pair priority:** first bright ? first state, including both-bright; otherwise second bright ? other state; both dark ? inconclusive.

**Pair binary:** first bright ? first state; otherwise ? other state. This ignores the second count, providing a baseline from the paired acquisitions.

Correct/selected counts inconclusive shots as unsuccessful. Conditional fidelity = correct/assigned. Success = assigned/selected. Balanced values weight the two inputs equally. Label reliability answers “given this label, how often was it right?”, assuming equal input priors BEFORE cuts. This is different from input-specific fidelity.

The per-attempt matrix includes rejected shots. Selection-conditioned matrices include an inconclusive row. Single binary supplies the requested 2×2 matrix (its inconclusive row is zero).''')
code('''def assignment_statistics(samples,protocol,first_state,t1,t2,mask):
    other='e2' if first_state=='e1' else 'e1'
    labels=['e1','e2','inconclusive','rejected']
    counts=np.zeros((4,2),dtype=int)
    for j,state in enumerate(('e1','e2')):
        x=samples[state];paired=protocol!='Single binary'
        bright=x[:,4 if paired else 1]>=t1
        answer=np.where(bright,first_state,other).astype(object)
        if protocol=='Pair priority': answer[~bright & (x[:,5]<t2)]='inconclusive'
        answer[~mask(x,paired)]='rejected'
        counts[:,j]=[(answer==label).sum() for label in labels]
    raw=counts.sum(axis=0);selected=counts[:3].sum(axis=0);assigned=counts[:2].sum(axis=0)
    if (selected==0).any(): raise ValueError('Empty selected input')
    matrix=counts[:3]/selected
    per_attempt=counts/raw
    correct=np.diag(counts[:2]).astype(float)
    fidelity=np.divide(correct,assigned,out=np.full(2,np.nan),where=assigned>0)
    joint=.5*per_attempt[:2]
    precision=np.divide(np.diag(joint),joint.sum(axis=1),out=np.full(2,np.nan),where=joint.sum(axis=1)>0)
    metrics=dict(protocol=protocol,e1_correct_selected=correct[0]/selected[0],e2_correct_selected=correct[1]/selected[1],
        balanced_correct_selected=np.mean(correct/selected),e1_conditional_fidelity=fidelity[0],e2_conditional_fidelity=fidelity[1],
        e1_success=assigned[0]/selected[0],e2_success=assigned[1]/selected[1],balanced_success=np.mean(assigned/selected),
        balanced_success_raw=np.mean(assigned/raw),e1_label_reliability=precision[0],e2_label_reliability=precision[1],
        conclusive_accuracy_equal_raw_priors=np.trace(joint)/joint.sum() if joint.sum() else np.nan)
    return counts,matrix,per_attempt,metrics
protocols=['Single binary','Pair priority','Pair binary']
results={p:assignment_statistics(samples,p,FIRST_STATE,THRESHOLD_FIRST,THRESHOLD_SECOND,valid_mask) for p in protocols}
summary=pd.DataFrame([r[3] for r in results.values()]).set_index('protocol')
display((100*summary).round(2).rename_axis('All entries in %'))
fig,axes=plt.subplots(1,3,figsize=(15,5),constrained_layout=True)
for ax,(p,(_,m,_,v)) in zip(axes,results.items()):
    ax.imshow(m,vmin=0,vmax=1,cmap='Blues')
    for i in range(3):
        for j in range(2): ax.text(j,i,f'{100*m[i,j]:.2f}%',ha='center',va='center')
    ax.set(xticks=[0,1],xticklabels=['e1','e2'],yticks=[0,1,2],yticklabels=['e1','e2','inconclusive'],xlabel='Prepared input',ylabel='Reported outcome',
           title=f"{p}\\nCorrect/selected {100*v['balanced_correct_selected']:.2f}%\\nSuccess/selected {100*v['balanced_success']:.2f}%")
plt.show()
for p,(counts,m,attempt,v) in results.items():
    print(p,'per-attempt matrix:')
    display(pd.DataFrame(attempt,index=['e1','e2','inconclusive','rejected'],columns=['prepared e1','prepared e2']))
if SAVE_OUTPUTS:
    out=Path.cwd()/f"SSR_assignment_{DATA_DIR.name}_{FIRST_STATE}_{'_'.join(map(str,DURATIONS_NS))}_t{THRESHOLD_FIRST}_{THRESHOLD_SECOND}"
    out.mkdir(exist_ok=True)
    summary.to_csv(out/'metrics_fractions.csv')
    for p,(counts,m,attempt,v) in results.items():
        name=p.lower().replace(' ','_')
        pd.DataFrame(m,index=['e1','e2','inconclusive'],columns=['e1','e2']).to_csv(out/f'{name}_selected_matrix.csv')
        pd.DataFrame(attempt,index=['e1','e2','inconclusive','rejected'],columns=['e1','e2']).to_csv(out/f'{name}_per_attempt_matrix.csv')
        pd.DataFrame(counts,index=['e1','e2','inconclusive','rejected'],columns=['e1','e2']).to_csv(out/f'{name}_counts.csv')
    (out/'settings.json').write_text(json.dumps(dict(data_dir=str(DATA_DIR),first_state=FIRST_STATE,durations_ns=DURATIONS_NS,threshold_first=THRESHOLD_FIRST,threshold_second=THRESHOLD_SECOND,apply_init_cut=APPLY_INIT_CUT,apply_csr_cut=APPLY_CSR_CUT,initial_max=initial_max,final_min=final_min,fixed_settings=FIXED_SETTINGS),indent=2))
    fig.savefig(out/'assignment_matrices.png',dpi=180)
    print('Saved:',out.resolve())
''')
md('''Change thresholds in the first code cell and rerun. Validate thresholds chosen from these data on fresh acquisitions or separate sweeps. For binary population correction use p_measured = M @ p_true; estimate physical probabilities with a constrained fit. Correction improves ensemble estimates, not certainty about individual shots. For paired readout retain the inconclusive outcome and input-dependent acceptance. No automatic threshold optimization or fidelity inflation is applied.''')
nb=dict(cells=cells,metadata=dict(kernelspec=dict(display_name='Python 3',language='python',name='python3'),language_info=dict(name='python',version='3.12')),nbformat=4,nbformat_minor=5)
Path('jupyternotebooks/Qinu_stuff/SSR_assignment_calibration.ipynb').write_text(json.dumps(nb,indent=1),encoding='utf-8')

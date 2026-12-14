import json
from pathlib import Path
cells=[]
def md(s):cells.append(dict(cell_type='markdown',metadata={},source=s.splitlines(True)))
def code(s):cells.append(dict(cell_type='code',metadata={},source=s.splitlines(True),execution_count=None,outputs=[]))
md('''# MW pulse calibration: preparation contrast versus Rabi period
Plots `abs(mean(result_0 | init e1) - mean(result_0 | init e2))` for the specified run, separately for pi/2 and pi gates when present. The x-axis is the saved full `Rabi_period` in ns, not the individual gate duration.

**Best:** pi/2 minimizes the difference (equal measured populations); pi maximizes the difference (state inversion contrast). This is a population diagnostic, not a complete gate-fidelity estimate: equal outputs can also arise from loss of coherence.

**Overshoot:** one measured Rabi-period setting above the optimum by default. This is a longer programmed pulse; no unmeasured point is invented if the optimum is at the upper boundary. Change `OVERSHOOT_STEPS` below to mark another higher point. No tracker settings are modified.''')
code('''from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from IPython.display import display

DATA_DIR = Path(r'F:\\Data\\NuclearOps\\Qinu\\MW_pulse_calibration\\20261119-h15m18s40_MW_pulse_calibration')
FIXED_SETTINGS = {'MW_amp':94,'SSR_state':'e1','axis':'x'}
SWEEP_RANGE = None # inclusive (first,last), or None
DROP_SWEEPS = []
OVERSHOOT_STEPS = 1 # next longer measured Rabi period
REQUIRE_COMPLETE_SWEEPS = True # same fully paired sweeps at every period, separately per gate
SAVE_OUTPUTS = True
OUTPUT_DIR = None # defaults to a named folder beneath the notebook working directory
''')
code('''rows=pd.DataFrame(json.loads((DATA_DIR/'results.json').read_text(encoding='utf-8'))['data'])
required={'Rabi_period','init_state','gate','result_0','events','sweeps'}
if not required.issubset(rows):raise ValueError(f'Missing columns: {required-set(rows)}')
for key,value in FIXED_SETTINGS.items():rows=rows.loc[rows[key].eq(value)]
if SWEEP_RANGE is not None:rows=rows.loc[rows.sweeps.between(*SWEEP_RANGE)]
rows=rows.loc[~rows.sweeps.isin(DROP_SWEEPS)].copy()
for key in ('MW_amp','SSR_state','axis','click_channel','cooldown_time','mw_mixing_frequency','local_oscillator_freq'):
    if key in rows and rows[key].nunique(dropna=False)>1:raise ValueError(f'Select one {key} in FIXED_SETTINGS')
rows=rows.loc[rows.init_state.isin(['e1','e2']) & rows.gate.isin(['pi/2','pi'])].copy()
rows['result_0']=pd.to_numeric(rows.result_0,errors='coerce')
rows['events']=pd.to_numeric(rows.events,errors='coerce')
valid=np.isfinite(rows.result_0)&rows.result_0.between(0,1)&np.isfinite(rows.events)&rows.events.gt(0)
print(f'Loaded {len(rows)} matching acquisitions; excluding {int((~valid).sum())} with missing/invalid results or zero accepted events.')
rows=rows.loc[valid].copy()
if rows.empty:raise ValueError('No valid acquisitions')
if rows.duplicated(['gate','Rabi_period','sweeps','init_state']).any():raise ValueError('Duplicate preparation within a sweep/period; choose fixed settings')
print('Gates currently saved:',', '.join(sorted(rows.gate.unique())))
''')
code('''def summarize_pulse_contrast(rows, require_complete_sweeps=True):
    summaries=[];audit=[]
    for gate,group in rows.groupby('gate',sort=False):
        periods=sorted(group.Rabi_period.unique())
        pairs=group.pivot(index=['sweeps','Rabi_period'],columns='init_state',values='result_0')
        if not {'e1','e2'}.issubset(pairs):continue
        paired=pairs[['e1','e2']].notna().all(axis=1)
        paired_index=pairs.index[paired]
        if require_complete_sweeps:
            counts=pd.Series(1,index=paired_index).groupby(level='sweeps').sum()
            complete=counts.index[counts.eq(len(periods))]
            paired_index=paired_index[paired_index.get_level_values('sweeps').isin(complete)]
        keep=pd.MultiIndex.from_frame(group[['sweeps','Rabi_period']]).isin(paired_index)
        retained=group.loc[keep]
        audit.append(dict(gate=gate,retained_acquisitions=len(retained),excluded_unpaired_or_incomplete=len(group)-len(retained),
                          retained_sweeps=sorted(retained.sweeps.unique().tolist())))
        for period,g in retained.groupby('Rabi_period'):
            values={};errors={};events={}
            for state in ('e1','e2'):
                a=g.loc[g.init_state.eq(state)]
                events[state]=int(a.events.sum())
                values[state]=float(np.sum(a.result_0*a.events)/events[state])
                binomial=np.sqrt(values[state]*(1-values[state])/events[state])
                # Include between-sweep variation when it exceeds the counting-error estimate.
                sweep_sem=float(a.result_0.std(ddof=1)/np.sqrt(len(a))) if len(a)>1 else 0.
                errors[state]=max(binomial,sweep_sem)
            signed=values['e1']-values['e2']
            summaries.append(dict(gate=gate,Rabi_period=int(period),result_e1=values['e1'],result_e2=values['e2'],
                difference=abs(signed),signed_difference=signed,difference_se=float(np.hypot(errors['e1'],errors['e2'])),
                e1_events=events['e1'],e2_events=events['e2'],paired_sweeps=int(g.sweeps.nunique())))
    return pd.DataFrame(summaries),pd.DataFrame(audit)
summary,audit=summarize_pulse_contrast(rows,REQUIRE_COMPLETE_SWEEPS)
if summary.empty:raise ValueError('No complete e1/e2 preparation pairs yet; wait for additional data or select completed sweeps')
display(audit)
display(summary.sort_values(['gate','Rabi_period']).round(6))
''')
md('''## Best and one-step overshoot
Sweep averages are weighted by accepted event counts. Only paired preparations are compared. By default, the same complete sweeps are used at every period within each gate. Error bars propagate the two population standard errors; the larger of binomial counting error and observed sweep-to-sweep standard error is used for each input. Around zero, these are descriptive error bars, not a Gaussian confidence interval for the absolute value. Adjacent points may be statistically indistinguishable.

Rerun all cells to include newly saved pi data. Separate figures are generated automatically for each available gate.''')
code('''def plot_pulse_contrasts(summary, overshoot_steps=1):
    if not isinstance(overshoot_steps,(int,np.integer)) or overshoot_steps<1:
        raise ValueError('Overshoot steps must be a positive integer')
    figures={};recommendations=[]
    for gate in ('pi/2','pi'):
        g=summary.loc[summary.gate.eq(gate)].sort_values('Rabi_period').reset_index(drop=True)
        if g.empty:
            print(f'No {gate} data currently available; no figure generated.')
            continue
        best_index=int(g.difference.idxmin() if gate=='pi/2' else g.difference.idxmax())
        best=g.iloc[best_index]
        over_index=best_index+overshoot_steps
        overshoot=g.iloc[over_index] if over_index<len(g) else None
        fig,ax=plt.subplots(figsize=(9,5),constrained_layout=True)
        y=g.difference.to_numpy(dtype=float);se=g.difference_se.to_numpy(dtype=float)
        ax.errorbar(g.Rabi_period,y,yerr=np.vstack([np.minimum(y,se),se]),marker='o',capsize=4,
                    linewidth=1.8,color='C0',label='|e1 - e2|, descriptive +/-1 SE')
        ax.scatter([best.Rabi_period],[best.difference],s=220,marker='*',color='green',zorder=5,
                   label=f'Best: {int(best.Rabi_period)} ns, difference {best.difference:.4f}')
        ax.axvline(best.Rabi_period,color='green',ls=':',alpha=.65)
        ax.annotate(f'Best: {int(best.Rabi_period)} ns',xy=(best.Rabi_period,best.difference),
                    xytext=(8,18),textcoords='offset points',color='green',fontsize=10)
        if overshoot is not None:
            ax.scatter([overshoot.Rabi_period],[overshoot.difference],s=100,marker='D',color='C3',zorder=5,
                       label=f'Overshoot +{overshoot_steps}: {int(overshoot.Rabi_period)} ns, difference {overshoot.difference:.4f}')
            ax.axvline(overshoot.Rabi_period,color='C3',ls=':',alpha=.65)
        else:
            ax.text(.02,.96,'No higher measured period available for the overshoot marker.',transform=ax.transAxes,va='top',fontsize=9)
        criterion='minimum difference' if gate=='pi/2' else 'maximum difference'
        ax.set(xlabel='Rabi period (ns)',ylabel='abs(result_0 from init e1 - result_0 from init e2)',
               title=f'{gate} pulse: {criterion} | {DATA_DIR.name}')
        ax.set_xticks(g.Rabi_period);ax.set_ylim(bottom=0)
        ax.margins(x=.08,y=.22);ax.grid(alpha=.2);ax.legend(fontsize=9,loc='best')
        figures[gate]=fig
        recommendations.append(dict(gate=gate,criterion=criterion,best_Rabi_period_ns=int(best.Rabi_period),
            best_difference=float(best.difference),best_difference_se=float(best.difference_se),
            best_gate_duration_ns=float(best.Rabi_period)/(4 if gate=='pi/2' else 2),
            overshoot_Rabi_period_ns=int(overshoot.Rabi_period) if overshoot is not None else None,
            overshoot_difference=float(overshoot.difference) if overshoot is not None else None))
        plt.show()
    return figures,pd.DataFrame(recommendations)
figures,recommendations=plot_pulse_contrasts(summary,OVERSHOOT_STEPS)
display(recommendations)
if SAVE_OUTPUTS:
    out=Path(OUTPUT_DIR) if OUTPUT_DIR else Path.cwd()/f'MW_pulse_contrast_{DATA_DIR.name}'
    out.mkdir(parents=True,exist_ok=True)
    summary.to_csv(out/'preparation_contrast.csv',index=False)
    recommendations.to_csv(out/'best_and_overshoot.csv',index=False)
    for gate,fig in figures.items():
        name='pi_over_2' if gate=='pi/2' else 'pi'
        fig.savefig(out/f'{name}_preparation_contrast.png',dpi=180)
        fig.savefig(out/f'{name}_preparation_contrast.pdf')
    print('Saved:',out.resolve())
''')
nb=dict(cells=cells,metadata=dict(kernelspec=dict(display_name='Python 3',language='python',name='python3'),language_info=dict(name='python',version='3.12')),nbformat=4,nbformat_minor=5)
Path('jupyternotebooks/Qinu_stuff/MW_pulse_calibration_contrast.ipynb').write_text(json.dumps(nb,indent=1),encoding='utf-8')

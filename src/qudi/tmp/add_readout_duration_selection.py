import json
from pathlib import Path
p=Path('jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb')
nb=json.loads(p.read_text(encoding='utf-8'))
md=r'''## Choose a short, high-fidelity readout at one power

There is no unique optimum that simultaneously maximizes fidelity, minimizes state imbalance and minimizes time. We use a **minimax-inspired plateau rule**, applied only to training data:

\[
F_{\rm avg}=(F_{e1}+F_{e2})/2,\quad
\Delta F=|F_{e1}-F_{e2}|,\quad
F_{\rm worst}=\min(F_{e1},F_{e2})=F_{\rm avg}-\Delta F/2.
\]

1. Retain durations within `fidelity_tolerance_pp` percentage points of the best average fidelity at the requested power.
2. Among these, retain durations within `worst_tolerance_pp` percentage points of the best worse-state fidelity.
3. Choose the **shortest measured duration**. Exact duration ties favor better worse-state fidelity, then smaller state gap.

An optional `max_gap_pp` sets a hard limit on the e1/e2 gap. If no candidate meets it, the function reports that instead of silently relaxing it. No interpolation or unmeasured optimum is claimed. The tolerances are explicit engineering preferences, **not** confidence bounds or equivalence tests. Zero tolerances choose the exact measured optima before the duration tie-break.

The minimax criterion maximizes the smaller correct-detection probability: [D'Ariano, Sacchi & Kahn, *Minimax quantum state discrimination*, PRA 72, 032310 (2005), Sec. II](https://arxiv.org/pdf/quant-ph/0504048). Here we apply that principle to the already measured SSR settings; we are not optimizing an arbitrary quantum measurement as in that paper. The use of an average correct-assignment fidelity and a duration calibration also follows the SnV readout characterization in [Beukers et al., Fig. 2 and Sec. II](https://arxiv.org/html/2409.08977v2).

Validation is reported **after** the training-only choice and never used to select a duration. The chosen power is your input; do not repeatedly choose powers/tolerances from validation results and still treat them as an untouched test. Fidelities inherit the initialization/CSR cuts above; success/raw is also reported. A smaller gap alone does not prove better readout or higher posterior label reliability.
'''
source='''def choose_ssr_readout(summary, power_nw, fidelity_tolerance_pp=0.5,
                       worst_tolerance_pp=0.5, max_gap_pp=None, plot=True):
    """Choose shortest training duration on a near-optimal average/worse-state plateau.

    Tolerances and max_gap_pp are in percentage points, not fractional probabilities.
    Returns choice, candidate table, untouched validation result, and figure.
    """
    required={'power_nw','duration_ns','split','fidelity','e1_fidelity','e2_fidelity',
              'e1_trials','e2_trials','standard_error','success_raw'}
    if not required.issubset(summary):
        raise ValueError(f'Missing summary columns: {sorted(required-set(summary))}')
    if not np.isfinite(power_nw) or power_nw<=0:
        raise ValueError('Power must be positive and finite, in nW')
    for value in (fidelity_tolerance_pp,worst_tolerance_pp):
        if not np.isfinite(value) or not 0<=value<=100:
            raise ValueError('Tolerances must be between 0 and 100 percentage points')
    if max_gap_pp is not None and (not np.isfinite(max_gap_pp) or not 0<=max_gap_pp<=100):
        raise ValueError('max_gap_pp must be None or between 0 and 100')
    selected_power=summary.loc[np.isclose(summary.power_nw,power_nw,rtol=1e-9,atol=1e-9)].copy()
    candidates=selected_power.loc[selected_power.split.eq('training')].sort_values('duration_ns').copy()
    if candidates.empty:
        available=sorted(summary.loc[summary.split.eq('training'),'power_nw'].unique())
        raise ValueError(f'No complete training data at {power_nw:g} nW. Available powers: {available}')
    if candidates.duration_ns.duplicated().any():
        raise ValueError('Duplicate settings: select one SSR transition and fixed experimental setting first')
    numeric=candidates[['duration_ns','fidelity','e1_fidelity','e2_fidelity','e1_trials','e2_trials','standard_error','success_raw']].to_numpy(dtype=float)
    if not np.isfinite(numeric).all() or (candidates.duration_ns<=0).any() or (candidates[['e1_trials','e2_trials']]<=0).any().any():
        raise ValueError('Candidates require finite values, positive times and nonempty inputs')
    probabilities=candidates[['fidelity','e1_fidelity','e2_fidelity','success_raw']].to_numpy(dtype=float)
    if ((probabilities<0)|(probabilities>1)).any():raise ValueError('Fidelities/success must be fractions between zero and one')
    if not np.allclose(candidates.fidelity,(candidates.e1_fidelity+candidates.e2_fidelity)/2):
        raise ValueError('Summary fidelity must be the equal-weight mean of the two input fidelities')
    candidates['gap']=np.abs(candidates.e1_fidelity-candidates.e2_fidelity)
    candidates['worst_fidelity']=np.minimum(candidates.e1_fidelity,candidates.e2_fidelity)
    candidates['near_best_average']=candidates.fidelity>=candidates.fidelity.max()-fidelity_tolerance_pp/100-1e-12
    eligible=candidates.near_best_average.copy()
    if max_gap_pp is not None:eligible &= candidates.gap<=max_gap_pp/100+1e-12
    if not eligible.any():
        smallest=100*candidates.loc[candidates.near_best_average,'gap'].min()
        raise ValueError(f'No near-best-average setting meets the gap limit. Smallest available gap: {smallest:.2f} pp')
    best_worst=candidates.loc[eligible,'worst_fidelity'].max()
    candidates['eligible']=eligible & (candidates.worst_fidelity>=best_worst-worst_tolerance_pp/100-1e-12)
    choice=candidates.loc[candidates.eligible].sort_values(
        ['duration_ns','worst_fidelity','gap'],ascending=[True,False,True]).iloc[0].copy()
    validation=selected_power.loc[selected_power.split.eq('validation') & selected_power.duration_ns.eq(choice.duration_ns)].copy()
    if len(validation)>1:raise ValueError('Duplicate validation setting')
    print(f"Choose {power_nw:g} nW, {choice.duration_ns/1000:g} us, using training data only")
    print(f"Training: balanced {100*choice.fidelity:.2f}%, e1 {100*choice.e1_fidelity:.2f}%, "
          f"e2 {100*choice.e2_fidelity:.2f}%, gap {100*choice.gap:.2f} pp, worse state {100*choice.worst_fidelity:.2f}%")
    print(f"Training assignment success/selected: 100%; success/raw: {100*choice.success_raw:.2f}%")
    if validation.empty:
        print('Independent validation is not yet available for this choice.')
    else:
        v=validation.iloc[0]
        print(f"VALIDATION: balanced {100*v.fidelity:.2f} +/- {100*v.standard_error:.2f}% statistical SE; "
              f"e1 {100*v.e1_fidelity:.2f}%, e2 {100*v.e2_fidelity:.2f}%, "
              f"gap {100*abs(v.e1_fidelity-v.e2_fidelity):.2f} pp; success/raw {100*v.success_raw:.2f}%")
    fig=None
    if plot:
        fig,axes=plt.subplots(1,3,figsize=(16,5),constrained_layout=True)
        x=candidates.duration_ns.to_numpy(dtype=float)/1000
        f1=100*candidates.e1_fidelity.to_numpy(dtype=float)
        f2=100*candidates.e2_fidelity.to_numpy(dtype=float)
        axes[0].fill_between(x,np.minimum(f1,f2),np.maximum(f1,f2),alpha=.12,color='C0',label='e1/e2 range')
        axes[0].errorbar(x,100*candidates.fidelity,yerr=100*candidates.standard_error,
                         color='C0',marker='o',capsize=3,label='Balanced +/-1 SE')
        axes[0].plot(x,f1,'--^',color='C1',label='e1')
        axes[0].plot(x,f2,':s',color='C2',label='e2')
        axes[0].scatter([choice.duration_ns/1000],[100*choice.fidelity],marker='*',s=220,color='black',label='Selected',zorder=5)
        if not validation.empty:
            v=validation.iloc[0]
            axes[0].errorbar([v.duration_ns/1000],[100*v.fidelity],yerr=[100*v.standard_error],
                             color='C3',marker='D',capsize=5,label='Held-out validation')
        axes[0].set(ylabel='Assignment fidelity (%)',title='Fidelities and state range')
        axes[0].legend(fontsize=8)
        axes[1].plot(x,100*candidates.gap,'o-',color='C4',label='|e1 - e2|')
        axes[1].scatter([choice.duration_ns/1000],[100*choice.gap],marker='*',s=220,color='black',zorder=5)
        if max_gap_pp is not None:axes[1].axhline(max_gap_pp,color='k',ls=':',label='Gap limit')
        axes[1].set(ylabel='State-fidelity gap (percentage points)',title='Smaller is more balanced')
        axes[1].legend(fontsize=8)
        axes[2].plot(x,100*candidates.worst_fidelity,'o-',color='C5',label='Worse-state fidelity')
        allowed=candidates.loc[candidates.eligible]
        axes[2].scatter(allowed.duration_ns/1000,100*allowed.worst_fidelity,
                        s=100,facecolors='none',edgecolors='green',linewidths=2,label='Eligible plateau')
        axes[2].scatter([choice.duration_ns/1000],[100*choice.worst_fidelity],marker='*',s=220,color='black',label='Shortest eligible',zorder=5)
        axes[2].set(ylabel='min(e1 fidelity, e2 fidelity) (%)',title='Minimax-inspired criterion')
        axes[2].legend(fontsize=8)
        for ax in axes:
            ax.axvline(choice.duration_ns/1000,color='k',ls=':',alpha=.5)
            ax.set_xlabel('Readout duration (us)');ax.grid(alpha=.2)
        fig.suptitle(f"{power_nw:g} nW: choose {choice.duration_ns/1000:g} us | "
            f"Training balanced {100*choice.fidelity:.2f}%, gap {100*choice.gap:.2f} pp, "
            f"success/raw {100*choice.success_raw:.2f}%")
        plt.show()
    return dict(choice=choice,candidates=candidates,validation=validation,figure=fig)
'''
call='''# Edit the requested measured power and acceptable losses below.
# All tolerances are percentage points: 0.5 means a 0.5-point fidelity loss.
POWER_TO_CHOOSE_NW = 20.0
FIDELITY_TOLERANCE_PP = 0.5
WORST_STATE_TOLERANCE_PP = 0.5
MAX_STATE_GAP_PP = None # e.g. 10; None imposes no hard gap limit

readout_choice=choose_ssr_readout(summary,POWER_TO_CHOOSE_NW,
    fidelity_tolerance_pp=FIDELITY_TOLERANCE_PP,
    worst_tolerance_pp=WORST_STATE_TOLERANCE_PP,max_gap_pp=MAX_STATE_GAP_PP)
choice=readout_choice['choice']
columns=['duration_ns','fidelity','e1_fidelity','e2_fidelity','gap','worst_fidelity','success_raw','near_best_average','eligible']
display(readout_choice['candidates'][columns].round(5)) # fidelity/gap values in this table are fractions
if SAVE_OUTPUTS:
    selection_dir=Path.cwd()/f'SSR_duration_choice_{DATA_DIR.name}_{SSR_STATE}_power{POWER_TO_CHOOSE_NW:g}_threshold{THRESHOLD}'
    selection_dir.mkdir(exist_ok=True)
    readout_choice['figure'].savefig(selection_dir/'duration_choice.png',dpi=180)
    readout_choice['candidates'].to_csv(selection_dir/'training_candidates.csv',index=False)
    readout_choice['validation'].to_csv(selection_dir/'selected_validation.csv',index=False)
    (selection_dir/'choice.json').write_text(json.dumps(dict(data_dir=str(DATA_DIR),ssr_state=SSR_STATE,
        power_nw=POWER_TO_CHOOSE_NW,duration_ns=int(choice.duration_ns),threshold=THRESHOLD,
        fidelity_tolerance_pp=FIDELITY_TOLERANCE_PP,worst_tolerance_pp=WORST_STATE_TOLERANCE_PP,
        max_state_gap_pp=MAX_STATE_GAP_PP,apply_init_cut=APPLY_INIT_CUT,apply_csr_cut=APPLY_CSR_CUT,
        validation_fraction=VALIDATION_FRACTION,init_check_duration_ns=INIT_CHECK_DURATION_NS,
        fixed_settings=FIXED_SETTINGS),indent=2),encoding='utf-8')
    print('Saved selection:',selection_dir.resolve())
'''
for s in (source,call):compile(s,'<duration selection>','exec')
nb['cells'].extend([dict(cell_type='markdown',metadata={},source=md.splitlines(True))]+[dict(cell_type='code',metadata={},source=s.splitlines(True),outputs=[],execution_count=None) for s in (source,call)])
p.write_text(json.dumps(nb,indent=1,ensure_ascii=False),encoding='utf-8')

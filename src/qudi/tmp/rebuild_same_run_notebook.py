from pathlib import Path
import json
p=Path('jupyternotebooks/Qinu_stuff/self_hom_analysis.ipynb');n=json.loads(p.read_text());Path('tmp/self_hom_analysis_before_same_run.ipynb').write_text(json.dumps(n))
old=''.join(n['cells'][1]['source']);data_line=next(l for l in old.splitlines() if l.startswith('DATA_DIR ='))
cells=[]
def md(s):cells.append(dict(cell_type='markdown',metadata={},source=s.splitlines(True)))
def code(s):cells.append(dict(cell_type='code',metadata={},source=s.splitlines(True),execution_count=None,outputs=[]))
md('''# Self-HOM from one acquisition: middle-middle versus early-late
Only spacing-matched (56 ns) signal recordings are analysed. The 88 ns recordings and pooled GUI histogram are excluded. Each source-file list is frozen when this notebook loads the data.

The first photon taking the long arm and the second taking the short arm produces the middle overlap. The reverse routing produces distinguishable early-late photons. Both contain the same short-times-long transmission product.

We report the **raw path contrast**, $V=1-C_{MM}/(\\kappa C_{EL})$, assuming equal accepted path efficiencies ($\\kappa=1$). Both E-L detector assignments are summed. No background subtraction, purity correction, side-peak baseline assumption or independent colour normalization is applied. This is not a calibrated intrinsic indistinguishability; systematics can bias the result in either direction.
''')
code('''from pathlib import Path
import sys, json
from importlib import reload
from IPython.display import display
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
REPO = next(p for p in [Path.cwd(), *Path.cwd().parents] if (p/'logic/self_hom_analysis.py').is_file())
sys.path.insert(0,str(REPO/'logic'))
import self_hom_analysis, self_hom_same_run
reload(self_hom_analysis); reload(self_hom_same_run)
from self_hom_analysis import analyse_run
from self_hom_same_run import collect_pairs, estimate, plot_arrivals, plot_central, plot_train, plot_cut_scan

'''+data_line+'''
INTERFEROMETER_DELAY_NS = 56.
PHOTON_OFFSETS_NS = (1.5, 25.) # identical fluorescence gates after fitted laser centres
FIRST_SHORT_PEAK_NS = None
DETECTOR_OFFSETS_NS = (0., 0.)
PHASE_RANGE_NS = (0., 800.)
BIN_WIDTH_NS = 1.
GAUSSIAN_FIT_HALFWIDTH_NS = 3.
GAUSSIAN_FIT_BIN_NS = 0.2
OPTICAL_POWER_NW = None
GATE_PAIR_RATIO = 1. # kappa: assumed relative MM/EL acceptance, not fitted from coincidences
MAX_RESIDUAL_DIFFERENCE_NS = None # None: all gated pairs; e.g. 10. applies |delta t| <= 10 ns to BOTH
HOM_BIN_NS = 4.
WIDE_MAX_DELAY_NS = 6000.
WIDE_BIN_NS = 4.
SIDE_GROUP_HALFWIDTH_NS = 80.
OUTPUT_DIR = REPO/'jupyternotebooks/Qinu_stuff/self_hom_results/same_run'
OUTPUT_DIR.mkdir(parents=True,exist_ok=True)
''')
md('''## Load only the overlapping sequence
Gaussian-plus-decay fits locate the E, M and L laser origins for each detector. Their centres define fluorescence gates; prompt laser counts do not normalize the coincidence yields. Metadata from excluded recordings may be inspected to filter them, but their detector arrays are not analysed.
''')
code('''result = analyse_run(DATA_DIR, matched_only=True,
    interferometer_delay_ns=INTERFEROMETER_DELAY_NS, bin_width_ns=BIN_WIDTH_NS,
    phase_range_ns=PHASE_RANGE_NS, first_short_peak_ns=FIRST_SHORT_PEAK_NS,
    photon_offsets_ns=PHOTON_OFFSETS_NS, detector_offsets_ns=DETECTOR_OFFSETS_NS,
    gaussian_fit_halfwidth_ns=GAUSSIAN_FIT_HALFWIDTH_NS, gaussian_fit_bin_ns=GAUSSIAN_FIT_BIN_NS,
    optical_power_nw=OPTICAL_POWER_NW)
assert set(result['conditions']) == {'matched'}
item=result['conditions']['matched']
print(f"56 ns only: {len(result['source_files'])} complete recordings; {item['trials']:,} attempts")
display(result['summary'][['condition','pulse_spacing_ns','shots','duration_s']])
result['acquisitions'].to_csv(OUTPUT_DIR/'included_acquisitions.csv',index=False)
(OUTPUT_DIR/'source_files.json').write_text(json.dumps([str(p) for p in result['source_files']],indent=2))
display(plot_arrivals(result,OUTPUT_DIR))
''')
md('''## Same-attempt reference and aligned coincidence distributions
For each accepted click subtract its own fitted arrival-window centre. For a pair, $\\delta t=(t_B-\\mu_B)-(t_A-\\mu_A)$. Middle-middle uses M on both detectors; early-late uses (E on A, L on B) **plus** (L on A, E on B). Reference peaks are shifted, not reflected or duplicated. Attempt timestamps and IDs are retained.

Only pairs with identical attempt IDs contribute to the reported contrast. The same optional $|\\delta t|$ cut is applied to signal and reference. Their exposure is the same set of attempts, so $V=1-(C_{MM}/N)/(\\kappa C_{EL}/N)$.
''')
code('''pairs=collect_pairs(result,max_delay_ns=WIDE_MAX_DELAY_NS,bin_ns=WIDE_BIN_NS,cache_dir=OUTPUT_DIR/'cache')
report=estimate(pairs,MAX_RESIDUAL_DIFFERENCE_NS,GATE_PAIR_RATIO)
# Independent count check against the original E/M/L same-attempt matrix.
if MAX_RESIDUAL_DIFFERENCE_NS is None:
    matrix=item['window_matrix']
    assert report['overlap_pairs']==int(matrix[1,1])
    assert report['control_pairs']==int(matrix[0,2]+matrix[2,0])
print(f"M-M: {report['overlap_pairs']} pairs; E-L reference: {report['control_pairs']} pairs")
if report['value'] is not None:
    v=100*report['value'];up=100*(report['ci95_high']-report['value']);down=100*(report['value']-report['ci95_low'])
    print(f'Raw HOM contrast = {v:.1f}% (+{up:.1f}/-{down:.1f} percentage points), 95% counting uncertainty')
print('E-A / L-B:',report['early_a_late_b'],'; L-A / E-B:',report['late_a_early_b'])
print(report['uncertainty_note'])
(OUTPUT_DIR/'same_run_visibility.json').write_text(json.dumps(report,indent=2))
np.savez_compressed(OUTPUT_DIR/'same_attempt_aligned_lags.npz',**{k:v for k,v in pairs.items() if k.startswith('lags_')})
display(plot_central(pairs,report,HOM_BIN_NS,OUTPUT_DIR))
''')
md('''## Coincidence peak train: overlapping bars
The central bars are exact same-attempt counts with the selected residual-time cut. Side groups contain different-attempt pairs around integer multiples of the measured repetition period. They are contextual: CRC gaps and source correlations can affect their heights.

**One common display scale** is used for both colours: the mean E-L side-group area. Thus the ratio of the two central bars is unchanged. Blue and orange side peaks need not have equal means, because M contains two photon origins whereas E and L each contain one. No 0.5 baseline is assumed. The dashed line marks the measured central E-L reference.
''')
code('''fig_bars,peak_table=plot_train(pairs,report,OUTPUT_DIR,SIDE_GROUP_HALFWIDTH_NS,bar=True)
display(fig_bars)
fig_lines,_=plot_train(pairs,report,OUTPUT_DIR,SIDE_GROUP_HALFWIDTH_NS,bar=False)
display(fig_lines)
display(peak_table[peak_table.attempt_offset==0])
''')
md('''## Detection-time selection: contrast versus retained counts
The same cut $|\\delta t|\\le w$ is applied to both M-M and E-L pairs, in addition to the fluorescence gates. This follows the measured interfering/distinguishable comparison principle used by Delft, with an internal E-L path reference rather than a separate delayed run. A narrower cut may change contrast at the cost of counts; the curve is not an automatic optimisation. Intervals are 95% counting intervals and the nested points are correlated.
''')
code('''fig_cut,cut_table=plot_cut_scan(pairs,GATE_PAIR_RATIO,OUTPUT_DIR,
    max_halfwidth_ns=PHOTON_OFFSETS_NS[1]-PHOTON_OFFSETS_NS[0])
display(fig_cut)
display(cut_table.round(3))
''')
md('''## All window pairs and fluorescence balance
The matrix provides an independent accounting of all same-attempt pairs before the optional residual-time cut. E-L off-diagonal corners are the reference; the central M-M entry is the overlap signal. E-E and L-L are diagnostics, not background estimates. Singles below exclude the prompt laser and are diagnostics only; they do not replace pair counts or rescale the contrast.
''')
code('''matrix=item['window_matrix']
fig,ax=plt.subplots(figsize=(5.5,4.5),constrained_layout=True)
ax.imshow(matrix,cmap='Blues',vmin=0)
for (i,j),count in np.ndenumerate(matrix):
    ax.text(j,i,str(count),ha='center',va='center',color='white' if count>matrix.max()*.6 else '#222222')
ax.set(xticks=range(3),yticks=range(3),xticklabels=['Early','Middle','Late'],yticklabels=['Early','Middle','Late'],
    xlabel=f"Channel {result['detector_channels'][1]}",ylabel=f"Channel {result['detector_channels'][0]}",title='56 ns: same-attempt coincidence counts')
from self_hom_same_run import save_fig
display(save_fig(fig,OUTPUT_DIR,'same_run_window_matrix'))
pd.DataFrame(matrix,index=['E','M','L'],columns=['E','M','L']).to_csv(OUTPUT_DIR/'same_run_window_matrix.csv')
singles=pd.DataFrame({'window':['Early','Middle','Late'],'channel_a':item['window_singles_a'],
    'channel_b':item['window_singles_b']})
singles['a_per_attempt']=singles.channel_a/item['trials'];singles['b_per_attempt']=singles.channel_b/item['trials']
display(singles);singles.to_csv(OUTPUT_DIR/'same_run_fluorescence_singles.csv',index=False)
print('Assumption: kappa =',GATE_PAIR_RATIO,'; no noise subtraction or intrinsic-overlap correction.')
print('Static unequal arm losses cancel as s*l in the ideal pair model. Other systematics are not guaranteed to reduce the contrast.')
''')
n['cells']=cells;p.write_text(json.dumps(n,indent=1),encoding='utf8')
print('Rebuilt notebook for matched-only MM/EL analysis.')

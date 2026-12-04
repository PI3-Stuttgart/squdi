"""Read one existing raw block through the new engine. Never writes to data drive."""
import sys,pickle,json,time
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path('logic').resolve()))
from TimeTagger import FileReader
from self_hom_online import PairAccumulator,TAG_DTYPE
from self_hom_pair_analysis import load_pair_run,select_pair_data,fit_pair_arrivals
from self_hom_same_run import collect_pairs,estimate,plot_central,plot_selection_normalized,plot_arrivals
p=Path('jupyternotebooks/Qinu_stuff/self_hom_results/same_run/cache')
r=json.loads(Path('tmp/hom_online_seed.json').read_text())
f=Path(r['source_files'][0]);raw=f.with_suffix('.ttbin')
with np.load(f) as z:meta=json.loads(str(z['metadata_json']))
n=meta['shots'];a,b=meta['detector_channels']
engine=PairAccumulator([a,b],meta['reference_channel'],meta['begin_channel'],meta['end_channel'],n)
reader=FileReader(str(raw));t0=time.perf_counter();events=0
while reader.hasData() and engine.state[3]<n and not engine.error:
 data=reader.getData(250000);tags=np.empty(len(data.getTimestamps()),dtype=TAG_DTYPE)
 tags['time']=data.getTimestamps();tags['channel']=data.getChannels();tags['type']=data.getEventTypes()
 events+=len(tags);engine.feed(tags)
del reader
elapsed=time.perf_counter()-t0
print('Existing raw block replay:',n,'attempts',events,'tags',round(elapsed,3),'seconds; candidates',engine.pair_count,'error',engine.error)
out=Path('tmp/hom_online_validation');out.mkdir(parents=True,exist_ok=True)
meta_out=engine.finish(out/'hom_pairs'/'replayed.npz',meta)
if meta_out['status']!='complete':raise RuntimeError(meta_out)
run=load_pair_run(out)
subset={**r,'source_files':[f]}
for window in ((2.,22.),(5.,15.)):
 subset['settings']={**r['settings'],'photon_offsets_ns':window}
 offline=collect_pairs(subset,compute_wide=False)
 online=select_pair_data(run,r['conditions']['matched'],window)
 for key in online:
  np.testing.assert_array_equal(np.sort(online[key]),np.sort(offline[key]),err_msg=key)
 print('Exact offline agreement, gate',window)
# Fit actual saved single-photon histograms and render all main plot helpers.
item=fit_pair_arrivals(run,cache_dir=out/'cache')
pairs=select_pair_data(run,item);report=estimate(pairs,5.)
plot_central(pairs,report,output_dir=out)
plot_selection_normalized(pairs,report,output_dir=out)
plot_arrivals(dict(conditions={'matched':item},settings=dict(photon_offsets_ns=(2.,22.)),detector_channels=run['detector_channels']),out)
(out/'validation.json').write_text(json.dumps(dict(attempts=int(n),tags=events,seconds=elapsed,candidates=engine.pair_count,exact_offline_agreement=True,report=report),indent=2))
print('Decay fitting and main plots rendered from the new compact archive.')

"""Offline tests: trial association, zero-count trials and pulsed normalization."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hom', ROOT/'logic/self_hom_analysis.py')
hom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hom)


class AnalysisTests(unittest.TestCase):
    def test_side_peak_visibility_states_and_applies_its_no_hom_baseline(self):
        import pandas as pd
        table=pd.DataFrame(dict(condition=['matched']*5,attempt_offset=[-2,-1,0,1,2],raw_pairs=[100,100,10,100,100]))
        estimate=hom.peak_train_visibility(table,.5)
        self.assertAlmostEqual(estimate['value'],.8)
        self.assertLess(estimate['ci95_low'],.8)
        self.assertGreater(estimate['ci95_high'],.8)
        self.assertIsNone(estimate['intrinsic_indistinguishability'])
        self.assertAlmostEqual(hom.peak_train_visibility(table,1.)['value'],.9)

    def test_nearly_matched_calibrated_delay_keeps_one_middle_gate(self):
        rng=np.random.default_rng(91)
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'hom_raw';raw.mkdir()
            streams={}
            for label,origin in [('a',100.),('b',113.)]:
                times=np.concatenate([rng.normal(origin+shift,.4,700) for shift in [0,56.1,112.2]])
                streams[label+'_shot']=np.arange(len(times))
                streams[label+'_delay_ps']=np.rint(times*1000).astype(np.int64)
            meta=dict(format='self-hom-two-detector',status='complete',detector_channels=[1,3],shots=3000,pulse_spacing_ns=56.)
            np.savez(raw/'block.npz',metadata_json=json.dumps(meta),**streams)
            result=hom.analyse_run(folder,interferometer_delay_ns=56.2,first_short_peak_ns=(100.,113.),phase_range_ns=(0,300))
            self.assertEqual(result['conditions']['matched']['window_matrix'].shape,(3,3))
            centers=result['conditions']['matched']['centers_ns']['a']
            self.assertEqual(centers[1],centers[2])

    def test_wide_histogram_keeps_real_cross_trial_delays(self):
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'hom_raw';raw.mkdir()
            meta=dict(format='self-hom-two-detector',status='complete',pulse_spacing_ns=56.)
            np.savez(raw/'block.npz',metadata_json=json.dumps(meta),reference_ps=[0,1000000],
                     a_shot=[0,0],a_delay_ps=[12000,68000],b_shot=[0,1],b_delay_ps=[68000,68000])
            centers=dict(a=np.array([10.,66.,66.,122.]),b=np.array([10.,66.,66.,122.]))
            result=dict(data_dir=Path(folder),conditions={'matched':dict(centers_ns=centers)},
                        settings=dict(interferometer_delay_ns=56.,detector_offsets_ns=(0,0),photon_offsets_ns=(1.5,10)))
            wide=hom.wide_coincidences(result,max_delay_ns=1100,bin_ns=4)
            self.assertEqual(wide['counts']['matched'].sum(),4)
            x=(wide['edges_ns'][:-1]+wide['edges_ns'][1:])/2
            self.assertEqual(wide['counts']['matched'][x>900].sum(),2)
            self.assertEqual(wide['median_attempt_spacing_ns'],1000.)
            self.assertEqual(wide['periods_ns']['matched'],1000.)
            middle=hom.wide_coincidences(result,max_delay_ns=1100,bin_ns=4,selection='middle')
            self.assertEqual(middle['counts']['matched'].sum(),2)
            self.assertEqual(middle['counts']['matched'][x>900].sum(),1)
            _,table=hom.plot_middle_peak_train(result,middle,output_dir=Path(folder)/'middle')
            self.assertEqual(table[table.attempt_offset==0].raw_pairs.iloc[0],1)

    def test_reference_middle_train_excludes_same_window_pairs_at_every_offset(self):
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'hom_raw';raw.mkdir()
            meta=dict(format='self-hom-two-detector',status='complete',pulse_spacing_ns=88.)
            np.savez(raw/'block.npz',metadata_json=json.dumps(meta),reference_ps=[0,1000000],
                     a_shot=[0,1],a_delay_ps=[68000,68000],
                     b_shot=[0,0,1,1],b_delay_ps=[68000,100000,68000,100000])
            centers=dict(a=np.array([10.,66.,98.,154.]),b=np.array([10.,66.,98.,154.]))
            result=dict(data_dir=Path(folder),conditions={'reference':dict(centers_ns=centers)},
                        settings=dict(interferometer_delay_ns=56.,detector_offsets_ns=(0,0),photon_offsets_ns=(1.5,10)))
            w=hom.wide_coincidences(result,max_delay_ns=1100,bin_ns=4,selection='middle',cache_dir=Path(folder)/'cache')
            self.assertEqual(w['counts']['reference'].sum(),4) # Two central and two cross-trial, never same-window pairs.
            lag=(w['edges_ns'][:-1]+w['edges_ns'][1:])/2
            self.assertEqual(w['counts']['reference'][np.abs(lag)<4].sum(),2)
            self.assertEqual(w['counts']['reference'][np.abs(lag-32)<4].sum(),0)
            cached=hom.wide_coincidences(result,max_delay_ns=1100,bin_ns=4,selection='middle',cache_dir=Path(folder)/'cache')
            np.testing.assert_array_equal(cached['counts']['reference'],w['counts']['reference'])

    def test_gaussian_filter_uses_each_detector_center_and_filters_baseline(self):
        rng = np.random.default_rng(15)
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder)/'hom_raw'; raw.mkdir()
            streams = {}
            for label, first in [('a',100.),('b',113.)]:
                # Strong prompt laser cores for a reliable timing fit.
                times = np.concatenate([rng.normal(center,.4,400) for center in [first,first+56,first+112]])
                ids = np.arange(len(times))+10
                # Only one same-trial pair in the accepted middle decay window.
                times = np.r_[times, first+60, first+5, first+56]
                ids = np.r_[ids, 0, 1, 2]
                order = np.argsort(ids,kind='stable')
                streams[label+'_shot'] = ids[order]
                streams[label+'_delay_ps'] = np.rint(times[order]*1000).astype(int)
            meta=dict(format='self-hom-two-detector',status='complete',detector_channels=[1,3],
                      shots=2000,pulse_spacing_ns=56.,duration_s=1.)
            np.savez(raw/'block.npz',metadata_json=json.dumps(meta),**streams)
            result=hom.analyse_run(folder,phase_range_ns=(0,300),
                peak_search_ns=(80,140),photon_offsets_ns=(2,10),fit_gaussian_centers=True)
            item=result['conditions']['matched']
            self.assertAlmostEqual(item['centers_ns']['a'][1],156,delta=.2)
            self.assertAlmostEqual(item['centers_ns']['b'][1],169,delta=.2)
            self.assertEqual(item['selected_counts'].sum(),1)
            self.assertEqual(item['inner_pairs'],1)
            self.assertEqual(item['accepted_a'],1)
            self.assertEqual(item['accepted_b'],1)
            self.assertAlmostEqual(item['selected_expected'].sum(),0)
            self.assertEqual(item['trials'],2000)

    def test_compact_keeps_empty_trials_and_both_detectors(self):
        channels = np.array([5, 8, 2, 3, 4, 5, 8, 4, 5, 8, 2, 4])
        times = np.array([0, 10, 20, 25, 90, 100, 110, 190, 200, 210, 220, 290])
        class Reader:
            def __init__(self, filename): self.ready = True
            def hasData(self): return self.ready
            def getData(self, count): self.ready = False; return self
            def getChannels(self): return channels
            def getTimestamps(self): return times
            def getEventTypes(self): return np.zeros(len(times), dtype=int)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'raw.ttbin'
            path.touch()
            output = hom.compact_recording(path, dict(detector_channels=[2,3],
                reference_channel=8, begin_channel=5, end_channel=4), reader_factory=Reader)
            with np.load(output) as data:
                np.testing.assert_array_equal(data['a_shot'], [0,2])
                np.testing.assert_array_equal(data['b_shot'], [0])
                np.testing.assert_array_equal(data['a_delay_ps'], [10,10])
                self.assertEqual(len(data['reference_ps']), 3)
            self.assertTrue(path.exists())

    def test_g2_matches_explicit_different_trial_pairs(self):
        with tempfile.TemporaryDirectory() as folder:
            raw = Path(folder)/'hom_raw'; raw.mkdir()
            # Four trials, including an empty trial. A-to-B same-trial lag is +2 ns.
            meta = dict(format='self-hom-two-detector', status='complete', detector_channels=[2,3], shots=4,
                        pulse_spacing_ns=56., duration_s=1.)
            np.savez(raw/'block.npz', metadata_json=json.dumps(meta),
                     a_shot=[0,1], a_delay_ps=[10000,10000],
                     b_shot=[0,2], b_delay_ps=[12000,12000])
            result = hom.analyse_run(folder, bin_width_ns=1, phase_range_ns=(0,180),
                                     first_short_peak_ns=10, max_lag_ns=5, fit_gaussian_centers=False)
            item = result['conditions']['matched']
            k = np.where(result['lag_ns']==2)[0][0]
            self.assertEqual(item['selected_counts'][k], 1)
            self.assertAlmostEqual(item['selected_expected'][k], (4-1)/3)
            self.assertAlmostEqual(item['g2'][k], 1.)
            self.assertEqual(item['trials'],4)
            hom.save_analysis(result, Path(folder)/'plots')
            self.assertTrue((Path(folder)/'plots/hom_comparison.png').exists())

    def test_shifted_reference_windows_and_visibility(self):
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'hom_raw'; raw.mkdir()
            for spacing, pair_count in [(56,1),(88,2)]:
                # Fixed, equally bright outer path windows and shifted middle pairs.
                a_ids=[0,1,2,3]+list(range(4,4+pair_count))
                a_times=[12000,12000,(10+spacing+56+2)*1000,(10+spacing+56+2)*1000]+[68000]*pair_count
                b_ids=list(range(4,4+pair_count))
                b_times=[(10+spacing+2)*1000]*pair_count
                meta=dict(format='self-hom-two-detector', status='complete', detector_channels=[2,3], shots=20,
                          pulse_spacing_ns=spacing, duration_s=1.)
                np.savez(raw/f'{spacing}.npz', metadata_json=json.dumps(meta),
                         a_shot=a_ids,a_delay_ps=a_times,b_shot=b_ids,b_delay_ps=b_times)
            result=hom.analyse_run(folder,first_short_peak_ns=10,phase_range_ns=(0,200),fit_gaussian_centers=False)
            self.assertEqual(result['conditions']['reference']['inner_pairs'],2)
            self.assertEqual(result['conditions']['matched']['inner_pairs'],1)
            self.assertEqual(result['conditions']['matched']['hom_counts'].sum(),1)
            self.assertEqual(result['conditions']['reference']['hom_counts'].sum(),2)
            self.assertAlmostEqual(result['visibility']['value'],.5)


if __name__ == '__main__': unittest.main()

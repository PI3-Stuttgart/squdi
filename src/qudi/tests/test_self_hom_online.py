"""Streaming/offline equivalence, chunk boundaries, error and limits."""
import json
import sys
import tempfile
from pathlib import Path
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'logic'))
from self_hom_online import PairAccumulator
from self_hom_pair_analysis import load_pair_run,select_pair_data,pair_exposure
from self_hom_same_run import collect_pairs, estimate, plot_selection_normalized

DT=np.dtype([('time','<i8'),('channel','<i4'),('type','<i4')])


def stream(photons):
    events=[]
    for shot,(aa,bb) in enumerate(photons):
        base=shot*1_000_000
        events.extend([(base,5,0),(base+10000,8,0),(base+900000,4,0)])
        for ch,values in ((1,aa),(3,bb)):
            events.extend((base+10000+q,ch,0) for q in values)
    return np.array(sorted(events),dtype=DT)


class OnlineTests(unittest.TestCase):
    def test_exposure_counts_unique_included_sweeps_not_range_or_files(self):
        blocks=[dict(metadata=dict(scan_rows=[{'sweeps':s}],shots=n)) for s,n in ((0,10),(0,10),(5,20))]
        self.assertEqual(pair_exposure(blocks),dict(sweeps=2,blocks=3,attempts=40))

    def engine(self,n,**kwargs):return PairAccumulator([1,3],8,5,4,n,**kwargs)

    def test_random_stream_matches_bruteforce_across_chunk_sizes(self):
        rng=np.random.default_rng(36)
        photons=[tuple(np.sort(rng.integers(1000,700000,size=rng.integers(0,4))).tolist()
                       for _ in range(2)) for _ in range(150)]
        expected=sorted((a,b,x,y) for a,(aa,_) in enumerate(photons)
            for b in range(max(0,a-3),min(len(photons),a+4)) for x in aa for y in photons[b][1])
        tags=stream(photons)
        for size in (1,7,200,len(tags)):
            engine=self.engine(len(photons),max_attempt_offset=3)
            for start in range(0,len(tags),size):engine.feed(tags[start:start+size])
            self.assertIsNone(engine.error)
            self.assertEqual(engine.state[3],150)
            self.assertEqual(sorted(map(tuple,np.concatenate(engine.parts))),expected)

    def test_native_adapter_contract_without_hardware(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from self_hom_online import create_pair_measurement
        class Native:
            def __init__(self,tagger):self.registered=[]
            def register_channel(self,channel):self.registered.append(channel)
            def finalize_init(self):self.finalized=True
            def stop(self):pass
        with patch.dict(sys.modules,TimeTagger=SimpleNamespace(CustomMeasurement=Native)):
            m=create_pair_measurement(None,detector_channels=[1,3],reference_channel=8,
                begin_channel=5,end_channel=4,expected_shots=1)
        self.assertEqual(m.registered,[1,3,8,5,4]);self.assertTrue(m.finalized)
        m.process(stream([([12000],[15000])]),0,1000000)
        self.assertEqual(m.engine.pair_count,1)
        previous=m.engine
        m.reset_block(detector_channels=[1,3],reference_channel=8,begin_channel=5,end_channel=4,expected_shots=1)
        self.assertEqual(previous.pair_count,1)
        self.assertEqual(m.engine.pair_count,0)
        with self.assertRaises(ValueError):
            m.reset_block(detector_channels=[2,3],reference_channel=8,begin_channel=5,end_channel=4,expected_shots=1)
        m.mutex=SimpleNamespace(iter=m)
        mutex=m.mutex;m.close()
        self.assertIsNone(m.mutex);self.assertIsNone(mutex.iter)

    def test_all_pairs_chunking_same_shot_crc_and_offline_equivalence(self):
        photons=[([12000,68000],[15000,71000]),([],[]),([124000],[15000]),
                 ([12000],[127000]),([68000,69000],[71000,72000]),([12000],[127000])]
        tags=stream(photons);engine=self.engine(6,max_attempt_offset=2)
        for chunk in np.array_split(tags,17):engine.feed(chunk)
        expected=[]
        for a,(aa,_) in enumerate(photons):
            for b,(_,bb) in enumerate(photons):
                if abs(a-b)<=2:
                    expected.extend((a,b,x,y) for x in aa for y in bb)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);pairfile=root/'hom_pairs'/'one.npz'
            meta=dict(pulse_spacing_ns=56.,crc_every_attempts=3,scan_rows=[dict(sweeps=0)],acquisition_mode='signal')
            saved=engine.finish(pairfile,meta)
            self.assertEqual(saved['status'],'complete')
            with np.load(pairfile) as z:
                self.assertEqual(sorted(map(tuple,z['pairs'])),sorted(expected))
                self.assertEqual(z['arrival_counts'].sum(),sum(len(a)+len(b) for a,b in photons))
            raw=root/'offline.npz'
            np.savez(raw,metadata_json=json.dumps(meta),reference_ps=np.arange(6)*1000000+10000,
                a_shot=[i for i,(a,b) in enumerate(photons) for _ in a],
                b_shot=[i for i,(a,b) in enumerate(photons) for _ in b],
                a_delay_ps=[q for a,b in photons for q in a],b_delay_ps=[q for a,b in photons for q in b])
            centers=dict(a=np.array([10.,66.,66.,122.]),b=np.array([13.,69.,69.,125.]))
            item=dict(centers_ns=centers)
            result=dict(source_files=[raw],conditions={'matched':item},settings=dict(
                interferometer_delay_ns=56.,reference_tolerance_ns=.5,detector_offsets_ns=(0.,0.),photon_offsets_ns=(1.5,10.)))
            offline=collect_pairs(result,max_pulse_offset=2,compute_wide=False)
            run=load_pair_run(root);online=select_pair_data(run,item,(1.5,10.),2)
            for key in online:
                np.testing.assert_array_equal(np.sort(online[key]),np.sort(offline[key]),err_msg=key)
            # Change cuts without another stream/raw read.
            narrow=select_pair_data(run,item,(1.5,2.5),2)
            self.assertLess(len(narrow['lags_MM_ns']),len(online['lags_MM_ns']))
            with self.assertRaises(ValueError):select_pair_data(run,item,max_pulse_offset=3)

    def test_error_overflow_truncation_and_multiple_references_invalidate(self):
        for tags in (np.array([(0,5,0),(1,8,0),(2,8,0),(3,4,0)],dtype=DT),
                     np.array([(0,0,2)],dtype=DT),stream([([12000,13000],[])])):
            engine=self.engine(1,max_clicks_per_attempt=1);engine.feed(tags)
            with tempfile.TemporaryDirectory() as folder:
                meta=engine.finish(Path(folder)/'bad.npz',{})
                self.assertNotEqual(meta['status'],'complete');self.assertTrue(meta['error'])
        engine=self.engine(2);engine.feed(stream([([],[])]))
        with tempfile.TemporaryDirectory() as folder:
            self.assertNotEqual(engine.finish(Path(folder)/'short.npz',{})['status'],'complete')

    def test_outer_side_projection_uses_measured_counts_and_preserves_central_ratio(self):
        rows = np.array([
            [0, 1, 12000, 15000],    # E-E, +1
            [0, 1, 12000, 19000],    # E-E, outside the aligned difference cut
            [0, 1, 12000, 127000],   # E-L, +1
            [0, 1, 124000, 15000],   # L-E, +1
            [1, 0, 124000, 127000],  # L-L, -1
            [2, 3, 12000, 15000],    # E-E across CRC blocks
            [1, 1, 12000, 15000],    # E-E at zero
            [1, 1, 124000, 127000],  # L-L at zero
            [1, 1, 12000, 127000],   # E-L at zero
            [1, 1, 124000, 15000],   # L-E at zero
            [1, 1, 68000, 71000],    # M-M at zero
        ])
        metadata = dict(shots=6, crc_every_attempts=3, max_attempt_offset=2, arrival_range_ps=[0,800000])
        run = dict(blocks=[dict(metadata=metadata, pairs=rows)])
        item = dict(centers_ns={'a': [10, 66, 122], 'b': [13, 69, 125]})
        baseline = select_pair_data(run, item, (1., 8.), max_pulse_offset=1)
        pairs = select_pair_data(run, item, (1., 8.), max_pulse_offset=1, include_outer_side_pairs=True)
        report = estimate(pairs, 1.)
        self.assertEqual(report, estimate(baseline, 1.))
        self.assertEqual((report['overlap_pairs'], report['control_pairs']), (1, 2))
        np.testing.assert_array_equal(pairs['pulse_offsets_EE'], [1, 1])
        np.testing.assert_array_equal(pairs['pulse_offsets_LL'], [-1])
        from matplotlib import pyplot as plt
        figure, table = plot_selection_normalized(pairs, report, outer_window_side_peaks=True)
        self.addCleanup(plt.close, figure)
        outer = table[table.category == 'outer'].set_index('pulse_offset')
        self.assertEqual(outer.raw_pairs.to_dict(), {-1: 1, 0: 2, 1: 3})
        self.assertTrue((table.combination_weight == 1).all())
        self.assertAlmostEqual(outer.loc[0, 'normalized_area'], 2 / (6 * (4 / 8)))

    def test_limit_ignores_extra_attempts_and_buffer_limit_is_explicit(self):
        engine=self.engine(1);engine.feed(stream([([12000],[15000]),([12000],[15000])]))
        self.assertEqual(engine.state[3],1);self.assertEqual(engine.pair_count,1)
        engine.feed(np.array([(9999999,0,2)],dtype=DT))
        self.assertIsNone(engine.error) # Errors after the target exposure cannot corrupt that prefix.
        engine=self.engine(1,max_pairs=1);engine.feed(stream([([12000,13000],[15000])]))
        self.assertIn('max_pairs',engine.error)


if __name__=='__main__':unittest.main()

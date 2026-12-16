"""Publication, incremental conversion, locking and raw preservation."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'logic'))
from deferred_recordings import atomic_json,conversion_lock,convert_recording,prepare_recordings
from test_shot_histogram import example,reader_for


def hom_example():
    events=[(0,5,0),(10,8,0),(30,1,0),(40,3,0),(100,4,0),
            (1000,5,0),(1010,8,0),(1100,4,0)]
    meta=dict(status='complete',conversion_status='pending',format='self-hom-raw',
        detector_channels=[1,3],reference_channel=8,begin_channel=5,end_channel=4,
        pulse_spacing_ns=56.,interferometer_delay_ns=56.,expected_shots=2,
        acquisition_mode='signal',scan_rows=[dict(sweeps=0)])
    return events,meta


def publish(folder,name,meta):
    raw=Path(folder)/(name+'.ttbin');raw.write_bytes(b'original raw')
    atomic_json(raw.with_suffix('.json'),meta)
    return raw


class DeferredTests(unittest.TestCase):
    def test_only_completed_matching_blocks_convert_once_and_keep_raw(self):
        events,meta=hom_example()
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder)/'hom_raw';directory.mkdir()
            ready=publish(directory,'ready',meta)
            publish(directory,'active',{**meta,'status':'recording'})
            publish(directory,'interrupted',{**meta,'status':'interrupted'})
            publish(directory,'other_spacing',{**meta,'pulse_spacing_ns':88.})
            publish(directory,'calibration',{**meta,'acquisition_mode':'excitation_off'})
            calls=[]
            def factory(path):calls.append(path);return reader_for(events)(path)
            prepared=prepare_recordings(folder,matched_only=True,mode='signal',reader_factory=factory)
            self.assertEqual(prepared['converted'],1)
            self.assertEqual(prepared['files'],[ready.with_suffix('.npz')])
            self.assertEqual(ready.read_bytes(),b'original raw')
            with np.load(prepared['files'][0]) as z:
                self.assertEqual(len(z['reference_ps']),2) # Includes zero-photon attempt.
                np.testing.assert_array_equal(z['a_shot'],[0])
            second=prepare_recordings(folder,matched_only=True,mode='signal',reader_factory=factory)
            self.assertEqual(second['existing'],1)
            self.assertEqual(len(calls),1)

    def test_discovery_is_frozen_during_conversion(self):
        events,meta=hom_example()
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder)/'hom_raw';directory.mkdir();publish(directory,'first',meta)
            def factory(path):
                publish(directory,'later',meta)
                return reader_for(events)(path)
            first=prepare_recordings(folder,reader_factory=factory)
            self.assertEqual(len(first['files']),1)
            second=prepare_recordings(folder,reader_factory=reader_for(events))
            self.assertEqual(len(second['files']),2)
            self.assertEqual(second['converted'],1)

    def test_lock_busy_and_released_without_stale_lock_failure(self):
        events,meta=hom_example()
        with tempfile.TemporaryDirectory() as folder:
            raw=publish(folder,'block',meta)
            with conversion_lock(raw) as acquired:
                self.assertTrue(acquired)
                result=convert_recording(raw,reader_factory=reader_for(events))
                self.assertEqual(result['status'],'busy')
                self.assertFalse(raw.with_suffix('.npz').exists())
            self.assertEqual(convert_recording(raw,reader_factory=reader_for(events))['status'],'converted')

    def test_failed_conversion_retains_source_and_can_retry(self):
        events,meta=hom_example()
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder)/'hom_raw';directory.mkdir();raw=publish(directory,'bad',meta)
            broken=[(t,ch,2 if i==0 else 0) for i,(t,ch,_) in enumerate(events)]
            report=prepare_recordings(folder,reader_factory=reader_for(broken),strict=False)
            self.assertEqual(report['failed'],1);self.assertFalse(report['files'])
            self.assertTrue(raw.exists());self.assertFalse(raw.with_suffix('.npz').exists())
            recovered=prepare_recordings(folder,reader_factory=reader_for(events))
            self.assertEqual(recovered['converted'],1)

    def test_general_shot_format_is_cached_without_deleting_raw_or_counts(self):
        events,counts,meta=example();meta.update(conversion_status='pending',expected_shots=3)
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder)/'histogram_shots';directory.mkdir();raw=publish(directory,'shot',meta)
            np.save(raw.with_suffix('.counts.npy'),counts.ravel())
            result=prepare_recordings(folder,kind='shot',reader_factory=reader_for(events))
            self.assertEqual(result['converted'],1)
            self.assertTrue(raw.exists());self.assertTrue(raw.with_suffix('.counts.npy').exists())
            with np.load(result['files'][0]) as z:np.testing.assert_array_equal(z['shot_counts'],counts)

    def test_histogram_conversion_uses_shared_trace_and_preserves_block_id(self):
        events, counts, meta = example()
        meta.update(conversion_status="pending", expected_shots=3, block_id="block",
                    trace_reference="traces/block.npy")
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "histogram_shots"
            directory.mkdir()
            raw = publish(directory, "block", meta)
            trace = Path(folder) / meta["trace_reference"]
            trace.parent.mkdir()
            np.save(trace, counts.ravel())
            output = prepare_recordings(folder, kind="shot", reader_factory=reader_for(events))
            self.assertEqual(output["converted"], 1)
            self.assertTrue(raw.exists())
            self.assertTrue(trace.exists())
            self.assertFalse(raw.with_suffix(".counts.npy").exists())
            with np.load(output["files"][0], allow_pickle=False) as archive:
                np.testing.assert_array_equal(archive["shot_counts"], counts)
                self.assertEqual(json.loads(str(archive["metadata_json"]))["block_id"], "block")

    def test_existing_archive_with_wrong_expected_shots_is_not_included(self):
        events,meta=hom_example()
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder)/'hom_raw';directory.mkdir();raw=publish(directory,'block',meta)
            convert_recording(raw,reader_factory=reader_for(events))
            atomic_json(raw.with_suffix('.json'),{**meta,'expected_shots':3})
            result=prepare_recordings(folder,strict=False)
            self.assertEqual(result['failed'],1)
            self.assertFalse(result['files'])


if __name__=='__main__':unittest.main()

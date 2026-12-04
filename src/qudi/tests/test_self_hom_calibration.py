"""Independent timing calibration and no-fabricated-calibration tests."""
from pathlib import Path
import sys,json,tempfile,unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'logic'))
from self_hom_calibration import calibration_arrivals,measure_arm_delay,calibration_status,single_arm_hbt
from self_hom_delay_scan import analyse_delay_scan,plot_delay_scan


class CalibrationTests(unittest.TestCase):
    def test_independent_arm_delay_is_measured_not_forced(self):
        rng=np.random.default_rng(8)
        with tempfile.TemporaryDirectory() as folder:
            roots=[]
            for mode,delay in [('short_arm_only',0.),('long_arm_only',57.2)]:
                root=Path(folder)/mode;raw=root/'hom_raw';raw.mkdir(parents=True);roots.append(root)
                streams={}
                for label,origin in [('a',25.),('b',38.)]:
                    times=[]
                    for shift in [0.,56.]:
                        center=origin+delay+shift
                        times.extend(rng.normal(center,.4,1500))
                        times.extend(center+rng.exponential(7,3000)+rng.normal(0,.4,3000))
                    streams[label+'_delay_ps']=np.rint(np.array(times)*1000).astype(np.int64)
                    streams[label+'_shot']=rng.integers(0,10000,len(times))
                metadata=dict(format='self-hom-two-detector',status='complete',acquisition_mode=mode,
                    pulse_spacing_ns=56.,shots=10000,detector_channels=[1,3],timing_snapshot={'gate':826},
                    scan_rows=[{'Laser_620_pi_power':100.}])
                np.savez(raw/'cal.npz',metadata_json=json.dumps(metadata),**streams)
            short=calibration_arrivals(roots[0],'short_arm_only')
            long=calibration_arrivals(roots[1],'long_arm_only')
            measured=measure_arm_delay(short,long)
            np.testing.assert_allclose(measured.measured_arm_delay_ns,57.2,atol=.12)
            self.assertEqual(len(single_arm_hbt(short)),4)
            long['records'][0][1]['timing_snapshot']={'gate':900}
            with self.assertRaisesRegex(ValueError,'digital-delay'):
                measure_arm_delay(short,long)

    def test_missing_calibrations_do_not_become_perfect_defaults(self):
        status=calibration_status({'hbt':None})
        self.assertIn('not measured',status.status.iloc[0])
        with self.assertRaisesRegex(ValueError,'independently measured'):
            analyse_delay_scan('not_a_run',None,7.)

    def test_delay_scan_uses_union_gates_and_same_attempt_control(self):
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'hom_raw';raw.mkdir()
            for spacing,overlap_count in [(50.,5),(56.,1),(62.,5)]:
                controls=np.arange(10);overlap=np.arange(10,10+overlap_count)
                ids=np.r_[controls,overlap]
                meta=dict(format='self-hom-two-detector',status='complete',acquisition_mode='delay_scan',
                    pulse_spacing_ns=spacing,shots=200,detector_channels=[1,3],timing_snapshot={'gate':826},
                    scan_rows=[{'Laser_620_pi_power':100.}])
                np.savez(raw/f'{spacing}.npz',metadata_json=json.dumps(meta),
                    a_shot=ids,b_shot=ids,
                    a_delay_ps=np.r_[np.full(10,103000),np.full(overlap_count,159000)],
                    b_delay_ps=np.r_[np.full(10,(113+spacing+56+3)*1000),np.full(overlap_count,(113+spacing+3)*1000)])
            timing=dict(arm_delay_ns=56.,first_short_centers_ns={'a':100.,'b':113.},
                        timing_snapshot={'gate':826},detector_channels=[1,3])
            table,inference=analyse_delay_scan(folder,timing,7.)
            self.assertEqual(table.mm_pairs.to_list(),[5,1,5])
            self.assertEqual(table.el_pairs.to_list(),[10,10,10])
            self.assertTrue(0<=inference['effective_overlap_fit']<=1)
            self.assertIn('NOT intrinsic',inference['status'])
            plot_delay_scan(table,inference,output_dir=Path(folder)/'plots')
            self.assertTrue((Path(folder)/'plots/delay_scan.png').exists())


if __name__=='__main__':unittest.main()

"""Same-recording MM/EL selection and common-scale normalization."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'logic'))
from self_hom_same_run import collect_pairs,estimate,plot_train,pulse_index_table,collect_same_attempt_pairs,selected_window_matrix,plot_central
from self_hom_analysis import analyse_run,cached_analyse_run
from self_hom_same_run import iter_sweep_hom


class SameRunTests(unittest.TestCase):
    def test_timing_fit_cache_reuses_fit_and_invalidates_changed_fit_parameters(self):
        from unittest.mock import patch
        from self_hom_analysis import fit_arrival_centers
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/'source.npz';file.write_bytes(b'source')
            with patch('self_hom_analysis._fit_arrival_centers',return_value=('centers','fit')) as fit:
                for _ in range(2):
                    self.assertEqual(fit_arrival_centers([(file,{})],np.arange(5),56.,56.,
                        (0.,0.),None,(0,100),3.,.2,cache_dir=folder),('centers','fit'))
                self.assertEqual(fit.call_count,1)
                fit_arrival_centers([(file,{})],np.arange(5),56.,56.,
                    (0.,0.),None,(0,100),4.,.2,cache_dir=folder)
                self.assertEqual(fit.call_count,2)

    def test_sweep_groups_use_actual_numbers_and_fixed_origins(self):
        from unittest.mock import patch
        result=dict(source_files=['c','a','b','d'],source_metadata=[
            {'scan_rows':[{'sweeps':s}]} for s in (100,0,99,205)],
            conditions={'matched':{'centers_ns':'fixed'}})
        pairs={f'lags_{key}_ns':np.array([0.,3.]) for key in ('MM','EL','EL_forward','EL_reverse')}
        with patch('self_hom_same_run.collect_pairs',return_value=pairs) as collect:
            groups=list(iter_sweep_hom(result,100,halfwidth_ns=1.))
        self.assertEqual([(g['start'],g['stop'],g['present_sweeps']) for g in groups],
                         [(0,99,2),(100,199,1),(200,299,1)])
        self.assertEqual(collect.call_args_list[0].args[0]['source_files'],['a','b'])
        for call in collect.call_args_list:
            self.assertIs(call.args[0]['conditions'],result['conditions'])
        self.assertEqual(groups[-1]['report']['overlap_pairs'],1)
        with self.assertRaises(ValueError):list(iter_sweep_hom(result,0))

    def test_arrival_cache_invalidates_for_settings_and_new_data(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);file=root/'block.npz';file.write_bytes(b'first')
            kwargs=dict(cache_dir=root/'cache',source_files=[file],photon_offsets_ns=(2,22))
            with patch('self_hom_analysis.analyse_run',return_value={'result':42}) as analyse:
                self.assertEqual(cached_analyse_run(root,**kwargs),{'result':42})
                cached_analyse_run(root,**kwargs)
                self.assertEqual(analyse.call_count,1)
                cached_analyse_run(root,**{**kwargs,'photon_offsets_ns':(3,22)})
                self.assertEqual(analyse.call_count,2)
                file.write_bytes(b'changed data')
                cached_analyse_run(root,**kwargs)
                self.assertEqual(analyse.call_count,3)

    def test_selected_cut_agrees_between_report_matrix_histogram_and_pulse_table(self):
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/'matched.npz'
            np.savez(file,metadata_json=json.dumps(dict(pulse_spacing_ns=56.,crc_every_attempts=100)),
                reference_ps=np.arange(4)*1000000,a_shot=np.arange(4),b_shot=np.arange(4),
                a_delay_ps=[68000,68000,12000,124000],b_delay_ps=[71000,75000,127000,19000])
            result=dict(source_files=[file],conditions={'matched':dict(centers_ns=dict(
                a=np.array([10.,66.,66.,122.]),b=np.array([13.,69.,69.,125.])))},
                settings=dict(interferometer_delay_ns=56.,reference_tolerance_ns=.5,
                    detector_offsets_ns=(0,0),photon_offsets_ns=(1.5,10.)))
            pairs=collect_pairs(result,max_delay_ns=1100,bin_ns=2,max_pulse_offset=2)
            report=estimate(pairs,1.)
            self.assertEqual((report['overlap_pairs'],report['control_pairs']),(1,1))
            matrix=selected_window_matrix(result,1.)
            self.assertEqual(matrix[1,1],report['overlap_pairs'])
            self.assertEqual(matrix[0,2]+matrix[2,0],report['control_pairs'])
            table=pulse_index_table(pairs,1.)
            zero=table[table.pulse_offset==0].set_index('category')
            self.assertEqual(zero.loc['MM','raw_pairs'],1)
            self.assertEqual(zero.loc['EL','raw_pairs'],1)
            fig=plot_central(pairs,report)
            self.assertEqual(sum(p.get_height() for p in fig.axes[0].containers[0]),1)
            np.testing.assert_allclose(fig.axes[0].get_xlim(),[-1,1])
            for invalid in (0,-1,float('nan'),float('inf')):
                with self.assertRaises(ValueError):estimate(pairs,invalid)

    def test_exact_pulse_offsets_have_finite_block_exposure_and_no_cross_crc_pairs(self):
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/'matched.npz';shots=np.arange(205)
            # All M clicks, two full CRC blocks and a five-attempt tail.
            np.savez(file,metadata_json=json.dumps(dict(pulse_spacing_ns=56.,crc_every_attempts=100)),
                reference_ps=shots*1000000,a_shot=shots,b_shot=shots,
                a_delay_ps=np.full(205,68000),b_delay_ps=np.full(205,71000))
            centers=dict(a=np.array([10.,66.,66.,122.]),b=np.array([13.,69.,69.,125.]))
            result=dict(source_files=[file],conditions={'matched':dict(centers_ns=centers)},
                settings=dict(interferometer_delay_ns=56.,reference_tolerance_ns=.5,
                    detector_offsets_ns=(0,0),photon_offsets_ns=(1.5,10.)))
            pairs=collect_pairs(result,max_delay_ns=1100,bin_ns=2,max_pulse_offset=20)
            table=pulse_index_table(pairs,halfwidth_ns=1.)
            mm=table[table.category=='MM'].set_index('pulse_offset')
            self.assertEqual(mm.loc[0,'raw_pairs'],205)
            self.assertEqual(mm.loc[1,'raw_pairs'],202) # 2*99 + 4; no cross-CRC pair.
            self.assertEqual(mm.loc[20,'raw_pairs'],160) # 2*(100-20), tail cannot contribute.
            np.testing.assert_array_equal(mm.raw_pairs,mm.available_attempt_pairs)
            np.testing.assert_allclose(mm.pairs_per_opportunity,1.)

    def test_same_attempt_alignment_excludes_other_spacing_and_preserves_pairs(self):
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/'matched.npz'
            # One MM pair, one forward EL pair, one reverse EL pair.
            np.savez(file,metadata_json=json.dumps(dict(pulse_spacing_ns=56.,crc_every_attempts=100)),
                reference_ps=[0,1000000,2000000],a_shot=[0,1,2],b_shot=[0,1,2],
                a_delay_ps=[68000,12000,124000],b_delay_ps=[71000,127000,15000])
            centers=dict(a=np.array([10.,66.,66.,122.]),b=np.array([13.,69.,69.,125.]))
            result=dict(source_files=[file],conditions={'matched':dict(centers_ns=centers)},
                settings=dict(interferometer_delay_ns=56.,reference_tolerance_ns=.5,
                    detector_offsets_ns=(0,0),photon_offsets_ns=(1.5,10.)))
            p=collect_pairs(result,max_delay_ns=2500,bin_ns=2,cache_dir=Path(folder)/'cache')
            fast=collect_pairs(result,max_delay_ns=2500,bin_ns=2,cache_dir=Path(folder)/'cache',compute_wide=False)
            for key in ('lags_MM_ns','lags_EL_ns','pulse_offsets_MM','pulse_offsets_EL','pulse_lags_MM_ns','pulse_lags_EL_ns'):
                np.testing.assert_array_equal(fast[key],p[key])
            second=Path(folder)/'second.npz';second.write_bytes(file.read_bytes())
            parallel=collect_pairs({**result,'source_files':[file,second]},max_delay_ns=2500,
                bin_ns=2,cache_dir=Path(folder)/'cache',workers=2,compute_wide=False)
            serial=collect_pairs({**result,'source_files':[file,second]},max_delay_ns=2500,
                bin_ns=2,workers=1,compute_wide=True)
            for key in ('lags_MM_ns','lags_EL_ns','pulse_offsets_MM','pulse_offsets_EL','pulse_lags_MM_ns','pulse_lags_EL_ns','pulse_opportunities','period_ns'):
                np.testing.assert_array_equal(parallel[key],serial[key])
            np.testing.assert_allclose(p['lags_MM_ns'],[0.])
            np.testing.assert_allclose(p['lags_EL_ns'],[0.,0.])
            self.assertEqual(p['pulse_opportunities'][p['pulse_orders']==0][0],3)
            self.assertEqual(np.count_nonzero(p['pulse_offsets_MM']==0),1)
            self.assertEqual(np.count_nonzero(p['pulse_offsets_EL']==0),2)
            direct=collect_same_attempt_pairs(result,cache_dir=Path(folder)/'cache')
            for key in ('MM','EL','EL_forward','EL_reverse'):
                np.testing.assert_array_equal(direct[f'lags_{key}_ns'],p[f'lags_{key}_ns'])
            r=estimate(p)
            self.assertEqual((r['overlap_pairs'],r['control_pairs']),(1,2))
            self.assertEqual((r['early_a_late_b'],r['late_a_early_b']),(1,1))
            self.assertEqual(r['value'],.5)
            cached=collect_pairs(result,max_delay_ns=2500,bin_ns=2,cache_dir=Path(folder)/'cache')
            np.testing.assert_array_equal(cached['counts_EL'],p['counts_EL'])
            _,table=plot_train(p,r)
            zero=table[table.attempt_offset==0].set_index('category')
            self.assertAlmostEqual(zero.loc['MM','plotted_area']/zero.loc['EL','plotted_area'],.5)

    def test_matched_filter_is_applied_before_loading_other_detector_arrays(self):
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'hom_raw';raw.mkdir()
            # No detector arrays: excluded metadata must be sufficient to skip it.
            np.savez(raw/'reference.npz',metadata_json=json.dumps(dict(format='self-hom-two-detector',
                status='complete',pulse_spacing_ns=88.)))
            with self.assertRaises(FileNotFoundError):analyse_run(folder,matched_only=True)


if __name__=='__main__':unittest.main()

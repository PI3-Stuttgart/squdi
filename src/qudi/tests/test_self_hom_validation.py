"""Path model, same-attempt control, and source-correlation regression tests."""
from pathlib import Path
import sys
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'logic'))
from self_hom_analysis import poisson_pair_contrast
from self_hom_validation import paired_path_report,paired_gate_probabilities


class ValidationTests(unittest.TestCase):
    def test_raw_contrast_includes_uncertainty_in_both_counts(self):
        c=poisson_pair_contrast(6,53)
        self.assertAlmostEqual(c['value'],1-6/53)
        self.assertLess(c['ci95_low'],c['value'])
        self.assertGreater(c['ci95_high'],c['value'])
        self.assertIsNone(c['intrinsic_indistinguishability'])
        self.assertIsNone(poisson_pair_contrast(0,0)['value'])
        self.assertEqual(poisson_pair_contrast(0,10)['ci95_high'],1)

    def test_source_pair_anticorrelation_alone_does_not_create_path_contrast(self):
        # All four path alternatives share the SAME source pair probability.
        for scale in [1,10]:
            m=np.array([[0,50,40],[50,80,32],[40,32,0]])*scale
            result=dict(conditions={'matched':dict(window_matrix=m,outer_first=100,outer_second=100)})
            r=paired_path_report(result)
            self.assertAlmostEqual(r['contrast']['value'],0)
            np.testing.assert_allclose(r['categories'].distinguishable_model.iloc[:4],
                                       np.array([100,80,80,64])*scale,rtol=1e-5)

    def test_same_attempt_outer_control_cancels_arm_loss_and_bs_imbalance(self):
        for t in [.3,.5,.7]:
            p=paired_gate_probabilities(56,56,5,overlap=0,first_bs_short=.35,
                final_bs_transmission=t,short_transmission=.4,long_transmission=.8)['probabilities']
            self.assertAlmostEqual(p[1,1]/(p[0,2]+p[2,0]),1,delta=.001)
            p1=paired_gate_probabilities(56,56,5,overlap=1,first_bs_short=.35,
                final_bs_transmission=t,short_transmission=.4,long_transmission=.8)['probabilities']
            raw=1-p1[1,1]/(p1[0,2]+p1[2,0])
            expected=2*t*(1-t)/(t*t+(1-t)**2)
            self.assertAlmostEqual(raw,expected,delta=.001)

    def test_distinguishable_reference_predicts_equal_cross_path_areas(self):
        p=paired_gate_probabilities(88,56,7,overlap=0)['probabilities']
        self.assertAlmostEqual((p[1,2]+p[2,1])/(p[0,3]+p[3,0]),1,delta=.001)

    def test_delay_scan_union_does_not_double_count_overlapping_middle_gates(self):
        p=paired_gate_probabilities(56,56,7,merge_middle=True)
        self.assertEqual(p['gates'][1],[(57.5,81.)])
        p1=paired_gate_probabilities(54,56,7,merge_middle=True)
        self.assertEqual(p1['gates'][1],[(55.5,81.)])
        self.assertTrue(np.all(p1['probabilities']>=0))


if __name__=='__main__':unittest.main()

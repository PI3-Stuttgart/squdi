"""Five-Gaussian area constraints and fixed-offset recovery."""
from pathlib import Path
import sys,unittest
import numpy as np
from scipy.special import ndtr
from scipy.stats import exponnorm
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'logic'))
from self_hom_gaussian_histogram import fit_gaussian_pattern


class GaussianPatternTests(unittest.TestCase):
    def test_fixed_narrow_width_recovers_fluorescence_lifetime(self):
        edges=np.arange(80.,330.,.25);origin=100.3;sigma=1.1/2.354820045;tau=7.
        weights=np.array([.25,.375,.125,.125,.125]);expected=np.zeros(len(edges)-1)
        for offset,w in zip([0.,56.,88.,112.,176.],weights):
            expected+=w*(20000*np.diff(ndtr((edges-origin-offset)/sigma))+
                80000*np.diff(exponnorm.cdf(edges,tau/sigma,loc=origin+offset,scale=sigma)))
        profile=dict(edges_ns=edges,counts=np.random.default_rng(4).poisson(np.maximum(expected,0)),metadata={})
        fit=fit_gaussian_pattern(profile,first_center_ns=100.,constant_background=False,
            gaussian_fwhm_ns=1.1,include_decay=True)
        self.assertTrue(fit['success'])
        self.assertAlmostEqual(fit['origin_ns'],origin,delta=.04)
        self.assertAlmostEqual(fit['decay_lifetime_ns'],tau,delta=.2)
        np.testing.assert_allclose(fit['table'].fwhm_ns,1.1)
        np.testing.assert_allclose(fit['table'].combined_area_fraction,weights)

    def test_recovers_prescribed_integrated_fractions_and_positions(self):
        edges=np.arange(80.,310.,.5);origin=100.3;sigma=.9;area=50000
        offsets=np.array([0.,56.,88.,112.,176.]);weights=np.array([.25,.375,.125,.125,.125])
        expected=np.zeros(len(edges)-1)
        for offset,w in zip(offsets,weights):
            expected+=area*w*np.diff(ndtr((edges-origin-offset)/sigma))
        profile=dict(edges_ns=edges,counts=np.random.default_rng(2).poisson(expected),metadata={})
        fitted=fit_gaussian_pattern(profile,first_center_ns=100.,constant_background=False)
        self.assertTrue(fitted['success'])
        self.assertAlmostEqual(fitted['origin_ns'],origin,delta=.03)
        np.testing.assert_allclose(fitted['table'].area_fraction,weights)
        np.testing.assert_allclose(np.diff(fitted['table'].center_ns),np.diff(offsets))
        np.testing.assert_allclose(fitted['table'].sigma_ns,sigma,atol=.03)
        self.assertAlmostEqual(fitted['table'].gaussian_area_counts.sum(),fitted['total_gaussian_area'])

    def test_wrong_last_peak_is_penalized_not_silently_moved(self):
        edges=np.arange(90.,300.,.5);offsets=np.array([0.,56.,88.,112.,144.]);y=np.zeros(len(edges)-1)
        for shift,w in zip(offsets,[.25,.375,.125,.125,.125]):
            y+=30000*w*np.diff(ndtr((edges-100-shift)/.8))
        profile=dict(edges_ns=edges,counts=np.rint(y),metadata={})
        wrong=fit_gaussian_pattern(profile,first_center_ns=100.,constant_background=True)
        right=fit_gaussian_pattern(profile,offsets_ns=offsets,first_center_ns=100.,
                                   constant_background=True,fit_range_ns=wrong['fit_range_ns'])
        self.assertGreater(wrong['deviance'],right['deviance']+1000)
        self.assertEqual(wrong['table'].offset_ns.iloc[-1],176.)


if __name__=='__main__':unittest.main()

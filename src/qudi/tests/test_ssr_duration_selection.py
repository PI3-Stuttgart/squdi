"""Training-only SSR duration selection: no preference tuning on validation."""
import json,os
os.environ.setdefault('MPLBACKEND','Agg')
from pathlib import Path
import unittest
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
ROOT=Path(__file__).resolve().parents[1]
NB=ROOT/'jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb'
def function():
    n=json.loads(NB.read_text(encoding='utf-8'))
    s=next(''.join(c['source']) for c in n['cells'] if 'def choose_ssr_readout(' in ''.join(c.get('source',[])))
    env=dict(np=np,pd=pd,plt=plt);exec(s,env);return env['choose_ssr_readout']
def frame():
    rows=[]
    # 10 us has high imbalance, 20 us is near the 30 us plateau; 5 us low average but perfectly balanced.
    for t,a,b in [(5000,.5,.5),(10000,.80,.98),(20000,.82,.96),(30000,.824,.962)]:
        rows.append(dict(power_nw=20.,duration_ns=t,split='training',e1_fidelity=a,e2_fidelity=b,
             fidelity=(a+b)/2,e1_trials=1000,e2_trials=1000,standard_error=.005,success_raw=.7))
    val=dict(rows[0],split='validation',duration_ns=20000,e1_fidelity=.7,e2_fidelity=.9,fidelity=.8)
    return pd.DataFrame(rows+[val])
class SelectionTests(unittest.TestCase):
    def tearDown(self):plt.close('all')
    def test_shortest_near_best_and_validation_never_selects(self):
        f=function();data=frame()
        r=f(data,20,plot=True)
        self.assertEqual(r['choice'].duration_ns,20000)
        self.assertAlmostEqual(r['choice'].worst_fidelity,.82)
        self.assertEqual(len(r['validation']),1)
        data.loc[data.split.eq('validation'),'fidelity']=.1
        self.assertEqual(f(data,20,plot=False)['choice'].duration_ns,20000)
        self.assertIsNotNone(r['figure'])
    def test_exact_optimum_missing_power_and_gap_constraints(self):
        f=function();data=frame()
        self.assertEqual(f(data,20,0,0,plot=False)['choice'].duration_ns,30000)
        with self.assertRaisesRegex(ValueError,'Available powers'):f(data,25,plot=False)
        with self.assertRaisesRegex(ValueError,'gap limit'):f(data,20,max_gap_pp=1,plot=False)
        with self.assertRaises(ValueError):f(data,20,fidelity_tolerance_pp=-1,plot=False)
    def test_missing_validation_is_explicit(self):
        r=function()(frame().query("split == 'training'"),20,plot=False)
        self.assertTrue(r['validation'].empty)
if __name__=='__main__':unittest.main()

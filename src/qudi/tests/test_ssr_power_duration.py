"""Offline checks for the single-pulse SSR power/duration acquisition and analysis."""
import ast
import json
import os
from pathlib import Path
from contextlib import nullcontext
from collections import OrderedDict
from types import SimpleNamespace as NS
from unittest.mock import Mock
import tempfile
import unittest
os.environ.setdefault('MPLBACKEND','Agg')
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
ROOT=Path(__file__).resolve().parents[1]
SCRIPT=ROOT/'UserScripts/Qinu/SSR_assignment_calibration.py'
NOTEBOOK=ROOT/'jupyternotebooks/Qinu_stuff/SSR_power_duration_calibration.ipynb'
def functions():
    tree=ast.parse(SCRIPT.read_text(encoding='utf-8'))
    return ast.Module(body=[n for n in tree.body if isinstance(n,ast.FunctionDef)],type_ignores=[])
class PowerDurationTests(unittest.TestCase):
    def test_settings_three_gates_and_reference(self):
        nuclear=NS(setup_parameters=NS(ssr=NS(init_threshold=1,threshold=1,laser_power_A1=25,laser_power_B2=25),electron_init=NS(laser_power_A1=10,laser_power_B2=10),csr=NS(csr_threshold=5)),queue=NS(gated_counter=Mock()))
        ns=dict(np=np,OrderedDict=OrderedDict,nuclear=nuclear,sch=NS(settings=Mock()),meas_code='')
        exec(compile(functions(),str(SCRIPT),'exec'),ns)
        ns['settings']()
        self.assertGreater(nuclear.queue.gated_counter.set_n_values.call_args.kwargs['n_values'],0)
        self.assertEqual(nuclear.queue.gated_counter.set_n_values.call_args.kwargs['n_values']%3,0)
        self.assertTrue(np.all(np.asarray(nuclear.parameters['ssr_power_nw'][0])>0))
        self.assertIn(300000,nuclear.parameters['ssr_duration_ns'][0])
        self.assertEqual(nuclear.parameters['Init_state'][0],['e1','e2'])
        self.assertEqual(list(nuclear.parameters)[-1],'Init_state')
    def test_probe_power_only_and_fixed_check_across_compilations(self):
        setup=NS(ssr=NS(laser_power_A1=25,laser_power_B2=25),electron_init=NS(laser_power_A1=12,laser_power_B2=13))
        calls=[]
        def ssr(m,state,**kw):
            calls.append((state,kw))
            setattr(setup.ssr,'laser_power_A1' if state=='e1' else 'laser_power_B2',kw['laser_power_probe'])
        ou=NS(setup_parameters=setup,get_fast_sweep_qua_array=lambda i:np.array([0]),init_program=Mock(),pause=Mock(),i_1=0,i_2=0)
        sna=NS(ssr=ssr,crc=Mock(),csr=Mock(),electron_init=Mock(),setup_laser_powers=Mock())
        ns=dict(np=np,nuclear=NS(setup_parameters=setup),pc=NS(MultiChSeq=lambda **kw:NS()),qua=NS(program=lambda:nullcontext()),sna=sna,infinite_loop_=lambda:nullcontext(),for_=lambda *a:nullcontext(),from_array=lambda *a:())
        exec(compile(functions(),str(SCRIPT),'exec'),ns)
        build=ns['ret_ret_mcas']({})
        host=NS(queue=NS(nuclear_ops_opx_utils=ou,awg=None))
        for initial,state,power in [('e1','e2',5),('e2','e1',40),('e1','e2',10)]:
            frame=pd.DataFrame([dict(Init_state=initial,SSR_state=state,ssr_power_nw=power,init_check_duration_ns=300000,ssr_duration_ns=20000)])
            build(host,frame)
            self.assertEqual(calls[-2][1]['laser_power_probe'],25)
            self.assertEqual(calls[-1][1]['laser_power_probe'],power)
            self.assertEqual(calls[-1][1]['duration'],20000)
        self.assertEqual(len(calls),6)
        self.assertTrue(all(c[1]['set_laser_power'] for c in calls))
        self.assertTrue(sna.csr.call_args.kwargs['set_laser_power'])
    def test_notebook_selects_on_training_and_validates_independently(self):
        nb=json.loads(NOTEBOOK.read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);rows=[]
            for sweep in range(5):
                for power in (5,25):
                    for state in ('e1','e2'):
                        # Training chooses 25; validation deliberately favors 5.
                        good=(power==25) if sweep<4 else (power==5)
                        accuracy=90 if good else 70
                        correct=np.arange(100)<accuracy
                        bright=correct if state=='e1' else ~correct
                        x=np.column_stack([np.zeros(100,int),bright.astype(int),np.full(100,6)])
                        name=f'{sweep}_{power}_{state}.npy';np.save(d/name,x.ravel())
                        rows.append(dict(trace=name,sweeps=sweep,SSR_state='e1',Init_state=state,ssr_power_nw=power,ssr_duration_ns=20000,init_check_duration_ns=300000))
            (d/'results.json').write_text(json.dumps(dict(data=rows)))
            (d/'setup_parameters.json').write_text(json.dumps(dict(parameters=dict(ssr=dict(init_threshold=1),csr=dict(csr_threshold=5)))))
            env={}
            for c in nb['cells']:
                if c['cell_type']!='code':continue
                source=''.join(c['source'])
                # Request a power that exists in this synthetic acquisition.
                if 'POWER_TO_CHOOSE_NW = 20.0' in source:
                    source=source.replace('POWER_TO_CHOOSE_NW = 20.0','POWER_TO_CHOOSE_NW = 25.0')
                exec(compile(source,'<notebook>','exec'),env)
                if 'DATA_DIR = Path' in source:env.update(DATA_DIR=d,SAVE_OUTPUTS=False,SSR_STATE='e1',APPLY_INIT_CUT=False,APPLY_CSR_CUT=False)
            self.assertEqual(env['best_power'],25)
            self.assertAlmostEqual(env['v'].fidelity,.7)
            self.assertTrue(np.allclose(env['matrix'].sum(axis=0),1))
        plt.close('all')
if __name__=='__main__':unittest.main()

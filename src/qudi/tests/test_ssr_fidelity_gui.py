"""SSR calibration: confusion matrices, real QUA, queue GUI and frozen run provenance."""
import json,threading
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch
import unittest
import numpy as np
import pandas as pd
import test_snv_calibration_integration as integration
from qudi.logic.ssr_fidelity_calibration import summarize_ssr,effective_settings,load_latest,save_latest,run_record
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.logic.NuclearOPs import NuclearOPs
from qudi.gui.queue.snv_calibration import SSRFidelityCalibrationDock
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from PySide2 import QtWidgets,QtCore
ROOT=integration.ROOT

def samples():
    result={}
    for probe,prepared,bright in [('e1','e1',80),('e1','e2',5),('e2','e1',5),('e2','e2',70)]:
        result[probe,prepared]=np.array([[0,int(i<bright),10] for i in range(100)])
    return result

def record(snapshot):
    return dict(schema_version=1,timestamp_utc='2026-11-19T12:00:00+00:00',source_run='calibration-run',
        effective_settings=effective_settings(snapshot),results=summarize_ssr(samples(),snapshot),
        selection=dict(apply_init_cut=False,apply_csr_cut=False))

class SSRTests(unittest.TestCase):
    setUpClass=classmethod(integration.IntegrationTests.setUpClass.__func__)
    setUp=integration.IntegrationTests.setUp
    make_settings_tracker=integration.IntegrationTests.make_settings_tracker
    make_test_queue=integration.IntegrationTests.make_test_queue

    def test_matrices_both_directions_and_selection(self):
        x=samples();r=summarize_ssr(x,self.settings)
        np.testing.assert_allclose(r['e1']['matrix'],[[.8,.05],[.2,.95]])
        np.testing.assert_allclose(r['e2']['matrix'],[[.95,.3],[.05,.7]])
        self.assertAlmostEqual(r['e1']['balanced_fidelity'],.875)
        self.assertAlmostEqual(r['e2']['balanced_fidelity'],.825)
        x['e1','e1'][0,0]=1;x['e1','e1'][1,2]=0
        c=summarize_ssr(x,self.settings,True,True)['e1']
        self.assertEqual(c['selected_trials'],[98,100])
        self.assertAlmostEqual(c['balanced_acceptance'],.99)
        np.testing.assert_allclose(np.sum(c['matrix'],axis=0),1)
        self.assertFalse(summarize_ssr({},self.settings)['e1']['complete'])

    def test_effective_match_changed_settings_and_scan_override(self):
        r=record(self.settings)
        self.assertTrue(run_record(r,self.settings)['matches_run_settings'])
        # General override resolves group powers: a stored unused group edit remains compatible.
        changed=self.store.update({'ssr':{'laser_power_A1':123}})
        self.assertTrue(run_record(r,changed)['matches_tracker_settings'])
        changed=self.store.update({'general':{'laser_power_A1':40}})
        mismatch=run_record(r,changed)
        self.assertFalse(mismatch['matches_run_settings'])
        self.assertIn('ssr.laser_power_A1',[d['setting'] for d in mismatch['differences']])
        self.assertFalse(run_record(r,self.settings,{'ssr_duration_ns':[20000]})['matches_run_settings'])
        self.assertIsNone(run_record(None,self.settings)['matches_run_settings'])
        separate=self.store.update({'general':{'override_operation_powers':False},'ssr':{'laser_power_A1':15,'laser_power_B2':20}})
        separate_record=record(separate)
        self.assertTrue(run_record(separate_record,separate,{'SSR_state':['e1'],'ssr_power_nw':[15]})['matches_run_settings'])
        self.assertFalse(run_record(separate_record,separate,{'SSR_state':['e2'],'ssr_power_nw':[15]})['matches_run_settings'])


    def test_analysis_threshold_and_selection_are_compared_separately(self):
        r=record(self.settings)
        r['selection'].update(apply_init_cut=True,apply_csr_cut=True)
        seq=[['init','<',1,1,0,1],['result','>',0,1,0,1],
             ['init','>',self.settings.csr.csr_threshold,1,0,1]]
        result=run_record(r,self.settings,analysis_sequence=seq)
        self.assertTrue(result['analysis_rule_matches_calibration'])
        self.assertTrue(result['selection_matches_calibration'])
        self.assertEqual(result['applicability_status'],'settings_and_analysis_match')
        seq[1][2]=1
        result=run_record(r,self.settings,analysis_sequence=seq)
        self.assertTrue(result['matches_tracker_settings'])
        self.assertFalse(result['analysis_rule_matches_calibration'])
        self.assertEqual(result['applicability_status'],'settings_match_analysis_requires_review')
        r['selection']['apply_init_cut']=False
        self.assertFalse(run_record(r,self.settings,analysis_sequence=seq)['selection_matches_calibration'])
        changed=self.store.update({'ssr':{'duration':20000,'threshold':2}})
        self.assertFalse(run_record(r,changed)['matches_tracker_settings'])
        self.assertIsNone(load_latest(self.settings_folder.name))
        Path(self.settings_folder.name,'snv_ssr_fidelity_calibration.json').write_text('[]')
        with self.assertRaises(ValueError):load_latest(self.settings_folder.name)

    def test_capture_is_frozen_and_saved_with_nuclearops_data(self):
        tracker=self.make_settings_tracker();r=record(tracker.setup_parameters)
        save_latest(tracker.log_folder,r)
        n=NuclearOPs();n.queue=NS(transition_tracker=tracker,gated_counter=NS(trace=NS(analyze_sequence=[])),save_pi3diamond=Mock(),log=Mock())
        n.capture_setup_parameters()
        newer=dict(r,timestamp_utc='2026-11-20T12:00:00+00:00');save_latest(tracker.log_folder,newer)
        n.pld=NS(data=NS(df=pd.DataFrame({'result':[1]})))
        n.file_path,n.file_name=self.settings_folder.name,'measurement'
        n.start_time=integration.datetime.datetime.now();n.save_trace_efficient=True
        n.parameters=OrderedDict([('ssr_duration_ns',([20000],'slow'))])
        with patch.object(integration.DataGeneration,'save'),patch.object(n,'save_sequence_file'),patch.object(n,'save_histogram_data'),patch('qudi.logic.NuclearOPs.save_qutip_enhanced'):
            # DataGeneration is mocked so supply the folder its save would create.
            Path(n.save_dir).mkdir(parents=True,exist_ok=True)
            n.save()
        saved=json.loads(Path(n.save_dir,'ssr_fidelity_calibration.json').read_text())
        self.assertEqual(saved['calibration']['timestamp_utc'],r['timestamp_utc'])
        self.assertFalse(saved['matches_run_settings'])
        self.assertEqual(saved['parameter_overrides'][0]['parameter'],'ssr_duration_ns')

    def test_ssr_configure_qua_publish_and_abort(self):
        tracker=self.make_settings_tracker()
        tracker.update_setup_parameters({'general':{'override_operation_powers':False},'ssr':{'laser_power_A1':15,'laser_power_B2':20,'duration':200000}})
        queue=NS(transition_tracker=tracker,tt=tracker,gated_counter=NS(trace=NS(),set_n_values=Mock()),
            snv_calibration_updated=Mock(),acquisition_progress=Mock(),log=Mock(),
            awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()))
        n=SnVCalibration('ssr',str(ROOT/'UserScripts/Qinu/SnV_SSR_fidelity_calibration.py'))
        n.configure(queue,sweeps=1,repetitions=100,apply_init_cut=False,apply_csr_cut=False,do_ple_refocus_A1=False)
        self.assertEqual(n.expected_rows,4);self.assertTrue(n.save_trace_efficient)
        self.assertFalse(n.do_ple_refocus_A1)
        self.assertEqual(queue.gated_counter.set_n_values.call_args.kwargs['n_values'],300)
        ou=NuclearOpsOPXUtils(name='ssr_test',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(n.setup_parameters);queue.nuclear_ops_opx_utils=ou
        for probe in ('e1','e2'):
            for initial in ('e1','e2'):
                frame=pd.DataFrame(dict(SSR_state=[probe],init_state=[initial]))
                ou.create_fast_sweep_qua_arrays(frame)
                with patch.object(ou,'set_laser_power') as power:
                    seq=n.ssr_sequence(n,frame)
                self.assertIn('Laser_620_det',str(seq.program._program.to_dict()))
                power.assert_any_call(laser_name='Laser_620_det' if probe=='e1' else 'Laser_620',power_nw=15 if probe=='e1' else 20,pause_after=1000)
        n.start_time=integration.datetime.datetime.now();Path(n.save_dir).mkdir(parents=True,exist_ok=True)
        rows=[]
        for (probe,initial),x in samples().items():
            name=f'{probe}_{initial}.npy';np.save(Path(n.save_dir,name),x.ravel())
            rows.append(dict(SSR_state=probe,init_state=initial,trace=name))
        n.pld=NS(data=NS(df=pd.DataFrame(rows)))
        with patch.object(NuclearOPs,'run_measurement'):
            n.run_measurement(threading.Event())
        latest=load_latest(tracker.log_folder)
        self.assertAlmostEqual(latest['results']['e2']['balanced_fidelity'],.825)
        self.assertTrue(Path(n.save_dir,'ssr_fidelity_result.json').exists())
        abort=threading.Event();abort.set()
        with patch.object(NuclearOPs,'run_measurement'):
            n.run_measurement(abort)
        self.assertEqual(load_latest(tracker.log_folder)['timestamp_utc'],latest['timestamp_utc'])

    def test_gui_queue_scheduler_and_result_view(self):
        queue=self.make_test_queue()
        window=QtWidgets.QMainWindow();self.addCleanup(window.close)
        dock=SSRFidelityCalibrationDock(queue,window)
        dock.init_cut.setChecked(True);dock.csr_cut.setChecked(True);dock.ple_refocus.setChecked(False)
        dock.start.click();self.assertEqual(queue.q.qsize(),1)
        module=queue.q.queue[0]['module_name'];self.addCleanup(integration.sys.modules.pop,module,None)
        with patch.object(SnVCalibration, "configure") as configure, patch.object(SnVCalibration, "run") as run:
            queue.mainloop_handler()
            configure.assert_called_once()
            run.assert_called_once_with(queue.thread.stop_request)
            self.assertTrue(configure.call_args.kwargs['apply_init_cut'])
            self.assertFalse(configure.call_args.kwargs['do_ple_refocus_A1'])
        queue.finish_measurement()
        dock.update_result(dict(kind='ssr',ssr_results=summarize_ssr(samples(),self.settings),status='Calibration saved'))
        self.assertIn('87.50',dock.summary.item(0,3).text())
        self.assertIn('95.00',dock.matrices['e2'].item(0,0).text())
        window.addDockWidget(QtCore.Qt.RightDockWidgetArea,dock);window.resize(1100,950);window.show();self.app.processEvents()
        window.grab().save(str(ROOT/'tmp/ssr_fidelity_tab_preview.png'))
        dock.run_progress.disconnect_queue()

if __name__=='__main__':unittest.main()

"""Independent gate calibration: real QUA timings, selection, tracker migration and GUI."""
import json,threading,tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch
import unittest
import numpy as np
import pandas as pd
import test_snv_calibration_integration as integration
from qudi.logic.snv_calibration import mw_gate_duration_ns,mw_gate_periods,summarize_mw_gate_timings,select_mw_gate_timings
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.logic.transition_tracker_settings import SetupParameterStore
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qudi.gui.queue.snv_calibration import MWGateTimingCalibrationDock
from qudi.UserScripts.helpers import snippets_awg_OPX as sna
from PySide2 import QtWidgets,QtCore
ROOT=integration.ROOT

def data():
    rows=[]
    periods=np.arange(368,465,16)
    for gate,contrasts in [('pi/2',[.3,.2,.1,.02,.005,.1,.2]),('pi',[.4,.5,.7,.8,.9,.95,.9])]:
        for period,contrast in zip(periods,contrasts):
            for sweep in range(2):
                for initial in ('e1','e2'):
                    rows.append(dict(gate=gate,Rabi_period=period,sweeps=sweep,init_state=initial,
                        result_0=.5+(contrast/2 if initial=='e1' else -contrast/2),events=1000,
                        MW_amp=94,MW_f=221100000,SSR_state='e1',axis='x',cooldown_time=5000))
    return pd.DataFrame(rows)

def plays(value):
    if isinstance(value,dict):
        for k,v in value.items():
            if k=='play':yield v
            else:yield from plays(v)
    elif isinstance(value,list):
        for v in value:yield from plays(v)

class GateTimingTests(unittest.TestCase):
    setUpClass=classmethod(integration.IntegrationTests.setUpClass.__func__)
    setUp=integration.IntegrationTests.setUp
    make_settings_tracker=integration.IntegrationTests.make_settings_tracker
    make_test_queue=integration.IntegrationTests.make_test_queue

    def test_physical_clock_grid_and_auto_range(self):
        np.testing.assert_equal(mw_gate_periods([],True,414),np.arange(368,465,16))
        self.assertEqual(mw_gate_duration_ns(436,'pi/2'),108)
        self.assertEqual(mw_gate_duration_ns(436,'pi'),216)
        for invalid in ([404,408,412],[60,80,100],[400,390,420]):
            with self.assertRaises(ValueError):mw_gate_periods(invalid)
        with self.assertRaises(ValueError):mw_gate_periods([],True,80)

    def test_selection_is_minimum_and_maximum_without_overshoot(self):
        curves=summarize_mw_gate_timings(data());selected=select_mw_gate_timings(curves)
        self.assertEqual(selected['pi/2']['rabi_period_ns'],432)
        self.assertEqual(selected['pi']['rabi_period_ns'],448)
        self.assertEqual(selected['pi/2']['duration_ns'],108)
        self.assertEqual(selected['pi']['duration_ns'],224)
        incomplete=data().query("gate == 'pi/2'")
        with self.assertRaises(ValueError):select_mw_gate_timings(summarize_mw_gate_timings(incomplete))

    def test_migration_and_independent_helper_times(self):
        doc={'version':1,'parameters':self.settings.to_dict()}
        doc['parameters']['electron'].pop('electron_pi_duration')
        doc['parameters']['electron'].pop('electron_pi_half_duration')
        doc['parameters']['electron']['electron_rabi_period']=320
        path=Path(self.settings_folder.name,'legacy.json');path.write_text(json.dumps(doc))
        migrated=SetupParameterStore(path).snapshot()
        self.assertEqual(migrated.electron.electron_pi_duration,160)
        self.assertEqual(migrated.electron.electron_pi_half_duration,80)
        self.assertIn('electron_pi_duration',json.loads(path.read_text())['parameters']['electron'])
        snapshot=self.store.update({'electron':{'electron_pi_duration':224,'electron_pi_half_duration':108}})
        ou=NuclearOpsOPXUtils(name='independent_gate_test',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(snapshot)
        from qm import qua
        with qua.program() as program:
            ou.init_program();sna.electron_gate(NS(ou=ou),'pi/2');sna.electron_gate(NS(ou=ou),'pi')
        emitted=[p for p in plays(program._program.to_dict()) if p['qe']['name']=='MW']
        self.assertEqual([p['duration']['literal']['value'] for p in emitted],['27','56'])

    def test_configure_real_scan_and_atomic_tracker_publication(self):
        tracker=self.make_settings_tracker()
        q=NS(tt=tracker,transition_tracker=tracker,gated_counter=NS(trace=NS(),set_n_values=Mock()),
             awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()),snv_calibration_updated=Mock(),
             acquisition_progress=Mock(),log=Mock())
        n=SnVCalibration('mw_gate',str(ROOT/'UserScripts/Qinu/SnV_MW_gate_timing_calibration.py'))
        n.configure(q,use_tracker_period=False,rabi_periods_ns=list(range(368,465,16)),amplitude_percent=94,sweeps=2,repetitions=100)
        self.assertEqual(n.expected_rows,56)
        self.assertEqual(n.parameters['gate'],['pi/2','pi'])
        ou=NuclearOpsOPXUtils(name='gate_scan_test',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(n.setup_parameters);q.nuclear_ops_opx_utils=ou
        for gate in ('pi/2','pi'):
            frame=data().query('gate == @gate').iloc[:1].copy();frame['Rabi_period']=436
            ou.create_fast_sweep_qua_arrays(frame)
            with patch.object(ou,'set_laser_power'):
                seq=n.mw_gate_sequence(n,frame)
            emitted=[p for p in plays(seq.program._program.to_dict()) if p['qe']['name']=='MW']
            self.assertEqual(len(emitted),1)
            self.assertEqual(int(emitted[0]['duration']['literal']['value'])*4,108 if gate=='pi/2' else 216)
        n.pld=NS(data=NS(df=data()));n.start_time=integration.datetime.datetime.now()
        Path(n.save_dir).mkdir(parents=True,exist_ok=True)
        with patch.object(integration.NuclearOPs,'run_measurement'):
            n.run_measurement(threading.Event())
        self.assertEqual(tracker.setup_parameters.electron.electron_pi_duration,224)
        self.assertEqual(tracker.setup_parameters.electron.electron_pi_half_duration,108)
        self.assertEqual(tracker.setup_parameters.electron.electron_rabi_opx_amp,94)
        self.assertEqual(tracker.setup_parameters.electron.electron_rabi_period,432)
        self.assertEqual(tracker.estimate_snv_rabi_period(94),432)
        self.assertTrue(Path(tracker.log_folder,'snv_mw_gate_timings.json').exists())
        # Aborting a later scan must not replace either result.
        before=tracker.setup_parameters.to_dict();abort=threading.Event();abort.set()
        with patch.object(integration.NuclearOPs,'run_measurement'):n.run_measurement(abort)
        self.assertEqual(tracker.setup_parameters.to_dict(),before)

    def test_spin_photon_program_uses_new_independent_gate_times(self):
        import test_spin_photon_timing as timing
        snapshot=self.store.update({'electron':{'electron_pi_duration':224,'electron_pi_half_duration':108}})
        ou=NuclearOpsOPXUtils(name='correlation_gate_times',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(snapshot)
        frame=pd.DataFrame(dict(init_state=['e2'],SSR_state=['e1'],Laser_620_pi_power=[900],cooldown_time=[500]))
        ou.create_fast_sweep_qua_arrays(frame)
        owner=NS(queue=NS(nuclear_ops_opx_utils=ou,awg=NS(qm=None,qmm=None,_configuration=None)))
        with patch.object(ou,'set_laser_power'):
            sequence=timing.load_functions()['ret_ret_mcas']({})(owner,frame)
        emitted=[p for p in plays(sequence.program._program.to_dict()) if p['qe']['name']=='MW']
        self.assertEqual([int(p['duration']['literal']['value'])*4 for p in emitted],[108,224])

    def test_tracker_estimate_requires_matching_amplitude_or_measured_curve(self):
        tracker=self.make_settings_tracker()
        self.assertEqual(tracker.estimate_snv_rabi_period(100),208)
        with self.assertRaises(ValueError):tracker.estimate_snv_rabi_period(94)
        with patch.object(integration.tracker_module,'save_values_to_file'):
            tracker.save_snv_rabi_calibration([.2,.5,1.],[1.,2.5,5.])
        self.assertAlmostEqual(tracker.estimate_snv_rabi_period(80),250)

    def test_gui_manual_and_auto_queue_and_plot(self):
        q=self.make_test_queue()
        # This queue fixture intentionally has no tracker calibration API; select manual input.
        window=QtWidgets.QMainWindow();self.addCleanup(window.close)
        dock=MWGateTimingCalibrationDock(q,window)
        q.tt.estimate_snv_rabi_period=lambda amplitude:414
        dock.periods.setText('ignored while automatic')
        dock.auto_period.setChecked(True)
        np.testing.assert_equal(dock.scan_periods(),np.arange(368,465,16))
        dock.auto_period.setChecked(False);dock.periods.setText('368, 384, 400, 416, 432, 448, 464')
        dock.controls['amplitude_percent'].setValue(94)
        dock.start.click();self.assertEqual(q.q.qsize(),1)
        module=q.q.queue[0]['module_name'];self.addCleanup(integration.sys.modules.pop,module,None)
        with patch.object(SnVCalibration, "configure") as configure, patch.object(SnVCalibration, "run") as run:
            q.mainloop_handler()
            configure.assert_called_once()
            run.assert_called_once_with(q.thread.stop_request)
            self.assertEqual(configure.call_args.kwargs['amplitude_percent'],94)
        q.finish_measurement()
        curves=summarize_mw_gate_timings(data());selected=select_mw_gate_timings(curves)
        dock.update_result(dict(kind='mw_gate',status='Saved actual times: pi/2 108 ns, pi 224 ns',gate_curves=curves,gate_selected=selected))
        self.assertEqual(dock.results.item(0,2).text(),'108')
        self.assertEqual(dock.results.item(1,2).text(),'224')
        window.addDockWidget(QtCore.Qt.RightDockWidgetArea,dock);window.resize(1250,1000);window.show();self.app.processEvents()
        window.grab().save(str(ROOT/'tmp/mw_gate_timing_tab_preview.png'))
        dock.run_progress.disconnect_queue()

if __name__=='__main__':unittest.main()

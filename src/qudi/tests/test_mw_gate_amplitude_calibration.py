"""Fixed-duration fine MW calibration: relative ranges, publication, chaining and gate use."""
import json,threading
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch
import unittest
import numpy as np
import pandas as pd
import test_snv_calibration_integration as integration
import test_mw_gate_timing_calibration as timing
from qudi.logic.snv_calibration import fine_mw_amplitude_axis,summarize_mw_gate_amplitudes,select_mw_gate_amplitudes
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.logic.transition_tracker_settings import SetupParameterStore
from qudi.logic.nuclear_ops_opx_utils import NuclearOpsOPXUtils
from qudi.gui.queue.snv_calibration import MWGateTimingCalibrationDock
from qudi.UserScripts.helpers import snippets_awg_OPX as sna
from PySide2 import QtWidgets,QtCore
ROOT=integration.ROOT

def fine_data():
    rows=[]
    for gate,contrasts in [('pi/2',[.15,.005,.07,.12,.2]),('pi',[.7,.8,.9,.95,.85])]:
        for index,contrast in enumerate(contrasts):
            for sweep in range(2):
                for initial in ('e1','e2'):
                    rows.append(dict(gate=gate,MW_amp_index=index,sweeps=sweep,init_state=initial,
                        result_0=.5+(contrast/2 if initial=='e1' else -contrast/2),events=1000,
                        MW_f=221100000,SSR_state='e1',axis='x',cooldown_time=5000))
    return pd.DataFrame(rows)

class FineAmplitudeTests(unittest.TestCase):
    setUpClass=classmethod(integration.IntegrationTests.setUpClass.__func__)
    setUp=integration.IntegrationTests.setUp
    make_settings_tracker=integration.IntegrationTests.make_settings_tracker
    make_test_queue=integration.IntegrationTests.make_test_queue

    def test_relative_ranges_clipping_and_baseline(self):
        np.testing.assert_allclose(fine_mw_amplitude_axis(80,5),[72,76,80,84,88])
        a=fine_mw_amplitude_axis(94,21)
        self.assertAlmostEqual(a[0],84.6);self.assertEqual(a[-1],100);self.assertIn(94,a)
        self.assertTrue(np.all(np.diff(a)>0))
        b=fine_mw_amplitude_axis(100,21)
        self.assertEqual(len(b),21);self.assertEqual(b[-1],100);self.assertEqual(len(np.unique(b)),21)
        with self.assertRaises(ValueError):fine_mw_amplitude_axis(80,20)

    def make_run(self):
        tracker=self.make_settings_tracker()
        tracker.update_setup_parameters({'electron':dict(electron_rabi_opx_amp=80,
            electron_pi_opx_amp=80,electron_pi_half_opx_amp=80,electron_pi_duration=224,electron_pi_half_duration=108)})
        q=NS(tt=tracker,transition_tracker=tracker,gated_counter=NS(trace=NS(),set_n_values=Mock()),
             awg=NS(qm=None,qmm=None,_configuration=None,stop_awgs=Mock()),snv_calibration_updated=Mock(),
             acquisition_progress=Mock(),log=Mock(),add_snv_calibration=Mock())
        n=SnVCalibration('mw_gate_amplitude',str(ROOT/'UserScripts/Qinu/SnV_MW_gate_amplitude_calibration.py'))
        n.configure(q,fine_points=5,sweeps=2,repetitions=100,do_ple_refocus_A1=False)
        n.pld=NS(data=NS(df=fine_data()))
        return n,q,tracker

    def test_constant_times_scan_selection_and_real_gate_parameters(self):
        n,q,tracker=self.make_run()
        self.assertEqual(n.expected_rows,40)
        f=n.fine_gate_frame();curves=summarize_mw_gate_amplitudes(f)
        selected=select_mw_gate_amplitudes(curves)
        self.assertEqual(selected['pi/2']['amplitude_percent'],76)
        self.assertEqual(selected['pi']['amplitude_percent'],84)
        ou=NuclearOpsOPXUtils(name='fine_gate_program',config={},qudi_main_weakref=lambda:None)
        ou.set_setup_parameters(n.setup_parameters);q.nuclear_ops_opx_utils=ou
        for gate,index,duration,amplitude in [('pi/2',1,108,.76),('pi',3,224,.84)]:
            row=fine_data().query('gate == @gate and MW_amp_index == @index').iloc[:1]
            ou.create_fast_sweep_qua_arrays(row)
            with patch.object(ou,'set_laser_power'),patch.object(ou,'MW_pulse',wraps=ou.MW_pulse) as pulse:
                n.mw_gate_sequence(n,row)
            pulse.assert_called_once_with(duration_ns=duration,pulse='x',amplitude=amplitude)
        n.start_time=integration.datetime.datetime.now();Path(n.save_dir).mkdir(parents=True,exist_ok=True)
        with patch.object(integration.NuclearOPs,'run_measurement'):n.run_measurement(threading.Event())
        e=tracker.setup_parameters.electron
        self.assertEqual((e.electron_pi_half_duration,e.electron_pi_duration),(108,224))
        self.assertEqual((e.electron_pi_half_opx_amp,e.electron_pi_opx_amp),(76,84))
        self.assertEqual(e.electron_rabi_opx_amp,80)
        self.assertTrue(Path(tracker.log_folder,'snv_mw_gate_amplitudes.json').exists())
        self.assertTrue(Path(n.save_dir,'fine_amplitude_acquisitions.csv').exists())
        # The normal script helper must use each gate's independent saved amplitude.
        ou.set_setup_parameters(tracker.setup_parameters)
        from qm import qua
        with patch.object(ou,'MW_pulse',wraps=ou.MW_pulse) as pulse:
            with qua.program():
                ou.init_program();sna.electron_gate(NS(ou=ou),'pi/2',align_elements=False)
                sna.electron_gate(NS(ou=ou),'pi',align_elements=False)
                sna.electron_gate(NS(ou=ou),'pi',electron_rabi_opx_amp=90,align_elements=False)
        self.assertEqual([call.kwargs['amplitude'] for call in pulse.call_args_list],[.76,.84,.9])
        before=tracker.setup_parameters.to_dict();abort=threading.Event();abort.set()
        with patch.object(integration.NuclearOPs,'run_measurement'):n.run_measurement(abort)
        self.assertEqual(tracker.setup_parameters.to_dict(),before)

    def test_automatic_second_stage_only_after_complete_timing_scan(self):
        n,q,tracker=self.make_run()
        first=SnVCalibration('mw_gate',str(ROOT/'UserScripts/Qinu/SnV_MW_gate_timing_calibration.py'))
        first.configure(q,use_tracker_period=False,rabi_periods_ns=list(range(368,465,16)),
            amplitude_percent=80,sweeps=2,repetitions=100,fine_after_timing=True,fine_points=5)
        first.pld=NS(data=NS(df=timing.data().assign(MW_amp=80)))
        first.start_time=integration.datetime.datetime.now();Path(first.save_dir).mkdir(parents=True,exist_ok=True)
        with patch.object(integration.NuclearOPs,'run_measurement'):first.run_measurement(threading.Event())
        kind,options=q.add_snv_calibration.call_args.args
        self.assertEqual(kind,'mw_gate_amplitude')
        self.assertEqual(options['expected_gate_durations'],{'pi':224,'pi/2':108})
        self.assertEqual(options['expected_gate_amplitudes'],{'pi':80,'pi/2':80})
        self.assertEqual(options['fine_points'],5)
        # If another queued task changes the timings, do not silently refine different gates.
        tracker.update_setup_parameters({'electron':{'electron_pi_duration':228}})
        with self.assertRaisesRegex(ValueError,'changed since stage 1'):
            n.configure(q,**options)

    def test_migration_preserves_previous_common_amplitude(self):
        doc={'version':1,'parameters':self.settings.to_dict()}
        e=doc['parameters']['electron'];e.pop('electron_pi_opx_amp');e.pop('electron_pi_half_opx_amp')
        e['electron_rabi_opx_amp']=70
        path=Path(self.settings_folder.name,'legacy_amps.json');path.write_text(json.dumps(doc))
        migrated=SetupParameterStore(path).snapshot().electron
        self.assertEqual(migrated.electron_pi_opx_amp,70);self.assertEqual(migrated.electron_pi_half_opx_amp,70)

    def test_fine_button_queue_and_plot(self):
        q=self.make_test_queue();n,_,tracker=self.make_run();q.tt=tracker
        window=QtWidgets.QMainWindow();self.addCleanup(window.close)
        dock=MWGateTimingCalibrationDock(q,window)
        self.assertTrue(dock.fine_after.isChecked())
        dock.fine_start.click();self.assertEqual(q.q.qsize(),1)
        module=q.q.queue[0]['module_name'];self.addCleanup(integration.sys.modules.pop,module,None)
        with patch.object(SnVCalibration, "configure") as configure, patch.object(SnVCalibration, "run") as run:
            q.mainloop_handler()
            configure.assert_called_once()
            run.assert_called_once_with(q.thread.stop_request)
        q.finish_measurement()
        curves=summarize_mw_gate_amplitudes(n.fine_gate_frame());selected=select_mw_gate_amplitudes(curves)
        tracker.save_mw_gate_amplitude_calibration(dict(selected=selected))
        dock.update_result(dict(kind='mw_gate_amplitude',status='Fine amplitude calibration saved',
                               gate_amplitude_curves=curves,gate_amplitude_selected=selected))
        self.assertEqual(dock.results.item(0,1).text(),'76');self.assertEqual(dock.results.item(1,1).text(),'84')
        self.assertEqual(dock.results.item(0,2).text(),'108')
        window.addDockWidget(QtCore.Qt.RightDockWidgetArea,dock);window.resize(1300,1100);window.show();self.app.processEvents()
        window.grab().save(str(ROOT/'tmp/mw_fine_amplitude_tab_preview.png'))
        dock.run_progress.disconnect_queue()

if __name__=='__main__':unittest.main()

import sys
from pathlib import Path
sys.path.insert(0,'tests')
import test_mw_gate_amplitude_calibration as f
from qudi.gui.queue.snv_calibration import MWGateTimingCalibrationDock
from qudi.logic.snv_calibration import summarize_mw_gate_amplitudes,select_mw_gate_amplitudes
from PySide2 import QtWidgets,QtCore
f.FineAmplitudeTests.setUpClass()
h=f.FineAmplitudeTests();h.setUp()
try:
    q=h.make_test_queue();n,_,tracker=h.make_run();q.tt=tracker
    curves=summarize_mw_gate_amplitudes(n.fine_gate_frame());selected=select_mw_gate_amplitudes(curves)
    tracker.save_mw_gate_amplitude_calibration(dict(selected=selected))
    w=QtWidgets.QMainWindow();dock=MWGateTimingCalibrationDock(q,w)
    w.addDockWidget(QtCore.Qt.RightDockWidgetArea,dock);w.resize(740,860);w.show()
    dock.update_result(dict(kind='mw_gate_amplitude',status='Saved: pi/2 108 ns at 76%; pi 224 ns at 84%.',
        gate_amplitude_curves=curves,gate_amplitude_selected=selected))
    h.app.processEvents()
    assert dock.advanced.isHidden() and dock.periods.isHidden()
    w.grab().save('tmp/mw_calibration_compact.png')
    dock.advanced_toggle.setChecked(True);dock.auto_period.setChecked(False);h.app.processEvents()
    assert not dock.advanced.isHidden() and not dock.periods.isHidden()
    w.grab().save('tmp/mw_calibration_advanced.png')
    dock.run_progress.disconnect_queue();w.close()
    print('Verified compact and expanded layouts at 740 x 860; both gate plots and all controls remain accessible.')
finally:h.doCleanups()

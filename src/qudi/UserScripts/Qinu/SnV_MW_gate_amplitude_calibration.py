"""Fine MW amplitude calibration at fixed, independently saved pi/2 and pi times."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('mw_gate_amplitude',__file__)

def run_fun(abort,**kwargs):
    queue=kwargs.pop('queue')
    nuclear.start_calibration(abort,queue,**kwargs)

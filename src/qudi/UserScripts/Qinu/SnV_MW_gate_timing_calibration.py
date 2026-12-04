"""Calibrate independent pi/2 and pi durations from paired preparation contrast."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('mw_gate',__file__)

def run_fun(abort,**kwargs):
    queue=kwargs.pop('queue')
    nuclear.start_calibration(abort,queue,**kwargs)

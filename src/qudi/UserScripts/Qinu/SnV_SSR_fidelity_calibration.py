"""Queue-owned SSR fidelity calibration from transition-tracker settings."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('ssr',__file__)

def run_fun(abort,**kwargs):
    queue=kwargs.pop('queue')
    nuclear.start_calibration(abort,queue,**kwargs)

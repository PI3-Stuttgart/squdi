"""Queue-owned optical power Rabi sweep; controls supplied by its calibration tab."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear = SnVCalibration("optical_power", __file__)

def run_fun(abort, **kwargs):
    queue = kwargs.pop("queue")
    nuclear.start_calibration(abort, queue, **kwargs)

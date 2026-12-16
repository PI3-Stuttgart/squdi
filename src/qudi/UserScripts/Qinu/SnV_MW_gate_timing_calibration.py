"""Calibrate independent pi/2 and pi durations from paired preparation contrast."""
from qudi.logic.recording_storage import MeasurementStorage
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('mw_gate',__file__)

MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **options):
    nuclear.configure(queue, **options)

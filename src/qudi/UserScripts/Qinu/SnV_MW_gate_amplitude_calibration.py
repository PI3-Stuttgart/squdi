"""Fine MW amplitude calibration at fixed, independently saved pi/2 and pi times."""
from qudi.logic.recording_storage import MeasurementStorage
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('mw_gate_amplitude',__file__)

MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **options):
    nuclear.configure(queue, **options)
